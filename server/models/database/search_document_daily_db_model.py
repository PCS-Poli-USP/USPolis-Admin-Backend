from datetime import date

from sqlalchemy import Column, Float, UniqueConstraint
from sqlmodel import Field

from server.models.database.base_db_model import BaseModel


class SearchDocumentDaily(BaseModel, table=True):
    """How often a search document was shown and opened on one day (see
    docs/SEARCH.md, "Learning from the history").

    One row per (day, doc_key), so the table grows with the documents that
    show up each day (at most the size of the index), never with traffic.
    Kept forever by default (SEARCH_STATS_RETENTION_DAYS): popularity decays
    when it is read, so the full history lets the half-life be tuned later.
    Holds no personal data."""

    __table_args__ = (
        UniqueConstraint("day", "doc_key", name="uq_searchdocumentdaily_day_doc_key"),
    )

    # Brazil date.
    day: date = Field(nullable=False)
    # search_document.doc_key ("<entity_type>:<entity_id>"). Not a foreign
    # key: the index is a materialized view rebuilt every few minutes.
    doc_key: str = Field(max_length=100, nullable=False)
    # Times it was in the top 10 of a search someone settled on.
    impressions: int = Field(nullable=False)
    # Times it was opened from a search.
    clicks: int = Field(nullable=False)
    # Clicks a document shown at those positions would get on average
    # (sum of the position click-through prior): the COEC denominator.
    expected_clicks: float = Field(sa_column=Column(Float(), nullable=False))
