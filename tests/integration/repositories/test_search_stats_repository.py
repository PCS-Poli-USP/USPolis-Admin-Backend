from datetime import date, datetime, timedelta

import pytest
from sqlmodel import Session, select

from server.models.database.search_document_daily_db_model import (
    SearchDocumentDaily,
)
from server.models.database.search_document_popularity_db_model import (
    SearchDocumentPopularity,
)
from server.repositories.search_stats_repository import (
    SearchStatsRepository,
    expected_ctr,
)

TODAY = date(2026, 11, 27)
NOW = datetime(2026, 11, 27, 12, 0)


def _day(
    session: Session,
    doc_key: str,
    *,
    days_ago: int,
    clicks: int,
    expected: float = 0.0,
    impressions: int = 0,
) -> None:
    session.add(
        SearchDocumentDaily(
            day=TODAY - timedelta(days=days_ago),
            doc_key=doc_key,
            impressions=impressions,
            clicks=clicks,
            expected_clicks=expected,
        )
    )


def _recompute(
    session: Session, half_life: float = 30.0, trend_half_life: float = 7.0
) -> dict[str, SearchDocumentPopularity]:
    session.commit()
    SearchStatsRepository.recompute_popularity(
        today=TODAY,
        now=NOW,
        half_life_days=half_life,
        trend_half_life_days=trend_half_life,
        session=session,
    )
    session.commit()
    return {row.doc_key: row for row in session.exec(select(SearchDocumentPopularity))}


def test_expected_ctr_falls_with_the_position() -> None:
    assert expected_ctr(1) == pytest.approx(0.3)
    assert expected_ctr(10) == pytest.approx(0.03)


def test_half_life_halves_old_clicks(session: Session) -> None:
    # 30 clicks 30 days ago (half-life 30) weigh like 15 clicks today.
    _day(session, "subject:1", days_ago=30, clicks=30)
    _day(session, "subject:2", days_ago=0, clicks=15)
    # The type's most clicked document sets the 0..1 scale.
    _day(session, "subject:3", days_ago=0, clicks=100)

    popularity = _recompute(session)

    assert popularity["subject:1"].popularity == pytest.approx(
        popularity["subject:2"].popularity
    )
    assert popularity["subject:3"].popularity > popularity["subject:2"].popularity


def test_shown_often_but_rarely_opened_ranks_lower(session: Session) -> None:
    # Same clicks; one was shown at the top all the time (high expected clicks).
    _day(session, "class:1", days_ago=1, clicks=10, expected=40.0, impressions=130)
    _day(session, "class:2", days_ago=1, clicks=10, expected=2.0, impressions=60)

    popularity = _recompute(session)

    assert popularity["class:1"].popularity < popularity["class:2"].popularity


def test_each_type_has_its_own_scale(session: Session) -> None:
    _day(session, "subject:1", days_ago=0, clicks=200)
    _day(session, "classroom:1", days_ago=0, clicks=5)

    popularity = _recompute(session)

    # Both are the most clicked of their type.
    assert popularity["subject:1"].popularity == pytest.approx(
        popularity["classroom:1"].popularity
    )


def test_documents_never_clicked_get_no_row(session: Session) -> None:
    _day(session, "subject:1", days_ago=0, clicks=0, expected=3.0, impressions=10)
    _day(session, "subject:2", days_ago=0, clicks=1)

    assert set(_recompute(session)) == {"subject:2"}


def test_recent_spike_is_trending_and_steady_is_not(session: Session) -> None:
    for days_ago in range(60):
        _day(session, "event:steady", days_ago=days_ago, clicks=2)
    _day(session, "event:spike", days_ago=59, clicks=1)
    for days_ago in range(3):
        _day(session, "event:spike", days_ago=days_ago, clicks=15)

    popularity = _recompute(session)

    assert popularity["event:spike"].trend > 2
    assert popularity["event:steady"].trend == pytest.approx(1.0, abs=0.2)
    assert popularity["event:spike"].clicks_recent == 45
    assert popularity["event:steady"].clicks_recent == 14


def test_recompute_replaces_the_previous_values(session: Session) -> None:
    _day(session, "subject:1", days_ago=0, clicks=3)
    _recompute(session)
    for row in session.exec(select(SearchDocumentDaily)):
        session.delete(row)
    _day(session, "subject:2", days_ago=0, clicks=3)

    assert set(_recompute(session)) == {"subject:2"}


def test_purge_drops_only_days_before_the_cutoff(session: Session) -> None:
    _day(session, "subject:1", days_ago=400, clicks=1)
    _day(session, "subject:1", days_ago=10, clicks=1)
    session.commit()

    deleted = SearchStatsRepository.delete_older_than(
        cutoff=TODAY - timedelta(days=365), session=session
    )
    session.commit()

    assert deleted == 1
    assert [row.day for row in session.exec(select(SearchDocumentDaily))] == [
        TODAY - timedelta(days=10)
    ]
