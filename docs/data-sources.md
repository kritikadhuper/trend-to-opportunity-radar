# Data Sources

This document lists every data source used by Trend-to-Opportunity Radar,
what we collect from it, its known limitations, and how it is accessed.
It also lists sources we considered and rejected, and why.

Spots marked **[FILL IN]** must be completed from the project owner's own
accounts (Google Cloud Console, application dates) before committing.

## Summary

| Source | Type of signal | Access | Status |
|---|---|---|---|
| Google Trends via SerpApi | Relative search interest over time (same CSV format) | Automated (SerpApi key) | In use when `trends_source: serpapi` |
| Google Trends CSV | Relative search interest over time | Manual download | Fallback when `trends_source: manual`; older files |
| Google Trends API (alpha) | Consistently scaled search interest | Automated (if access granted) | Applied, pending: [FILL IN date applied] |
| YouTube Data API v3 | Public consumer comments on videos | Automated (API key) | API key tested |
| User-uploaded reviews | Customer feedback supplied by the user | Manual upload | Planned |

## Rejected sources

| Source | Why it was rejected |
|---|---|
| pytrends | Unofficial library that scrapes Google Trends; can break or be blocked at any time and is not a supported access method. |
| Reddit API | Access for this kind of use is approval-gated; not available to this project. |
| Marketplace scraping (Amazon, Nykaa, Flipkart) | Against their terms of service (see Non-goals in `docs/problemStatement.md`). |

---

## 1. Google Trends CSV

**Source:** Google Trends website (trends.google.com), exported as CSV.

**What we collect:**
- Weekly relative search interest for each keyword in the watchlist
  (`config/watchlists.yaml`, watchlist `skincare-india`).
- Geography: India (`IN`).
- Files (naming pattern):
  - `data/raw/trends_skincare-india_combined_<date>.csv` (relative size)
  - `data/raw/trends_skincare-india_<keyword>_<date>.csv` (one per
    keyword, trend metrics)
- Range: 'Past 5 years' preset on trends.google.com, weekly. The exact
  range depends on the download date in the file name.
- Keywords: sunscreen, niacinamide, retinol, skin barrier, azelaic acid.

**Caveats:**
- **Relative, not absolute.** Values are 0–100, where 100 is the peak
  interest for the selected keywords, region, and time range. They are
  not search volumes and not demand in units.
- **Rescaled on every download.** Each export is scaled to its own peak,
  so a new download (different date range or keyword set) produces
  different numbers for the same weeks. Separate exports cannot simply be
  joined or appended.
- **Which file for which metric.** The combined download puts all
  keywords on one shared scale, so it is used to compare relative size
  between keywords. Each single-keyword download is scaled to its own
  peak, which gives more resolution for low-volume keywords, so those
  files are used for trend metrics (growth, recency) within a keyword.
- **Anchor keyword:** sunscreen is included in every combined download.
  If the watchlist ever grows past 5 keywords, each batch of up to 5
  will include sunscreen so batches can be put on one scale.
  Single-keyword files don't need an anchor, because trend metrics are
  calculated within one keyword.
- **Partial last week is dropped.** If the final week in an export is
  not yet complete, its value is incomplete and is removed before
  analysis.
- **`<1` values.** Very low interest is reported as the text `<1`, not a
  number, and must be converted (e.g. to 0.5 or 0) during cleaning.
- **Extra header lines.** The CSV starts with `Category: All categories`
  and a blank line, which must be skipped when loading.
- Search interest shows attention, not purchase intent or sales.
- **Keyword selection rule:** a keyword is excluded if its
  single-keyword download has more than 30% zero weeks.
  'travel skincare' was excluded (82% zero weeks, 1 Dec 2026) and
  replaced with azelaic acid.
- Benchmark file (skin care, 1 Dec 2026) was extracted from a two-term
  comparison download because the single-term export repeatedly included
  'skincare'. 'skin care' holds the file's peak (100), so the column is
  on its own scale. The original is kept in data/raw/benchmark/. Replace
  it with a true single-term download at the next refresh.

**Access:** Two sources, chosen with `trends_source` in
`config/sources.yaml`:

