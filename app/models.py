"""Data models for the Trend-to-Opportunity Radar.

A model describes what one clean row of data must look like.
Pydantic checks every row when it is created and raises a
ValidationError if any rule is broken, so bad data is caught early.
"""

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

# Matches a region suffix at the end of a Google Trends column name,
# e.g. ": (India)" in "Niacinamide: (India)".
REGION_SUFFIX = re.compile(r":\s*\(.*\)\s*$")


class TrendObservation(BaseModel):
    """One week of Google Trends interest for one keyword."""

    watchlist_id: str
    keyword: str
    geo: str = Field(pattern=r"^[A-Z]{2}$")  # e.g. "IN"
    week_start: date
    value: float = Field(ge=0, le=100)  # Google Trends scale is 0-100
    is_below_one: bool  # True if the CSV said "<1"
    file_type: Literal["single", "combined"]
    snapshot_id: str
    download_date: date

    @field_validator("keyword")
    @classmethod
    def clean_keyword(cls, keyword: str) -> str:
        """Turn "Niacinamide: (India)" into "niacinamide"."""
        cleaned = REGION_SUFFIX.sub("", keyword).strip().lower()
        if not cleaned:
            raise ValueError("keyword must not be empty")
        return cleaned

    @field_validator("week_start")
    @classmethod
    def check_sunday(cls, week_start: date) -> date:
        """Google Trends weeks in our files start on a Sunday."""
        # weekday(): Monday is 0 ... Sunday is 6
        if week_start.weekday() != 6:
            raise ValueError("week_start must be a Sunday")
        return week_start

    @model_validator(mode="after")
    def check_below_one(self) -> "TrendObservation":
        """A "<1" value is stored as 0.5, so the two must agree."""
        if self.is_below_one and self.value != 0.5:
            raise ValueError("is_below_one=True requires value == 0.5")
        # Reverse: Google Trends only reports whole numbers, so 0.5
        # can only come from "<1".
        if self.value == 0.5 and not self.is_below_one:
            raise ValueError("value == 0.5 requires is_below_one=True")
        return self
