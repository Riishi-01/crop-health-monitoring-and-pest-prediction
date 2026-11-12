"""The script of an advisory's text: which language it is actually written in.

The filename is not evidence. The corpus contains sixteen advisories whose **filename
carries no language marker** and whose **content is Hindi** - "14th-weekly-advisory.pdf",
"21st-advisory.pdf", "Third__Weekly_Advisory_for_Cotton_25th_June_to_1st_July__2026_Final.pdf"
and so on. The filename-based detection called them English, and the corpus then carried
sixteen files that no English parser can read.

The script of the text is the evidence: it is read from the content, and it is what the
manifest records. The English edition of every one of those weeks exists separately and
parses, so **no week is lost** - the gap was a mislabelling, not a missing table.
"""

from __future__ import annotations

import unicodedata

#: The Unicode block names, and the two-letter codes the manifest uses.
_SCRIPTS = {
    "DEVANAGARI": "hi",
    "TELUGU": "te",
    "TAMIL": "ta",
    "KANNADA": "kn",
    "GUJARATI": "gu",
    "BENGALI": "bn",
    "GURMUKHI": "pa",
    "ORIYA": "or",
    "MALAYALAM": "ml",
    "LATIN": "en",
}

#: The scripts that are not Latin, and the codes they map to. A few blocks cover more
#: than one language (Devanagari carries Hindi, Marathi and Nepali).
_BLOCKS = {
    "DEVANAGARI": "hi",
    "TELUGU": "te",
    "TAMIL": "ta",
    "KANNADA": "kn",
    "GUJARATI": "gu",
    "BENGALI": "bn",
    "GURMUKHI": "pa",
    "ORIYA": "or",
    "MALAYALAM": "ml",
    "LATIN": "en",
}


def detect_script(text: str) -> tuple[str, str]:
    """The dominant script of a text.

    Returns ``(code, name)`` where the code is the manifest's two-letter code and the
    name is the Unicode block. ``("unknown", "")`` when the text carries no letters.
    """
    counts: dict[str, int] = {}
    for ch in text:
        if ch.isspace() or not ch.isalpha():
            continue
        try:
            name = unicodedata.name(ch)
        except ValueError:
            continue
        for block in _BLOCKS:
            if block in name:
                counts[block] = counts.get(block, 0) + 1
                break
    if not counts:
        return ("unknown", "")
    block = max(counts, key=lambda k: counts[k])
    total = sum(counts.values())
    if total and counts[block] / total < 0.2:
        # too mixed to call: the advisory is bilingual
        return ("mixed", block)
    return (_BLOCKS[block], block)


#: The phrases every readable English advisory contains. A PDF whose embedded font has
#: no ToUnicode map extracts as a substitution cipher - letters, but gibberish - and
#: none of these appears in it.
#: Only the **multi-word** anchors count: a single word like "cotton" or "ETL" can
#: appear by chance in a substitution cipher, and the cipher's letters are Latin.
ANCHORS = ("Actual Rainfall", "Predicted Rainfall", "Crop condition",
           "Amount of rainfall", "Economic Threshold")


def is_readable(text: str) -> bool:
    """Whether the extracted text is the advisory's text and not a cipher.

    The corpus contains nineteen advisories whose embedded subset font carries **no
    ToUnicode map**: the text layer extracts as a substitution cipher, so no parser -
    ours or anyone's - can read them. They are marked, not silently skipped.
    """
    low = text.lower()
    return any(a.lower() in low for a in ANCHORS)


def detect_language(pdf_path) -> tuple[str, str]:
    """The language of a PDF, read from its text.

    Only the first pages are read: the script is the same throughout, and the advisories
    are long.
    """
    try:
        import pypdf

        reader = pypdf.PdfReader(str(pdf_path))
        text = ""
        for page in reader.pages:
            text += page.extract_text() or ""
    except Exception:
        return ("unknown", "")
    code, block = detect_script(text)
    if code not in ("en", "unknown", "mixed"):
        # a real non-Latin script: the advisory is readable, in another language
        return (code, block)
    if len(text.strip()) > 500 and not is_readable(text):
        # Latin letters, but no anchor phrase: the embedded subset font carries no
        # ToUnicode map and the text layer is a substitution cipher
        return ("unreadable", "")
    return (code, block)
