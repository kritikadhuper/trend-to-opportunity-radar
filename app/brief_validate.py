"""Validate an LLM brief against the evidence pack. Nothing is rendered
unless validate_brief() returns no errors.

Checks:
1. The response parses as JSON and matches the pydantic schema.
2. Every evidence_id exists in the pack.
3. Every number in a claim appears in its cited evidence (rounded to 1 decimal,
   sign ignored, so "fell 16.4 points" matches -16.4).
4. Suggested tests contain no numbers at all. (Headlines are written by code.)
5. Every consumer_pain claim cites at least one C: comment.
6. Every C: comment cited in an opportunity belongs to that opportunity's keyword.
7. Every suggested_test cites at least one of its keyword's theme_share items.
8. Keywords and rank order match the opportunity scores.
9. No URLs anywhere.
The LLM writes no quotes: the renderer shows the cited comments' own text.
"""

import json
import re

from pydantic import BaseModel, ConfigDict, Field, ValidationError

# Standalone numbers only: no letter, digit, underscore or "." directly before,
# no letter/digit/underscore directly after. So "D2C" and "SPF50" are words, not
# numbers, while "54.5", "(45.3)", "19.7%" and "12-week" are numbers.
NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?!\w)")
URL = re.compile(r"https?://|www\.", re.IGNORECASE)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Claim(Strict):
    claim: str = Field(min_length=1)
    evidence_ids: list[str] = Field(min_length=1)


class Summary(Strict):
    text: str = Field(min_length=1)
    evidence_ids: list[str] = Field(min_length=1)


class Opportunity(Strict):
    keyword: str
    rank: int
    why_now: list[Claim]
    consumer_pain: list[Claim]
    risks: list[Claim]
    suggested_test: Claim


class Brief(Strict):
    summary: Summary
    opportunities: list[Opportunity]


def numbers_in(text):
    return {round(float(n), 1) for n in NUMBER.findall(text)}


def allowed_numbers(evidence_ids, items):
    """Numbers a claim may use: values of cited metrics, numbers in their unit
    text ("points out of 100", "last 12 weeks") and numbers inside cited comments."""
    allowed = set()
    for eid in evidence_ids:
        item = items.get(eid)
        if item is None:
            continue
        if "text" in item:
            allowed |= numbers_in(item["text"])
            continue
        allowed |= numbers_in(item.get("unit", ""))
        if isinstance(item["value"], (int, float)):
            allowed.add(round(abs(item["value"]), 1))
    return allowed


def comment_keywords(item):
    """Keywords a comment belongs to: its own keyword plus any keyword it was
    picked for (themes look like "<keyword>/<theme>")."""
    return {item["keyword"]} | {t.split("/", 1)[0] for t in item.get("themes", [])}


def all_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from all_strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from all_strings(v)


def validate_brief(raw_text, pack):
    """Return (brief as dict or None, [error strings]). Empty list = valid."""
    try:
        data = json.loads(raw_text)
    except (json.JSONDecodeError, TypeError) as e:
        return None, [f"response is not valid JSON: {e.msg if hasattr(e, 'msg') else e}"]
    try:
        brief = Brief.model_validate(data)
    except ValidationError as e:
        return None, [f"schema: {'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
                      for err in e.errors()]

    items = {m["evidence_id"]: m for m in pack["metrics"]}
    items.update({c["evidence_id"]: c for c in pack["comments"]})
    errors = []

    def check_claim(where, text, evidence_ids):
        for eid in evidence_ids:
            if eid not in items:
                errors.append(f"{where}: unknown evidence_id {eid}")
        missing = numbers_in(text) - allowed_numbers(evidence_ids, items)
        for n in sorted(missing):
            errors.append(f"{where}: number {n:g} is not in the cited evidence {evidence_ids}")

    check_claim("summary", brief.summary.text, brief.summary.evidence_ids)

    expected = [(r["rank"], r["keyword"]) for r in pack["ranking"]]
    got = [(o.rank, o.keyword) for o in brief.opportunities]
    if got != expected:
        errors.append(f"opportunities must be exactly {expected} in this order, got {got}")

    for o in brief.opportunities:
        prefix = f"{o.keyword}"
        if NUMBER.search(o.suggested_test.claim):
            errors.append(f"{prefix}.suggested_test: must not contain numbers: "
                          f"{o.suggested_test.claim!r}")
        theme_prefix = f"M:{o.keyword}:theme_share:"
        if not any(eid.startswith(theme_prefix) for eid in o.suggested_test.evidence_ids):
            errors.append(f"{prefix}.suggested_test: must cite at least one {theme_prefix}* item "
                          "(the theme the test addresses)")
        for section, claims in [("why_now", o.why_now), ("consumer_pain", o.consumer_pain),
                                ("risks", o.risks), ("suggested_test", [o.suggested_test])]:
            for i, c in enumerate(claims):
                for eid in c.evidence_ids:
                    item = items.get(eid)
                    if eid.startswith("C:") and item and o.keyword not in comment_keywords(item):
                        errors.append(f"{prefix}.{section}[{i}]: {eid} is a comment about "
                                      f"{item['keyword']}, not {o.keyword}")
        check_claim(f"{prefix}.suggested_test", o.suggested_test.claim,
                    o.suggested_test.evidence_ids)
        for section in ("why_now", "risks"):
            for i, c in enumerate(getattr(o, section)):
                check_claim(f"{prefix}.{section}[{i}]", c.claim, c.evidence_ids)
        for i, c in enumerate(o.consumer_pain):
            where = f"{prefix}.consumer_pain[{i}]"
            check_claim(where, c.claim, c.evidence_ids)
            if not any(eid.startswith("C:") for eid in c.evidence_ids):
                errors.append(f"{where}: must cite at least one C: comment id")

    for s in all_strings(data):
        if URL.search(s):
            errors.append(f"URL not allowed: {s[:80]!r}")

    return brief.model_dump(), errors
