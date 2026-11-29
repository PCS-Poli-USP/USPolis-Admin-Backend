from enum import Enum


class SearchClickSource(str, Enum):
    """Where a search result was opened from (POST /search/click)."""

    RESULT = "result"  # a result of the list (has a position)
    RELATED = "related"  # a document of the highlight panel (no position)
