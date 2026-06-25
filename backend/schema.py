"""
Structured data contract for the BS Detector pipeline.

Every agent reads and writes these Pydantic models — never raw text blobs.
This file is the single source of truth for the shape of data that flows
between agents and out through the /analyze endpoint.

Design note: epistemic honesty is encoded in the type system. "Could not
verify" is a first-class Verdict, not an error or an afterthought. A claim
we cannot ground is a different outcome from a claim we have grounded as
false. Conflating the two is the exact failure mode this product exists to
prevent, so the schema refuses to let us conflate them.
"""

from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class ClaimType(str, Enum):
    """What kind of assertion was extracted from the brief."""

    CITATION = "citation"  # A reference to legal authority (a case, statute).
    QUOTE = "quote"  # A direct quotation attributed to an authority.
    FACT = "fact"  # A factual assertion about the underlying events.


class EvidenceSource(str, Enum):
    """Where the truth of a claim can be checked.

    This drives agent routing. The verification *standard* differs by source:
    claims checkable against the provided corpus can be grounded to an exact
    span; claims that require external legal authority cannot be grounded with
    the documents we were given, so they demand epistemic humility.
    """

    CORPUS = "corpus"  # Verifiable against the provided case-file documents.
    EXTERNAL_AUTHORITY = "external_authority"  # Needs a legal database we lack.


class Verdict(str, Enum):
    """The outcome of verifying a single claim.

    SUPPORTED and CONTRADICTED are confident, grounded outcomes. UNVERIFIABLE
    is the honest outcome when we lack the evidence to decide — it is NOT a
    failure, it is the correct answer for, e.g., whether an unfamiliar case
    citation actually exists. FABRICATION_LIKELY is reserved for claims with
    strong positive signal of invention, stated as a likelihood, never as a
    certainty we cannot possibly have without an authoritative source.
    """

    SUPPORTED = "supported"  # Evidence confirms the claim as stated.
    CONTRADICTED = "contradicted"  # Evidence directly contradicts the claim.
    MISREPRESENTED = "misrepresented"  # Authority exists but is overstated/distorted.
    FABRICATION_LIKELY = "fabrication_likely"  # Strong signal the source is invented.
    UNVERIFIABLE = "unverifiable"  # Insufficient evidence to decide. Honest abstention.


class Severity(str, Enum):
    """How much a confirmed problem matters to the motion's integrity."""

    HIGH = "high"  # Goes to a dispositive argument (e.g., the SOL date).
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"  # Noted, not a defect.


# ---------------------------------------------------------------------------
# Extracted claims (output of the Extractor agent)
# ---------------------------------------------------------------------------


class Claim(BaseModel):
    """A single verifiable assertion lifted from the Motion for Summary Judgment.

    The Extractor turns prose into a list of these. Each claim carries enough
    context (the proposition it supports, the verbatim text, where it sits in
    the brief) for a downstream verifier to check it without re-reading the
    whole document.
    """

    id: str = Field(description="Stable identifier, e.g. 'claim-001'.")
    claim_type: ClaimType
    text: str = Field(
        description="The verbatim text of the claim as it appears in the brief."
    )
    proposition: Optional[str] = Field(
        default=None,
        description=(
            "For citations/quotes: the legal proposition the authority is cited "
            "to support, in the brief's own framing."
        ),
    )
    citation: Optional[str] = Field(
        default=None,
        description="For citations/quotes: the normalized authority, e.g. "
        "'Privette v. Superior Court, 5 Cal.4th 689 (1993)'.",
    )
    quote: Optional[str] = Field(
        default=None,
        description="For quotes: the exact quoted language attributed to authority.",
    )
    source_location: Optional[str] = Field(
        default=None,
        description="Where in the MSJ this appears, e.g. 'Section III.A' or "
        "'Statement of Undisputed Material Facts #4'.",
    )

    # Set by the Router agent, not the Extractor.
    evidence_source: Optional[EvidenceSource] = Field(
        default=None,
        description="Which verification track this claim is routed to.",
    )


class ExtractionResult(BaseModel):
    """The Extractor's full output: every claim found in the brief."""

    claims: list[Claim] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Verification findings (output of the verifier agents)
# ---------------------------------------------------------------------------


class Finding(BaseModel):
    """The verified result for one claim.

    A Finding is only allowed to assert a problem if it can point at evidence.
    For CORPUS claims, `evidence_span` MUST be an exact substring of the cited
    source document — that constraint makes hallucination mechanically testable
    (see evals). For EXTERNAL_AUTHORITY claims we cannot ground a span, so the
    honest verdict is UNVERIFIABLE unless there is strong fabrication signal.
    """

    claim_id: str
    claim_type: ClaimType
    verdict: Verdict
    severity: Severity

    summary: str = Field(
        description="One-sentence, plain-language statement of the finding."
    )
    reasoning: str = Field(
        description="Why this verdict was reached. Must reference the evidence "
        "(or explain why no evidence could be found)."
    )

    evidence_span: Optional[str] = Field(
        default=None,
        description="Verbatim substring from the source document that supports "
        "or contradicts the claim. Required to assert CONTRADICTED/SUPPORTED "
        "on a corpus claim.",
    )
    evidence_source_document: Optional[str] = Field(
        default=None,
        description="Stem of the document the evidence_span came from, e.g. "
        "'police_report'.",
    )

    # Set by the Confidence agent.
    confidence: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="0..1 calibrated certainty in this finding.",
    )
    confidence_reasoning: Optional[str] = Field(
        default=None,
        description="Why the confidence is what it is — what would raise or "
        "lower it.",
    )


# ---------------------------------------------------------------------------
# Final report (assembled by the orchestrator)
# ---------------------------------------------------------------------------


class AgentStatus(BaseModel):
    """Per-agent execution record, so failures are visible, not silent."""

    agent: str
    ok: bool
    detail: Optional[str] = None


class VerificationReport(BaseModel):
    """The complete structured output returned by POST /analyze."""

    judicial_memo: Optional[str] = Field(
        default=None,
        description="One-paragraph synthesis of the top findings, written for "
        "a judge.",
    )
    findings: list[Finding] = Field(default_factory=list)
    claims_examined: int = 0
    flags_raised: int = Field(
        default=0,
        description="Count of findings with a non-SUPPORTED, non-INFO verdict.",
    )
    agent_trace: list[AgentStatus] = Field(
        default_factory=list,
        description="Execution status of each agent, including degraded runs.",
    )
    errors: list[str] = Field(
        default_factory=list,
        description="Non-fatal errors encountered; the report is still returned.",
    )
