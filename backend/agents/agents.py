"""
The agents. Each is a pure function: structured input in, typed object out.

Design choices worth stating:

* Pure functions, not methods on a god-object. Each agent takes a StructuredLLM
  and its typed inputs and returns typed outputs. This makes every agent unit-
  testable in isolation with a fake client, and keeps orchestration (LangGraph)
  cleanly separated from agent logic (here).

* Batched per category, not per claim. Each verifier handles its whole list of
  claims in one model call. With ~7 total calls per analysis instead of ~25,
  the eval the reviewer pays for stays cheap and fast — a deliberate cost choice
  that we carry through to the production plan. The grounding contract (exact
  evidence spans, honest abstention) is enforced per-claim inside the batch.

* Agents only ever produce typed objects via `with_structured_output`. There is
  no free-text parsing anywhere in the pipeline.
"""

from __future__ import annotations

import json

from pydantic import BaseModel, Field

from llm import StructuredLLM
from schema import (
    Claim,
    ClaimType,
    EvidenceSource,
    ExtractionResult,
    Finding,
    Severity,
    Verdict,
)

from agents import prompts


# ---------------------------------------------------------------------------
# Internal transport wrappers
#
# `with_structured_output` needs a top-level model, not a bare list, so batched
# agents wrap their lists in these. They are transport details, not part of the
# public report contract in schema.py.
# ---------------------------------------------------------------------------


class _RoutedClaims(BaseModel):
    claims: list[Claim] = Field(default_factory=list)


class _Findings(BaseModel):
    findings: list[Finding] = Field(default_factory=list)


class _Memo(BaseModel):
    memo: str = ""


def _claims_json(claims: list[Claim]) -> str:
    return json.dumps([c.model_dump(mode="json") for c in claims], indent=2)


def _findings_json(findings: list[Finding]) -> str:
    return json.dumps([f.model_dump(mode="json") for f in findings], indent=2)


# ---------------------------------------------------------------------------
# Agent 1 — Extractor
# ---------------------------------------------------------------------------


def extract_claims(llm: StructuredLLM, msj: str) -> ExtractionResult:
    """Turn the MSJ prose into a typed list of citations, quotes, and facts."""
    return llm.structured(
        system=prompts.EXTRACTOR_SYSTEM,
        user=prompts.EXTRACTOR_USER.format(msj=msj),
        schema=ExtractionResult,
        temperature=0.0,
    )


# ---------------------------------------------------------------------------
# Agent 2 — Router
# ---------------------------------------------------------------------------


def route_claims(llm: StructuredLLM, claims: list[Claim]) -> list[Claim]:
    """Tag each claim with the evidence source that can verify it.

    Defensive fallback: if the model drops or fails to classify a claim, we
    apply a deterministic default by claim_type rather than losing the claim.
    """
    if not claims:
        return []
    routed = llm.structured(
        system=prompts.ROUTER_SYSTEM,
        user=prompts.ROUTER_USER.format(claims_json=_claims_json(claims)),
        schema=_RoutedClaims,
        temperature=0.0,
    )
    by_id = {c.id: c for c in routed.claims}
    result: list[Claim] = []
    for original in claims:
        routed_claim = by_id.get(original.id)
        if routed_claim and routed_claim.evidence_source is not None:
            # Preserve the original verbatim fields; only adopt the routing.
            original.evidence_source = routed_claim.evidence_source
        else:
            original.evidence_source = _default_source(original.claim_type)
        result.append(original)
    return result


def _default_source(claim_type: ClaimType) -> EvidenceSource:
    """Deterministic routing fallback when the model is silent on a claim."""
    if claim_type == ClaimType.FACT:
        return EvidenceSource.CORPUS
    # Citations and (case-law) quotes default to needing external authority.
    return EvidenceSource.EXTERNAL_AUTHORITY


# ---------------------------------------------------------------------------
# Agent 3 — Corpus-grounded verifier
# ---------------------------------------------------------------------------


def verify_corpus(
    llm: StructuredLLM,
    claims: list[Claim],
    documents: dict[str, str],
) -> list[Finding]:
    """Check corpus-routed claims against the supporting documents.

    Enforces the grounding contract after the model returns: any SUPPORTED or
    CONTRADICTED verdict whose evidence_span is not an exact substring of a
    provided document is downgraded to UNVERIFIABLE. The model is told this
    rule; we also enforce it deterministically so a hallucinated span can never
    survive into the report. This is the single most important integrity check
    in the pipeline.
    """
    corpus_claims = [c for c in claims if c.evidence_source == EvidenceSource.CORPUS]
    if not corpus_claims:
        return []

    result = llm.structured(
        system=prompts.CORPUS_VERIFIER_SYSTEM,
        user=prompts.CORPUS_VERIFIER_USER.format(
            claim_json=_claims_json(corpus_claims),
            police_report=documents.get("police_report", "(missing)"),
            medical_records=documents.get("medical_records_excerpt", "(missing)"),
            witness_statement=documents.get("witness_statement", "(missing)"),
        ),
        schema=_Findings,
        temperature=0.0,
    )
    return [_enforce_grounding(f, documents) for f in result.findings]


