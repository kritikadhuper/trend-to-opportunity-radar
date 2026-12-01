# Trend Metrics and Labels

This document explains how Trend-to-Opportunity Radar turns weekly Google
Trends data into metrics, labels and flags. Python calculates every number
(`app/metrics.py`); the thresholds live in `config/pipeline.yaml`. The
values in brackets below are the current settings in that file.

## Ground rules

- **One snapshot per keyword.** Each keyword's metrics come from its latest
  single-keyword download only. Values from different downloads are never
  compared, because Google rescales every download to its own 0–100 peak.
- **Compare keywords through percentages, not values.** Momentum, YoY and
  excess growth are ratios inside one snapshot, so the scaling cancels out.
- **Complete weeks only.** The partial current week is dropped on import.
- **Saved results are append-only.** Each computation is stored in
  `trend_metrics` with the snapshots and the SHA-256 of `pipeline.yaml`
  it used. The same inputs and config are never saved twice.

## Time windows

| Window | What it covers |
|---|---|
| **A** | The last `recent_window_weeks` [12] complete weeks. |
| **B** | The 12 weeks immediately before A. |
| **C** | A shifted back `yoy_shift_weeks` [52] weeks, i.e. the same weeks one year earlier. 52 weeks (364 days) keeps every date a Sunday. |

Example (1 Dec 2026 download): A = 6 Sep–22 Nov 2026, B = 14 Jun–30 Aug
2026, C = 7 Sep–23 Nov 2025.

## Metrics

| Metric | Formula | Meaning |
|---|---|---|
| `mean_A`, `mean_B`, `mean_C` | Average weekly value in each window | Level of interest in that period (only comparable within one keyword). |
| `momentum_pct` | (mean_A ÷ mean_B − 1) × 100 | Short-term change vs the previous 12 weeks. Includes seasonal swings. |
| `yoy_pct` | (mean_A ÷ mean_C − 1) × 100 | Change vs the same weeks last year. Removes most seasonality. |
| `benchmark_yoy_pct` | `yoy_pct` of the benchmark keyword (`skin care`) | How fast the whole category grew. |
| `excess_growth_pts` | yoy_pct − benchmark_yoy_pct | Percentage points the keyword grew faster (+) or slower (−) than the category. |
| `zero_share` | Weeks with value 0 ÷ all weeks | How sparse the data is. `<1` weeks (stored as 0.5) are not zeros. |
| `weeks_available` | Number of complete weeks in the snapshot | Length of history. |
| `seasonality_strength` | Average correlation between consecutive 52-week years (counted back from the latest week, complete years only) | Near 1 = every year has the same shape. Empty if it cannot be calculated (under 2 years, or a year with no variation). |
| `relative_size_vs_anchor` | Keyword mean ÷ anchor mean (`sunscreen`), over the last 12 complete weeks of the latest **combined** download | Rough size compared with the anchor. 1.0 = same size as sunscreen. |

## Labels

The rules are checked in this order; the **first match wins**. Every label
comes with a reason that names the rule and the numbers that triggered it.

1. **insufficient_data** — any of:
   - fewer than `min_history_weeks` [104] weeks, or
   - `zero_share` above `max_zero_share` [0.30], or
   - `mean_B` or `mean_C` missing or below `min_baseline_mean` [5]
     (too small to divide by reliably).
2. **seasonal** — all of:
   - `seasonality_strength` ≥ `seasonality_strength_min` [0.6], and
   - |momentum_pct| ≥ `seasonal_momentum_pct` [20], and
   - |yoy_pct| ≤ `seasonal_yoy_band_pct` [20].

   A big short-term swing, flat against last year, in a pattern that
   repeats every year.
3. **rising** — `yoy_pct` ≥ `rising_yoy_pct` [20] **and**
   `excess_growth_pts` ≥ `rising_excess_pts` [10]. Growing, and faster
   than the category.
4. **declining** — `yoy_pct` ≤ `declining_yoy_pct` [−10].
5. **stable** — none of the above.

## Flags

Flags are added on top of the label. They never change it. A keyword can
have several, stored comma-separated in `flags`.

| Flag | Rule | Meaning |
|---|---|---|
| `losing_share` | `excess_growth_pts` ≤ `losing_share_pts` [−10] (not checked for insufficient_data) | Growing at least 10 points slower than the category. |
| `small_term` | `relative_size_vs_anchor` < `small_term_ratio` [0.10] | Less than a tenth the size of sunscreen; percentages can swing on small numbers. |

## Known limitations

- **Seasonality strength is inflated by trend.** Correlation measures
  shape, so two years that both rise steadily correlate highly even with
  no yearly pattern. A growing keyword can look "seasonal-shaped".
  Removing the trend before correlating would fix this.
- **Relative size is coarse.** The combined download puts all keywords on
  sunscreen's scale, so small keywords sit at whole numbers like 1–7, and
  `<1` becomes 0.5. A one-point change can move the ratio a lot.
- **The benchmark was extracted from a comparison download.** The 1 Dec
  2026 `skin care` file was taken from a two-term download (see
  `docs/data-sources.md`). It is on its own scale because `skin care`
  holds the peak, but it should be replaced with a true single-term
  download at the next refresh.
- Search interest shows attention, not purchase intent or sales.
