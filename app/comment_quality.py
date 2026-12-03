"""Flag comments that carry almost no information ("nice video 🔥").

Low-signal comments are still stored; they are only marked, so later
analysis can leave them out and the share of them can be reported.
"""

import re

from app.pii import scrub

MIN_WORDS = 4
PLACEHOLDERS = re.compile(r"\[(?:URL|EMAIL|PHONE|USER)\]")


def count_words(text):
    """Words = whitespace-separated pieces with at least one letter or digit.
    Hindi (Devanagari) words count; emojis and punctuation don't."""
    return sum(1 for token in text.split() if any(ch.isalnum() for ch in token))


def is_low_signal(text, phrases):
    """True if, after scrubbing, the comment has fewer than 4 words, is only
    emojis/punctuation, or is mainly generic praise from `phrases`
    (fewer than 4 words left once those phrases are removed)."""
    clean, _ = scrub(text)
    clean = PLACEHOLDERS.sub(" ", clean)
    if count_words(clean) < MIN_WORDS:  # also covers emoji/punctuation-only (0 words)
        return True

    without_praise = clean
    for phrase in phrases:
        without_praise = re.sub(rf"\b{re.escape(phrase)}\b", " ", without_praise,
                                flags=re.IGNORECASE)
    return count_words(without_praise) < MIN_WORDS
