"""Remove personal information (PII) from comment text before it is saved.

Replaces URLs, emails, phone numbers and @handles with placeholders.
Nothing else is changed: no lowercasing, no translation, no other cleanup.
"""

import re

# Order matters: URLs and emails are replaced first, so the @handle rule
# can't eat the "@gmail.com" part of an email or the "@name" inside a URL.
PATTERNS = [
    ("[URL]", re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)),
    ("[EMAIL]", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    # Indian mobile: optional +91, then 10 digits starting 6-9, optionally
    # split 5+5 by a space or dash. (?<!\d) and (?!\d) stop it matching part
    # of a longer number.
    ("[PHONE]", re.compile(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")),
    ("[USER]", re.compile(r"(?<![\w@])@[\w.-]+")),
]


def scrub(text):
    """Return (clean_text, removed) where removed is True if anything was replaced."""
    removed = False
    for placeholder, pattern in PATTERNS:
        text, n = pattern.subn(placeholder, text)
        removed = removed or n > 0
    return text, removed
