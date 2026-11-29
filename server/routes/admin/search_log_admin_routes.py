from datetime import timedelta

from fastapi import APIRouter, Query

from server.config import CONFIG
from server.deps.session_dep import SessionDep
from server.models.http.responses.search_response_models import (
    SearchDocumentStatResponse,
    SearchDocumentSummaryResponse,
    SearchLogSummaryResponse,
    SearchPositionStatResponse,
    SearchQueryStatResponse,
)
from server.repositories.search_query_log_repository import SearchQueryLogRepository
from server.repositories.search_stats_repository import (
    DocumentSort,
    SearchStatsRepository,
)
from server.utils.brazil_datetime import BrazilDatetime

router = APIRouter(prefix="/search-logs", tags=["Search Logs"])

# The click history is kept forever by default; cap the window anyway.
MAX_DOCUMENT_DAYS = 3650
# "Trending" needs a few recent clicks, or one click on a quiet document
# would top the list.
MIN_TRENDING_RECENT_CLICKS = 3


@router.get("/summary")
def get_search_log_summary(
    session: SessionDep,
    days: int = Query(default=30, ge=1, le=CONFIG.search_log_retention_days),
    only_empty: bool = Query(default=False),
    only_unclicked: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=500),
) -> SearchLogSummaryResponse:
    """What people searched in the last `days` days, grouped by normalized
    query. `only_empty=true` lists the queries that returned nothing at least
    once, most frequent first: the gaps of the search (missing synonyms,
    typos the index does not tolerate, data that is not public yet).
    `only_unclicked=true` lists the queries that found something but whose
    results nobody opened: a ranking (or titles) people do not trust."""
    # Today plus the days - 1 before it.
    since = BrazilDatetime.now_utc().date() - timedelta(days=days - 1)
    totals = SearchQueryLogRepository.get_totals(since=since, session=session)
    stats = SearchQueryLogRepository.get_stats(
        since=since,
        only_empty=only_empty,
        only_unclicked=only_unclicked,
        limit=limit,
        session=session,
    )
    return SearchLogSummaryResponse(
        since_days=days,
        total_searches=totals.searches,
        distinct_queries=totals.distinct_queries,
        empty_searches=totals.empty_searches,
        clicked_queries=totals.clicked_queries,
        queries=[SearchQueryStatResponse.from_stat(s) for s in stats],
    )


@router.get("/documents")
def get_search_document_summary(
    session: SessionDep,
    days: int = Query(default=30, ge=1, le=MAX_DOCUMENT_DAYS),
    sort: DocumentSort = Query(default=DocumentSort.CLICKS),
    limit: int = Query(default=50, ge=1, le=500),
) -> SearchDocumentSummaryResponse:
    """The documents people opened from the search in the last `days` days
    (see docs/SEARCH.md, "Learning from the history"). `sort=clicks`: most
    opened first. `sort=trending`: rising the most (recent clicks over the
    long-term rate, from the last popularity recompute), with at least a few
    recent clicks. Also the measured click-through per result position and
    the average position of the opened results."""
    since = BrazilDatetime.now_utc().date() - timedelta(days=days - 1)
    totals = SearchStatsRepository.get_document_totals(since=since, session=session)
    positions = SearchStatsRepository.get_positions(since=since, session=session)
    documents = SearchStatsRepository.get_documents(
        since=since,
        sort=sort,
        limit=limit,
        min_recent_clicks=MIN_TRENDING_RECENT_CLICKS,
        session=session,
    )
    return SearchDocumentSummaryResponse(
        since_days=days,
        impressions=totals.impressions,
        clicks=totals.clicks,
        distinct_documents=totals.distinct_documents,
        mean_click_position=round(totals.mean_click_position, 2)
        if totals.mean_click_position is not None
        else None,
        positions=[SearchPositionStatResponse.from_stat(p) for p in positions],
        documents=[SearchDocumentStatResponse.from_stat(d) for d in documents],
    )
