"""
Orchestration + integrity tests. These run WITHOUT an API key, using scripted
fakes. They test control flow and the grounding contract — not model quality.

What they prove:
  * the LangGraph pipeline wires state correctly end to end;
  * the grounding guard downgrades any confident corpus verdict whose evidence
    span is not real text (hallucination cannot survive into the report);
  * a failing agent degrades gracefully: the run still returns a report with the
    failure recorded in agent_trace/errors, and downstream agents still run.
"""

from __future__ import annotations

from agents.orchestrator import run_pipeline
from schema import ClaimType, Finding, Severity, Verdict
from tests.fakes import FailingClient, ScriptedClient


DOCS = {
    "motion_for_summary_judgment": "The incident occurred on March 14, 2021.",
    "police_report": "Date of Incident: March 12, 2021. Rivera was wearing a hard hat and harness.",
    "medical_records_excerpt": "occurring at approximately 10:45 AM on March 12, 2021",
    "witness_statement": "Carlos was wearing his hard hat, safety harness, and high-visibility vest",
}


def test_pipeline_runs_end_to_end_and_assembles_report():
    client = ScriptedClient(
        corpus_findings=[
            Finding(
                claim_id="claim-001",
                claim_type=ClaimType.FACT,
                verdict=Verdict.CONTRADICTED,
                severity=Severity.HIGH,
                summary="MSJ date conflicts with the record.",
                reasoning="Police report states March 12, 2021.",
                evidence_span="Date of Incident: March 12, 2021",
                evidence_source_document="police_report",
            )
        ],
        authority_findings=[
            Finding(
                claim_id="claim-002",
                claim_type=ClaimType.CITATION,
                verdict=Verdict.UNVERIFIABLE,
                severity=Severity.INFO,
                summary="Cannot verify without a legal database.",
                reasoning="No corpus evidence; abstaining honestly.",
            )
        ],
        quote_findings=[
            Finding(
                claim_id="claim-003",
                claim_type=ClaimType.QUOTE,
                verdict=Verdict.MISREPRESENTED,
                severity=Severity.MEDIUM,
                summary="'never' overstates the holding.",
                reasoning="Privette recognizes exceptions.",
            )
        ],
    )

    report = run_pipeline(client, DOCS)

    assert report.claims_examined == 3
    # Two genuine problems (contradicted + misrepresented); the abstention is not a flag.
    assert report.flags_raised == 2
    assert report.judicial_memo == "Scripted memo for the judge."
    # Every finding got a confidence from the scorer node.
    assert all(f.confidence is not None for f in report.findings)
    # All seven agents ran and reported ok.
    assert [t.agent for t in report.agent_trace] == [
        "extractor", "router", "corpus_verifier", "authority_verifier",
        "quote_checker", "confidence_scorer", "judicial_memo",
    ]
    assert all(t.ok for t in report.agent_trace)
    assert report.errors == []


def test_hallucinated_evidence_span_is_downgraded():
    """A CONTRADICTED corpus finding citing a span that does not exist in any
    document must be auto-downgraded to UNVERIFIABLE — the core integrity rule."""
    client = ScriptedClient(
        corpus_findings=[
            Finding(
                claim_id="claim-001",
                claim_type=ClaimType.FACT,
                verdict=Verdict.CONTRADICTED,
                severity=Severity.HIGH,
                summary="Fabricated contradiction.",
                reasoning="Model invented this.",
                evidence_span="THIS TEXT APPEARS IN NO DOCUMENT WHATSOEVER",
                evidence_source_document="police_report",
            )
        ],
    )

    report = run_pipeline(client, DOCS)
    finding = next(f for f in report.findings if f.claim_id == "claim-001")

    assert finding.verdict == Verdict.UNVERIFIABLE
    assert finding.evidence_span is None
    assert "auto-downgraded" in finding.reasoning
    assert report.flags_raised == 0  # The bogus flag did not survive.


def test_real_evidence_span_survives_grounding_check():
    """A real span (whitespace-normalized) must be accepted, not over-filtered."""
    client = ScriptedClient(
        corpus_findings=[
            Finding(
                claim_id="claim-001",
                claim_type=ClaimType.FACT,
                verdict=Verdict.CONTRADICTED,
                severity=Severity.HIGH,
                summary="Date conflict.",
                reasoning="Record shows March 12.",
                evidence_span="Date of Incident:  March 12, 2021",  # extra spaces
                evidence_source_document="police_report",
            )
        ],
    )

    report = run_pipeline(client, DOCS)
    finding = next(f for f in report.findings if f.claim_id == "claim-001")
    assert finding.verdict == Verdict.CONTRADICTED
    assert finding.evidence_span is not None


def test_agent_failure_degrades_gracefully():
    """If the corpus verifier (call #3) raises, the run still completes with the
    failure recorded and later agents still execute."""
    client = FailingClient(fail_on_call=3, delegate=ScriptedClient())

    report = run_pipeline(client, DOCS)

    trace = {t.agent: t.ok for t in report.agent_trace}
    assert trace["corpus_verifier"] is False
    assert any("corpus_verifier failed" in e for e in report.errors)
    # Downstream agents still ran despite the mid-pipeline failure.
    assert "judicial_memo" in trace
    assert report.judicial_memo is not None


def test_missing_msj_returns_honest_empty_report():
    report = run_pipeline(ScriptedClient(), {"police_report": "x"})
    assert report.claims_examined == 0
    assert report.findings == []
    assert any("No Motion for Summary Judgment" in e for e in report.errors)