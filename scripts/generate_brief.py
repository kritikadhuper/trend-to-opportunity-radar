"""Generate the evidence-grounded opportunity brief.

Run from the project root:
  python -m scripts.generate_brief --dry-run   # build evidence + prompt, no API call
  python -m scripts.generate_brief             # generate, validate, save, render

Only a VALIDATED brief is rendered, to data/briefs/brief_<today>.md, together
with data/audit/brief_claim_review_<today>_brief<id>.csv (one row per AI claim, for a
manual "is this claim supported?" check; never overwritten).
A rejected brief is saved in the database with its errors and not rendered.
"""

import argparse
import csv
import json
import os
from datetime import date

import yaml
from dotenv import load_dotenv

from app.brief import build_messages, generate_brief, LLMAPIError, prompt_sha256
from app.evidence import build_evidence, pack_sha256, plain_theme
from scripts.import_trends import (DEFAULT_DATABASE_URL, PROJECT_ROOT, WATCHLIST_ID,
                                   load_watchlist, sqlite_path_from_url)

LLM_CONFIG_PATH = PROJECT_ROOT / "config" / "llm.yaml"
BRIEF_DIR = PROJECT_ROOT / "data" / "briefs"
AUDIT_DIR = PROJECT_ROOT / "data" / "audit"
COMMENTS_PER_CLAIM = 2
COMMENT_WORDS = 25
SECTIONS = ["why_now", "consumer_pain", "risks", "suggested_test"]


def fmt(value, digits=0):
    return "-" if value is None else f"{value:.{digits}f}"


def cite(ids):
    return f" `[{', '.join(ids)}]`"


def truncate_words(text, max_words=COMMENT_WORDS):
    """First max_words words of the text, with "…" if anything was cut."""
    words = text.split()
    return " ".join(words[:max_words]) + ("…" if len(words) > max_words else "")


def code_headline(score, theme_names):
    """"<keyword>: <label>, top consumer theme <top theme in plain words>", made by code."""
    themes = json.loads(score["top_themes_json"])
    top = plain_theme(themes[0]["theme"], theme_names) if themes else "none"
    return f"{score['keyword']}: {score['label'] or 'no label'}, top consumer theme {top}"


def claims_of(opportunity):
    """[(section, claim dict)] for one opportunity, in display order."""
    out = []
    for section in SECTIONS:
        value = opportunity[section]
        out += [(section, c) for c in (value if isinstance(value, list) else [value])]
    return out


def render_markdown(scores, brief, meta, pack, theme_names=None):
    comment_text = {c["evidence_id"]: c["text"] for c in pack["comments"]}
    score_by_keyword = {s["keyword"]: s for s in scores}
    lines = [f"# Trend-to-Opportunity Radar: Indian D2C skincare brief ({date.today().isoformat()})",
             "",
             f"Model: {meta['model']} | evidence sha256: {meta['evidence_sha'][:12]} | "
             f"prompt sha256: {meta['prompt_sha'][:12]} | brief id: {meta['brief_id']}",
             "",
             "## Part 1: Measured (calculated by code)",
             "",
             "Straight from the `opportunity_scores` table. Scores are 0-100. Confidence is a "
             "data reliability score, not product quality.",
             "",
             "| Rank | Keyword | Score | Confidence | Trend | Need | Gap | Feasibility | Label | Flags |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for rank, s in enumerate(scores, 1):
        lines.append(
            f"| {rank} | {s['keyword']} | {fmt(s['final_score'], 1)} | {fmt(s['confidence'])} | "
            f"{fmt(s['trend_score'])} | {fmt(s['consumer_need_score'])} | "
            f"{fmt(s['competitive_gap_score'])} | {fmt(s['feasibility_score'])} | "
            f"{s['label'] or '-'} | {s['flags'] or '-'} |")

    lines += ["",
              "## Part 2: AI interpretation (validated against evidence)",
              "",
              "Written by an LLM from the evidence pack only, then checked by code: every "
              "evidence id exists, every number appears in the cited evidence, and every "
              "consumer-pain claim cites real comments. Evidence ids are shown after each claim. "
              "Headlines and comment excerpts are written by code, not the LLM "
              f"(excerpts = first {COMMENT_WORDS} words of the cited comment).",
              "",
              "### Summary",
              "",
              brief["summary"]["text"] + cite(brief["summary"]["evidence_ids"]),
              ""]
    titles = {"why_now": "Why now", "consumer_pain": "Consumer pain", "risks": "Risks",
              "suggested_test": "Suggested test"}
    for o in brief["opportunities"]:
        lines += [f"### {o['rank']}. {code_headline(score_by_keyword[o['keyword']], theme_names)}", ""]
        for section in SECTIONS:
            lines += [f"**{titles[section]}**", ""]
            for c in [c for s, c in claims_of(o) if s == section]:
                lines.append(f"- {c['claim']}{cite(c['evidence_ids'])}")
                if section == "consumer_pain":
                    cited = [eid for eid in c["evidence_ids"] if eid.startswith("C:")]
                    lines += [f"  > {truncate_words(comment_text[eid])} `[{eid}]`"
                              for eid in cited[:COMMENTS_PER_CLAIM]]
            lines.append("")
    return "\n".join(lines)


def claim_review_path(day, brief_id, audit_dir=AUDIT_DIR):
    """One review file per brief, so a review always matches the brief it checks."""
    return audit_dir / f"brief_claim_review_{day}_brief{brief_id}.csv"


def write_claim_review(brief, pack, out_path):
    """One row per AI claim with an empty supported_y_n column. Returns the
    number of rows, or None if the file already exists (never overwritten)."""
    if out_path.exists():
        return None
    comment_text = {c["evidence_id"]: c["text"] for c in pack["comments"]}
    rows = [("all", "summary", brief["summary"]["text"], brief["summary"]["evidence_ids"])]
    for o in brief["opportunities"]:
        rows += [(o["keyword"], section, c["claim"], c["evidence_ids"])
                 for section, c in claims_of(o)]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig so Excel shows Hindi (Devanagari) text correctly.
    with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["keyword", "section", "claim", "evidence_ids", "cited_comment_texts",
                         "supported_y_n"])
        for keyword, section, claim, ids in rows:
            texts = " || ".join(f"{eid}: {comment_text[eid]}" for eid in ids
                                if eid in comment_text)
            writer.writerow([keyword, section, claim, "; ".join(ids), texts, ""])
    return len(rows)


