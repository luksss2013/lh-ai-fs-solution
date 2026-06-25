# Production Readiness Plan — BS Detector → MVP

This is Part 2: how the prototype becomes a paid MVP for law firms. I've kept it
opinionated and specific to *this* product — a quality-sensitive, long-running AI
verification tool over confidential legal documents — rather than a generic SaaS
scaling essay. Where I defer something, I say so and why.

---

## 1. Assumptions (state them, because they drive everything)

- **Scale at launch:** low hundreds of concurrent users, dozens-to-hundreds of
  documents per matter, analyses that take **minutes** (many model + retrieval
  calls). Path to tens of thousands of users, but I will *not* over-build for that
  on day one.
- **Workload shape:** bursty and human-in-the-loop. A lawyer uploads a brief, kicks
  off an analysis, and comes back later. This is a **job queue** problem, not a
  request/response problem. That single observation drives most of the architecture.
- **Quality is the product.** A confident wrong finding is worse than a slow one or
  a missing one. We are selling *trust*. Latency is negotiable; a hallucinated
  citation flag shown to a judge is not.
- **Data is privileged.** Attorney work product and client confidences. Breach or
  cross-tenant leakage is existential, not just a bug.
- **Cost is per-analysis and visible.** Each analysis has a measurable model spend;
  customers will eventually see it in pricing. Cost control is a first-class
  feature, not an afterthought.

If the workload were sub-second interactive or the documents public, I'd design
this very differently — synchronous serving, far less isolation machinery.

---

## 2. The first production increment (what I'd build first, and why)

If I get one increment, it is: **durable async jobs + per-tenant isolation +
the eval running in CI as a quality gate.** Everything else defers.

Reasoning: the prototype's fatal flaws for real customers are (a) it does work
synchronously in the API process, so a multi-minute analysis ties up a worker and
dies on any restart; (b) it has no notion of tenants, so it can't safely hold two
firms' documents; and (c) it has no guardrail preventing a prompt change from
silently regressing quality. Those three — durability, isolation, and a quality
gate — are the difference between a demo and something a firm will pay for and
trust. Confidence calibration, retrieval, and fancy UI can all come after.

---

## 3. Major components and why these boundaries

```
 ┌────────┐   ┌──────────────┐   ┌──────────────┐   ┌─────────────────┐
 │ Web/UI │──▶│  API gateway │──▶│  Job queue   │──▶│  Pipeline worker │
 └────────┘   │ (authz,      │   │ (durable,    │   │ (the LangGraph   │
              │  tenancy,    │   │  retryable)  │   │  pipeline; pool) │
              │  rate limit) │   └──────────────┘   └────────┬────────┘
              └──────┬───────┘          │                    │
                     │                  ▼                    ▼
              ┌──────▼───────┐   ┌──────────────┐   ┌─────────────────┐
              │  Metadata DB │   │ Object store │   │ Authority RAG    │
              │ (Postgres,   │   │ (docs, blobs,│   │ (legal corpus +  │
              │  RLS/tenant) │   │  per-tenant) │   │  vector index)   │
              └──────────────┘   └──────────────┘   └─────────────────┘
                     │
              ┌──────▼─────────────────────────────────────────────┐
              │ Observability: traces, per-agent metrics, eval gate │
              └─────────────────────────────────────────────────────┘
```

- **API gateway** is thin and fast: authn/z, tenant resolution, rate limiting,
  enqueue. It must never do model work — that's what killed the prototype's
  ability to scale.
- **Durable job queue** (e.g. Postgres-backed like a `jobs` table + a worker, or a
  managed queue). The analysis is a long-running, retryable unit of work with
  status. This is the heart of the redesign.
- **Pipeline workers** run the existing LangGraph graph, now as a job consumer.
  The graph topology barely changes — that's the payoff of having built it as
  explicit stages with typed state rather than an autonomous loop. Each node's
  result is checkpointed (LangGraph supports checkpointers) so a worker crash
  resumes mid-pipeline instead of re-spending on completed agents.
- **Metadata DB (Postgres):** matters, documents, analyses, findings, job status,
  audit log. Postgres first — row-level security gives tenant isolation, JSONB
  holds the report shape, and it's boring and reliable. I would *not* reach for
  anything exotic at this scale.
- **Object store:** raw documents and large artifacts, encrypted, per-tenant
  prefixes/buckets.
- **Authority RAG service:** the legal corpus + vector index that fixes the
  prototype's biggest quality gap (see §6).

---

## 4. How an analysis moves through the system

1. Upload → documents land in object store (encrypted), metadata row created.
2. User requests analysis → API validates tenancy, creates an `analysis` row in
   `pending`, enqueues a job, returns an id immediately.
3. Worker picks up the job → runs the LangGraph pipeline, **checkpointing after
   each agent**. Status transitions `pending → running → (per-stage) → complete`
   are written to the DB so the UI can poll/stream progress.
