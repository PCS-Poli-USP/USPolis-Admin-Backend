from datetime import date

from sqlalchemy import Column, String, UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlmodel import Field

from server.models.database.base_db_model import BaseModel


class SearchClickDaily(BaseModel, table=True):
    """Documents opened from each search on one day: which result people
    choose for a query (see docs/SEARCH.md, "Learning from the history").

    One row per (day, query, types, doc_key). New clicks are deduplicated and
    capped per client IP (search_log_service), which bounds the table.
    Queries that look like personal data are never stored here (their clicks
    still count in SearchDocumentDaily). Holds no personal data."""

    __table_args__ = (
        UniqueConstraint(
            "day",
            "query",
            "types",
            "doc_key",
            name="uq_searchclickdaily_day_query_types_doc_key",
        ),
    )

    # Brazil date.
    day: date = Field(nullable=False)
    # Same normalization as SearchQueryLog.query.
    query: str = Field(max_length=100, nullable=False)
    # Same normalization as SearchQueryLog.types; empty means all types.
    types: list[str] = Field(
        sa_column=Column(
            postgresql.ARRAY(String()), nullable=False, server_default="{}"
        )
    )
    doc_key: str = Field(max_length=100, nullable=False)
    clicks: int = Field(nullable=False)
