# BS Detector

A multi-agent pipeline that verifies a legal brief against its own case file and
its cited authority, and produces a structured, auditable report — not a wall of
prose. Built for the *Rivera v. Harmon Construction Group* motion for summary
judgment.

The guiding principle: **a BS detector must not itself BS.** Catching a flaw is
only half the job; the other half is refusing to invent findings and saying
"could not verify" when that is the honest answer. The architecture, the prompts,
and the eval all enforce that.

If you only read three things: `backend/agents/agents.py` (the grounding guard
is there), `backend/evals/metrics.py` (what "precision" and "recall" actually
mean here), and `docs/reflection.md` (what I'd change). The rest is plumbing.

---

## Quick start

### Docker (recommended)

```bash
cp .env.example .env      # add your OpenAI API key
docker compose up --build
```

- API: `http://localhost:8002` (`POST /analyze`, `GET /health`)
- UI:  `http://localhost:5175`

### Manual

```bash
# backend
cd backend
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env       # add OPENAI_API_KEY
uvicorn main:app --reload --port 8002

# frontend
cd frontend && npm install && npm run dev
```

> Models: defaults to `gpt-4o-mini` (cheap/fast, the right default for an eval
> someone else pays to run). Override with `BSD_MODEL=gpt-4o` in `.env`.

---

## Running the evals

The eval suite measures the **live** pipeline against a hand-labeled gold set.

```bash
cd backend
source venv/bin/activate         # if not already
python run_evals.py              # 2 live runs, reports metric ranges
python run_evals.py --runs 3     # more runs -> tighter variance estimate
python run_evals.py --json out.json
```

It needs `OPENAI_API_KEY`. If the key is missing it fails loudly (exit 2) rather
than reporting a misleading green — see the reflection for why that asymmetry is
deliberate.

It runs the gold set a few times and reports each metric as a **range**, because
the model is non-deterministic even at temperature 0. The whole pipeline is ~7
model calls, so a couple of runs costs cents and seconds.

### The plumbing/quality split

Two test layers, kept deliberately separate:

| Command | What it tests | Needs a key? |
|---|---|---|
| `pytest` (in `backend/`) | Orchestration, graceful degradation, the grounding guard, and the eval **metric logic itself** — all with deterministic stubs | No |
| `python run_evals.py` | The **quality** of the live pipeline: recall, precision, hallucination rate | Yes |

Stubs verify control flow; the live model measures truth. We never let those two
get confused — a mock-backed quality number would be exactly the dishonest green
this product exists to prevent.

```bash
cd backend && pytest -q     # 9 tests, no key required
```

---

## Architecture

```
                       POST /analyze
                            │
                            ▼
   ┌──────────────────  LangGraph StateGraph  ──────────────────┐
   │                                                            │
   │  extract ─► route ─► corpus_verify ─► authority_verify ─►  │
   │                 │         (facts)        (citations)       │
   │                 │                                          │
   │                 └────────────────────► quote_check ─►      │
   │                                                            │
   │  ─► merge ─► confidence ─► judicial_memo ─► END             │
   │                                                            │
   └────────────────────────────────────────────────────────────┘
        every node wrapped for graceful degradation;
        typed Pydantic objects flow between nodes (never raw text)
```

**Agents are split by *where the truth lives*, not by vibe.** That is what makes
their roles non-overlapping:

| Agent | Role | Evidence source | Honesty rule |
|---|---|---|---|
| **Extractor** | Prose → typed claims (citations, quotes, facts) | — | Never judges, only extracts |
| **Router** | Tags each claim corpus vs external-authority | — | Deterministic fallback if model is silent |
| **Corpus verifier** | Facts/quotes vs the 4 case-file docs | provided corpus | Must cite an **exact span** or downgrade to "could not verify" |
| **Authority verifier** | Do citations support their proposition? | external (none available) | Abstains unless there's positive fabrication signal |
| **Quote checker** | Direct quotes altered/overstated? | external | Same abstention bar |
| **Confidence scorer** | Calibrated 0–1 + reasoning per finding | — | More cautious for un-grounded verdicts |
| **Judicial memo** | One-paragraph synthesis for the judge | — | May not assert anything findings marked "unverifiable" |

Why these boundaries: the *standard of proof differs by source*. A factual
contradiction can be grounded to a verbatim span in the documents we were given.
A citation's validity cannot — we have no legal database — so the honest default
there is abstention. Conflating the two is the failure mode this product exists
to prevent, so the type system (`schema.py`) refuses to let us conflate them.

### The grounding guard (the core integrity mechanism)

Any `CONTRADICTED`/`SUPPORTED` verdict on a corpus claim is only allowed to
survive if its `evidence_span` is **real verbatim text** in a source document
(whitespace-normalized). If the model invents a span, the orchestrator
auto-downgrades the verdict to `UNVERIFIABLE`. Hallucinated evidence cannot reach
the report — and the eval independently re-checks this to compute a *mechanical*
(non-LLM-judged) hallucination rate.

### Graceful degradation

Every LLM node is wrapped: if an agent raises, its failure is recorded in the
report's `agent_trace`/`errors` and the pipeline continues with whatever state
exists. `POST /analyze` never 500s on an agent fault — it returns a partial,
honest report. The UI surfaces degraded runs.

---

## Output shape

`POST /analyze` returns a `VerificationReport` (see `backend/schema.py`):

```jsonc
{
  "judicial_memo": "One paragraph for the judge…",
  "findings": [
    {
      "claim_id": "claim-003",
      "claim_type": "fact",
      "verdict": "contradicted",        // supported | contradicted | misrepresented
                                        //          | fabrication_likely | unverifiable
      "severity": "high",
      "summary": "…",
      "reasoning": "…",
      "evidence_span": "Date of Incident:  March 12, 2021",
      "evidence_source_document": "police_report",
      "confidence": 0.94,
      "confidence_reasoning": "…"
    }
  ],
  "claims_examined": 18,
  "flags_raised": 5,
  "agent_trace": [{ "agent": "extractor", "ok": true }, …],
  "errors": []
}
```

---

## Repo layout

```
backend/
  main.py                 FastAPI surface (thin)
  schema.py               the data contract — Pydantic models, verdict enums
  llm.py                  StructuredLLM protocol + live OpenAI client
  agents/
    prompts.py            every agent's explicit, named prompt (the real logic)
    agents.py             agents as pure functions (LLM in, typed object out)
    orchestrator.py       LangGraph StateGraph + graceful degradation
  evals/
    gold_set.py           hand-labeled flaws + clean claims (the ground truth)
    metrics.py            metric definitions, with rationale inline
  run_evals.py            single-command live eval harness
  tests/                  keyless plumbing + metric-logic tests
frontend/src/App.jsx      structured report UI
docs/
  reflection.md           design decisions, tradeoffs, what I'd change
  production-readiness.md  Part 2 — prototype → MVP system design
```

See `docs/reflection.md` for the honest write-up of tradeoffs and known gaps, and
`docs/production-readiness.md` for the Part 2 plan.
