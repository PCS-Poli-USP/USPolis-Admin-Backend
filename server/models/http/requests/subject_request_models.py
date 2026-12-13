from fastapi import HTTPException, status
from pydantic import BaseModel, field_validator

from server.models.http.validators.subject.subject_validator import SubjectValidator
from server.utils.common_utils import clean_strings
from server.utils.enums.crawler_enums import CrawlerType
from server.utils.enums.subject_type import SubjectType


def _clean_subject_codes(codes: list[str]) -> list[str]:
    cleaned = clean_strings(code.upper() for code in codes)
    if len(cleaned) == 0:
        raise SubjectInvalidData("Informe ao menos uma disciplina")
    return cleaned


class CrawlSubject(BaseModel):
    subject_codes: list[str]
    calendar_ids: list[int] = []
    type: CrawlerType
    include_classes: bool = True

    @field_validator("subject_codes")
    def validate_subject_codes(cls, codes: list[str]) -> list[str]:
        return _clean_subject_codes(codes)


class UpdateCrawlSubject(BaseModel):
    subject_codes: list[str]
    type: CrawlerType

    @field_validator("subject_codes")
    def validate_subject_codes(cls, codes: list[str]) -> list[str]:
        return _clean_subject_codes(codes)


class SubjectRegister(BaseModel):
    building_ids: list[int]
    code: str
    name: str
    professors: list[str]
    type: SubjectType
    class_credit: int
    work_credit: int

    @field_validator("code")
    def validate_code(cls, code: str) -> str:
        if not SubjectValidator.validate_subject_code(code):
            raise SubjectInvalidData("Subject Code must have 7 characters")
        return code

    @field_validator("building_ids")
    def validate_buildings(cls, building_ids: list[int]) -> list[int]:
        if len(building_ids) == 0:
            raise SubjectInvalidData("Buildings must not be empty")
        return building_ids


class SubjectUpdate(SubjectRegister):
    pass


class SubjectAddBuildings(BaseModel):
    building_ids: list[int]

    @field_validator("building_ids")
    def validate_buildings(cls, building_ids: list[int]) -> list[int]:
        if len(building_ids) == 0:
            raise SubjectInvalidData("Buildings must not be empty")
        return building_ids


class SubjectInvalidData(HTTPException):
    def __init__(self, detail: str) -> None:
        super().__init__(
            status.HTTP_400_BAD_REQUEST,
            detail=detail,
        )
