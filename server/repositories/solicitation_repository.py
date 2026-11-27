from datetime import date
from typing import cast
from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, and_, or_, true
from sqlalchemy.exc import NoResultFound
from sqlmodel import Session, col, select
from server.models.database.reservation_db_model import Reservation
from server.models.database.schedule_db_model import Schedule
from server.models.database.solicitation_db_model import (
    Solicitation,
)
from server.models.database.user_db_model import User
from server.models.http.requests.exam_request_models import ExamUpdate
from server.models.http.requests.event_request_models import EventUpdate
from server.models.http.requests.meeting_request_models import MeetingUpdate
from server.models.http.requests.solicitation_request_models import (
    SolicitationDeny,
    SolicitationRegister,
)

from server.models.page_models import Page, PaginationInput
from server.repositories.building_repository import BuildingRepository
from server.repositories.classroom_repository import ClassroomRepository

from server.repositories.event_repository import EventRepository
from server.repositories.exam_repository import ExamRepository
from server.repositories.meeting_repository import MeetingRepository
from server.repositories.occurrence_repository import OccurrenceRepository
from server.services.security.role_permission_evaluator import (
    PermissionIndex,
    build_permission_index,
)
from server.utils.brazil_datetime import BrazilDatetime
from server.utils.enums.actions_enums import ClassroomAction
from server.utils.enums.resources_enums import Resource
from server.utils.enums.reservation_status import ReservationStatus
from server.utils.enums.reservation_type import ReservationType
from server.utils.must_be_int import must_be_int


