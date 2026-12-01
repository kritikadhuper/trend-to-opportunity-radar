# Data Sources

This document lists every data source used by Trend-to-Opportunity Radar,
what we collect from it, its known limitations, and how it is accessed.
It also lists sources we considered and rejected, and why.

Spots marked **[FILL IN]** must be completed from the project owner's own
accounts (Google Cloud Console, application dates) before committing.

## Summary

| Source | Type of signal | Access | Status |
|---|---|---|---|
| Google Trends CSV | Relative search interest over time | Manual download | In use |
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

**Access:** The Google Trends download is **manual, not automated.** The
CSV is downloaded by hand from the website and saved to `data/raw/`.

### Google Trends API (alpha)

Google opened an official Trends API as an invite-only alpha on
July 24, 2025. Unlike the website, the alpha API scales interest
consistently instead of rescaling 0–100 per request.

- Status: applied, pending. Date applied: **[FILL IN]**
- Until access is granted, the manual CSV above is the only Trends source.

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
commenter names are not stored.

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
