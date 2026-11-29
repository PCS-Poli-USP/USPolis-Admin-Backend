"""Recording of the anonymous search query log, with its flood guards.

The log is fed by a public endpoint, so anyone can write to it. Three things
keep that from flooding the database:

1. Aggregation: one row per (Brazil day, normalized query, type filter).
   Repeating a query only bumps counters on its row, so requests alone never
   grow the table; only *distinct* queries do.
2. Per-IP quota: one client IP may add at most
   SEARCH_LOG_MAX_NEW_QUERIES_PER_IP_PER_DAY new rows per day. Counted in
   Redis like the rate limiter (IPv6 grouped by /64), with a key that expires
   after two days; the IP never reaches the database.
3. Daily cap: at most SEARCH_LOG_MAX_NEW_QUERIES_PER_DAY new rows per day for
   everyone. Checked in Postgres, so it holds even without Redis. With the
   retention, this bounds the table at cap x SEARCH_LOG_RETENTION_DAYS rows.

A dropped search is never an error for the client: the search itself already
happened, only its record is lost. On top of this, every request still goes
through the API-wide per-IP rate limit.

The same module records what people choose among the results (impressions
and clicks, see docs/SEARCH.md, "Learning from the history"), with guards of
its own: one impression per IP, query and day; one click per IP, document and
day; a per-IP cap of credited documents; and a click only counts for a
document the search really returned (or one edge away from it).
"""

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import date
from enum import Enum

from sqlmodel import Session

from server.config import CONFIG
from server.repositories.search_query_log_repository import (
    SearchQueryLogRepository,
    normalize_log_query,
    normalize_log_types,
)
from server.repositories.search_repository import SearchHit, SearchRepository
from server.repositories.search_stats_repository import SearchStatsRepository
from server.services.rate_limiter import client_identity
from server.services.redis_client import get_redis
from server.utils.brazil_datetime import BrazilDatetime
from server.utils.enums.search_click_source import SearchClickSource
from server.utils.enums.search_entity_type import SearchEntityType

logger = logging.getLogger(__name__)

# Keys live a bit longer than the day they count, so a request right after
# midnight never sees the previous day's counter expire mid-day.
IP_QUOTA_KEY_TTL_SECONDS = 2 * 86_400


# Results per type the search page lists: 5, or 20 under a single-type
# filter. Impressions and click positions follow the same shape.
PAGE_RESULTS_PER_TYPE = 5
FILTERED_RESULTS_PER_TYPE = 20


def page_results_per_type(types: list[SearchEntityType] | None) -> int:
    return (
        FILTERED_RESULTS_PER_TYPE
        if types and len(types) == 1
        else PAGE_RESULTS_PER_TYPE
    )


class ClickOutcome(str, Enum):
    RECORDED = "recorded"
    # Not among the results of the query (nor one edge away from them).
    SKIPPED_INVALID = "skipped_invalid"
    # Same client already credited this document today.
    SKIPPED_DUPLICATE = "skipped_duplicate"
    SKIPPED_IP_QUOTA = "skipped_ip_quota"


class SearchLogOutcome(str, Enum):
    RECORDED = "recorded"  # new row, or one more search on an existing row
    SKIPPED_PRIVATE = "skipped_private"  # looks like personal data
    SKIPPED_DAILY_CAP = "skipped_daily_cap"
    SKIPPED_IP_QUOTA = "skipped_ip_quota"


@dataclass
class _WarnedDays:
    """Last day each cap was logged as reached, per worker: during a flood
    the cap is hit on every request, and one warning per day is enough."""

    days: dict[SearchLogOutcome, date] = field(default_factory=dict)

    def first_today(self, outcome: SearchLogOutcome, day: date) -> bool:
        if self.days.get(outcome) == day:
            return False
        self.days[outcome] = day
        return True


_warned = _WarnedDays()


def _identity(host: str | None) -> str:
    return client_identity(host) if host else "unknown"


