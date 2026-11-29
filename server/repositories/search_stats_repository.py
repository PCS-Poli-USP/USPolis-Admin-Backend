"""What people choose among the search results, and the popularity learned
from it (see docs/SEARCH.md, "Learning from the history").

Every table here is aggregated per Brazil day and holds no personal data.
Writes are upserts on the unique keys, so concurrent requests add up instead
of failing; callers commit."""

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum

from sqlalchemy import CursorResult, delete, text
from sqlmodel import Session, col

from server.models.database.search_click_daily_db_model import SearchClickDaily
from server.models.database.search_document_daily_db_model import (
    SearchDocumentDaily,
)
from server.models.database.search_position_daily_db_model import (
    SearchPositionDaily,
)

# Positions that count as impressions: the top of the page (top panel plus the
# first items of each group).
MAX_TRACKED_POSITION = 10

# Expected click-through at position p is POSITION_CTR_PRIOR / p (about 30%
# for the first result, 3% for the tenth): the usual shape of web search
# click curves. Summed over a document's impressions it gives the clicks a
# document shown at those positions would get on average, which is what
# corrects the position bias (COEC). searchpositiondaily measures the real
# curve, to check this prior once there is data.
POSITION_CTR_PRIOR = 0.3

# COEC smoothing: (clicks + a) / (expected + a). A document with no data
# stays at 1 (neutral) and a handful of clicks cannot move it far.
COEC_SMOOTHING = 5.0
COEC_MIN = 0.5
COEC_MAX = 1.5

# Trend smoothing: one click a week, so a document going from 0 to 1 click
# is not "trending" by a huge ratio.
TREND_SMOOTHING_PER_DAY = 1.0 / 7.0

# Days in the "recent clicks" window shown in the admin page.
RECENT_DAYS = 7


def expected_ctr(position: int) -> float:
    return POSITION_CTR_PRIOR / position


class DocumentSort(str, Enum):
    CLICKS = "clicks"
    TRENDING = "trending"


@dataclass
class SearchDocumentStat:
    doc_key: str
    entity_type: str | None
    title: str | None
    impressions: int
    clicks: int
    trend: float | None


@dataclass
class SearchDocumentTotals:
    impressions: int
    clicks: int
    distinct_documents: int
    # Average 1-based position of the clicked results (None without clicks).
    mean_click_position: float | None


@dataclass
class SearchPositionStat:
    position: int
    impressions: int
    clicks: int


_IMPRESSIONS_DOC_SQL = text(
    """
    INSERT INTO searchdocumentdaily
        (day, doc_key, impressions, clicks, expected_clicks)
    SELECT :day, t.doc_key, 1, 0, t.expected
    FROM unnest(CAST(:doc_keys AS text[]), CAST(:expected AS float8[]))
         AS t(doc_key, expected)
    ON CONFLICT ON CONSTRAINT uq_searchdocumentdaily_day_doc_key DO UPDATE SET
        impressions = searchdocumentdaily.impressions + 1,
        expected_clicks = searchdocumentdaily.expected_clicks
                          + EXCLUDED.expected_clicks
    """
)

_IMPRESSIONS_POSITION_SQL = text(
    """
    INSERT INTO searchpositiondaily (day, position, impressions, clicks)
    SELECT :day, p, 1, 0 FROM unnest(CAST(:positions AS int[])) AS p
    ON CONFLICT ON CONSTRAINT uq_searchpositiondaily_day_position DO UPDATE SET
        impressions = searchpositiondaily.impressions + 1
    """
)

_CLICK_DOC_SQL = text(
    """
    INSERT INTO searchdocumentdaily
        (day, doc_key, impressions, clicks, expected_clicks)
    VALUES (:day, :doc_key, 0, 1, 0)
    ON CONFLICT ON CONSTRAINT uq_searchdocumentdaily_day_doc_key DO UPDATE SET
        clicks = searchdocumentdaily.clicks + 1
    """
)

_CLICK_POSITION_SQL = text(
    """
    INSERT INTO searchpositiondaily (day, position, impressions, clicks)
    VALUES (:day, :position, 0, 1)
    ON CONFLICT ON CONSTRAINT uq_searchpositiondaily_day_position DO UPDATE SET
        clicks = searchpositiondaily.clicks + 1
    """
)

_CLICK_QUERY_SQL = text(
    """
    INSERT INTO searchclickdaily (day, query, types, doc_key, clicks)
    VALUES (:day, :query, CAST(:types AS varchar[]), :doc_key, 1)
    ON CONFLICT ON CONSTRAINT uq_searchclickdaily_day_query_types_doc_key
    DO UPDATE SET clicks = searchclickdaily.clicks + 1
    """
)

