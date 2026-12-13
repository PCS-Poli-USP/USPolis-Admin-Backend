from server.utils.common_utils import clean_strings


def test_clean_strings_strips_and_drops_empty_values() -> None:
    assert clean_strings(["", "  ", " Ana ", "\tBeto\n", ""]) == ["Ana", "Beto"]


def test_clean_strings_drops_repeated_values_keeping_order() -> None:
    assert clean_strings(["Beto", "Ana", " Beto", "Ana "]) == ["Beto", "Ana"]


def test_clean_strings_with_no_values() -> None:
    assert clean_strings([]) == []
    assert clean_strings([""]) == []