def ip_quota_key(host: str | None, day: date) -> str:
    return f"sl:ip:{_identity(host)}:{day.isoformat()}"


def click_quota_key(host: str | None, day: date) -> str:
    return f"sc:ip:{_identity(host)}:{day.isoformat()}"


def impression_key(host: str | None, day: date, query: str, types: list[str]) -> str:
    # Hashed: the key holds no query text, and its length stays bounded.
    digest = hashlib.sha1(f"{query}|{','.join(types)}".encode()).hexdigest()
    return f"si:{_identity(host)}:{day.isoformat()}:{digest}"


def click_key(host: str | None, day: date, doc_key: str) -> str:
    return f"sc:doc:{_identity(host)}:{day.isoformat()}:{doc_key}"


async def _spend_slot(key: str, limit: int, what: str) -> bool:
    """Count one use of `key` (expires after two days); True while within
    `limit`. Fails open without Redis (not configured or unreachable), like
    the rate limiter."""
    redis = get_redis()
    if redis is None:
        return True
    try:
        async with redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, IP_QUOTA_KEY_TTL_SECONDS)
            count, _ = await pipe.execute()
    except Exception:
        # Not only RedisError/OSError: a client bound to another event loop
        # raises RuntimeError. Recording must never fail the request.
        logger.warning("%s: Redis unavailable, not enforced", what, exc_info=True)
        return True
    return int(count) <= limit


async def _first_time_today(key: str, what: str) -> bool:
    """True the first time `key` is seen (it expires after two days). Fails
    open without Redis."""
    redis = get_redis()
    if redis is None:
        return True
    try:
        created = await redis.set(key, 1, nx=True, ex=IP_QUOTA_KEY_TTL_SECONDS)
    except Exception:
        logger.warning("%s: Redis unavailable, not enforced", what, exc_info=True)
        return True
    return bool(created)


async def take_new_query_slot(host: str | None, day: date) -> bool:
    """Spend one of the client's new-query slots of `day`. True while the
    client is within SEARCH_LOG_MAX_NEW_QUERIES_PER_IP_PER_DAY. Without
    Redis, the daily cap, checked in Postgres, still bounds the table."""
    return await _spend_slot(
        ip_quota_key(host, day),
        CONFIG.search_log_max_new_queries_per_ip_per_day,
        "Search log IP quota",
    )


async def record_search(
    *,
    query: str,
    types: list[SearchEntityType] | None,
    host: str | None,
    session: Session,
) -> SearchLogOutcome:
    """Record one search the user settled on. The result count is computed
    here (never trusted from the client), and only when something will be
    written, so dropped searches cost no extra search."""
    normalized = normalize_log_query(query)
    if normalized is None:
        return SearchLogOutcome.SKIPPED_PRIVATE
    stored_types = normalize_log_types(types)
    now = BrazilDatetime.now_utc()  # Brazil wall clock, naive
    day = now.date()

    if not SearchQueryLogRepository.exists(
        day=day, query=normalized, types=stored_types, session=session
    ):
        # Only new rows grow the table, so only they spend quota.
        if (
            SearchQueryLogRepository.count_rows_of_day(day=day, session=session)
            >= CONFIG.search_log_max_new_queries_per_day
        ):
            if _warned.first_today(SearchLogOutcome.SKIPPED_DAILY_CAP, day):
                logger.warning(
                    "Search log: daily cap of %d new queries reached for %s",
                    CONFIG.search_log_max_new_queries_per_day,
                    day,
                )
            return SearchLogOutcome.SKIPPED_DAILY_CAP
        if not await take_new_query_slot(host, day):
            if _warned.first_today(SearchLogOutcome.SKIPPED_IP_QUOTA, day):
                logger.warning(
                    "Search log: a client reached its quota of %d new queries "
                    "for %s (logged once per day and worker)",
                    CONFIG.search_log_max_new_queries_per_ip_per_day,
                    day,
                )
            return SearchLogOutcome.SKIPPED_IP_QUOTA

    # What the page shows: the impressions come from it.
    hits = SearchRepository.search(
        query=query,
        types=types or SearchEntityType.values(),
        limit_per_type=page_results_per_type(types),
        session=session,
    )
    SearchQueryLogRepository.create_or_increment(
        day=day,
        query=normalized,
        types=stored_types,
        # Every hit carries the total of its type.
        result_count=sum({hit.entity_type: hit.total for hit in hits}.values()),
        now=now,
        session=session,
    )
    # One impression per client, query and day: repeating the request must
    # not lower the click-through of what was shown.
    if hits and await _first_time_today(
        impression_key(host, day, normalized, stored_types), "Search impressions"
    ):
        SearchStatsRepository.record_impressions(
            day=day, doc_keys=[hit.doc_key for hit in hits], session=session
        )
    session.commit()
    return SearchLogOutcome.RECORDED


