# Reflection

## The one idea everything hangs on

A BS detector that fabricates findings is no better than the brief it audits — it
has just moved the lie. So I treated **self-honesty as the core deliverable**, not
a nice-to-have, and let it drive every other decision.

The planted flaws split into two epistemically different kinds, and recognizing
that split shaped the whole design:

- **Corpus-verifiable** — the incident date (MSJ says March 14; police report,
  witness statement, and medical records all say March 12) and the PPE claim
  (MSJ says no PPE; the record says he was wearing a harness whose anchor was
  part of the collapsing scaffold). Ground truth lives *inside the provided
  documents*. The system can and should catch these confidently, with an exact
  quoted span.
- **Not corpus-verifiable** — whether *Privette* actually says "never," whether
  *Whitmore v. Delgado* or *Kellerman* even exist. Ground truth lives in a legal
  database I do not have. Here the only honest verdict, when the model is unsure,
  is "could not verify."

The trap is that the second category is exactly where an eager model hallucinates
a confident answer. The whole architecture is built so it cannot.

## Decisions and tradeoffs

**Agents split by evidence source, not by task vibe.** This is what makes the
roles genuinely non-overlapping and gives each a different *standard of proof*.
The corpus verifier must ground to a verbatim span; the authority verifier must
abstain absent positive fabrication signal. "At least 4 agents" was easy to hit;
making the boundaries *principled* was the actual work.

**A deterministic grounding guard, not just a prompt.** I tell the corpus
verifier to quote exact spans, but I don't trust the prompt alone. The
orchestrator re-checks every confident corpus verdict: if the `evidence_span`
isn't real verbatim text in a document, the verdict is auto-downgraded to
`UNVERIFIABLE`. Hallucinated evidence structurally cannot reach the report. This
is the single mechanism I'd defend hardest.

**LangGraph as explicit stages, not an autonomous agent loop.** The spec says
"agents," but what it describes are controlled, prompted steps with typed I/O. An
autonomous ReAct swarm would be non-deterministic and nearly impossible to eval
honestly. A `StateGraph` with deterministic edges gives inspectable control flow,
typed state between nodes, and a clean place to wrap each node for graceful
degradation. I used LangChain's `with_structured_output` so no agent ever parses
free text. (This is the LangChain **1.x** line, not the 0.x most tutorials show.)

**Eval-first, gold set written before tuning.** The labels in `gold_set.py` came
from reading the case file, before I tuned anything against live output. That
ordering is the whole point — you can't cherry-pick against labels that predate
the pipeline. The eval includes *clean* claims (real facts, the genuinely-correct
CCP §335.1 two-year SOL, the real *Privette* citation) that the pipeline must
leave alone, so I measure false positives, not just catches.

**Metric design over metric scores.** Three choices I'd defend:
- *Per-category recall.* Corpus contradictions and citation validity are not the
  same difficulty; a blended number would hide the exact weakness Part 2 fixes.
- *Abstention as a first-class outcome.* For citation flaws I report caught /
  abstained / missed separately. A pipeline that abstains is behaving correctly
  even though it didn't "catch"; one that confidently calls a real case fake is
  failing. Collapsing those into one number would reward the wrong behavior.
- *Mechanical hallucination rate.* A confident corpus finding whose span isn't
  real text counts as a hallucination — checked by substring membership, no
  LLM-as-judge. I deliberately avoided an LLM grading the LLM for the one metric
  where that circularity would be most dangerous.

**Batched calls (~7 per analysis), cheap by default (`gpt-4o-mini`).** Someone
else pays to run my eval, so I kept it to cents and seconds. That same cost
instinct carries into the production plan.

**Honest non-determinism.** Even at temperature 0 the model isn't byte-stable, so
`run_evals.py` runs the gold set a few times and reports each metric as a *range*.
Claiming one run is reproducible would be its own small lie in a lie-detector
project.

**An asymmetry I want to call out.** The API swallows agent failures (graceful
degradation — right for `/analyze`). The eval does the opposite: no key → loud
exit 2, never a green-looking empty run. The two have opposite contracts on
purpose. I found this exact bug during testing: a keyless eval was silently
scoring an all-empty run as success. Catching it is the kind of thing the
grounding philosophy is supposed to force.

## What I'd do differently / didn't get to

- **Real citation retrieval is the biggest gap.** Citation validity rests on the
  model's parametric memory, which is why the honest eval will show low *strict*
  recall there. The fix is not a better prompt — it's retrieval against
  CourtListener/Westlaw. That measured weakness is precisely what motivates the
  Part 2 architecture; the two halves connect on this point.
- **Confidence is LLM-assigned, not empirically calibrated.** I'd want a reliability
  curve (do 0.9-confidence findings hit ~90%?) once there's enough labeled data.
- **Gold set is one document.** The metrics are real but the n is tiny. The harness
  is built to scale to a labeled corpus; I just don't have one here.
- **Span matching is whitespace-normalized substring.** It would miss a genuine
  contradiction the model paraphrases instead of quoting. I chose strictness:
  better to downgrade a real-but-unquoted finding to "unverifiable" than to let a
  fabricated span through. That tradeoff favors precision/honesty over recall,
  which is the right call for this product.
- **Bounded retry with backoff is now in the client.** The graph still degrades
  gracefully as the last line of defense, but the client retries transient model
  errors (rate limits, timeouts, the occasional malformed gateway response) up to
  three times with exponential backoff before letting a node degrade. I added
  this after watching a flaky endpoint degrade a whole eval run on a single
  transient fault — "handle failures gracefully" should mean *recover* from the
  common transient case first, and only degrade when recovery genuinely fails.
- **OpenAI-compatible-gateway fallback.** The primary path is OpenAI-native
  structured output (what the graded `gpt-4o-mini` path uses, with zero overhead).
  But to stay runnable against any OpenAI-compatible gateway — including reasoning
  models that wrap output in `<think>` blocks or markdown fences — the client
  falls back to requesting raw JSON and validating it against the same Pydantic
  schema. The fallback latches per client so it is attempted at most once, and
  the "typed object out" guarantee is preserved either way: malformed output
  fails loudly against the schema rather than slipping through.
- **Two eval-harness correctness fixes (the ruler must be straight).** While
  running the live eval I caught two ways the *metrics* mismeasured a correct
  pipeline: (1) the hallucination check counted any span-less confident verdict
  as a hallucination, which wrongly punished legitimate external-authority
  `supported` verdicts that have no corpus span to ground — it now only counts a
  finding that *presents an unreal span*; (2) the clean-claim matcher was
  content-only, so a correct quote-accuracy catch on Privette's "never" collided
  with the clean item asserting the Privette *citation* exists and double-counted
  as a false positive — clean items are now scoped by claim type. Both fixes are
  pinned with keyless tests. The discipline is the same one the whole project
  rests on: a dishonest *measurement* is as bad as a dishonest finding.

## Time

Roughly 5–6 hours on the prototype, weighted toward the schema, the grounding
guard, and the eval rather than the UI. I'd rather ship a well-tested pipeline
that honestly reports its limits than an untested one that claims to catch
everything — which is also, I think, the point of the exercise.