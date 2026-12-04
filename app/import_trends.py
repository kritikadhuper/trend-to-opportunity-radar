"""Import one Google Trends CSV: a manual export from trends.google.com, or a
file written by app/serpapi_trends.py in exactly the same format. Both are
imported the same way; trends_fetches records which files came from SerpApi.

Turns a wide CSV (one column per keyword) into a list of validated
TrendObservation rows (one row per week per keyword). Bad cells are
collected in `rejected` instead of stopping the whole import.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
from pydantic import ValidationError

from app.models import REGION_SUFFIX, TrendObservation

FILE_NAME_PATTERN = "trends_<watchlist_id>_<combined|keyword>_<YYYY-MM-DD>.csv"


@dataclass
class ImportResult:
    observations: list = field(default_factory=list)  # TrendObservation rows
    rejected: list = field(default_factory=list)  # dicts: row, column, raw_value, reason
    dropped_partial_week: date | None = None
    snapshot_id: str = ""


def parse_file_name(path):
    """Read watchlist id, keyword (or "combined") and download date from the name.

    Example: trends_skincare-india_skin-barrier_2026-12-01.csv
    -> ("skincare-india", "skin barrier", date(2026, 12, 1), "skincare-india_skin-barrier_2026-12-01")
    """
    name = Path(path).name
    error = ValueError(f"Bad file name '{name}': expected {FILE_NAME_PATTERN}")

    if not name.endswith(".csv"):
        raise error
    parts = name[: -len(".csv")].split("_")
    if len(parts) != 4 or parts[0] != "trends":
        raise error

    _, watchlist_id, keyword_part, date_part = parts
    try:
        download_date = date.fromisoformat(date_part)
    except ValueError:
        raise error

    keyword = keyword_part.replace("-", " ")  # hyphens in file names mean spaces
    snapshot_id = "_".join(parts[1:])  # file name without "trends_" and ".csv"
    return watchlist_id, keyword, download_date, snapshot_id


def clean_column_keyword(column):
    """Same cleaning as TrendObservation: "Niacinamide: (India)" -> "niacinamide"."""
    return REGION_SUFFIX.sub("", column).strip().lower()


def import_trends_file(path, watchlist):
    """Import one Google Trends CSV. `watchlist` is one entry from config/watchlists.yaml."""
    watchlist_id, file_keyword, download_date, snapshot_id = parse_file_name(path)
    if watchlist_id != watchlist["id"]:
        raise ValueError(
            f"File is for watchlist '{watchlist_id}', but watchlist '{watchlist['id']}' was given"
        )
    file_type = "combined" if file_keyword == "combined" else "single"

    # 1. Skip the preamble ("Category: All categories", blank line) up to the "Week" header.
    with open(path, encoding="utf-8-sig") as f:
        lines = f.read().splitlines()
    header_index = next((i for i, line in enumerate(lines) if line.startswith("Week")), None)
    if header_index is None:
        raise ValueError(f"No line starting with 'Week' in {Path(path).name}")

    # dtype=str and keep_default_na=False keep every cell as the raw text from the file.
    df = pd.read_csv(path, skiprows=header_index, dtype=str, keep_default_na=False,
                     encoding="utf-8-sig")

    # 2. Check that every keyword column belongs here.
    allowed = [k.lower() for k in watchlist["keywords"]]
    if watchlist.get("benchmark_keyword"):
        allowed.append(watchlist["benchmark_keyword"].lower())
    keyword_of_column = {}
    for column in df.columns[1:]:  # first column is "Week"
        keyword = clean_column_keyword(column)
        if keyword not in allowed:
            raise ValueError(f"Keyword '{keyword}' is not in watchlist '{watchlist['id']}'")
        if file_type == "single" and keyword != file_keyword:
            raise ValueError(
                f"Column keyword '{keyword}' does not match file name keyword '{file_keyword}'"
            )
        keyword_of_column[column] = keyword

    # Line number in the CSV file for each data row (header is line header_index + 1).
    df["line"] = df.index + header_index + 2

    # 3. Drop the last week only if it was still in progress on the download date.
    result = ImportResult(snapshot_id=snapshot_id)
    if len(df) > 0:
        last_week = date.fromisoformat(df["Week"].iloc[-1])
        if last_week + timedelta(days=6) >= download_date:
            df = df.iloc[:-1]
            result.dropped_partial_week = last_week

    # 4. Wide to long: one row per week per keyword.
    long_df = df.melt(id_vars=["Week", "line"], var_name="column", value_name="raw_value")

    # 5. Convert each cell and validate it.
    for row in long_df.itertuples(index=False):
        raw = row.raw_value.strip()

        def reject(reason):
            result.rejected.append(
                {"row": row.line, "column": row.column, "raw_value": row.raw_value, "reason": reason}
            )

        if raw == "<1":
            value, is_below_one = 0.5, True
        else:
            try:
                value, is_below_one = float(raw), False
            except ValueError:
                reject("not a number")
                continue

        try:
            observation = TrendObservation(
                watchlist_id=watchlist["id"],
                keyword=keyword_of_column[row.column],
                geo=watchlist["geography"],
                week_start=row.Week,
                value=value,
                is_below_one=is_below_one,
                file_type=file_type,
                snapshot_id=snapshot_id,
                download_date=download_date,
            )
        except ValidationError as e:
            reject("; ".join(err["msg"] for err in e.errors()))
            continue
        result.observations.append(observation)

    return result