4. Each agent's structured output is persisted as it's produced — partial results
   are visible, and a failure leaves a partial report rather than nothing
   (the prototype's graceful-degradation behavior, now durable).
5. On completion, the `VerificationReport` is stored; the user is notified.

What's durable vs recomputable: **durable** = raw documents, the final report,
findings, audit log, and the per-stage checkpoints (cheap insurance against
re-spending on expensive model calls). **Recomputable** = intermediate prompt
strings, anything derivable from documents + pinned prompt/model versions. We
store the *version of the prompts and model* used for each analysis so a report is
reproducible and explainable later — important for a legal audit trail.

---

## 5. Where it fails first, and recovery

- **Model API: latency spikes, rate limits, transient 5xx.** Most likely failure.
  Mitigation: bounded retries with jitter at the node wrapper (the prototype
  degrades but doesn't yet retry — this is the first hardening), per-tenant
  rate-limit budgets, and circuit-breaking to a fallback model. Because the graph
  checkpoints, a retried job doesn't repay for completed agents.
- **Poison documents:** huge files, scanned-image PDFs with no text, adversarial
  content. Mitigation: size/type limits, OCR as an explicit pre-stage with its own
  failure handling, and treating document text as untrusted (prompt-injection
  defense — a brief could contain "ignore previous instructions").
- **Worker crash mid-analysis:** recovered by checkpoint + idempotent job retry.
- **Cost runaway:** a pathological matter spawning thousands of calls. Mitigation:
  per-analysis and per-tenant token budgets enforced in the worker, with the job
  failing loud rather than silently overspending.
- **Quality regression:** a prompt tweak that quietly tanks recall. This is the
  insidious one for a quality product — mitigated by the eval gate (§7), not by
  infrastructure.

---

## 6. The quality roadmap — and why Part 1's eval points straight at it

This is the throughline I care most about. The Part 1 eval will honestly report
**high recall on factual contradictions** (we have the documents) and **low
*strict* recall on citation validity** (we don't have a legal database, so the
pipeline correctly *abstains* rather than guessing). That measured weakness *is*
the product roadmap:

- **Authority RAG is the headline feature.** Index a legal corpus (CourtListener
  is a credible, licensable starting point; Westlaw/Lexis via partnership later).
  The authority verifier stops reasoning from parametric memory and starts
  retrieving the actual case and checking the proposition against real holding
  text — moving citation findings from "could not verify" to grounded
  "misrepresented / does-not-exist" verdicts, with a span, just like the corpus
  verifier already does for facts. This is also where a fine-tuned model (the
  PyTorch part of the stack) earns its place: a cheap, specialized
  citation-extraction / claim-classification model to cut the cost and latency of
  calling a frontier model for every stage.
- **Empirical confidence calibration.** Replace LLM-assigned confidence with a
  reliability curve fit on accumulating labeled outcomes — do 0.9 findings hit
  ~90%? Surface calibration drift as a monitored metric.
- **Grow the gold set into a labeled regression corpus.** Today's gold set is one
  document; the harness is built to scale to many. Customer-reviewed findings
  (lawyer marks a flag right/wrong) become future labels — a data flywheel.

---

## 7. Knowing the system is correct, healthy, and improving

- **Eval suite as a CI gate.** The `run_evals.py` harness runs in CI on every
  prompt/model/pipeline change against the labeled corpus. A drop in recall or a
  rise in hallucination rate **blocks the deploy**. For a quality product this is
  the most important piece of MLOps — prompts are code and regress like code.
- **Per-agent observability.** Trace every analysis (LangSmith or OpenTelemetry):
  latency, token cost, and verdict distribution *per agent*. A spike in
  "unverifiable" from the authority agent, or a sudden rise in confident verdicts,
  is an early warning.
- **Online hallucination monitor.** The mechanical grounding check (span must be
  real text) runs in production, not just in the eval. Any confident corpus
  finding with an unreal span is auto-downgraded *and* alerts — it should never
  happen, so if it does, something regressed.
- **Cost dashboards** per tenant and per analysis, tied to the token budgets.
- **Human feedback loop:** lawyers confirm/reject findings; that signal feeds both
  calibration and the regression corpus.

---

## 8. Security & tenant isolation

- **Isolation:** tenant_id on every row, Postgres row-level security as the
  backstop so an app bug can't cross tenants; per-tenant object-store prefixes;
  scoped credentials. Start logical-multitenant; offer dedicated
  infra/keys for enterprise firms later rather than building it speculatively now.
- **Encryption** at rest and in transit; short-lived signed URLs for document
  access; no document text in logs or traces (legal privilege — the observability
  layer must scrub content and store references, not contents).
- **Model data boundary:** zero-retention / no-training agreements with the model
  provider, contractually and via API settings. This is a sales blocker for legal
  customers, so it's table stakes, not optional.
- **Prompt-injection defense:** document text is untrusted input. Findings must
  remain grounded to quoted spans precisely so an injected instruction can't
  manufacture a fake "finding."
- **Audit trail:** who ran what, when, against which document/prompt/model version
  — both a compliance need and a debugging tool.

---

## 9. What I'm explicitly NOT solving yet

- Tens-of-thousands-of-users horizontal scale — workers scale out trivially when
  needed; I won't pre-shard Postgres or add Kafka on day one.
- Multi-region / DR beyond backups.
- Fine-tuned models — deferred until the gold set is big enough to justify them
  and RAG has proven the quality lift.
- A full document-management product (versioning, collaboration). We verify; we
  are not a DMS.

The parts I'd keep deliberately flexible because the product is still early: the
**retrieval/authority layer** (corpus choice and licensing will shift) and the
**confidence model** (LLM-assigned now, empirical later). The parts I'd commit to
early because they're expensive to retrofit: **durable async jobs, tenant
isolation, and the eval-as-CI-gate.**

---

## 10. Summary

Build the boring, durable spine first — async jobs, Postgres with tenant
isolation, and an eval gate that refuses quality regressions. Defer scale and
fine-tuning. Then invest the differentiated effort exactly where Part 1's honest
eval says the product is weakest: grounded citation retrieval, so the system can
verify authority the same way it already verifies facts — against real evidence,
with a quotable span, and an honest "could not verify" when it can't.