class SolicitationRepository:
    @staticmethod
    def get_by_id(id: int, session: Session) -> Solicitation:
        statement = select(Solicitation).where(col(Solicitation.id) == id)
        try:
            solicitation = session.exec(statement).one()
        except NoResultFound:
            raise SolicitationNotFound(f"id {id}")
        return solicitation

    @staticmethod
    def get_by_user(user: User, session: Session) -> list[Solicitation]:
        statement = (
            select(Solicitation)
            .where(col(Solicitation.user_id) == user.id)
            .order_by(col(Solicitation.updated_at).desc())
        )
        solicitations = session.exec(statement).all()
        return list(solicitations)

    @staticmethod
    def get_by_buildings_ids(
        building_ids: list[int], session: Session
    ) -> list[Solicitation]:
        statement = (
            select(Solicitation)
            .where(col(Solicitation.building_id).in_(building_ids))
            .order_by(col(Solicitation.updated_at).desc())
        )
        solicitations = session.exec(statement).all()
        return list(solicitations)

    @staticmethod
    def visible_to(
        user: User, permission_index: PermissionIndex | None = None
    ) -> ColumnElement[bool]:
        """SQL filter with the rule of Solicitation.get_administrative_users
        and SolicitationPermissionChecker, for listings: the solicitations of
        the classrooms the user handles (allocated classroom, or the solicited
        one while nothing is allocated), plus those without any classroom in
        the buildings whose main group the user is in. A role granting
        RESERVE on a classroom counts as access to it, and one granting it on
        a building covers everything in that building. Needs Schedule joined.
        Admins see all."""
        if user.is_admin:
            return true()
        if permission_index is None:
            permission_index = build_permission_index(user)
        classroom_ids = user.classrooms_ids_set() | permission_index.granted_ids(
            resource=Resource.CLASSROOM, action=ClassroomAction.RESERVE
        )
        role_building_ids = permission_index.granted_ids(
            resource=Resource.BUILDING, action=ClassroomAction.RESERVE
        )
        main_group_building_ids = {
            group.building_id
            for group in user.groups
            if group.building.main_group_id == group.id
        }
        allocated = col(Schedule.classroom_id)
        solicited = col(Solicitation.solicited_classroom_id)
        return or_(
            col(Solicitation.building_id).in_(role_building_ids),
            allocated.in_(classroom_ids),
            and_(allocated.is_(None), solicited.in_(classroom_ids)),
            and_(
                allocated.is_(None),
                solicited.is_(None),
                col(Solicitation.building_id).in_(main_group_building_ids),
            ),
        )

    @staticmethod
    def get_by_buildings_ids_paginated(
        building_ids: list[int],
        user: User,
        pagination: PaginationInput,
        session: Session,
        permission_index: PermissionIndex | None = None,
    ) -> Page[Solicitation]:
        statement = (
            select(Solicitation)
            .join(Reservation, col(Solicitation.reservation_id) == col(Reservation.id))
            .join(Schedule, col(Reservation.id) == col(Schedule.reservation_id))
            .where(
                col(Solicitation.building_id).in_(building_ids),
                SolicitationRepository.visible_to(user, permission_index),
            )
            .order_by(col(Solicitation.updated_at).desc())
        )
        return Page.paginate(statement, pagination, session)

    @staticmethod
    def get_by_buildings_ids_on_range(
        start: date, end: date, building_ids: list[int], session: Session
    ) -> list[Solicitation]:
        statement = (
            select(Solicitation)
            .where(
                col(Solicitation.building_id).in_(building_ids),
                col(Solicitation.created_at) >= start,
                col(Solicitation.created_at) <= end,
            )
            .order_by(col(Solicitation.updated_at).desc())
        )
        solicitations = session.exec(statement).all()
        return list(solicitations)

    @staticmethod
    def get_pending_by_buildings_ids(
        building_ids: list[int],
        user: User,
        session: Session,
        permission_index: PermissionIndex | None = None,
    ) -> list[Solicitation]:
        today = date.today()
        statement = (
            select(Solicitation)
            .join(Reservation, col(Solicitation.reservation_id) == col(Reservation.id))
            .join(Schedule, col(Reservation.id) == col(Schedule.reservation_id))
            .where(
                col(Solicitation.building_id).in_(building_ids),
                SolicitationRepository.visible_to(user, permission_index),
                col(Reservation.status) == ReservationStatus.PENDING,
                col(Schedule.end_date) >= today,
            )
            .order_by(col(Solicitation.updated_at).desc())
        )
        solicitations = session.exec(statement).all()
        return list(solicitations)

    @staticmethod
    def create(
        requester: User, input: SolicitationRegister, session: Session
    ) -> Solicitation:
        building = BuildingRepository.get_by_id(id=input.building_id, session=session)
        classroom = None
        if input.reservation_data.classroom_id:
            classroom = ClassroomRepository.get_by_id(
                id=input.reservation_data.classroom_id, session=session
            )
        if classroom and classroom.building != building:
            raise SolicitationInvalidClassroom(
                f"Solicitação: A sala {classroom.name} não pertence ao prédio {building.name}."
            )
        if classroom and not classroom.reservable:
            raise ClassroomNotReservable(f"A sala {classroom.name} não é reservável.")

        reservation: Reservation | None = None
        solicitation_type = input.reservation_data.type
        if solicitation_type == ReservationType.EXAM:
            exam = ExamRepository.create(
                creator=requester,
                input=input.reservation_data,  # type: ignore
                session=session,
                allocate=False,
            )
            reservation = exam.reservation

        if solicitation_type == ReservationType.EVENT:
            event = EventRepository.create(
                creator=requester,
                input=input.reservation_data,  # type: ignore
                session=session,
                allocate=False,
            )
            reservation = event.reservation

        if solicitation_type == ReservationType.MEETING:
            meeting = MeetingRepository.create(
                creator=requester,
                input=input.reservation_data,  # type: ignore
                session=session,
                allocate=False,
            )
            reservation = meeting.reservation

        if not reservation:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Tipo de solicitação inválido.",
            )

        solicitation = Solicitation(
            required_classroom=input.required_classroom,
            building_id=must_be_int(building.id),
            building=building,
            solicited_classroom_id=input.reservation_data.classroom_id,
            solicited_classroom=classroom,
            user_id=must_be_int(requester.id),
            user=requester,
            reservation=reservation,
            capacity=input.capacity,
        )  # pyright: ignore[reportCallIssue]
        session.add(solicitation)
        return solicitation
    
    @staticmethod
    def update(
        id: int,
        input: SolicitationRegister,
        user: User,
        session: Session,
    ) -> Solicitation:
        solicitation = SolicitationRepository.get_by_id(
            id=id,
            session=session,
        )

        if solicitation.user_id != user.id:
            raise SolicitationPermissionDenied(
                "Não é permitido editar a solicitação de outro usuário."
            )

        if solicitation.get_status() != ReservationStatus.PENDING:
            raise SolicitationAlreadyClosed(
                "A solicitação não pode mais ser editada."
            )

        building = BuildingRepository.get_by_id(
            id=input.building_id,
            session=session,
        )

        classroom = None
        if input.reservation_data.classroom_id:
            classroom = ClassroomRepository.get_by_id(
                id=input.reservation_data.classroom_id,
                session=session,
            )

            if classroom.building_id != building.id:
                raise SolicitationInvalidClassroom(
                    f"A sala {classroom.name} não pertence ao prédio {building.name}."
                )

            if not classroom.reservable:
                raise ClassroomNotReservable(
                    f"A sala {classroom.name} não é reservável."
                )

        solicitation.building = building
        solicitation.building_id = must_be_int(building.id)

        solicitation.solicited_classroom = classroom
        solicitation.solicited_classroom_id = (
            must_be_int(classroom.id) if classroom else None
        )

        solicitation.required_classroom = input.required_classroom
        solicitation.capacity = input.capacity

        reservation = solicitation.reservation
        reservation_data = input.reservation_data

        if reservation.type != reservation_data.type:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Não é permitido alterar o tipo da solicitação.",
            )

        if reservation.type == ReservationType.EXAM and reservation.exam:
            ExamRepository.update(
                user=user,
                id=must_be_int(reservation.exam.id),
                input=cast(ExamUpdate, reservation_data),
                session=session,
                # Editing a solicitation never books the classroom: only
                # approve() does.
                allocate=False,
            )

        elif reservation.type == ReservationType.EVENT and reservation.event:
            EventRepository.update(
                user=user,
                id=must_be_int(reservation.event.id),
                input=cast(EventUpdate, reservation_data),
                session=session,
                # Editing a solicitation never books the classroom: only
                # approve() does.
                allocate=False,
            )

        elif reservation.type == ReservationType.MEETING and reservation.meeting:
            MeetingRepository.update(
                user=user,
                id=must_be_int(reservation.meeting.id),
                input=cast(MeetingUpdate, reservation_data),
                session=session,
                # Editing a solicitation never books the classroom: only
                # approve() does.
                allocate=False,
            )

        solicitation.updated_at = BrazilDatetime.now_utc()
        session.add(solicitation)

        return solicitation

    @staticmethod
    def approve(
        id: int, classroom_id: int, user: User, session: Session
    ) -> Solicitation:
        solicitation = SolicitationRepository.get_by_id(id=id, session=session)
        status = solicitation.get_status()
        if status != ReservationStatus.PENDING:
            raise SolicitationAlreadyClosed(ReservationStatus.get_status_detail(status))
        SolicitationRepository.approve_solicitation_obj(
            solicitation=solicitation, user=user, session=session
        )

        solicited_classroom = solicitation.solicited_classroom
        if (
            solicited_classroom
            and solicitation.required_classroom
            and solicited_classroom.id != classroom_id
        ):
            raise SolicitationInvalidClassroom(
                f"Solicitação: A sala aprovada não é compatível com a solicitação, a solicitação requer a sala {solicited_classroom.name}."
            )

        approved_classroom = solicited_classroom
        if not approved_classroom or approved_classroom.id != classroom_id:
            approved_classroom = ClassroomRepository.get_by_id(
                id=classroom_id, session=session
            )

        if approved_classroom.building_id != solicitation.building_id:
            raise SolicitationInvalidClassroom(
                f"Solicitação: A sala {approved_classroom.name} não pertence ao prédio {solicitation.building.name}."
            )

        OccurrenceRepository.allocate_schedule(
            user=user,
            schedule=solicitation.reservation.schedule,
            classroom=approved_classroom,
            session=session,
        )
        return solicitation

    @staticmethod
    def approve_solicitation_obj(
        solicitation: Solicitation, user: User, session: Session
    ) -> Solicitation:
        solicitation.set_status(ReservationStatus.APPROVED)
        solicitation.closed_by = user.name
        solicitation.updated_at = BrazilDatetime.now_utc()
        session.add(solicitation)
        return solicitation

    @staticmethod
    def deny(
        id: int, input: SolicitationDeny, user: User, session: Session
    ) -> Solicitation:
        solicitation = SolicitationRepository.get_by_id(id=id, session=session)
        status = solicitation.get_status()
        if status != ReservationStatus.PENDING:
            raise SolicitationAlreadyClosed(ReservationStatus.get_status_detail(status))
        solicitation.set_status(ReservationStatus.DENIED)
        solicitation.closed_by = user.name
        solicitation.denial_justification = input.justification
        solicitation.updated_at = BrazilDatetime.now_utc()
        session.add(solicitation)
        return solicitation

    @staticmethod
    def cancel(id: int, user: User, session: Session) -> Solicitation:
        solicitation = SolicitationRepository.get_by_id(id=id, session=session)
        if not user.is_admin and solicitation.user_id != user.id:
            raise SolicitationPermissionDenied(
                "Não é permitido cancelar a solicitação de outro usuário."
            )
        solicitation.set_status(ReservationStatus.CANCELLED)
        solicitation.closed_by = user.name
        solicitation.updated_at = BrazilDatetime.now_utc()
        session.add(solicitation)
        return solicitation


class SolicitationNotFound(HTTPException):
    def __init__(self, info: str):
        super().__init__(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Solicitação {info} não encontrada",
        )


class SolicitationPermissionDenied(HTTPException):
    def __init__(self, detail: str) -> None:
        super().__init__(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=detail,
        )


class SolicitationAlreadyClosed(HTTPException):
    def __init__(self, detail: str) -> None:
        super().__init__(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=detail,
        )


class SolicitationInvalidClassroom(HTTPException):
    def __init__(self, detail: str) -> None:
        super().__init__(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=detail,
        )


class ClassroomNotReservable(HTTPException):
    def __init__(self, message: str) -> None:
        super().__init__(status_code=status.HTTP_400_BAD_REQUEST, detail=message)
