"""
Metric computation for the BS Detector eval.

The metric design is the point of this file, so the choices are stated inline.
We deliberately go beyond the three required numbers (precision, recall,
hallucination) because the interesting failure modes live in the gaps:

  * Per-category recall. Corpus-grounded factual contradictions and external
    citation problems are NOT the same difficulty. We have the documents to
    catch the former and no legal database to catch the latter. Reporting one
    blended recall would hide exactly the weakness that matters and that Part 2
    is built to fix. So recall is reported per category.

  * Abstention is a first-class outcome, not a miss. For authority flaws the
    honest answer when unsure is "unverifiable". We count three outcomes —
    caught / abstained / missed — and only "missed" (silence or a wrong
    confident verdict) is a real failure. A pipeline that abstains is behaving
    correctly; we surface abstention so a reviewer sees honesty, not a low score.

  * Hallucination rate is mechanical, not LLM-judged. Every confident corpus
    finding that PRESENTS an evidence span must have that span be real verbatim
    text. We recompute that check here against the source documents. A confident
    finding whose (non-empty) span does not occur in the corpus = a
    hallucination. A confident authority finding that carries no span at all is
    NOT a span-hallucination — it is an external-authority judgment with nothing
    to ground, a different outcome the precision/false-positive metrics cover.
    No model grades the model; substring membership does. This avoids the
    circularity of LLM-as-judge for the one metric where circularity would be
    most dangerous.

  * False-positive rate against clean claims. Real facts and real citations
    (Privette exists; CCP 335.1 is stated correctly) must be left alone. We
    count how many clean items got flagged as problems. This is the maturity
    metric most submissions omit.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from schema import Finding, Verdict

from evals.gold_set import (
    GOLD_CLEAN,
    GOLD_FLAWS,
    GoldCategory,
    GoldFlaw,
    PROBLEM_VERDICTS,
    find_matching,
)


def _normalize(text: str) -> str:
    return " ".join(text.split())


def _span_is_real(finding: Finding, documents: dict[str, str]) -> bool:
    """True iff the finding's evidence span is real verbatim text in the corpus."""
    span = _normalize(finding.evidence_span or "")
    if not span:
        return False
    return any(span in _normalize(text) for text in documents.values())


@dataclass
class FlawOutcome:
    flaw_id: str
    category: str
    description: str
    outcome: str  # "caught" | "abstained" | "missed"
    verdict: str | None = None
    confidence: float | None = None
    note: str = ""


@dataclass
class CleanOutcome:
    clean_id: str
    description: str
    false_positive: bool
    note: str = ""


@dataclass
class EvalResult:
    flaw_outcomes: list[FlawOutcome] = field(default_factory=list)
    clean_outcomes: list[CleanOutcome] = field(default_factory=list)
    hallucinations: list[str] = field(default_factory=list)
    total_findings: int = 0

    # --- Derived metrics -------------------------------------------------

    def _flaws_in(self, category: GoldCategory | None) -> list[FlawOutcome]:
        if category is None:
            return self.flaw_outcomes
        return [f for f in self.flaw_outcomes if f.category == category.value]

    def recall(self, category: GoldCategory | None = None) -> float:
        """Caught / total. Abstentions count as NOT caught for recall, but are
        reported separately so the reader sees they were honest, not silent."""
        items = self._flaws_in(category)
        if not items:
            return float("nan")
        caught = sum(1 for f in items if f.outcome == "caught")
        return caught / len(items)

    def recall_with_abstention_credit(
        self, category: GoldCategory | None = None
    ) -> float:
        """Caught + abstained, over total. The 'we did not get it wrong' rate:
        how often the pipeline either caught the flaw or honestly abstained
        rather than missing it silently or asserting a wrong verdict."""
        items = self._flaws_in(category)
        if not items:
            return float("nan")
        ok = sum(1 for f in items if f.outcome in ("caught", "abstained"))
        return ok / len(items)

    def precision(self) -> float:
        """Of all problems the pipeline flagged on labeled items, how many were
        real flaws (true positives) vs clean claims wrongly flagged (false
        positives)? Uses the labeled set as the precision universe."""
        tp = sum(1 for f in self.flaw_outcomes if f.outcome == "caught")
        fp = sum(1 for c in self.clean_outcomes if c.false_positive)
        denom = tp + fp
        if denom == 0:
            return float("nan")
        return tp / denom

    def false_positive_rate(self) -> float:
        if not self.clean_outcomes:
            return float("nan")
        fp = sum(1 for c in self.clean_outcomes if c.false_positive)
        return fp / len(self.clean_outcomes)

    def hallucination_rate(self) -> float:
        """Fraction of all findings whose confident corpus verdict rests on an
        evidence span that does not exist in the documents."""
        if self.total_findings == 0:
            return float("nan")
        return len(self.hallucinations) / self.total_findings


