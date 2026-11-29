from datetime import date

from sqlalchemy import UniqueConstraint
from sqlmodel import Field

from server.models.database.base_db_model import BaseModel


class SearchPositionDaily(BaseModel, table=True):
    """Impressions and clicks per result position (1 to 10) on one day: the
    measured click-through curve, to check (and later replace) the prior that
    corrects the position bias. At most 10 rows a day."""

    __table_args__ = (
        UniqueConstraint("day", "position", name="uq_searchpositiondaily_day_position"),
    )

    # Brazil date.
    day: date = Field(nullable=False)
    # 1-based rank by score in the search results.
    position: int = Field(nullable=False)
    impressions: int = Field(nullable=False)
    clicks: int = Field(nullable=False)
