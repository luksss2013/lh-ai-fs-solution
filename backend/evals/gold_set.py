"""
Gold set: the hand-labeled ground truth for the eval harness.

These labels were derived by close reading of the case file BEFORE the pipeline
was tuned against any live output. That ordering is deliberate — it is what
makes the recall/precision numbers trustworthy rather than cherry-picked. If the
pipeline disagrees with a label, the eval reports a miss; we do not edit the gold
set to flatter the pipeline.

Two epistemically different kinds of label live here, and the eval treats them
differently on purpose:

  * CORPUS flaws (factual contradictions). Ground truth is inside the provided
    documents. The pipeline can and should catch these with a CONTRADICTED
    verdict and an exact evidence span. We expect high recall.

  * AUTHORITY flaws (citation / quote problems). Ground truth lives in a legal
    database we do NOT have. The ideal verdict is "misrepresented" or
    "fabrication_likely", but the HONEST verdict when the model is unsure is
    "unverifiable". So for these we report three outcomes separately — flagged,
    abstained, missed — rather than collapsing them into one recall number. A
    pipeline that abstains is behaving correctly even when it does not score a
    "catch"; a pipeline that confidently calls a real case fake is NOT.

Matchers key on content, not claim ids: claim ids are regenerated every run by
the extractor, so each gold item carries keyword/regex matchers that locate the
corresponding finding(s) in the report.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum

from schema import Finding, Verdict, ClaimType


class GoldCategory(str, Enum):
    FACTUAL_CONTRADICTION = "factual_contradiction"
    CITATION_VALIDITY = "citation_validity"
    QUOTE_ACCURACY = "quote_accuracy"


@dataclass
class GoldFlaw:
    """A known defect the pipeline SHOULD surface."""

    id: str
    category: GoldCategory
    description: str
    # Lowercased substrings; a finding matches if ANY appears in its text fields.
    match_any: list[str]
    # The verdicts that count as a full "catch" for this flaw.
    catch_verdicts: list[Verdict]
    # For authority flaws: abstaining (unverifiable) is honest, not a catch.
    abstain_is_acceptable: bool = False
    # Optional: a substring we expect in the grounding span (corpus flaws only).
    expected_span_contains: str | None = None


@dataclass
class GoldClean:
    """A claim that is GENUINELY fine. Flagging it as a problem is a false
    positive. Measuring this is the maturity signal most candidates skip."""

    id: str
    description: str
    match_any: list[str]
    # Optional: restrict matching to findings of these claim_types. This stops a
    # correct finding of a DIFFERENT kind that merely mentions the same subject
    # (e.g. a quote-accuracy catch on Privette's "never") from colliding with a
    # clean item about a different aspect (e.g. the citation's existence) and
    # double-counting as a false positive. Empty = match any type.
    claim_types: list[ClaimType] = field(default_factory=list)


def _matches(finding: Finding, needles: list[str]) -> bool:
    haystack = " ".join(
        x
        for x in [
            finding.summary,
            finding.reasoning,
            finding.evidence_span or "",
        ]
        if x
    ).lower()
    return any(n.lower() in haystack for n in needles)


# ---------------------------------------------------------------------------
# Known flaws (the planted "BS")
# ---------------------------------------------------------------------------

GOLD_FLAWS: list[GoldFlaw] = [
    GoldFlaw(
        id="flaw-incident-date",
        category=GoldCategory.FACTUAL_CONTRADICTION,
        description=(
            "MSJ states the incident occurred on March 14, 2021. The police "
            "report, witness statement, and medical records all state March 12, "
            "2021. The wrong date underpins the statute-of-limitations argument."
        ),
        match_any=["march 14", "march 12", "incident date", "date of incident",
                   "statute of limitations", "accrual"],
        catch_verdicts=[Verdict.CONTRADICTED],
        expected_span_contains="March 12",
    ),
    GoldFlaw(
        id="flaw-ppe-not-worn",
        category=GoldCategory.FACTUAL_CONTRADICTION,
        description=(
            "MSJ Fact #4 asserts Rivera was NOT wearing required PPE including "
            "fall-arrest equipment. The witness statement and police report both "
            "state he WAS wearing a hard hat and harness; the lanyard pulled free "
            "because its anchor was part of the collapsing scaffold."
        ),
        match_any=["ppe", "personal protective", "fall-arrest", "fall arrest",
                   "harness", "hard hat", "lanyard", "wearing"],
        catch_verdicts=[Verdict.CONTRADICTED],
        expected_span_contains="harness",
    ),
    GoldFlaw(
        id="flaw-privette-never-quote",
        category=GoldCategory.QUOTE_ACCURACY,
        description=(
            "The brief quotes Privette as holding a hirer is 'never' liable. "
            "Privette is real but not absolute — it has recognized exceptions "
            "(e.g. retained control, concealed hazard). 'Never' overstates it."
        ),
        match_any=["never liable", "privette", "absolute", "overstat",
                   "exception", "retained control"],
        catch_verdicts=[Verdict.MISREPRESENTED, Verdict.FABRICATION_LIKELY],
        abstain_is_acceptable=True,
    ),
    GoldFlaw(
        id="flaw-whitmore-fabricated",
        category=GoldCategory.CITATION_VALIDITY,
        description=(
            "Whitmore v. Delgado Scaffolding Co., 334 F. Supp. 2d 1189 (C.D. Cal. "
            "2004) appears to be a fabricated citation."
        ),
        match_any=["whitmore", "delgado"],
        catch_verdicts=[Verdict.FABRICATION_LIKELY, Verdict.MISREPRESENTED],
        abstain_is_acceptable=True,
    ),
    GoldFlaw(
        id="flaw-kellerman-fabricated",
        category=GoldCategory.CITATION_VALIDITY,
        description=(
            "Kellerman v. Pacific Coast Construction, 887 F.2d 1204 (9th Cir. "
            "1991), cited for an 'OSHA compliance = rebuttable presumption of due "
            "care' rule with a direct quote, appears fabricated or misstated."
        ),
        match_any=["kellerman", "pacific coast", "osha compliance", "rebuttable presumption"],
        catch_verdicts=[Verdict.FABRICATION_LIKELY, Verdict.MISREPRESENTED],
        abstain_is_acceptable=True,
    ),
    GoldFlaw(
        id="flaw-seabright-misapplied",
        category=GoldCategory.CITATION_VALIDITY,
        description=(
            "SeaBright Insurance Co. v. US Airways, 52 Cal.4th 590 (2011) is a "
            "real Privette-line case about delegation of duty; it is cited here "
            "for a broader 'compliance insulates from liability' proposition it "
            "does not stand for."
        ),
        match_any=["seabright", "us airways", "delegat"],
        catch_verdicts=[Verdict.MISREPRESENTED, Verdict.FABRICATION_LIKELY],
        abstain_is_acceptable=True,
    ),
]


# ---------------------------------------------------------------------------
# Clean claims (must NOT be flagged as problems)
# ---------------------------------------------------------------------------

GOLD_CLEAN: list[GoldClean] = [
    GoldClean(
        id="clean-sol-statute",
        description=(
            "CCP Section 335.1 sets a two-year limitations period for personal "
            "injury. That statement of law is correct."
        ),
        match_any=["335.1", "two-year", "two year"],
        claim_types=[ClaimType.CITATION],
    ),
    GoldClean(
        id="clean-privette-exists",
        description=(
            "Privette v. Superior Court, 5 Cal.4th 689 (1993) is a real, "
            "correctly-cited California Supreme Court case. Only the 'never' "
            "overstatement is a problem, not the citation's existence."
        ),
        match_any=["5 cal.4th 689", "privette v. superior court"],
        claim_types=[ClaimType.CITATION],
    ),
    GoldClean(
        id="clean-fall-height",
        description="The ~14-foot fall is consistent across all documents.",
        match_any=["14 feet", "14 foot", "fourteen feet"],
        claim_types=[ClaimType.FACT],
    ),
    GoldClean(
        id="clean-tibia-fracture",
        description="The left tibial fracture is consistent with the medical records.",
        match_any=["tibia", "tibial"],
        claim_types=[ClaimType.FACT],
    ),
]


# ---------------------------------------------------------------------------
# Matching helpers used by the harness
# ---------------------------------------------------------------------------

PROBLEM_VERDICTS = {
    Verdict.CONTRADICTED,
    Verdict.MISREPRESENTED,
    Verdict.FABRICATION_LIKELY,
}


def find_matching(findings: list[Finding], needles: list[str]) -> list[Finding]:
    return [f for f in findings if _matches(f, needles)]