# Exponential decay over the full history: a click `age` days old weighs
# 0.5^(age / half_life). Rates divide by the total weight of the days since
# the collection started (a finite geometric series), so a young history does
# not look like a quiet one.
_RECOMPUTE_SQL = text(
    """
    WITH bounds AS (
        SELECT CAST(:today AS date) - min(day) AS span FROM searchdocumentdaily
    ),
    weights AS (
        SELECT
            power(0.5, 1.0 / :half_life) AS r_long,
            power(0.5, 1.0 / :trend_half_life) AS r_short,
            b.span
        FROM bounds b
    ),
    per_doc AS (
        SELECT
            s.doc_key,
            split_part(s.doc_key, ':', 1) AS entity_type,
            sum(s.clicks * power(w.r_long, CAST(:today AS date) - s.day))
                AS clicks_long,
            sum(s.expected_clicks * power(w.r_long, CAST(:today AS date) - s.day))
                AS expected_long,
            sum(s.clicks * power(w.r_short, CAST(:today AS date) - s.day))
                AS clicks_short,
            COALESCE(sum(s.clicks) FILTER (
                WHERE s.day > CAST(:today AS date) - :recent_days
            ), 0) AS clicks_recent,
            -- Total weight of the days since the collection started.
            (1 - power(min(w.r_long), min(w.span) + 1)) / (1 - min(w.r_long))
                AS days_long,
            (1 - power(min(w.r_short), min(w.span) + 1)) / (1 - min(w.r_short))
                AS days_short
        FROM searchdocumentdaily s
        CROSS JOIN weights w
        GROUP BY s.doc_key
        HAVING sum(s.clicks) > 0
    ),
    scored AS (
        SELECT
            p.*,
            ln(1 + p.clicks_long) AS volume,
            (p.clicks_long + :coec_smoothing)
                / (p.expected_long + :coec_smoothing) AS coec
        FROM per_doc p
    )
    INSERT INTO searchdocumentpopularity
        (doc_key, popularity, trend, clicks_recent, updated_at)
    SELECT
        s.doc_key,
        COALESCE(
            s.volume / NULLIF(max(s.volume) OVER (PARTITION BY s.entity_type), 0),
            0
        ) * LEAST(GREATEST(s.coec, :coec_min), :coec_max) / :coec_max,
        (s.clicks_short / s.days_short + :trend_smoothing)
            / (s.clicks_long / s.days_long + :trend_smoothing),
        s.clicks_recent,
        :now
    FROM scored s
    """
)

_DOCUMENTS_SQL = text(
    """
    WITH period AS (
        SELECT doc_key, sum(impressions) AS impressions, sum(clicks) AS clicks
        FROM searchdocumentdaily
        WHERE day >= :since
        GROUP BY doc_key
        HAVING sum(clicks) > 0
    )
    SELECT
        p.doc_key, d.entity_type, d.title, p.impressions, p.clicks, pop.trend
    FROM period p
    LEFT JOIN search_document d ON d.doc_key = p.doc_key
    LEFT JOIN searchdocumentpopularity pop ON pop.doc_key = p.doc_key
    WHERE NOT :trending OR pop.clicks_recent >= :min_recent_clicks
    ORDER BY
        CASE WHEN :trending THEN pop.trend END DESC NULLS LAST,
        p.clicks DESC,
        p.impressions DESC,
        p.doc_key
    LIMIT :limit
    """
)

_DOCUMENT_TOTALS_SQL = text(
    """
    SELECT
        COALESCE(sum(impressions), 0) AS impressions,
        COALESCE(sum(clicks), 0) AS clicks,
        count(DISTINCT doc_key) FILTER (WHERE clicks > 0) AS distinct_documents
    FROM searchdocumentdaily
    WHERE day >= :since
    """
)

_POSITIONS_SQL = text(
    """
    SELECT position, sum(impressions) AS impressions, sum(clicks) AS clicks
    FROM searchpositiondaily
    WHERE day >= :since
    GROUP BY position
    ORDER BY position
    """
)


