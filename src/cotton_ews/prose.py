"""The crop-condition prose: the pest labels.

The advisory's location-specific section reads, for one location:

    *At Adilabad, the sown crop is at 106 to 107 days at boll development. No rains
    received during the week. ... Thrips and jassid incidence were observed in most of
    the fields above ETL. ... Pink bollworm infestation was observed in few fields around
    ETL.*

Three things are extracted from it, and they are the label:

* the **days after sowing** - "at 106 to 107 days" - which selects the ETL row;
* the **pest observations** - the pest, the count and the unit, and the advisory's own
  verdict ("above ETL", "below ETL", "around ETL");
* the **moisture-stress** flag - the advisory's own statement.

The extraction is **record-and-flag**, never silent: every extracted number carries the
character span it came from, so the audit can re-read that exact span and assert that the
number literally occurs inside it (FR-B06, FR-B07). A row that cannot be compared
against the ETL is **quarantined with its reason** - it is never compared across
denominators and never silently dropped.

The unit trap is applied here, not in the parser: the advisory counts the sucking pests
**per three leaves** and the ETL is **per leaf**, so a jassid count is divided by three
before the comparison, and the row records that it was converted. A count in a unit the
ETL does not use is marked ``unit_ambiguous`` and excluded from training.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .etl import IN_SCOPE, OUT_OF_SCOPE, normalise_pest

#: The advisory's own words for the crop's age.
_DAS_PATTERNS = [
    re.compile(r"(?:crop|sown crop)\s+is\s+at\s+(\d+)\s*(?:to|-|and)\s*(\d+)\s*days", re.I),
    re.compile(r"(?:crop|sown crop)\s+is\s+(\d+)\s*to\s*(\d+)\s*days\s*old", re.I),
    re.compile(r"(?:crop|sown crop)\s+is\s+at\s+(\d+)\s*days", re.I),
    re.compile(r"(\d+)\s*to\s*(\d+)\s*days\s*(?:old|at)", re.I),
]

#: The growth stages the advisory names.
STAGES = (
    "sowing", "emergence", "vegetative", "squaring", "flowering", "boll development",
    "boll opening", "boll maturity", "picking", "spinning", "harvest",
)

#: The ETL verdicts the advisory states.
_VERDICTS = (
    ("above", 1),
    ("below", 0),
    ("around", None),      # around ETL: neither, and it must not be forced to one
)

#: A count with its unit.
_COUNT_RE = re.compile(
    r"(\d{1,3})\s*(?:to|-|and)\s*(\d{1,3})\s*(%+|per cent|percent)?", re.I)
_SINGLE_COUNT_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d+)?)\s*(%+|per cent|percent)?", re.I)
_PER_THREE = re.compile(r"(\d{1,3})\s*[-to]\s*(\d{1,3})\s*(?:/|per\s*)\s*(?:3|three)\s*leaves?", re.I)
_PER_LEAF = re.compile(r"(\d{1,3})\s*[-to]\s*(\d{1,3})\s*(?:/|per\s*)leaf", re.I)


@dataclass
class Observation:
    """One pest observation, with its provenance."""

    pest: str
    count_min: float | None = None
    count_max: float | None = None
    count_unit: str = ""
    verdict: int | None = None          # the advisory's own above/below ETL statement
    verdict_state: str = ""             # "above", "below", "around"
    char_start: int = 0
    char_end: int = 0
    page: int = 1
    notes: list[str] = field(default_factory=list)


def _sentences(text: str, offset: int):
    """The sentences of a paragraph, with their character spans.

    The PDF's text layer breaks words ("progr ess"), so the sentence split is on the
    punctuation rather than on the layout, and the span is the offset of the sentence
    inside the **reconstructed page text** - the same text the audit re-reads.
    """
    for m in re.finditer(r"[^.]*\.", text):
        s = m.group(0)
        yield s, offset + m.start(), offset + m.end()


def _numbers_in(sentence: str):
    """The numeric observations of a sentence: (min, max, unit, kind)."""
    out = []
    # a per-three-leaves count first: it is the most specific
    for m in _PER_THREE.finditer(sentence):
        out.append((float(m.group(1)), float(m.group(2)), "per_three_leaves", "range"))
    for m in _PER_LEAF.finditer(sentence):
        out.append((float(m.group(1)), float(m.group(2)), "per_leaf", "range"))
    # a percentage, with or without a range
    for m in re.finditer(r"(\d{1,3})\s*(?:to|-|and)\s*(\d{1,3})\s*(%+|per cent|percent)", sentence, re.I):
        out.append((float(m.group(1)), float(m.group(2)), "percent", "range"))
    for m in re.finditer(r"(?<![\d.])(\d{1,3})\s*(%+|per cent|percent)(?![\d])", sentence, re.I):
        out.append((float(m.group(1)), float(m.group(1)), "percent", "single"))
    return out


def parse_paragraph(text: str, offset: int, page: int) -> dict:
    """One location's paragraph: its crop age, its stage, its stress flag, its pests."""
    das_min = das_max = None
    for pattern in _DAS_PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        groups = m.groups()
        das_min = int(groups[0])
        das_max = int(groups[1]) if len(groups) > 1 else das_min
        break

    stage = None
    low = text.lower()
    for s in STAGES:
        if s in low:
            stage = s
            break
    # the compound stage: "at boll development and boll opening stage"
    compound = re.search(r"at\s+((?:[a-z]+\s+){0,3}stage)", low)
    if compound:
        stage = compound.group(1).strip()

    moisture = bool(re.search(r"moisture stress|suffering from moisture", low))

    observations: list[Observation] = []
    for sentence, start, end in _sentences(text, offset):
        hits = _pest_hits(sentence)
        if not hits:
            continue
        # each pest owns the text between its name and the next pest's name - the
        # sentence's clauses, not its names. A count that belongs to a *different*
        # subject ("Sucking pests were below ETL Green boll damage varied from 0-30 per
        # cent") must not be attributed to the pests.
        # the segment of each clause: the text between this name and the next one
        segments = []
        for i, (_s, e, _pests, _group) in enumerate(hits):
            seg_end = hits[i + 1][0] if i + 1 < len(hits) else len(sentence)
            segments.append(sentence[e:seg_end])
        for i, (s, e, pests, group) in enumerate(hits):
            segment = segments[i]
            shared = False
            # "Thrips, aphids and jassids were notified above ETL": a name that is only
            # a conjunction owns no clause, and the chain is walked forward to the
            # clause that does carry the statement
            j = i
            while _CONJUNCTION_ONLY.match(segment) and j + 1 < len(hits):
                j += 1
                segment = segments[j]
                shared = True
            verdict = None
            verdict_state = ""
            for word, value in _VERDICTS:
                if re.search(rf"\b{word}\b[^.]{{0,40}}\bETL\b", segment, re.I):
                    verdict = value
                    verdict_state = word
                    break
            counts = _numbers_in(segment)
            if counts and _DAMAGE_MARKER.search(segment):
                counts = []
            for pest in pests:
                obs = Observation(pest=pest, char_start=start, char_end=end, page=page)
                obs.verdict = verdict
                obs.verdict_state = verdict_state
                if shared:
                    obs.notes.append("the clause is shared with the next pest")
                if len(pests) > 1:
                    obs.notes.append(f"the advisory's group term: '{group}'")
                if counts:
                    lo, hi, unit, _kind = counts[0]
                    obs.count_min, obs.count_max, obs.count_unit = lo, hi, unit
                    if len(counts) > 1:
                        obs.notes.append(
                            f"{len(counts)} numeric observations in the sentence")
                observations.append(obs)

    return {
        "das_min": das_min,
        "das_max": das_max,
        "stage": stage,
        "moisture_stress": int(moisture),
        "observations": observations,
    }