- **`serpapi` (automated):** the `fetch_trends` stage of
  `scripts/run_pipeline.py` fetches the same data through SerpApi (see
  below) and writes it to `data/raw/` in exactly the manual-export format.
- **`manual`:** the CSV is downloaded by hand from the website and saved to
  `data/raw/` (or uploaded on the dashboard's Upload page).

Both are imported the same way. A file counts as automated **only** if a
successful SerpApi fetch wrote it: each such file gets a row in the
`trends_fetches` table (file name + sha256). Every other file is labelled a
manual download. The dashboard's Data health page shows the source of
every imported file. The files dated 1 Dec 2026 are manual downloads.

### Google Trends via SerpApi

**Source:** SerpApi (serpapi.com), engine `google_trends`, `data_type`
`TIMESERIES`, `geo` IN, `date` "today 5-y", `tz` -330 (India). Settings
are in `config/sources.yaml`.

**What we collect:** the same files as the manual download: one per
watchlist keyword, one for the benchmark (`skin care`) and one combined
comparison of all 5 keywords, named with the fetch date.

**Caveats:**
- SerpApi is a **third-party paid service** that retrieves Google Trends
  results. It is not an official Google API.
- Quota: the free plan allows 250 searches a month. A full fetch uses 7
  searches; a file that already exists is skipped with no search, and a
  repeat of the same search within 1 hour is served from cache for free.
- The same Trends caveats apply (relative 0–100, rescaled per request,
  `<1` kept as text, partial last week dropped on import).
- SerpApi's docs do not say how values below 1 or the week timestamps are
  returned. The code keeps `value: "<1"` as text and reads the week start
  from the date range text (it must be a Sunday, or the fetch fails).

**Security:** the key (`SERPAPI_API_KEY` in `.env`) is sent as a query
parameter, so the request URL and parameters are never printed or logged.
Errors show only the HTTP status and SerpApi's error message.

**Check against the manual download (niacinamide, 4 Dec 2026).** Before
switching to SerpApi, its single-keyword niacinamide series was compared
with the manual CSV of 1 Dec 2026 over the same 261 complete weeks
(28 Nov 2021 – 22 Nov 2026):

- Raw values: correlation 0.99, mean absolute difference 2.1 points,
  maximum 16 points. The two series peak in different weeks (SerpApi
  22 Nov 2026, manual 16 Nov 2025), and Google rescales every request to
  its own peak, so individual weekly values shift.
- Trend metrics (`app/metrics.py`, same windows A/B/C, same benchmark
  snapshot `skin care` 1 Dec 2026, YoY +11.3%):

  | Metric | SerpApi | Manual | Difference |
  |---|---|---|---|
  | YoY | +11.4% | +13.4% | −2.0 pts |
  | Momentum | +6.1% | +8.4% | −2.3 pts |
  | Excess vs benchmark | +0.1 pts | +2.1 pts | −2.0 pts |
  | Label | stable | stable | same |

- Gate used: same label, YoY and momentum each within 10 points. Passed.
  The pipeline only uses these ratios, which cancel out the rescaling,
  so the raw-value differences do not change the result.

### Google Trends API (alpha)

Google opened an official Trends API as an invite-only alpha on
July 24, 2025. Unlike the website, the alpha API scales interest
consistently instead of rescaling 0–100 per request.

- Status: applied, pending. Date applied: **[FILL IN]**
- Until access is granted, Trends data comes from SerpApi or the manual
  CSV above.

---

## 2. YouTube Data API v3

**Source:** YouTube Data API v3 (Google Cloud), using an API key stored
in `.env` as `YOUTUBE_API_KEY`. The key is never committed or printed.

**What we collect:**
- Public metadata of videos found through skincare keyword searches
  (e.g. video ID, title, channel, publish date).
- Public top-level comments on those videos (comment ID, text, publish
  date, like count).
- These comments are used to identify recurring consumer feedback themes.

**Quota (the API is free; the limit is a daily quota, not money):**

| Item | Value (from own Cloud Console / Google quota calculator) |
|---|---|
| Daily quota | [FILL IN] units/day |
| `commentThreads.list` | [FILL IN] unit(s) per call |
| `search.list` | [FILL IN] units per call |

**Limitations:**
- Only **public** comments are available. Comments may be disabled on
  some videos.
- Comments reflect people who chose to comment on YouTube. They are not a
  representative sample of Indian skincare consumers.
- Comments may be in English, Hindi, or Hinglish, and may contain spam,
  brand promotion, or off-topic text.
- `search.list` ([FILL IN] units per call) is far more expensive than
  `commentThreads.list` ([FILL IN] unit(s) per call), so searches must be
  kept to a minimum.

**Terms:** Uses the official API under the YouTube API Services Terms;
commenter names are not stored. Channel names and video titles are not
kept in config either: `config/youtube_sources.yaml` holds only video ids,
audience and signal numbers.

**Retention (30-day policy, 23-day setting).** The YouTube API Services
Developer Policies require stored API data to be refreshed or deleted
within 30 days. `retention_days: 23` is set in `config/youtube.yaml`, and
`retention` is the first stage of `scripts/run_pipeline.py`
(`app/retention.py`).

Why 23 and not 30: retention only runs when the pipeline runs, which is
once a week. Something that passes the cutoff just after a run waits for
the next run, up to 7 days later. So the longest anything is kept is
`retention_days` + 7 days, and 23 + 7 = 30 stays within the policy. With
30, it could be kept for up to 37 days. This only holds if the weekly runs
actually happen: a skipped or late run (PC off on Monday) keeps data
longer, until the next run.

- **Refresh:** comment text and counts live in `comment_store`. Every
  re-fetch updates the comment (scrubbed text, like and reply counts,
  `last_seen_at`).
- **Delete:** a comment not refreshed for 23 days is deleted, with its
  theme, skin-type and brand tags. That happens when it was deleted on
  YouTube, or no longer appears in the pages fetched.
- **Kept without text:** before deleting, each run saves that week's theme
  counts and shares and brand counts per keyword to `comment_aggregates`,
  so the history survives without any comment text.
- **Briefs:** briefs older than 23 days keep their claims and evidence IDs,
  but `raw_response` and any quoted comment text are set to NULL. The
  database allows no other change to a brief.
- **Files:** retention deletes these when they are more than 23 days old
  (by file modified time):
  - `data/briefs/*.md` and `data/audit/*.csv` (comment excerpts)
  - `data/logs/*.log`
  - `data/youtube/candidates_*.csv` (video titles and channel names)
  - `data/radar_backup_*.db` (database backups)
- **Logs:** pipeline logs contain counts only, never comment text.
- **Record:** every run is recorded in `retention_log`.
- **Schedule:** the Windows task "TrendRadarWeekly"
  (`scripts/schedule_windows.ps1`) runs the pipeline every Monday at
  09:00 IST. So comments still in the fetched pages are refreshed weekly.
  A comment that stops being refreshed is deleted at the first weekly run
  after its 23 days, so at most 30 days after it was last refreshed. If
  the pipeline is not run, nothing is refreshed or deleted. The Data health page shows the oldest comment's age and the
  last retention run.

**Access:** Automated, through Python scripts calling the API.
Connection check: `scripts/check_youtube_api.py`.

---

## 3. User-uploaded reviews

**Source:** Review or feedback files provided by the user (for example, a
brand's own customer reviews exported as CSV).

**What we collect:**
- Review text, and optionally rating, date, and product name.
- The exact required columns and file format will be defined when this
  feature is built.

**Limitations:**
- Quality and coverage depend entirely on what the user uploads.
- The user is responsible for having the right to use the data. Data
  scraped from marketplaces is **not** accepted.
- Reviews may contain personal information (names, phone numbers,
  emails). These are removed or masked before analysis.
- One brand's reviews do not represent the whole market.

**Access:** Manual. The user uploads a file. No automated collection.

---

## General rules for all sources

- Raw files are stored in `data/raw/` and are not committed to Git
  (`data/` is in `.gitignore`).
- Every metric is calculated by code from these sources. The LLM never
  produces numbers (see Design rules in `docs/problemStatement.md`).
- Each piece of evidence keeps its source and an ID so that report claims
  can be traced back to it.
