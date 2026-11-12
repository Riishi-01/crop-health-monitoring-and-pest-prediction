"""Matching the advisory's place names to the project's vocabulary.

The advisory writes the districts by their current names, and its PDF text layer splits
those names in ways the reader never intended: "Ah ilyanagar", "Sr i Ganganagar",
"Kar imnagar". A plain string comparison therefore resolves almost nothing, and the
panel's district column would be empty - which is the failure the data contract warns
about ("via crosswalk; never string equality").

So the matching is **whitespace-insensitive and edit-distance tolerant**: the name is
reduced to its letters, and the closest vocabulary entry is taken - and only if it is
close enough. A name that matches nothing is left unresolved rather than forced onto
the nearest district.
"""

from __future__ import annotations

import re
import unicodedata

#: The Indian states and union territories, as the Kapas list and the advisory write them.
STATES = (
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh", "Delhi",
    "Goa", "Gujarat", "Haryana", "Himachal Pradesh", "Jammu and Kashmir", "Jharkhand",
    "Karnataka", "Kerala", "Madhya Pradesh", "Maharashtra", "Manipur", "Meghalaya",
    "Mizoram", "Nagaland", "Odisha", "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu",
    "Telangana", "Tripura", "Uttar Pradesh", "Uttarakhand", "West Bengal",
)

#: The maximum edit distance a name may have from a vocabulary entry to be accepted.
MAX_DISTANCE = 3


def letters(name: str) -> str:
    """The name's letters alone: no spaces, no punctuation, folded to lower case."""
    s = unicodedata.normalize("NFKD", name or "")
    return re.sub(r"[^a-z0-9]", "", s.lower())


def slug(name: str) -> str:
    """A readable slug: lower case, the words joined by underscores."""
    return re.sub(r"[^a-z0-9]+", "_", (name or "").strip().lower()).strip("_")


def edit_distance(a: str, b: str, cap: int = MAX_DISTANCE) -> int:
    """The Levenshtein distance, with an early exit above ``cap``."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        current = [i]
        for j, cb in enumerate(b, start=1):
            current.append(min(previous[j] + 1, current[j - 1] + 1,
                               previous[j - 1] + (ca != cb)))
        if min(current) > cap:
            return cap + 1
        previous = current
    return previous[-1]


def match_state(name: str) -> str | None:
    """The canonical state name, or None.

    The advisory's tables sometimes put the month row where the state row should be, so
    the state's name has to be *recognised* rather than *read at a fixed position*.
    """
    if not name:
        return None
    target = letters(name)
    # A state name is at least four letters: without the guard the section number
    # "B." matches "Goa" at a distance of two, and the table's state becomes Goa.
    if len(target) < 4:
        return None
    for state in STATES:
        if letters(state) == target:
            return state
    best, best_d = None, MAX_DISTANCE + 1
    for state in STATES:
        d = edit_distance(target, letters(state))
        if d < best_d:
            best, best_d = state, d
    # the tolerance scales with the name: a long name may not be matched to a short one
    limit = min(MAX_DISTANCE, max(1, len(target) // 3))
    return best if best_d <= limit else None


def match_location(name: str, vocabulary: dict[str, str]) -> tuple[str | None, int]:
    """The canonical slug for a location, with the distance that matched it.

    ``vocabulary`` maps a source name to its canonical slug. The name is compared
    without its whitespace, so "Ah ilyanagar" still finds "ahilyanagar", and the edit
    distance allows the PDF's other word-splitting.

    The tolerance **scales with the name**: a short name may not be matched to a
    long one on a whim. Without that rule "surat" matched "mewat" at a distance of
    three, and "khandwa" matched "mandya" - three false friends that would have put
    one district's weather on another's labels.
    """
    if not name or not vocabulary:
        return (None, MAX_DISTANCE + 1)
    target = letters(name)
    if not target:
        return (None, MAX_DISTANCE + 1)
    # the exact match first
    for source, canonical in vocabulary.items():
        if letters(source) == target:
            return (canonical, 0)
    best, best_d = None, MAX_DISTANCE + 1
    for source, canonical in vocabulary.items():
        d = edit_distance(target, letters(source))
        if d < best_d:
            best, best_d = canonical, d
    limit = min(MAX_DISTANCE, max(1, len(target) // 4))
    if best_d <= limit:
        return (best, best_d)
    return (None, best_d)
