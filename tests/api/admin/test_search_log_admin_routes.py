from datetime import timedelta

from fastapi import status
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from server.models.database.search_click_daily_db_model import SearchClickDaily
from server.models.database.search_document_daily_db_model import (
    SearchDocumentDaily,
)
from server.models.database.search_document_popularity_db_model import (
    SearchDocumentPopularity,
)
from server.models.database.search_position_daily_db_model import (
    SearchPositionDaily,
)
from server.models.database.search_query_log_db_model import SearchQueryLog
from server.models.database.subject_db_model import Subject
from server.repositories.search_repository import SearchRepository
from server.services.cron.daily_tasks import purge_old_search_logs
from server.utils.brazil_datetime import BrazilDatetime

URL_PREFIX = "/admin/search-logs"


def _add(session: Session, query: str, result_count: int, days_ago: int = 0) -> None:
    """One search, aggregated into its day's row like the service does."""
    searched_at = BrazilDatetime.now_utc() - timedelta(days=days_ago)
    day = searched_at.date()
    row = session.exec(
        select(SearchQueryLog).where(
            SearchQueryLog.day == day, SearchQueryLog.query == query
        )
    ).first()
    if row is None:
        row = SearchQueryLog(
            day=day,
            query=query,
            types=[],
            searches=0,
            empty_searches=0,
            last_result_count=result_count,
            last_searched_at=searched_at,
        )
    row.searches += 1
    row.empty_searches += 1 if result_count == 0 else 0
    if searched_at >= row.last_searched_at:
        row.last_result_count = result_count
        row.last_searched_at = searched_at
    session.add(row)
    session.flush()


def _seed(session: Session) -> None:
    _add(session, "calculo", 12, days_ago=2)
    _add(session, "calculo", 10, days_ago=1)
    _add(session, "calculo", 11)
    _add(session, "calculo", 11)
    _add(session, "calculo", 11, days_ago=29)  # last day of the 30-day window
    _add(session, "bandejao", 0, days_ago=4)
    _add(session, "bandejao", 0, days_ago=3)
    _add(session, "bandejao", 0)
    _add(session, "monitoria fisica", 0, days_ago=1)
    _add(session, "monitoria fisica", 4)
    _add(session, "biblioteca", 0, days_ago=60)  # outside the default 30 days
    session.commit()


class TestSearchLogSummary:
    def test_groups_by_query_most_searched_first(
        self, client: TestClient, session: Session
    ) -> None:
        _seed(session)

        response = client.get(f"{URL_PREFIX}/summary")

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["since_days"] == 30
        assert data["total_searches"] == 10
        assert data["distinct_queries"] == 3
        assert data["empty_searches"] == 4
        queries = data["queries"]
        assert [q["query"] for q in queries] == [
            "calculo",
            "bandejao",
            "monitoria fisica",
        ]
        assert queries[0]["searches"] == 5
        assert queries[0]["empty_searches"] == 0
        assert queries[0]["last_result_count"] == 11
        # Returned nothing yesterday, but something today.
        assert queries[2]["empty_searches"] == 1
        assert queries[2]["last_result_count"] == 4

    def test_only_empty_lists_queries_that_returned_nothing(
        self, client: TestClient, session: Session
    ) -> None:
        _seed(session)

        data = client.get(f"{URL_PREFIX}/summary", params={"only_empty": True}).json()

        assert [q["query"] for q in data["queries"]] == ["bandejao", "monitoria fisica"]

    def test_days_widens_the_window(self, client: TestClient, session: Session) -> None:
        _seed(session)

        data = client.get(f"{URL_PREFIX}/summary", params={"days": 90}).json()

        assert data["total_searches"] == 11
        assert "biblioteca" in {q["query"] for q in data["queries"]}

    def test_requires_admin(self, common_client: TestClient) -> None:
        response = common_client.get(f"{URL_PREFIX}/summary")
        assert response.status_code == status.HTTP_403_FORBIDDEN


def test_purge_removes_logs_past_retention(session: Session) -> None:
    _add(session, "antiga", 0, days_ago=400)
    _add(session, "recente", 3, days_ago=10)
    session.commit()

    purge_old_search_logs(session)
    session.commit()

    assert [log.query for log in session.exec(select(SearchQueryLog))] == ["recente"]


def test_summary_without_logs_is_all_zero(client: TestClient) -> None:
    data = client.get(f"{URL_PREFIX}/summary").json()

    assert (
        data["total_searches"],
        data["distinct_queries"],
        data["empty_searches"],
    ) == (
        0,
        0,
        0,
    )
    assert data["queries"] == []


def _click(session: Session, query: str, doc_key: str, clicks: int = 1) -> None:
    session.add(
        SearchClickDaily(
            day=BrazilDatetime.now_utc().date(),
            query=query,
            types=[],
            doc_key=doc_key,
            clicks=clicks,
        )
    )


