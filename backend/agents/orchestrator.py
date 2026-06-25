"""
Pipeline orchestration via LangGraph.

Why LangGraph and not an autonomous agent loop: the spec asks for "agents" and
for "orchestration that handles failures gracefully." What it describes are
controlled, prompted stages with typed I/O — not an autonomous swarm choosing
its own steps. An autonomous ReAct loop would make the pipeline non-
deterministic and nearly impossible to evaluate honestly. So we model the
pipeline as an explicit StateGraph: deterministic control flow, typed state
passed between nodes, and a clear, inspectable topology.

The graph:

    extract -> route -> [corpus_verify, authority_verify, quote_check]
            -> merge -> confidence -> memo -> END

The three verifiers are independent stages over disjoint claim subsets; they run
as sequential nodes here (simple, debuggable) but are pure and could fan out.

Graceful degradation: every node is wrapped by `_safe`. If an agent raises, the
wrapper records an AgentStatus(ok=False) and the graph continues with whatever
state exists. A failed extractor yields an empty report with the error recorded;
a failed memo agent still returns all the findings. The endpoint never 500s on
an agent fault — it returns a partial, honest report. That is the difference
between a demo and something a legal team could trust.
"""

from __future__ import annotations

from typing import Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from llm import StructuredLLM
from schema import (
    AgentStatus,
    Claim,
    Finding,
    Severity,
    Verdict,
    VerificationReport,
)

from agents import agents


class PipelineState(TypedDict, total=False):
    """Typed state threaded through the graph. Each node adds to it."""

    documents: dict[str, str]
    msj: str
    claims: list[Claim]
    corpus_findings: list[Finding]
    authority_findings: list[Finding]
    quote_findings: list[Finding]
    findings: list[Finding]
    memo: str
    trace: list[AgentStatus]
    errors: list[str]


def _safe(state: PipelineState, agent_name: str, fn: Callable[[], dict]) -> dict:
    """Run one node body, converting any failure into recorded, non-fatal state.

    Returns a state-update dict (LangGraph merges it). On success it also appends
    an ok=True trace entry; on failure it appends ok=False plus an error string
    and returns no other changes, so downstream nodes see prior state intact.
    """
    trace = state.get("trace", [])
    errors = state.get("errors", [])
    try:
        update = fn()
        update.setdefault("trace", trace + [AgentStatus(agent=agent_name, ok=True)])
        return update
    except Exception as exc:  # noqa: BLE001 — deliberate: no agent may crash the run.
        detail = f"{type(exc).__name__}: {exc}"
        return {
            "trace": trace + [AgentStatus(agent=agent_name, ok=False, detail=detail)],
            "errors": errors + [f"{agent_name} failed: {detail}"],
        }


def build_pipeline(llm: StructuredLLM):
    """Compile and return the LangGraph pipeline for the given LLM client."""

    def extract_node(state: PipelineState) -> dict:
        def run():
            result = agents.extract_claims(llm, state["msj"])
            return {"claims": result.claims}

        return _safe(state, "extractor", run)

    def route_node(state: PipelineState) -> dict:
        def run():
            return {"claims": agents.route_claims(llm, state.get("claims", []))}

        return _safe(state, "router", run)

    def corpus_node(state: PipelineState) -> dict:
        def run():
            return {
                "corpus_findings": agents.verify_corpus(
                    llm, state.get("claims", []), state["documents"]
                )
            }

        return _safe(state, "corpus_verifier", run)

    def authority_node(state: PipelineState) -> dict:
        def run():
            return {
                "authority_findings": agents.verify_authority(
                    llm, state.get("claims", [])
                )
            }

        return _safe(state, "authority_verifier", run)

    def quote_node(state: PipelineState) -> dict:
        def run():
            return {"quote_findings": agents.check_quotes(llm, state.get("claims", []))}

        return _safe(state, "quote_checker", run)

    def merge_node(state: PipelineState) -> dict:
        # Pure combination of the three verifier outputs. No LLM call, so it is
        # not wrapped in _safe — it cannot fail in a way worth degrading over.
        findings = (
            state.get("corpus_findings", [])
            + state.get("authority_findings", [])
            + state.get("quote_findings", [])
        )
        return {"findings": findings}

    def confidence_node(state: PipelineState) -> dict:
        def run():
            return {
                "findings": agents.score_confidence(llm, state.get("findings", []))
            }

        return _safe(state, "confidence_scorer", run)

    def memo_node(state: PipelineState) -> dict:
        def run():
            return {"memo": agents.write_memo(llm, state.get("findings", []))}

        return _safe(state, "judicial_memo", run)

    graph = StateGraph(PipelineState)
    graph.add_node("extract", extract_node)
    graph.add_node("route", route_node)
    graph.add_node("corpus_verify", corpus_node)
    graph.add_node("authority_verify", authority_node)
    graph.add_node("quote_check", quote_node)
    graph.add_node("merge", merge_node)
    graph.add_node("confidence", confidence_node)
    graph.add_node("memo", memo_node)

    graph.add_edge(START, "extract")
    graph.add_edge("extract", "route")
    # Verifiers run over disjoint claim subsets after routing.
    graph.add_edge("route", "corpus_verify")
    graph.add_edge("corpus_verify", "authority_verify")
    graph.add_edge("authority_verify", "quote_check")
    graph.add_edge("quote_check", "merge")
    graph.add_edge("merge", "confidence")
    graph.add_edge("confidence", "memo")
    graph.add_edge("memo", END)

    return graph.compile()


def _is_flag(finding: Finding) -> bool:
    """A flag is any confirmed-or-suspected problem, not a clean/abstained claim."""
    return finding.verdict in (
        Verdict.CONTRADICTED,
        Verdict.MISREPRESENTED,
        Verdict.FABRICATION_LIKELY,
    )


def assemble_report(state: PipelineState) -> VerificationReport:
    """Project final graph state into the public VerificationReport contract."""
    findings = state.get("findings", [])
    return VerificationReport(
        judicial_memo=state.get("memo"),
        findings=findings,
        claims_examined=len(state.get("claims", [])),
        flags_raised=sum(1 for f in findings if _is_flag(f)),
        agent_trace=state.get("trace", []),
        errors=state.get("errors", []),
    )


def run_pipeline(llm: StructuredLLM, documents: dict[str, str]) -> VerificationReport:
    """End-to-end entry point: documents in, structured report out.

    The MSJ is located case-insensitively by filename stem so the pipeline does
    not depend on an exact key. If it is absent, we return an honest empty report
    rather than guessing.
    """
    msj_key = next(
        (k for k in documents if "motion" in k.lower() or "summary" in k.lower()),
        None,
    )
    if msj_key is None:
        return VerificationReport(
            judicial_memo=None,
            findings=[],
            claims_examined=0,
            flags_raised=0,
            agent_trace=[AgentStatus(agent="orchestrator", ok=False)],
            errors=["No Motion for Summary Judgment found in the provided documents."],
        )

    pipeline = build_pipeline(llm)
    initial: PipelineState = {
        "documents": documents,
        "msj": documents[msj_key],
        "trace": [],
        "errors": [],
    }
    final_state = pipeline.invoke(initial)
    return assemble_report(final_state)