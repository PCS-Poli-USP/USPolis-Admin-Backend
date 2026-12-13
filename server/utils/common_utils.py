from collections.abc import Iterable, Sequence
from typing import Protocol, TypeVar


class GenericTable(Protocol):
    id: int | None


T = TypeVar("T", bound=GenericTable)


def compare_SQLModel_vectors_by_id(vec1: Sequence[T], vec2: Sequence[T]) -> bool:
    """Compare if two vectors of sqlmodel objects are equals by objects id"""
    if len(vec1) != len(vec2):
        return False

    ids1 = [obj.id for obj in vec1]
    ids2 = [obj.id for obj in vec2]

    return ids1 == ids2


def compare_SQLModel_vectors_by_objects(vec1: Sequence[T], vec2: Sequence[T]) -> bool:
    if len(vec1) != len(vec2):
        return False

    for obj1, obj2 in zip(vec1, vec2):
        if obj1 != obj2:
            return False

    return True


def clean_strings(values: Iterable[str]) -> list[str]:
    """Strips each value and drops empty ones and repeated ones, keeping the
    original order. Used on lists of text that come from outside, like the
    professors crawled from Jupiter/Janus and the subject codes typed by users.
    """
    result: list[str] = []
    for value in values:
        stripped = value.strip()
        if stripped and stripped not in result:
            result.append(stripped)
    return result