class TestSearchLogClicks:
    def test_summary_counts_clicks_per_query(
        self, client: TestClient, session: Session
    ) -> None:
        _seed(session)
        _click(session, "calculo", "subject:1", clicks=3)
        _click(session, "calculo", "class:1")
        session.commit()

        data = client.get(f"{URL_PREFIX}/summary").json()

        assert data["clicked_queries"] == 1
        clicks = {q["query"]: q["clicks"] for q in data["queries"]}
        assert clicks == {"calculo": 4, "bandejao": 0, "monitoria fisica": 0}

    def test_only_unclicked_lists_queries_that_found_something_nobody_opened(
        self, client: TestClient, session: Session
    ) -> None:
        _seed(session)
        _click(session, "calculo", "subject:1")
        session.commit()

        data = client.get(
            f"{URL_PREFIX}/summary", params={"only_unclicked": True}
        ).json()

        # "calculo" was opened; "bandejao" found nothing; "monitoria fisica"
        # found 4 results in its latest search and nobody opened one.
        assert [q["query"] for q in data["queries"]] == ["monitoria fisica"]


def _doc_day(
    session: Session,
    doc_key: str,
    *,
    clicks: int,
    impressions: int,
    days_ago: int = 0,
) -> None:
    session.add(
        SearchDocumentDaily(
            day=BrazilDatetime.now_utc().date() - timedelta(days=days_ago),
            doc_key=doc_key,
            impressions=impressions,
            clicks=clicks,
            expected_clicks=0.0,
        )
    )


def _position(session: Session, position: int, impressions: int, clicks: int) -> None:
    session.add(
        SearchPositionDaily(
            day=BrazilDatetime.now_utc().date(),
            position=position,
            impressions=impressions,
            clicks=clicks,
        )
    )


def _popularity(session: Session, doc_key: str, trend: float, recent: int) -> None:
    session.add(
        SearchDocumentPopularity(
            doc_key=doc_key,
            popularity=0.5,
            trend=trend,
            clicks_recent=recent,
            updated_at=BrazilDatetime.now_utc(),
        )
    )


class TestSearchDocuments:
    def test_most_opened_first_with_title_ctr_and_positions(
        self, client: TestClient, session: Session, subject: Subject
    ) -> None:
        assert SearchRepository.refresh(session=session)
        subject_key = f"subject:{subject.id}"
        _doc_day(session, subject_key, clicks=6, impressions=20)
        _doc_day(session, "classroom:999999", clicks=2, impressions=4)
        _doc_day(session, "class:1", clicks=0, impressions=50)  # never opened
        _doc_day(session, "building:1", clicks=9, impressions=9, days_ago=60)
        _position(session, 1, impressions=10, clicks=6)
        _position(session, 2, impressions=10, clicks=2)
        session.commit()

        response = client.get(f"{URL_PREFIX}/documents")

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert (data["clicks"], data["impressions"], data["distinct_documents"]) == (
            8,
            74,
            2,
        )
        assert data["mean_click_position"] == 1.25
        assert [(p["position"], p["ctr"]) for p in data["positions"]] == [
            (1, 0.6),
            (2, 0.2),
        ]
        documents = data["documents"]
        assert [d["doc_key"] for d in documents] == [subject_key, "classroom:999999"]
        assert documents[0]["type"] == "subject"
        assert documents[0]["title"] is not None
        assert documents[0]["ctr"] == 0.3
        # No longer in the index.
        assert (documents[1]["type"], documents[1]["title"]) == (None, None)

    def test_trending_needs_recent_clicks_and_orders_by_trend(
        self, client: TestClient, session: Session
    ) -> None:
        _doc_day(session, "event:1", clicks=10, impressions=10)
        _doc_day(session, "event:2", clicks=20, impressions=20)
        _doc_day(session, "event:3", clicks=2, impressions=2)
        _popularity(session, "event:1", trend=4.0, recent=10)
        _popularity(session, "event:2", trend=1.1, recent=20)
        _popularity(session, "event:3", trend=9.0, recent=2)  # too few clicks
        session.commit()

        data = client.get(f"{URL_PREFIX}/documents", params={"sort": "trending"}).json()

        assert [(d["doc_key"], d["trend"]) for d in data["documents"]] == [
            ("event:1", 4.0),
            ("event:2", 1.1),
        ]

    def test_without_data_is_all_zero(self, client: TestClient) -> None:
        data = client.get(f"{URL_PREFIX}/documents").json()

        assert (data["clicks"], data["impressions"], data["distinct_documents"]) == (
            0,
            0,
            0,
        )
        assert data["mean_click_position"] is None
        assert data["documents"] == []
        assert data["positions"] == []

    def test_requires_admin(self, common_client: TestClient) -> None:
        response = common_client.get(f"{URL_PREFIX}/documents")
        assert response.status_code == status.HTTP_403_FORBIDDEN