def main(argv=None):
    """argv=None reads the command line; scripts/run_pipeline.py passes []."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true",
                        help="build the evidence pack and prompt only; no API call")
    args = parser.parse_args(argv)

    load_dotenv()
    db_path = sqlite_path_from_url(os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL))
    with open(LLM_CONFIG_PATH, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    anchor = load_watchlist(WATCHLIST_ID)["anchor_keyword"]
    theme_names = cfg.get("theme_plain_names")

    pack, scores = build_evidence(db_path, anchor, cfg["examples_per_theme"],
                                  cfg["max_comments_per_keyword"], theme_names)
    evidence_sha = pack_sha256(pack)
    messages = build_messages(pack)
    chars = sum(len(m["content"]) for m in messages)
    print(f"Evidence: {len(pack['ranking'])} keywords, {len(pack['metrics'])} metric items, "
          f"{len(pack['comments'])} comment items | sha256 {evidence_sha[:12]}")
    print(f"Prompt: {chars} characters (~{chars // 4} tokens) | sha256 {prompt_sha256()[:12]}")
    print(f"Model: {cfg['model']} | max_tokens {cfg['max_tokens']} | "
          f"max_retries {cfg['max_retries']} (after a {cfg['retry_wait_seconds']}s wait)")
    if args.dry_run:
        print("Dry run: no API call made.")
        return

    if not cfg.get("model"):
        raise SystemExit("Set 'model' in config/llm.yaml first.")
    api_key = os.getenv("LLM_API_KEY")
    if not api_key:
        raise SystemExit("LLM_API_KEY is not set")

    try:
        result = generate_brief(db_path, pack, evidence_sha, cfg, api_key)
    except LLMAPIError as e:
        raise SystemExit(str(e)) from None

    if result["status"] != "validated":
        print(f"Brief {result['brief_id']} REJECTED after {1 + cfg['max_retries']} attempt(s). "
              "Not rendered. Errors:")
        for err in result["errors"]:
            print(f"  - {err}")
        return

    note = " (existing validated brief reused, no API call)" if result["reused"] else ""
    print(f"Brief {result['brief_id']} validated{note}.")
    meta = {"model": cfg["model"], "evidence_sha": evidence_sha, "prompt_sha": prompt_sha256(),
            "brief_id": result["brief_id"]}
    today = date.today().isoformat()
    BRIEF_DIR.mkdir(parents=True, exist_ok=True)
    out_path = BRIEF_DIR / f"brief_{today}.md"
    out_path.write_text(render_markdown(scores, result["brief"], meta, pack, theme_names),
                        encoding="utf-8")
    print(f"Rendered -> {out_path.relative_to(PROJECT_ROOT)}")

    review_path = claim_review_path(today, result["brief_id"])
    n = write_claim_review(result["brief"], pack, review_path)
    if n is None:
        print(f"Claim review NOT written: {review_path.relative_to(PROJECT_ROOT)} already exists.")
    else:
        print(f"Claim review: {n} claims -> {review_path.relative_to(PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
