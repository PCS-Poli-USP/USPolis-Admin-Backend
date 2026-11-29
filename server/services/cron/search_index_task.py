import logging

from sqlmodel import Session

from server.config import CONFIG
from server.db import engine
from server.repositories.search_repository import SearchRepository
from server.repositories.search_stats_repository import SearchStatsRepository
from server.utils.brazil_datetime import BrazilDatetime

logger = logging.getLogger(__name__)


def recompute_search_popularity(session: Session) -> int:
    """Rebuild the click popularity from the full search history (see
    docs/SEARCH.md, "Learning from the history") and commit."""
    now = BrazilDatetime.now_utc()
    count = SearchStatsRepository.recompute_popularity(
        today=now.date(),
        now=now,
        half_life_days=CONFIG.search_popularity_half_life_days,
        trend_half_life_days=CONFIG.search_trend_half_life_days,
        session=session,
    )
    session.commit()
    return count


def refresh_search_index() -> None:
    """Rebuild the public search index, then the click popularity. Every
    worker runs this on a timer; the advisory lock in SearchRepository.refresh
    makes the others skip both while one is refreshing. Errors are logged,
    never raised, so the timer survives."""
    try:
        with Session(engine) as session:
            refreshed = SearchRepository.refresh(session=session)
        if refreshed:
            logger.info("Search index refreshed")
    except Exception:
        logger.exception("Search index refresh failed")
        return
    if not refreshed:
        return
    try:
        with Session(engine) as session:
            count = recompute_search_popularity(session)
        logger.info("Search popularity recomputed for %d document(s)", count)
    except Exception:
        logger.exception("Search popularity recompute failed")