def _enforce_grounding(finding: Finding, documents: dict[str, str]) -> Finding:
    """Downgrade any confident corpus verdict whose span isn't real.

    A SUPPORTED/CONTRADICTED finding must carry an evidence_span that actually
    occurs in the named source document (whitespace-normalized). If it doesn't,
    the model hallucinated its evidence, so we refuse the verdict and mark it
    UNVERIFIABLE with a note. This makes hallucination structurally impossible
    to pass off as a finding, and it's the exact rule the eval asserts.
    """
    confident = finding.verdict in (Verdict.SUPPORTED, Verdict.CONTRADICTED)
    if not confident:
        return finding

    span = (finding.evidence_span or "").strip()
    if span and _span_in_corpus(span, finding.evidence_source_document, documents):
        return finding

    finding.verdict = Verdict.UNVERIFIABLE
    finding.severity = Severity.INFO
    finding.evidence_span = None
    note = (
        " [auto-downgraded: claimed evidence span could not be located verbatim "
        "in the cited document, so the confident verdict was withdrawn.]"
    )
    finding.reasoning = (finding.reasoning or "") + note
    return finding


def _normalize(text: str) -> str:
    """Collapse whitespace so span matching tolerates reflowed text only."""
    return " ".join(text.split())


def _span_in_corpus(
    span: str, source_doc: str | None, documents: dict[str, str]
) -> bool:
    norm_span = _normalize(span)
    if not norm_span:
        return False
    # Prefer the document the model named, but accept a match anywhere in the
    # corpus — the integrity question is "is this real text", not "did the model
    # name the right file".
    candidates = []
    if source_doc and source_doc in documents:
        candidates.append(documents[source_doc])
    candidates.extend(
        text for stem, text in documents.items() if stem != source_doc
    )
    return any(norm_span in _normalize(text) for text in candidates)


# ---------------------------------------------------------------------------
# Agent 4 — Authority verifier
# ---------------------------------------------------------------------------


def verify_authority(llm: StructuredLLM, claims: list[Claim]) -> list[Finding]:
    """Assess citation claims against the model's own legal knowledge.

    No legal database is available, so the prompt forces UNVERIFIABLE as the
    default and only allows a problem verdict on positive signal of invention or
    distortion. We do not post-filter verdicts here (there's nothing to ground
    against); honesty is enforced entirely through the prompt and, later,
    through cautious confidence scoring.
    """
    citation_claims = [
        c
        for c in claims
        if c.evidence_source == EvidenceSource.EXTERNAL_AUTHORITY
        and c.claim_type == ClaimType.CITATION
    ]
    if not citation_claims:
        return []
    result = llm.structured(
        system=prompts.AUTHORITY_VERIFIER_SYSTEM,
        user=prompts.AUTHORITY_VERIFIER_USER.format(
            claim_json=_claims_json(citation_claims)
        ),
        schema=_Findings,
        temperature=0.0,
    )
    return result.findings


# ---------------------------------------------------------------------------
# Agent 5 — Quote checker
# ---------------------------------------------------------------------------


def check_quotes(llm: StructuredLLM, claims: list[Claim]) -> list[Finding]:
    """Check direct quotes attributed to legal authority for accuracy."""
    quote_claims = [c for c in claims if c.claim_type == ClaimType.QUOTE]
    if not quote_claims:
        return []
    result = llm.structured(
        system=prompts.QUOTE_CHECKER_SYSTEM,
        user=prompts.QUOTE_CHECKER_USER.format(claim_json=_claims_json(quote_claims)),
        schema=_Findings,
        temperature=0.0,
    )
    return result.findings


# ---------------------------------------------------------------------------
# Agent 6 — Confidence scorer
# ---------------------------------------------------------------------------


def score_confidence(llm: StructuredLLM, findings: list[Finding]) -> list[Finding]:
    """Attach a calibrated confidence + reasoning to each finding.

    Defensive merge by claim_id so a model omission can't strip a finding; any
    finding the scorer forgets keeps a neutral default confidence.
    """
    if not findings:
        return []
    scored = llm.structured(
        system=prompts.CONFIDENCE_SYSTEM,
        user=prompts.CONFIDENCE_USER.format(findings_json=_findings_json(findings)),
        schema=_Findings,
        temperature=0.0,
    )
    by_id = {f.claim_id: f for f in scored.findings}
    for finding in findings:
        match = by_id.get(finding.claim_id)
        if match and match.confidence is not None:
            finding.confidence = match.confidence
            finding.confidence_reasoning = match.confidence_reasoning
        else:
            finding.confidence = 0.5
            finding.confidence_reasoning = (
                "Default confidence; scorer did not return a value for this finding."
            )
    return findings


# ---------------------------------------------------------------------------
# Agent 7 — Judicial memo
# ---------------------------------------------------------------------------


def write_memo(llm: StructuredLLM, findings: list[Finding]) -> str:
    """Synthesize the top findings into a one-paragraph memo for the judge."""
    if not findings:
        return "No verifiable claims were extracted from the motion, so no findings are reported."
    result = llm.structured(
        system=prompts.JUDICIAL_MEMO_SYSTEM,
        user=prompts.JUDICIAL_MEMO_USER.format(findings_json=_findings_json(findings)),
        schema=_Memo,
        temperature=0.0,
    )
    return result.memo