def _page_keys(hits: list[SearchHit], per_type: int) -> list[str]:
    """The results as the page lists them (best first, `per_type` per type),
    so positions match the ones the impressions were counted at."""
    kept: list[str] = []
    seen: dict[SearchEntityType, int] = {}
    for hit in hits:
        if seen.get(hit.entity_type, 0) < per_type:
            seen[hit.entity_type] = seen.get(hit.entity_type, 0) + 1
            kept.append(hit.doc_key)
    return kept


def _click_position(
    *,
    doc_key: str,
    source: SearchClickSource,
    hits: list[SearchHit],
    per_type: int,
    session: Session,
) -> tuple[bool, int | None]:
    """Whether a click on `doc_key` is valid for these results, and its
    1-based position. A result must be among the hits; a related document
    must be one edge away from one of them (in either direction), which
    covers the highlight panel of the best result and of an opened one."""
    keys = [hit.doc_key for hit in hits]
    if source == SearchClickSource.RESULT:
        if doc_key not in keys:
            return False, None
        page = _page_keys(hits, per_type)
        return True, page.index(doc_key) + 1 if doc_key in page else None
    if any(doc_key in hit.edges for hit in hits):
        return True, None
    document = SearchRepository.get_by_doc_key(doc_key=doc_key, session=session)
    if document is None:
        return False, None
    return bool(set(document.edges) & set(keys)), None


async def record_click(
    *,
    query: str,
    types: list[SearchEntityType] | None,
    doc_key: str,
    source: SearchClickSource,
    host: str | None,
    session: Session,
) -> ClickOutcome:
    """Record that a result of `query` was opened. Only documents the search
    really returns count, once per client and day, up to
    SEARCH_CLICK_MAX_PER_IP_PER_DAY documents per client and day."""
    day = BrazilDatetime.now_utc().date()
    # Cheap checks first: a repeated click costs no search.
    if not await _first_time_today(click_key(host, day, doc_key), "Search clicks"):
        return ClickOutcome.SKIPPED_DUPLICATE
    hits = SearchRepository.search(
        query=query,
        types=types or SearchEntityType.values(),
        # The most the page ever lists, so any listed result validates.
        limit_per_type=FILTERED_RESULTS_PER_TYPE,
        session=session,
    )
    valid, position = _click_position(
        doc_key=doc_key,
        source=source,
        hits=hits,
        per_type=page_results_per_type(types),
        session=session,
    )
    if not valid:
        return ClickOutcome.SKIPPED_INVALID
    if not await _spend_slot(
        click_quota_key(host, day),
        CONFIG.search_click_max_per_ip_per_day,
        "Search click IP quota",
    ):
        return ClickOutcome.SKIPPED_IP_QUOTA
    SearchStatsRepository.record_click(
        day=day,
        doc_key=doc_key,
        position=position,
        # A query that looks like personal data is not stored; the document
        # still gets its click.
        query=normalize_log_query(query),
        types=normalize_log_types(types),
        session=session,
    )
    session.commit()
    return ClickOutcome.RECORDED