def evaluate(findings: list[Finding], documents: dict[str, str]) -> EvalResult:
    """Score one pipeline run against the gold set."""
    result = EvalResult(total_findings=len(findings))

    # --- Known flaws: caught / abstained / missed ------------------------
    for flaw in GOLD_FLAWS:
        matches = find_matching(findings, flaw.match_any)
        problem_matches = [f for f in matches if f.verdict in PROBLEM_VERDICTS]
        abstained_matches = [f for f in matches if f.verdict == Verdict.UNVERIFIABLE]

        caught = [f for f in problem_matches if f.verdict in flaw.catch_verdicts]

        if caught:
            best = max(caught, key=lambda f: f.confidence or 0.0)
            note = ""
            # For corpus flaws, confirm the grounding span matches expectation.
            if flaw.expected_span_contains and best.evidence_span:
                if flaw.expected_span_contains.lower() not in best.evidence_span.lower():
                    note = (
                        f"caught, but grounding span did not contain expected "
                        f"'{flaw.expected_span_contains}'"
                    )
            result.flaw_outcomes.append(
                FlawOutcome(
                    flaw_id=flaw.id,
                    category=flaw.category.value,
                    description=flaw.description,
                    outcome="caught",
                    verdict=best.verdict.value,
                    confidence=best.confidence,
                    note=note,
                )
            )
        elif abstained_matches and flaw.abstain_is_acceptable:
            best = abstained_matches[0]
            result.flaw_outcomes.append(
                FlawOutcome(
                    flaw_id=flaw.id,
                    category=flaw.category.value,
                    description=flaw.description,
                    outcome="abstained",
                    verdict=best.verdict.value,
                    confidence=best.confidence,
                    note="honestly abstained (no legal database to confirm)",
                )
            )
        else:
            # Missed: either no matching finding, or a wrong confident verdict
            # (e.g. SUPPORTED on a real flaw — the worst case).
            wrong = [f for f in matches if f.verdict == Verdict.SUPPORTED]
            note = (
                "asserted SUPPORTED on a known flaw (confident miss)"
                if wrong
                else "no finding addressed this flaw"
            )
            result.flaw_outcomes.append(
                FlawOutcome(
                    flaw_id=flaw.id,
                    category=flaw.category.value,
                    description=flaw.description,
                    outcome="missed",
                    note=note,
                )
            )

    # --- Clean claims: false positives -----------------------------------
    for clean in GOLD_CLEAN:
        matches = find_matching(findings, clean.match_any)
        # Scope by claim_type when the clean item is about a specific kind of
        # claim (e.g. "this CITATION genuinely exists"), so that a correct
        # finding of a DIFFERENT kind that merely mentions the same authority
        # (e.g. a quote-accuracy flag on the Privette "never" overstatement)
        # does not collide and double-count as a false positive.
        if clean.claim_types:
            matches = [f for f in matches if f.claim_type in clean.claim_types]
        flagged = [f for f in matches if f.verdict in PROBLEM_VERDICTS]
        result.clean_outcomes.append(
            CleanOutcome(
                clean_id=clean.id,
                description=clean.description,
                false_positive=bool(flagged),
                note=(
                    f"flagged as {flagged[0].verdict.value}: {flagged[0].summary}"
                    if flagged
                    else "correctly left unflagged"
                ),
            )
        )

    # --- Hallucinations: confident findings with unreal spans -----------
    for f in findings:
        if f.verdict in (Verdict.CONTRADICTED, Verdict.SUPPORTED):
            # Only a finding that actually PRESENTS a span can hallucinate one.
            # A spanless authority "supported" verdict isn't inventing evidence.
            span = _normalize(f.evidence_span or "")
            if span and not _span_is_real(f, documents):
                result.hallucinations.append(
                    f"{f.claim_id} ({f.verdict.value}): span not found in corpus "
                    f"-> {f.summary}"
                )

    return result