import pytest

from server.repositories.search_query_log_repository import is_loggable_query
from server.repositories.search_repository import (
    build_term_tsqueries,
    normalize_query,
    parse_query,
)
from server.utils.enums.search_entity_type import SearchEntityType


def test_normalize_query_strips_accents_case_and_extra_spaces() -> None:
    assert normalize_query("  Cálculo   Diferencial  ") == "calculo diferencial"


def test_normalize_query_folds_crawler_mojibake_accents() -> None:
    # The crawler stores some names as "Jordăo" (ă instead of ã).
    assert normalize_query("Jordăo") == "jordao"


def _tsqueries(query: str) -> list[str]:
    return build_term_tsqueries(parse_query(query).terms)


def test_term_tsqueries_one_per_term_with_prefix_on_the_last() -> None:
    assert _tsqueries("Cálculo Dif") == ["calculo", "dif:*"]


def test_term_tsqueries_single_token() -> None:
    assert _tsqueries("MAC0110") == ["mac0110:*"]


def test_term_tsqueries_split_codes_with_punctuation() -> None:
    assert _tsqueries("B2-04") == ["b2", "04:*"]


def test_term_tsqueries_drop_tsquery_operators_from_input() -> None:
    assert _tsqueries("a & b | !c <-> (d):*") == ["a", "b", "c", "d:*"]


def test_term_tsqueries_empty_when_nothing_is_searchable() -> None:
    assert _tsqueries("  !!! & | ") == []


class TestParseQuery:
    def test_type_word_becomes_intent_and_leaves_the_terms(self) -> None:
        parsed = parse_query("Professor Levy")
        assert parsed.terms == ["levy"]
        assert parsed.intent_types == [SearchEntityType.PROFESSOR]
        assert parsed.core == "levy"

    def test_accented_type_word_and_stopword(self) -> None:
        parsed = parse_query("Prova de Cálculo")
        # "de" stays: the database drops stopwords from the count.
        assert parsed.terms == ["de", "calculo"]
        assert parsed.intent_types == [SearchEntityType.EXAM]
        assert parsed.core == "de calculo"

    def test_only_type_words_stay_as_terms(self) -> None:
        parsed = parse_query("Provas")
        assert parsed.terms == ["provas"]
        assert parsed.intent_types == []
        assert parsed.core == "provas"

    def test_code_keeps_its_punctuation_in_the_core(self) -> None:
        parsed = parse_query("sala B2-04")
        assert parsed.terms == ["b2", "04"]
        assert parsed.intent_types == [SearchEntityType.CLASSROOM]
        assert parsed.core == "b2-04"

    def test_several_types_without_repeats(self) -> None:
        parsed = parse_query("prova provas sala b2")
        assert parsed.intent_types == [
            SearchEntityType.EXAM,
            SearchEntityType.CLASSROOM,
        ]

    @pytest.mark.parametrize("query", ["monitoria calculo", "p2 sistemas"])
    def test_words_found_in_titles_are_not_intent(self, query: str) -> None:
        parsed = parse_query(query)
        assert parsed.intent_types == []
        assert parsed.terms == query.split()


@pytest.mark.parametrize(
    "query",
    ["calculo", "mac0110", "0303200", "b2-04", "monitoria pea3306", "sala 2026"],
)
def test_regular_queries_are_loggable(query: str) -> None:
    assert is_loggable_query(query)


@pytest.mark.parametrize(
    "query",
    [
        "fulano@usp.br",
        "12345678",
        "123.456.789-00",
        "(11) 99999-1234",
        "nusp 1234 5678",
    ],
)
def test_personal_data_is_not_loggable(query: str) -> None:
    assert not is_loggable_query(query)
