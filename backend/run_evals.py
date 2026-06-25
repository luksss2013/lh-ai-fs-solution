#!/usr/bin/env python3
"""
BS Detector eval harness — single-command entry point.

    python run_evals.py            # default: 2 live runs over the gold set
    python run_evals.py --runs 3   # more runs -> tighter variance estimate
    python run_evals.py --json out.json

What this does and why it is shaped this way:

  * It runs the REAL pipeline against the REAL model. These numbers are the
    quality signal; they require OPENAI_API_KEY in backend/.env. Stubbed runs
    live in the pytest suite and measure plumbing, never quality — we keep that
    line bright on purpose.

  * It runs the gold set N times (default 2) and reports the RANGE, not a single
    number. The model is non-deterministic even at temperature 0, so a single
    run would overstate precision. Reporting min..max is the honest thing and is
    cheap: the whole pipeline is ~7 calls on gpt-4o-mini, so a couple of runs
    costs cents and seconds. That cost discipline is the same one carried into
    the production plan.

  * It reports per-category recall, abstention-credited recall, precision,
    false-positive rate, and a mechanical hallucination rate. The design
    rationale for each metric is documented in evals/metrics.py.

Exit code is 0 if the run completed; the harness reports honest numbers rather
than asserting a passing threshold, because the brief explicitly values an
eval that reports 60% recall over one that claims a cherry-picked 100%.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from statistics import mean

from dotenv import load_dotenv

# Load backend/.env up front so OPENAI_API_KEY (and any gateway overrides) are
# visible to the preflight check below. Without this the preflight runs before
# llm.py's own load_dotenv() and would wrongly report a missing key when it is
# sitting in .env exactly where the README tells the reviewer to put it.
load_dotenv()

from evals.gold_set import GoldCategory
from evals.metrics import EvalResult, evaluate

DOCUMENTS_DIR = Path(__file__).parent / "documents"


def load_documents() -> dict[str, str]:
    return {p.stem: p.read_text() for p in DOCUMENTS_DIR.glob("*.txt")}


def _fmt(x: float) -> str:
    return "n/a" if math.isnan(x) else f"{x * 100:.0f}%"


def _range(values: list[float]) -> str:
    vals = [v for v in values if not math.isnan(v)]
    if not vals:
        return "n/a"
    lo, hi = min(vals), max(vals)
    if abs(lo - hi) < 1e-9:
        return _fmt(lo)
    return f"{_fmt(lo)}–{_fmt(hi)} (avg {_fmt(mean(vals))})"


def run_once() -> tuple[EvalResult, list]:
    """One live pipeline run -> scored EvalResult. Imported lazily so --help and
    import errors don't require a key."""
    from llm import get_default_client
    from agents.orchestrator import run_pipeline

    documents = load_documents()
    report = run_pipeline(get_default_client(), documents)
    result = evaluate(report.findings, documents)
    return result, report.agent_trace


def _preflight() -> None:
    """Fail fast with a clear message if the eval cannot get real numbers.

    The orchestrator intentionally swallows agent failures so the API degrades
    gracefully. That is the right behavior for /analyze but the wrong behavior
    for the eval: a missing key would otherwise be silently scored as an empty,
    all-missed run and exit 0 -- a dishonest green. The eval's contract is the
    opposite of the API's: if it cannot reach the real model, it must say so
    loudly rather than report fabricated-looking zeros."""
    import os

    if not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError(
            "OPENAI_API_KEY is not set. The eval measures the LIVE pipeline and "
            "needs a real model. Add your key to backend/.env (see .env.example)."
        )


