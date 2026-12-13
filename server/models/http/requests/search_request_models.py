from pydantic import BaseModel, Field

from server.utils.enums.search_click_source import SearchClickSource
from server.utils.enums.search_entity_type import SearchEntityType


class SearchLogRequest(BaseModel):
    """A search the user settled on. Only the query and the type filter are
    sent: the server recomputes the number of results itself."""

    q: str = Field(min_length=2, max_length=100)
    types: list[SearchEntityType] | None = None


class SearchClickRequest(BaseModel):
    """A result opened from a search. The server checks that the document is
    among the results of `q` (or one edge away from them, for `related`) and
    computes its position itself."""

    q: str = Field(min_length=2, max_length=100)
    types: list[SearchEntityType] | None = None
    # search_document.doc_key, "<entity_type>:<entity_id>".
    doc_key: str = Field(min_length=3, max_length=100, pattern=r"^[a-z_]+:[^\s]+$")
    source: SearchClickSource = SearchClickSource.RESULT