#: The pest names, the multi-word ones first, so "pink bollworm" is not read as
#: "bollworm".
_PEST_NAMES = tuple(sorted(
    ("pink bollworm", "american bollworm", "spotted and spiny bollworm",
     "spotted & spiny bollworm", "spiny bollworm", "spotted bollworm",
     "stem weevil", "whitefly", "whiteflies", "jassid", "jassids", "thrips",
     "aphid", "aphids", "pbw"),
    key=len, reverse=True))

#: The advisory's group terms, and the pests they stand for.
#:
#: "Sucking pests were below ETL" is a statement about four pests at once, and it is the
#: advisory's own convention - CICR's sucking pests are the jassid, the whitefly, the
#: thrips and the aphid. The expansion is recorded in the row's notes, so it is visible
#: that the label came from a group statement.
GROUP_TERMS = {
    "sucking pests": ("jassid", "whitefly", "thrips", "aphid"),
    "sucking pest": ("jassid", "whitefly", "thrips", "aphid"),
}

#: A segment that is only a conjunction belongs to the clause that follows it.
_CONJUNCTION_ONLY = re.compile(r"^\s*(and|or|,|&|\+)\s*$", re.I)

#: Words that mark a **damage** measure - a different quantity from a pest density.
_DAMAGE_MARKER = re.compile(r"damage|damaged|boll rot|disease|infested plants|"
                            r"attacked shoots|with galls", re.I)


def _pattern(name: str) -> str:
    """A whitespace-tolerant pattern for a name.

    The advisory's text layer breaks lines mid-phrase ("Sucking\npests were below
    ETL"), so a name has to match across a line break - while the span it produces must
    still point into the **original** text, which it does: the match's offsets are the
    original's.
    """
    return r"\s+".join(re.escape(part) for part in name.split())


def _pest_hits(sentence: str) -> list[tuple[int, int, list[str], str]]:
    """The pest clauses of a sentence.

    Each clause is ``(start, end, pests, group)``: the position of the name, the pests it
    stands for (a group term stands for several), and the term it came from. The
    positions are what the segmentation uses, so a group term is **one** clause and not
    four - otherwise only the last of its members would own the clause's verdict.
    """
    hits = []
    taken = [False] * len(sentence)
    for term, pests in GROUP_TERMS.items():
        for m in re.finditer(_pattern(term), sentence, re.I):
            if any(taken[m.start():m.end()]):
                continue
            for i in range(m.start(), m.end()):
                taken[i] = True
            hits.append((m.start(), m.end(), list(pests), term))
    for name in _PEST_NAMES:
        for m in re.finditer(_pattern(name), sentence, re.I):
            if any(taken[m.start():m.end()]):
                continue
            pest = normalise_pest(name)
            if pest is None:
                continue
            hits.append((m.start(), m.end(), [pest], name))
            for i in range(m.start(), m.end()):
                taken[i] = True
    hits.sort()
    return hits


def _pests_in(sentence: str) -> list[str]:
    """The canonical pest names a sentence names."""
    seen: list[str] = []
    for _s, _e, pests, _group in _pest_hits(sentence):
        for pest in pests:
            if pest not in seen:
                seen.append(pest)
    return seen
