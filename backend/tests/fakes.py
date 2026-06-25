"""
Deterministic fake LLM clients for testing orchestration and failure handling.

These exist to test PLUMBING, never quality. They let us prove the graph wires
state correctly, that grounding enforcement downgrades hallucinated spans, and
that a failing agent degrades gracefully — all without an API key and with no
non-determinism. The real precision/recall/hallucination numbers come from the
live model via run_evals.py, never from these. Keeping that line bright is a
deliberate discipline: stubs verify control flow, the live model measures truth.
"""

from __future__ import annotations

from typing import Type, TypeVar

from pydantic import BaseModel

from schema import (
    Claim,
    ClaimType,
    EvidenceSource,
    ExtractionResult,
    Finding,
    Severity,
    Verdict,
)

T = TypeVar("T", bound=BaseModel)


class ScriptedClient:
    """Returns canned typed objects keyed by the schema requested.

    Routing is by schema type and a light read of the prompt, which is all the
    orchestrator needs to exercise every node deterministically.
    """

    def __init__(self, *, corpus_findings=None, authority_findings=None,
                 quote_findings=None, claims=None):
        self._claims = claims if claims is not None else _default_claims()
        self._corpus = corpus_findings if corpus_findings is not None else []
        self._authority = authority_findings if authority_findings is not None else []
        self._quotes = quote_findings if quote_findings is not None else []

    def structured(self, *, system: str, user: str, schema: Type[T],
                   temperature: float = 0.0) -> T:
        name = schema.__name__

        if name == "ExtractionResult":
            return ExtractionResult(claims=self._claims)  # type: ignore[return-value]

        if name == "_RoutedClaims":
            # Echo claims back with deterministic routing applied.
            routed = []
            for c in self._claims:
                c2 = c.model_copy()
                c2.evidence_source = (
                    EvidenceSource.CORPUS
                    if c.claim_type == ClaimType.FACT
                    else EvidenceSource.EXTERNAL_AUTHORITY
                )
                routed.append(c2)
            return schema(claims=routed)  # type: ignore[call-arg]

        if name == "_Findings":
            # Distinguish verifier vs confidence vs which verifier by the prompt.
            sys_lower = system.lower()
            if "calibrate confidence" in sys_lower:
                # Confidence scorer: echo whatever findings were passed in.
                import json
                payload = json.loads(user.split("=== FINDINGS (JSON) ===")[1])
                out = []
                for raw in payload:
                    f = Finding(**raw)
                    f.confidence = 0.9
                    f.confidence_reasoning = "scripted"
                    out.append(f)
                return schema(findings=out)  # type: ignore[call-arg]
            if "verify factual" in sys_lower or "consistency check" in sys_lower:
                return schema(findings=self._corpus)  # type: ignore[call-arg]
            # Check the quote branch before the citation branch: the quote-checker
            # prompt mentions "citation review", so the more specific marker wins.
            if "direct quotes" in sys_lower:
                return schema(findings=self._quotes)  # type: ignore[call-arg]
            if "citation" in sys_lower:
                return schema(findings=self._authority)  # type: ignore[call-arg]
            return schema(findings=[])  # type: ignore[call-arg]

        if name == "_Memo":
            return schema(memo="Scripted memo for the judge.")  # type: ignore[call-arg]

        raise AssertionError(f"ScriptedClient has no script for schema {name}")


class FailingClient:
    """Raises on the Nth structured() call, to test graceful degradation."""

    def __init__(self, fail_on_call: int = 1, delegate=None):
        self.fail_on_call = fail_on_call
        self.calls = 0
        self.delegate = delegate or ScriptedClient()

    def structured(self, *, system, user, schema, temperature=0.0):
        self.calls += 1
        if self.calls == self.fail_on_call:
            raise RuntimeError("simulated agent failure")
        return self.delegate.structured(
            system=system, user=user, schema=schema, temperature=temperature
        )


def _default_claims() -> list[Claim]:
    return [
        Claim(
            id="claim-001",
            claim_type=ClaimType.FACT,
            text="the incident occurred on March 14, 2021",
            source_location="Statement of Undisputed Material Facts #3",
        ),
        Claim(
            id="claim-002",
            claim_type=ClaimType.CITATION,
            text="Privette v. Superior Court, 5 Cal.4th 689 (1993)",
            citation="Privette v. Superior Court, 5 Cal.4th 689 (1993)",
            proposition="A hirer is never liable for a contractor employee's injuries.",
            source_location="Section III.A",
        ),
        Claim(
            id="claim-003",
            claim_type=ClaimType.QUOTE,
            text='"A hirer is never liable..."',
            quote="A hirer is never liable for injuries sustained by an independent contractor's employees when the injuries arise from the contracted work.",
            citation="Privette v. Superior Court",
            source_location="Section III.A",
        ),
    ]