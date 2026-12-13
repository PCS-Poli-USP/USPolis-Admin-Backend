from typing import Annotated

from fastapi import Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from server.deps.authenticate import UserDep
from server.deps.owned_building_ids import OwnedBuildingIdsDep
from server.deps.permission_index_dep import PermissionIndexDep
from server.deps.session_dep import SessionDep
from server.models.database.subject_db_model import Subject
from server.models.http.requests.subject_request_models import (
    SubjectRegister,
    SubjectUpdate,
    UpdateCrawlSubject,
)
from server.models.http.responses.subject_response_models import SubjectCrawlResponse
from server.repositories.subject_repository import (
    SubjectNotFound,
    SubjectRepository,
)
from server.services.security.buildings_permission_checker import (
    BuildingPermissionChecker,
)
from server.services.security.subjects_permission_checker import (
    SubjectPermissionChecker,
)
from server.utils.enums.actions_enums import BuildingAction
from server.utils.must_be_int import must_be_int


class SubjectRepositoryAdapter:
    def __init__(
        self,
        owned_building_ids: OwnedBuildingIdsDep,
        session: SessionDep,
        user: UserDep,
        permission_index: PermissionIndexDep,
    ):
        self.owned_building_ids = owned_building_ids
        self.session = session
        self.user = user
        self.checker = SubjectPermissionChecker(
            user=user, session=session, permission_index=permission_index
        )
        self.building_checker = BuildingPermissionChecker(
            user=user,
            session=session,
            permission_index=permission_index,
        )

    def get_by_id(self, id: int) -> Subject:
        subject = SubjectRepository.get_by_id(id=id, session=self.session)
        self.checker.check_permission(subject, BuildingAction.READ)
        return subject

    def get_all(self) -> list[Subject]:
        return SubjectRepository.get_all_on_buildings(
            building_ids=self.owned_building_ids, session=self.session
        )

    def get_by_code(self, code: str) -> Subject:
        subject = SubjectRepository.get_by_code(code=code, session=self.session)
        self.checker.check_permission(subject, BuildingAction.READ)
        return subject

    def create(self, input: SubjectRegister) -> Subject:
        self.building_checker.check_permission(
            input.building_ids, BuildingAction.CREATE
        )
        try:
            existing = SubjectRepository.get_by_code(
                code=input.code, session=self.session
            )
        except SubjectNotFound:
            existing = None
        if existing is not None:
            # The code is unique across all buildings, and the subject may
            # belong only to buildings this user can't see. The details let
            # the frontend offer to add it to the user's buildings instead.
            raise SubjectAlreadyExistsOnBuildings(existing)

        subject = SubjectRepository.create(input=input, session=self.session)

        try:
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            raise SubjectAlreadyExists(input.code)
        self.session.refresh(subject)
        return subject

    def add_buildings(self, id: int, building_ids: list[int]) -> Subject:
        """Links an existing subject to more buildings, keeping the ones it has.

        Same rule as the crawler, which also attaches an existing subject to
        the requesting building: access to the target buildings is enough,
        access to the subject itself is not required.
        """
        self.building_checker.check_permission(building_ids, BuildingAction.CREATE)
        subject = SubjectRepository.get_by_id(id=id, session=self.session)
        SubjectRepository.add_buildings(
            subject=subject, building_ids=building_ids, session=self.session
        )
        self.session.commit()
        self.session.refresh(subject)
        return subject

    def update(self, id: int, input: SubjectUpdate) -> Subject:
        subject = SubjectRepository.get_by_id(id=id, session=self.session)
        self.checker.check_permission(subject, BuildingAction.UPDATE)
        # Only the buildings that change must be the user's: linking a subject
        # to a building is creating it there (CREATE), unlinking it is gated
        # by UPDATE like delete; the other buildings it has are kept as is.
        current_ids = {must_be_int(building.id) for building in subject.buildings}
        added_ids = set(input.building_ids) - current_ids
        removed_ids = current_ids - set(input.building_ids)
        if added_ids:
            self.building_checker.check_permission(
                list(added_ids), BuildingAction.CREATE
            )
        if removed_ids:
            self.building_checker.check_permission(
                list(removed_ids), BuildingAction.UPDATE
            )
        subject = SubjectRepository.update(id=id, input=input, session=self.session)

        try:
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            raise SubjectAlreadyExists(input.code)
        return subject

    async def crawler_update_many(
        self, input: UpdateCrawlSubject
    ) -> SubjectCrawlResponse:
        """Refreshes subjects from Jupiter/Janus. All the existing subjects
        must be on the user's buildings; codes that don't exist are reported
        as not found by the repository."""
        subjects = SubjectRepository.get_by_codes(
            codes=input.subject_codes, session=self.session
        )
        self.checker.check_permission(subjects, BuildingAction.UPDATE)
        return await SubjectRepository.crawler_update_many(
            input.subject_codes, self.session, input.type
        )

    def delete(self, id: int) -> None:
        # Deleting a Subject ("disciplina") is gated by UPDATE, not DELETE:
        # DELETE is reserved for destroying the Building/Classroom record
        # itself, so this doesn't imply the (far more impactful) ability to
        # delete the physical building.
        subject = SubjectRepository.get_by_id(id=id, session=self.session)
        self.checker.check_permission(subject, BuildingAction.UPDATE)
        SubjectRepository.delete(id=id, session=self.session)
        self.session.commit()


class SubjectAlreadyExists(HTTPException):
    def __init__(self, subject_code: str) -> None:
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A disciplina {subject_code} já existe",
        )


class SubjectAlreadyExistsOnBuildings(HTTPException):
    """409 for a create whose code already exists, with what the frontend
    needs to offer adding the existing subject to the user's buildings."""

    def __init__(self, subject: Subject) -> None:
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": f"A disciplina {subject.code} já existe",
                "error": "SUBJECT_ALREADY_EXISTS",
                "subject_id": subject.id,
                "subject_code": subject.code,
                "subject_name": subject.name,
                "building_ids": [building.id for building in subject.buildings],
                "building_names": [building.name for building in subject.buildings],
            },
        )


SubjectRepositoryDep = Annotated[SubjectRepositoryAdapter, Depends()]
