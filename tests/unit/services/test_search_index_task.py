from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from server.services.cron import search_index_task


@pytest.fixture(name="calls")
def calls_fixture(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Fake session and recompute: records what the task ran."""
    calls: list[str] = []

    @contextmanager
    def fake_session(_engine: Any) -> Iterator[object]:
        yield object()

    def fake_recompute(session: object) -> int:
        calls.append("recompute")
        return 3

    monkeypatch.setattr(search_index_task, "Session", fake_session)
    monkeypatch.setattr(
        search_index_task, "recompute_search_popularity", fake_recompute
    )
    return calls


def _refresh_returns(monkeypatch: pytest.MonkeyPatch, result: bool) -> None:
    monkeypatch.setattr(
        search_index_task.SearchRepository,
        "refresh",
        staticmethod(lambda session: result),
    )


def test_recomputes_popularity_after_refreshing(
    calls: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _refresh_returns(monkeypatch, True)

    search_index_task.refresh_search_index()

    assert calls == ["recompute"]


def test_skips_the_recompute_when_another_worker_holds_the_lock(
    calls: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _refresh_returns(monkeypatch, False)

    search_index_task.refresh_search_index()

    assert calls == []


def test_a_failing_recompute_never_raises(
    calls: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _refresh_returns(monkeypatch, True)

    def broken(session: object) -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(search_index_task, "recompute_search_popularity", broken)

    search_index_task.refresh_search_index()  # logged, not raised
