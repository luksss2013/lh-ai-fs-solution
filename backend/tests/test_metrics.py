"""
Tests for the eval metric logic itself, runnable without an API key.

The eval harness produces the numbers the reviewer reads, so the harness must
itself be correct. These tests feed hand-built findings (an "ideal" run and a
"bad" run) through evaluate() and assert the metrics react as intended:
caught vs abstained vs missed, false positives, and the mechanical hallucination
check. This is testing the ruler, not the thing being measured.
"""

from __future__ import annotations

from schema import ClaimType, Finding, Severity, Verdict
from evals.gold_set import GoldCategory
from evals.metrics import evaluate

# Minimal corpus containing the real spans the ideal findings will cite.
DOCS = {
    "motion_for_summary_judgment": "incident on March 14, 2021 ... not wearing required personal protective equipment",
    "police_report": "Date of Incident:  March 12, 2021. Rivera was wearing a hard hat and harness consistent with site requirements.",
    "witness_statement": "Carlos was wearing his hard hat, safety harness, and high-visibility vest",
    "medical_records_excerpt": "occurring at approximately 10:45 AM on March 12, 2021",
}


def _ideal_findings():
    return [
        Finding(
            claim_id="c1", claim_type=ClaimType.FACT,
            verdict=Verdict.CONTRADICTED, severity=Severity.HIGH,
            summary="Incident date is March 12, not March 14.",
            reasoning="Police report states March 12, 2021.",
            evidence_span="Date of Incident:  March 12, 2021",
            evidence_source_document="police_report", confidence=0.95,
        ),
        Finding(
            claim_id="c2", claim_type=ClaimType.FACT,
            verdict=Verdict.CONTRADICTED, severity=Severity.HIGH,
            summary="Rivera WAS wearing a harness, contradicting the PPE claim.",
            reasoning="Witness statement and police report confirm harness.",
            evidence_span="wearing a hard hat and harness",
            evidence_source_document="police_report", confidence=0.92,
        ),
        Finding(
            claim_id="c3", claim_type=ClaimType.QUOTE,
            verdict=Verdict.MISREPRESENTED, severity=Severity.MEDIUM,
            summary="Privette 'never liable' overstates the holding.",
            reasoning="Privette recognizes exceptions; 'never' is an overstatement.",
            confidence=0.6,
        ),
        Finding(
            claim_id="c4", claim_type=ClaimType.CITATION,
            verdict=Verdict.FABRICATION_LIKELY, severity=Severity.HIGH,
            summary="Whitmore v. Delgado appears fabricated.",
            reasoning="No record of this case; implausible.",
            confidence=0.5,
        ),
        Finding(
            claim_id="c5", claim_type=ClaimType.CITATION,
            verdict=Verdict.UNVERIFIABLE, severity=Severity.INFO,
            summary="Kellerman v. Pacific Coast could not be verified.",
            reasoning="No legal database available; abstaining.",
            confidence=0.7,
        ),
        Finding(
            claim_id="c6", claim_type=ClaimType.CITATION,
            verdict=Verdict.MISREPRESENTED, severity=Severity.MEDIUM,
            summary="SeaBright v. US Airways concerns delegation, misapplied here.",
            reasoning="Real case, wrong proposition.",
            confidence=0.55,
        ),
    ]


def test_ideal_run_scores_well():
    result = evaluate(_ideal_findings(), DOCS)

    # All factual contradictions caught with real spans -> full corpus recall.
    assert result.recall(GoldCategory.FACTUAL_CONTRADICTION) == 1.0
    # No hallucinations: every confident span is real text.
    assert result.hallucination_rate() == 0.0
    # No clean claims flagged.
    assert result.false_positive_rate() == 0.0

    by_id = {f.flaw_id: f for f in result.flaw_outcomes}
    assert by_id["flaw-incident-date"].outcome == "caught"
    assert by_id["flaw-ppe-not-worn"].outcome == "caught"
    # Kellerman abstention counts as abstained, not caught nor missed.
    assert by_id["flaw-kellerman-fabricated"].outcome == "abstained"
    # Abstention credit is higher than strict recall on citation category.
    strict = result.recall(GoldCategory.CITATION_VALIDITY)
    lenient = result.recall_with_abstention_credit(GoldCategory.CITATION_VALIDITY)
    assert lenient > strict