class SearchStatsRepository:
    @staticmethod
    def record_impressions(*, day: date, doc_keys: list[str], session: Session) -> None:
        """Count one impression for each document, at its position in the
        list (1-based, top MAX_TRACKED_POSITION only). `doc_keys` must not
        repeat (the search results never do)."""
        shown = doc_keys[:MAX_TRACKED_POSITION]
        if not shown:
            return
        positions = list(range(1, len(shown) + 1))
        connection = session.connection()
        connection.execute(
            _IMPRESSIONS_DOC_SQL,
            {
                "day": day,
                "doc_keys": shown,
                "expected": [expected_ctr(p) for p in positions],
            },
        )
        connection.execute(
            _IMPRESSIONS_POSITION_SQL, {"day": day, "positions": positions}
        )

    @staticmethod
    def record_click(
        *,
        day: date,
        doc_key: str,
        position: int | None,
        query: str | None,
        types: list[str],
        session: Session,
    ) -> None:
        """Count one click on `doc_key`. `position` (1-based) feeds the click
        curve when it is in the tracked top; `query` (already normalized, None
        when it must not be stored) feeds the per-query clicks."""
        connection = session.connection()
        connection.execute(_CLICK_DOC_SQL, {"day": day, "doc_key": doc_key})
        if position is not None and 1 <= position <= MAX_TRACKED_POSITION:
            connection.execute(_CLICK_POSITION_SQL, {"day": day, "position": position})
        if query is not None:
            connection.execute(
                _CLICK_QUERY_SQL,
                {"day": day, "query": query, "types": types, "doc_key": doc_key},
            )

    @staticmethod
    def recompute_popularity(
        *,
        today: date,
        now: datetime,
        half_life_days: float,
        trend_half_life_days: float,
        session: Session,
    ) -> int:
        """Rebuild searchdocumentpopularity from the full daily history and
        return how many documents it holds. Readers keep seeing the previous
        values until the caller commits."""
        connection = session.connection()
        connection.execute(text("DELETE FROM searchdocumentpopularity"))
        result: CursorResult[tuple[()]] = connection.execute(
            _RECOMPUTE_SQL,
            {
                "today": today,
                "now": now,
                "half_life": half_life_days,
                "trend_half_life": trend_half_life_days,
                "recent_days": RECENT_DAYS,
                "coec_smoothing": COEC_SMOOTHING,
                "coec_min": COEC_MIN,
                "coec_max": COEC_MAX,
                "trend_smoothing": TREND_SMOOTHING_PER_DAY,
            },
        )
        return result.rowcount

    @staticmethod
    def get_documents(
        *,
        since: date,
        sort: DocumentSort,
        limit: int,
        min_recent_clicks: int,
        session: Session,
    ) -> list[SearchDocumentStat]:
        """Documents opened from `since` on: most clicked first, or, with
        TRENDING, those rising the most (with at least `min_recent_clicks`
        in the last RECENT_DAYS days). Documents no longer in the index come
        with no type nor title."""
        rows = session.connection().execute(
            _DOCUMENTS_SQL,
            {
                "since": since,
                "trending": sort == DocumentSort.TRENDING,
                "min_recent_clicks": min_recent_clicks,
                "limit": limit,
            },
        )
        return [
            SearchDocumentStat(
                doc_key=row.doc_key,
                entity_type=row.entity_type,
                title=row.title,
                impressions=int(row.impressions),
                clicks=int(row.clicks),
                trend=float(row.trend) if row.trend is not None else None,
            )
            for row in rows
        ]

    @staticmethod
    def get_positions(*, since: date, session: Session) -> list[SearchPositionStat]:
        rows = session.connection().execute(_POSITIONS_SQL, {"since": since})
        return [
            SearchPositionStat(
                position=int(row.position),
                impressions=int(row.impressions),
                clicks=int(row.clicks),
            )
            for row in rows
        ]

    @staticmethod
    def get_document_totals(*, since: date, session: Session) -> SearchDocumentTotals:
        row = session.connection().execute(_DOCUMENT_TOTALS_SQL, {"since": since}).one()
        positions = SearchStatsRepository.get_positions(since=since, session=session)
        position_clicks = sum(p.clicks for p in positions)
        mean_position = (
            sum(p.position * p.clicks for p in positions) / position_clicks
            if position_clicks
            else None
        )
        return SearchDocumentTotals(
            impressions=int(row.impressions),
            clicks=int(row.clicks),
            distinct_documents=int(row.distinct_documents),
            mean_click_position=mean_position,
        )

    @staticmethod
    def delete_older_than(*, cutoff: date, session: Session) -> int:
        """Drop the daily stats before `cutoff` (only when a retention is
        set: by default the history is kept forever). Caller commits."""
        deleted = 0
        for model in (SearchDocumentDaily, SearchClickDaily, SearchPositionDaily):
            result: CursorResult[tuple[()]] = session.connection().execute(
                delete(model).where(col(model.day) < cutoff)
            )
            deleted += result.rowcount
        return deleted
