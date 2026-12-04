# Trend-to-Opportunity Radar

Ranks emerging skincare trends in India by combining Google Trends demand signals with YouTube consumer comments, then explains the ranking in an AI brief that code has checked against the evidence.

Built by Kritika Dhuper with AI-paired development (Claude Code), under written guardrails in CLAUDE.md: secrets locked, git done by hand, every change reviewed and tested.

**The problem.** Indian D2C skincare brands have to decide which trend to act on next. Today that means manually checking search interest, consumer discussions and product feedback across several sources, which is slow and can lead to decisions based on incomplete or outdated information (see [docs/problemStatement.md](docs/problemStatement.md)).

## What it produces

| Output | What it is |
|---|---|
| Ranked opportunity table | One 0–100 score per keyword, built from trend, consumer need, competitive gap and feasibility, plus a **confidence** score for how much data supports it. |
| Evidence-validated AI brief | An LLM explains the ranking. Every claim cites evidence IDs, and code rejects the brief if any claim fails the validators. Saved to `data/briefs/`. |
| Dashboard | A local Streamlit app with tabs for Overview, Trends, Consumer voice, Brief, Data health and Upload. |

## Architecture

```mermaid
flowchart LR
  SA["SerpApi (Google Trends)"] --> F
  MC["Manual Trends CSV"] --> I
  YT["YouTube Data API v3"] --> C
  FZ["Analyst feasibility ratings"] --> S
  LLM["Groq LLM"] --> B

  R["retention"]
  F["fetch_trends"] --> I["import"] --> M["compute_metrics"] --> S["score"]
  C["collect_comments"] --> T["tag_themes"] --> S
  S --> B["brief"]

  R & I & M & C & T & S & B --> DB[("SQLite data/radar.db")]
  DB --> D["Streamlit dashboard"]
```

`python -m scripts.run_pipeline` runs the stages in this order. If a stage fails, only the stages that depend on it are skipped. For example, a failed `fetch_trends` still lets `import` run on the files already in `data/raw/`.

| Stage | What it does | Writes |
|---|---|---|
| `retention` | Saves this week's theme and brand counts, then deletes comments not refreshed for 23 days, old files and quoted text in old briefs. | `comment_aggregates`, `retention_log` |
| `fetch_trends` | Fetches Trends through SerpApi when `trends_source: serpapi`. Files that already exist are skipped with no search. | `data/raw/*.csv`, `trends_fetches` |
| `import` | Validates and imports the Trends CSVs and drops the partial last week. | `snapshots`, `trend_observations`, `runs` |
| `compute_metrics` | Computes the 12-week windows, YoY, momentum, excess growth vs the category, seasonality, labels and flags. | `trend_metrics` |
| `collect_comments` | Fetches comments from the videos in `config/youtube_sources.yaml`, scrubs PII and marks low-signal comments. | `comment_store`, `collection_runs` |
| `tag_themes` | Tags themes, skin types and brands using the keyword taxonomy in `config/themes.yaml`. | `comment_themes`, `comment_skin_types`, `comment_brands` |
| `score` | Combines the four components into the score and confidence. | `opportunity_scores` |
| `brief` | Builds the evidence pack, calls the LLM, validates the result and reuses the last brief if the evidence hasn't changed. | `briefs`, `data/briefs/*.md`, `data/audit/*.csv` |

Every stage result is logged in `pipeline_runs`.

## Design principles

- **Code calculates; the LLM only explains.** Every number is computed in Python from config ([docs/metrics.md](docs/metrics.md), `config/scoring.yaml`). The LLM receives an evidence pack and writes text; it never produces a number that isn't in the evidence.
- **Every claim cites evidence IDs:** `M:<keyword>:<metric>` for a computed metric and `C:<comment_id>` for a comment. Comment excerpts in the brief are taken from the stored comment by code, not written by the LLM.
- **Validators** (`app/brief_validate.py`). A brief is saved as `validated` only if all of these pass:
  1. The response is JSON and matches the schema.
  2. Every evidence ID exists in the evidence pack.
  3. Every number in a claim appears in its cited evidence (rounded to 1 decimal, sign ignored).
  4. Suggested tests contain no numbers.
  5. Every consumer-pain claim cites at least one `C:` comment.
  6. Every comment cited for an opportunity belongs to that opportunity's keyword.
  7. Every suggested test cites at least one of its keyword's theme-share items.
  8. Keywords and rank order match the computed scores.
  9. There are no URLs anywhere.

  On failure the LLM gets the errors and up to 2 retries (`config/llm.yaml`). After that the brief is stored as `rejected` and never shown. Each validated brief also gets a claim-review CSV in `data/audit/` for a human to check every AI claim.