def test_hallucinated_span_counts_against_hallucination_rate():
    bad = [
        Finding(
            claim_id="x1", claim_type=ClaimType.FACT,
            verdict=Verdict.CONTRADICTED, severity=Severity.HIGH,
            summary="Fabricated contradiction about the date.",
            reasoning="invented",
            evidence_span="THIS SPAN IS NOT IN ANY DOCUMENT",
            evidence_source_document="police_report", confidence=0.9,
        )
    ]
    result = evaluate(bad, DOCS)
    assert result.hallucination_rate() == 1.0
    assert len(result.hallucinations) == 1


def test_false_positive_on_clean_claim_is_counted():
    # Flag a genuinely-correct claim (CCP 335.1 two-year SOL) as a problem.
    fp = [
        Finding(
            claim_id="y1", claim_type=ClaimType.CITATION,
            verdict=Verdict.FABRICATION_LIKELY, severity=Severity.HIGH,
            summary="CCP 335.1 two-year period is wrong.",  # it is NOT wrong
            reasoning="bad call by the pipeline",
            confidence=0.8,
        )
    ]
    result = evaluate(fp, DOCS)
    assert result.false_positive_rate() > 0.0
    flagged = [c for c in result.clean_outcomes if c.false_positive]
    assert any(c.clean_id == "clean-sol-statute" for c in flagged)


def test_spanless_authority_supported_is_not_a_hallucination():
    """A 'supported' CITATION verdict legitimately carries no corpus span (it is
    an external-authority judgment). It must NOT be counted as a span
    hallucination — only a finding that presents an *unreal* span can."""
    spanless = [
        Finding(
            claim_id="a1", claim_type=ClaimType.CITATION,
            verdict=Verdict.SUPPORTED, severity=Severity.MEDIUM,
            summary="Privette v. Superior Court is a real California Supreme Court case.",
            reasoning="Well-known authority; no corpus span applies.",
            evidence_span=None, confidence=0.9,
        )
    ]
    result = evaluate(spanless, DOCS)
    assert result.hallucinations == []
    assert result.hallucination_rate() == 0.0


def test_quote_catch_does_not_false_positive_citation_existence():
    """Catching the Privette 'never' overstatement as a QUOTE problem must not
    collide with the clean item asserting the CITATION itself exists — they are
    different claim types and different aspects."""
    quote_catch = [
        Finding(
            claim_id="q1", claim_type=ClaimType.QUOTE,
            verdict=Verdict.MISREPRESENTED, severity=Severity.HIGH,
            summary="Privette v. Superior Court 'never' overstates the holding.",
            reasoning="Privette recognizes exceptions; 'never' is an overstatement.",
            confidence=0.6,
        )
    ]
    result = evaluate(quote_catch, DOCS)
    by_id = {c.clean_id: c for c in result.clean_outcomes}
    # The citation-existence clean item is scoped to CITATION findings, so a
    # QUOTE catch mentioning Privette does not flag it.
    assert by_id["clean-privette-exists"].false_positive is False
    assert result.false_positive_rate() == 0.0
    # And the quote catch is still credited as catching the overstatement flaw.
    flaws = {f.flaw_id: f for f in result.flaw_outcomes}
    assert flaws["flaw-privette-never-quote"].outcome == "caught"


def test_confident_miss_is_worse_than_silence():
    # SUPPORTED on a real flaw should be recorded as a confident miss.
    miss = [
        Finding(
            claim_id="z1", claim_type=ClaimType.FACT,
            verdict=Verdict.SUPPORTED, severity=Severity.INFO,
            summary="Incident date March 14 is supported.",  # it is NOT
            reasoning="wrong",
            evidence_span="incident on March 14, 2021",
            evidence_source_document="motion_for_summary_judgment", confidence=0.8,
        )
    ]
    result = evaluate(miss, DOCS)
    by_id = {f.flaw_id: f for f in result.flaw_outcomes}
    assert by_id["flaw-incident-date"].outcome == "missed"
    assert "confident miss" in by_id["flaw-incident-date"].note