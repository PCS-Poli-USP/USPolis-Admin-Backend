"""Parsing of the schedules table of a Jupiter class, with blank cells.

Runs on a hand-written HTML table, without network access."""

from datetime import time

from bs4 import BeautifulSoup

from server.services.jupiter_crawler.crawler import JupiterCrawler
from server.utils.enums.week_day import WeekDay


def _rows(*cells: tuple[str, str, str, str]) -> list:
    header = "<tr><td>Horário</td><td></td><td></td><td>Professor</td></tr>"
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in cells
    )
    soup = BeautifulSoup(f"<table>{header}{body}</table>", "html.parser")
    return soup.find_all("tr")


def _parse(rows: list) -> list:
    crawler = JupiterCrawler("PCC3100")
    return crawler._JupiterCrawler__get_schedules_infos(rows)  # type: ignore[attr-defined]


def test_schedule_without_professor_has_no_empty_professor() -> None:
    infos = _parse(_rows(("seg", "08:20", "11:00", " ")))

    assert len(infos) == 1
    assert infos[0].professors == []


def test_second_slot_on_same_day_without_professor_is_kept() -> None:
    infos = _parse(
        _rows(
            ("ter", "08:20", "10:00", ""),
            ("", "10:10", "11:50", ""),
        )
    )

    assert [(i.week_day, i.start_time) for i in infos] == [
        (WeekDay.TUESDAY, time(8, 20)),
        (WeekDay.TUESDAY, time(10, 10)),
    ]
    assert all(i.professors == [] for i in infos)


def test_additional_professor_and_blank_rows() -> None:
    infos = _parse(
        _rows(
            ("qua", "14:00", "15:40", "Ana Souza"),
            ("", "", "", "Beto Lima"),
            ("", "", "", ""),
        )
    )

    assert len(infos) == 1
    assert infos[0].professors == ["Ana Souza", "Beto Lima"]