- **Measured data is kept separate from the AI interpretation.** The brief has Part 1, the score table straight from `opportunity_scores`, and Part 2, the validated AI text. The dashboard shows them as two separate cards.
- **Idempotent, append-only storage with a run ledger.**
  - SQLite triggers block updates and deletes on stored results (`snapshots`, `trend_observations`, `trend_metrics`, `opportunity_scores`, `pipeline_runs`, …).
  - Briefs can only be redacted.
  - Comment text and tags can be deleted, but only by retention.
  - Every run is recorded (`runs`, `collection_runs`, `pipeline_runs`, `retention_log`), and results store the SHA-256 of the config they used. Re-running with the same inputs adds nothing.
- **Provenance labels.** A Trends file is labelled "SerpApi (automated)" only if a successful SerpApi fetch wrote it (a `trends_fetches` row with the same file name and SHA-256). Every other file is labelled "manual download". The dashboard shows the source of every file.

## Data sources & compliance

| Source | Used for | Notes |
|---|---|---|
| Google Trends via SerpApi | Weekly relative search interest, India, past 5 years | A third-party service (free tier used), **not** an official Google API. It was checked against the manual export for niacinamide over the same 261 weeks: correlation 0.99, mean absolute difference 2.1 points, YoY 2.0 points apart (+11.4% vs +13.4%), and the same label. |
| Google Trends CSV (manual) | The same data, downloaded by hand | Fallback with `trends_source: manual` in `config/sources.yaml`, or uploaded on the dashboard. Labelled manual. |
| YouTube Data API v3 | Public top-level comments on selected videos | See below. |

**YouTube compliance**

- **India-focused source selection** (`scripts/discover_videos.py`). A video qualifies only if all of these hold:
  - the channel country is IN
  - it has at least 50 comments
  - it is not a paid placement
  - at least 20% of sampled comments show an India signal (Devanagari, Hinglish words, ₹/rupees)
  - under 50% of sampled comments are brand-only
  - it was published within the last 365 days

  Selection is capped at 2 videos per channel and 4 per keyword. The script only suggests videos; they are added to `config/youtube_sources.yaml` by hand.
- **PII scrub before saving** (`app/pii.py`). URLs, emails, Indian phone numbers and @handles are replaced with placeholders.
- **No author fields.** Commenter names are never read or stored.
- **Retention: 23 days under the 30-day policy.** The YouTube Developer Policies require stored API data to be refreshed or deleted within 30 days.
  - The pipeline runs weekly, so the setting is `retention_days: 23` (23 + 7 ≤ 30).
  - Before any deletion, weekly aggregate counts (no text) are saved to `comment_aggregates`.
  - Briefs older than the cutoff lose their quoted text.

**Rejected sources**

| Source | Why |
|---|---|
| pytrends | An unofficial scraper of Google Trends; it can break or be blocked at any time. |
| Reddit API | Access for this kind of use is approval-gated and not available to this project. |
| Marketplace scraping (Amazon, Nykaa, Flipkart) | Against their terms of service. |

Full details: [docs/data-sources.md](docs/data-sources.md).

## Scoring

From `config/scoring.yaml`. Each component is scaled linearly to 0–100 and clipped. If a component can't be computed, it is dropped, the remaining weights are renormalised and the drop is recorded.

| Component | Weight | How it is calculated |
|---|---|---|
| Trend | 0.30 | 0.7 × excess growth vs category (−150 → 0, +150 → 100) + 0.3 × momentum (−50% → 0, +50% → 100) |
| Consumer need | 0.30 | Share of useful comments with a complaint or unmet-need theme (0 → 0, 0.5 → 100) |
| Competitive gap | 0.20 | Share of brand-mentioning comments that also contain a complaint (0 → 0, 0.6 → 100). Null if there are fewer than 10 brand-mentioning comments. |
| Feasibility | 0.20 | (rating − 1) × 25, from `config/feasibility.yaml`. **This is an analyst assumption** (1 = hard to launch, 5 = easy), not measured data. |

**Confidence** starts at 100 and loses points for weak evidence:

| Condition | Penalty |
|---|---|
| Small search term (under 10% of the anchor keyword's interest) | −25 |
| Fewer than 50 useful comments / fewer than 150 (only the larger applies) | −40 / −20 |
| Feasibility not rated | −10 |
| Competitive gap could not be computed | −10 |
| Fewer than 30 brand-mentioning comments (when the gap was computed) | −15 |
| Seasonal label | −10 |
| Insufficient-data label | capped at 20 |

## Latest snapshot

Scores computed 2026-12-04 from Trends data up to the week of 2026-11-22 (SerpApi). The table is generated from `opportunity_scores` in the database.

| Rank | Keyword | Score | Confidence | Trend | Consumer need | Competitive gap | Feasibility | Label | Flags |
|---|---|---|---|---|---|---|---|---|---|
| 1 | azelaic acid | 73.0 | 60 | 90.0 | 59.4 | 90.9 | 50 | rising | small search base |
| 2 | skin barrier | 55.4 | 75 | 78.6 | 36.6 | 29.4 | 75 | rising | small search base |
| 3 | niacinamide | 54.1 | 85 | 51.8 | 37.8 | 36.2 | 100 | stable | - |
| 4 | sunscreen | 45.1 | 100 | 55.3 | 32.5 | 18.8 | 75 | rising | - |
| 5 | retinol | 32.5 | 100 | 48.0 | 23.7 | 5.1 | 50 | stable | losing share vs category |

*Caveat:* this is a dated copy; the dashboard shows the current numbers. Search interest is relative (0–100), not volume. YouTube commenters are not a representative sample of Indian consumers. Feasibility is an analyst assumption.

## Screenshots

| Overview | Trends | Data health |
|---|---|---|
| ![Overview](docs/images/opportunities.png) | ![Trends](docs/images/trends.png) | ![Data health](docs/images/data_health.png) |

## How to run

**Setup** (Python 3.10):

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows; on macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

**Keys:** create a `.env` file in the project root with these names (values not shown here; never commit this file):

| Name | Needed for |
|---|---|
| `YOUTUBE_API_KEY` | `collect_comments` |
| `SERPAPI_API_KEY` | `fetch_trends` (only with `trends_source: serpapi`) |
| `LLM_API_KEY` | `brief` (Groq) |
| `DATABASE_URL` | Optional; defaults to `sqlite:///data/radar.db` |

**Pipeline:**

```bash
python -m scripts.run_pipeline                 # all stages
python -m scripts.run_pipeline --dry-run       # show what would run; calls nothing, saves nothing
python -m scripts.run_pipeline --skip brief    # skip a stage (repeatable)
```

**Dashboard** (localhost only):

```bash
streamlit run app/dashboard.py
```

**Weekly schedule** (Windows Task Scheduler, Monday 09:00 IST; a missed run starts when the PC is next on; logs go to `data/logs/`):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\schedule_windows.ps1     # register
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\unschedule_windows.ps1   # remove
```

## Testing

```bash
pytest -q
```

186 tests at the time of writing. They use FAKE data in temporary folders and databases, with no network calls.

## Known limitations

- **Seasonality strength is inflated by trend.** Two years that both rise steadily correlate highly even with no yearly pattern.
- **Relative size is coarse.** On the combined download, small keywords sit at whole numbers like 1–7 on sunscreen's scale, so a one-point change moves the ratio a lot.
- **The benchmark (`skin care`) was extracted from a two-term comparison download.** It should be replaced with a true single-term download.
- **Attention, not intent.** Search interest shows attention, not purchase intent or sales.
- **Not representative.** YouTube commenters are not a representative sample of Indian skincare consumers.
- **Keyword-based taxonomy.** Themes, skin types and brands are matched by keyword and phrase lists (`config/themes.yaml`), including Hinglish terms. Sarcasm, negation and unlisted phrasings are missed.
- **Validated is not the same as correct.** A brief claim can pass every validator and still misread its evidence: the right number, cited correctly, in a wrong sentence. That is why each brief comes with a claim-review CSV for a human check.
- **Small samples in places.** Brand-mentioning comments are few for some keywords (azelaic acid 11, niacinamide 23, below the 30 that avoids a confidence penalty). Niacinamide has only 3 source videos, against 4 for every other keyword.

## Roadmap

- Apply for the official Google Trends API alpha (not yet applied). It scales interest consistently instead of rescaling each request to 0–100.
- Competitor monitoring.
- A hosted demo that shows aggregates only (`comment_aggregates`, no comment text).
