from datetime import datetime

from sqlalchemy import Column, Float
from sqlmodel import Field

from server.models.database.base_db_model import BaseModel


class SearchDocumentPopularity(BaseModel, table=True):
    """Popularity of each document that was ever opened from a search,
    recomputed from the full SearchDocumentDaily history with exponential
    decay (see docs/SEARCH.md, "Learning from the history"). Derived data:
    rebuilt on every recompute, never edited by hand."""

    doc_key: str = Field(max_length=100, nullable=False, unique=True)
    # 0..1 per entity type: decayed click volume times the position-corrected
    # click-through (COEC). Added to the search score with
    # SEARCH_POPULARITY_WEIGHT.
    popularity: float = Field(sa_column=Column(Float(), nullable=False))
    # Clicks of the last 7 days over the clicks expected from the long-term
    # rate (> 1: rising).
    trend: float = Field(sa_column=Column(Float(), nullable=False))
    # Clicks of the last 7 days.
    clicks_recent: int = Field(nullable=False)
    updated_at: datetime = Field(nullable=False)