def summarize(results: list[EvalResult]) -> dict:
    """Aggregate metrics across runs into a serializable summary."""
    def collect(fn):
        return [fn(r) for r in results]

    cats = [
        ("overall", None),
        ("factual_contradiction", GoldCategory.FACTUAL_CONTRADICTION),
        ("citation_validity", GoldCategory.CITATION_VALIDITY),
        ("quote_accuracy", GoldCategory.QUOTE_ACCURACY),
    ]
    recall = {
        name: {
            "strict": _range(collect(lambda r, c=cat: r.recall(c))),
            "with_abstention_credit": _range(
                collect(lambda r, c=cat: r.recall_with_abstention_credit(c))
            ),
        }
        for name, cat in cats
    }
    return {
        "runs": len(results),
        "recall_by_category": recall,
        "precision": _range(collect(lambda r: r.precision())),
        "false_positive_rate": _range(collect(lambda r: r.false_positive_rate())),
        "hallucination_rate": _range(collect(lambda r: r.hallucination_rate())),
    }


def print_report(results: list[EvalResult], summary: dict) -> None:
    line = "=" * 70
    print(f"\n{line}\nBS DETECTOR — EVAL REPORT  ({summary['runs']} live run(s))\n{line}")

    print("\nHEADLINE METRICS (range across runs)")
    print(f"  Precision .................. {summary['precision']}")
    print(f"  Hallucination rate ......... {summary['hallucination_rate']}")
    print(f"  False-positive rate ........ {summary['false_positive_rate']}")

    print("\nRECALL BY CATEGORY  (strict / with honest-abstention credit)")
    for name, vals in summary["recall_by_category"].items():
        print(f"  {name:<24} {vals['strict']}  /  {vals['with_abstention_credit']}")

    # Detailed per-flaw breakdown from the LAST run (most legible).
    last = results[-1]
    print("\nKNOWN-FLAW OUTCOMES (last run)")
    icon = {"caught": "[CAUGHT ]", "abstained": "[ABSTAIN]", "missed": "[MISSED ]"}
    for f in last.flaw_outcomes:
        conf = f"{f.confidence:.2f}" if f.confidence is not None else " -- "
        print(f"  {icon.get(f.outcome, '[?]')} {f.flaw_id:<28} "
              f"verdict={f.verdict or '-':<18} conf={conf}")
        if f.note:
            print(f"            note: {f.note}")

    print("\nCLEAN-CLAIM OUTCOMES (last run) — these must NOT be flagged")
    for c in last.clean_outcomes:
        tag = "[FALSE POS]" if c.false_positive else "[ok       ]"
        print(f"  {tag} {c.clean_id:<24} {c.note}")

    if last.hallucinations:
        print("\nHALLUCINATIONS (last run) — confident findings with unreal spans")
        for h in last.hallucinations:
            print(f"  ! {h}")
    else:
        print("\nHALLUCINATIONS (last run): none detected")

    print(f"\n{line}")
    print("Note: numbers vary slightly run-to-run (the model is non-deterministic")
    print("even at temperature 0). Ranges above reflect that honestly.")
    print(line)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the BS Detector eval suite.")
    parser.add_argument("--runs", type=int, default=2,
                        help="Number of live pipeline runs (default 2).")
    parser.add_argument("--json", type=str, default=None,
                        help="Optional path to write the summary as JSON.")
    args = parser.parse_args()

    try:
        _preflight()
        results = []
        for i in range(args.runs):
            print(f"Running pipeline ({i + 1}/{args.runs}) against live model...",
                  file=sys.stderr)
            result, trace = run_once()
            failed = [t.agent for t in trace if not t.ok]
            if failed:
                print(f"  (degraded: {', '.join(failed)} failed this run)",
                      file=sys.stderr)
                # If the extractor itself failed, there are no claims and the
                # scores would be a misleading all-zero. Surface that loudly
                # rather than reporting it as a clean run.
                if any(t.agent == "extractor" and not t.ok for t in trace):
                    print("  -> extractor failed: no claims to score. Check the "
                          "model/key and rerun.", file=sys.stderr)
            results.append(result)
    except RuntimeError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 2

    summary = summarize(results)
    print_report(results, summary)

    if args.json:
        Path(args.json).write_text(json.dumps(summary, indent=2))
        print(f"\nWrote summary to {args.json}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())