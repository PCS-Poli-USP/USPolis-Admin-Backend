from datetime import datetime
from typing import Any

from pydantic import BaseModel

from server.repositories.search_query_log_repository import SearchQueryStat
from server.repositories.search_repository import SearchHit
from server.repositories.search_stats_repository import (
    SearchDocumentStat,
    SearchPositionStat,
)
from server.utils.enums.search_entity_type import SearchEntityType


class SearchItemResponse(BaseModel):
    doc_key: str
    type: SearchEntityType
    entity_id: str
    title: str
    subtitle: str | None
    score: float
    payload: dict[str, Any]
    # Matches only some of the query terms.
    partial: bool = False

    @classmethod
    def from_hit(cls, hit: SearchHit) -> "SearchItemResponse":
        return cls(
            doc_key=hit.doc_key,
            type=hit.entity_type,
            entity_id=hit.entity_id,
            title=hit.title,
            subtitle=hit.subtitle,
            score=round(hit.score, 4),
            payload=hit.payload,
            partial=hit.partial,
        )


class SearchGroupResponse(BaseModel):
    type: SearchEntityType
    total: int
    items: list[SearchItemResponse]

    @classmethod
    def from_hits(cls, hits: list[SearchHit]) -> list["SearchGroupResponse"]:
        """Group hits by type, keeping the order in which each type first
        appears (hits come sorted by score, so the best group comes first)."""
        groups: dict[SearchEntityType, SearchGroupResponse] = {}
        for hit in hits:
            group = groups.get(hit.entity_type)
            if group is None:
                group = cls(type=hit.entity_type, total=hit.total, items=[])
                groups[hit.entity_type] = group
            group.items.append(SearchItemResponse.from_hit(hit))
        return list(groups.values())


class SearchTopResponse(SearchItemResponse):
    related: list[SearchGroupResponse]

    @classmethod
    def from_hit_and_related(
        cls, hit: SearchHit, related: list[SearchHit]
    ) -> "SearchTopResponse":
        item = SearchItemResponse.from_hit(hit)
        return cls(**item.model_dump(), related=SearchGroupResponse.from_hits(related))


class SearchResponse(BaseModel):
    query: str
    top: SearchTopResponse | None
    groups: list[SearchGroupResponse]
    # No document matched every term: the results match only part of the
    # query (the most terms any document matched).
    partial: bool = False
    # Types named in the query ("professor levy" -> professor), boosted in
    # the ranking but not used as a filter.
    intent_types: list[SearchEntityType] = []


class SearchQueryStatResponse(BaseModel):
    query: str
    searches: int
    # Searches of this query that returned nothing.
    empty_searches: int
    last_result_count: int
    last_searched_at: datetime
    # Results opened from this query.
    clicks: int

    @classmethod
    def from_stat(cls, stat: SearchQueryStat) -> "SearchQueryStatResponse":
        return cls(
            query=stat.query,
            searches=stat.searches,
            empty_searches=stat.empty_searches,
            last_result_count=stat.last_result_count,
            last_searched_at=stat.last_searched_at,
            clicks=stat.clicks,
        )


class SearchLogSummaryResponse(BaseModel):
    since_days: int
    total_searches: int
    distinct_queries: int
    empty_searches: int
    # Distinct queries with at least one result opened.
    clicked_queries: int
    queries: list[SearchQueryStatResponse]


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


class SearchDocumentStatResponse(BaseModel):
    doc_key: str
    # None when the document is no longer in the index.
    type: SearchEntityType | None
    title: str | None
    impressions: int
    clicks: int
    # clicks / impressions (None without impressions: opened only from the
    # highlight panel).
    ctr: float | None
    # Recent clicks over the long-term rate (> 1: rising).
    trend: float | None

    @classmethod
    def from_stat(cls, stat: SearchDocumentStat) -> "SearchDocumentStatResponse":
        types = {t.value for t in SearchEntityType}
        return cls(
            doc_key=stat.doc_key,
            type=SearchEntityType(stat.entity_type)
            if stat.entity_type in types
            else None,
            title=stat.title,
            impressions=stat.impressions,
            clicks=stat.clicks,
            ctr=_ratio(stat.clicks, stat.impressions),
            trend=round(stat.trend, 3) if stat.trend is not None else None,
        )


class SearchPositionStatResponse(BaseModel):
    position: int
    impressions: int
    clicks: int
    ctr: float | None

    @classmethod
    def from_stat(cls, stat: SearchPositionStat) -> "SearchPositionStatResponse":
        return cls(
            position=stat.position,
            impressions=stat.impressions,
            clicks=stat.clicks,
            ctr=_ratio(stat.clicks, stat.impressions),
        )


class SearchDocumentSummaryResponse(BaseModel):
    since_days: int
    impressions: int
    clicks: int
    # Documents opened at least once.
    distinct_documents: int
    # Average 1-based position of the opened results (None without clicks):
    # lower is better.
    mean_click_position: float | None
    # Measured click-through per position (1 to 10).
    positions: list[SearchPositionStatResponse]
    documents: list[SearchDocumentStatResponse]
