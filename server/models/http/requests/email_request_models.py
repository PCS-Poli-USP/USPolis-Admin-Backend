from datetime import datetime
from typing import Self

from pydantic import BaseModel

from server.models.database.api_key_db_model import ApiKey
from server.models.database.api_key_delivery_link_db_model import ApiKeyDeliveryLink
from server.models.database.bug_report_db_model import BugReport
from server.models.database.feedback_db_model import Feedback
from server.models.database.forum_db_model import ForumPost
from server.models.database.mobile_user_db_model import MobileUser
from server.models.database.solicitation_db_model import (
    Solicitation,
)
from server.models.http.requests.solicitation_request_models import (
    SolicitationApprove,
    SolicitationDeny,
)
from server.utils.enums.bug_enums import BugPriority, BugType
from server.utils.enums.month_week import MonthWeek
from server.utils.enums.recurrence import Recurrence
from server.utils.enums.reservation_type import ReservationType
from server.utils.enums.week_day import WeekDay
from server.utils.occurrence_utils import OccurrenceUtils


class MailSend(BaseModel):
    to: list[str]
    subject: str
    body: str
    cc: list[str] = []


class BCCMailSend(BaseModel):
    bcc_list: list[str]
    subject: str
    body: str


class SolicitationMailBase(BaseModel):
    title: str
    type: str
    building: str
    classroom: str
    time: str
    capacity: int
    recurrence: Recurrence
    week_day: WeekDay | None
    month_week: MonthWeek | None
    dates: str

    @classmethod
    def from_solicitation(cls, solicitation: Solicitation) -> Self:
        schedule = solicitation.reservation.schedule
        str_dates = [
            dt.strftime("%d/%m/%Y") for dt in OccurrenceUtils.generate_dates(schedule)
        ]
        classroom = solicitation.solicited_classroom
        return cls(
            title=solicitation.reservation.title,
            type=ReservationType.to_str(solicitation.reservation.type),
            building=solicitation.building.name,
            classroom=classroom.name if classroom else "Não especificada",
            capacity=solicitation.capacity,
            recurrence=schedule.recurrence,
            week_day=schedule.week_day,
            month_week=schedule.month_week,
            time=f"{schedule.start_time.strftime('%H:%M')} ~ {schedule.end_time.strftime('%H:%M')}",
            dates=", ".join(str_dates),
        )


class SolicitationDeniedMail(SolicitationMailBase):
    username: str
    justification: str

    @classmethod
    def from_solicitation(  # type: ignore
        cls, input: SolicitationDeny, solicitation: Solicitation
    ) -> "SolicitationDeniedMail":
        base = SolicitationMailBase.from_solicitation(solicitation)
        return cls(
            **base.model_dump(),
            username=solicitation.user.name,
            justification=input.justification,
        )


class SolicitationApprovedMail(SolicitationMailBase):
    username: str
    approved_classroom: str
    message: str | None = None

    @classmethod
    def from_solicitation(  # type: ignore
        cls,
        input: SolicitationApprove,
        solicitation: Solicitation,
    ) -> Self:
        base = SolicitationMailBase.from_solicitation(solicitation)
        return cls(
            **base.model_dump(),
            username=solicitation.user.name,
            approved_classroom=input.classroom_name,
            message=input.message,
        )


class SolicitationRequestedMail(SolicitationMailBase):
    requester: str
    requester_email: str
    reason: str

    @classmethod
    def from_solicitation(cls, solicitation: Solicitation) -> Self:
        base = SolicitationMailBase.from_solicitation(solicitation)
        reason = (
            solicitation.reservation.reason
            if solicitation.reservation.reason
            else "Não informado"
        )
        return cls(
            **base.model_dump(),
            requester=solicitation.user.name,
            requester_email=solicitation.user.email,
            reason=reason,
        )


class SolicitationDeletedMail(SolicitationMailBase):
    username: str

    @classmethod
    def from_solicitation(cls, solicitation: Solicitation) -> "SolicitationDeletedMail":
        base = SolicitationMailBase.from_solicitation(solicitation)
        return cls(
            **base.model_dump(),
            username=solicitation.user.name,
        )


class SolicitationCancelledMail(SolicitationRequestedMail):
    pass


class FeedbackMail(BaseModel):
    user_name: str
    user_email: str
    title: str
    message: str

    @classmethod
    def from_feedback(cls, feedback: Feedback) -> "FeedbackMail":
        return FeedbackMail(
            user_name=feedback.user.name,
            user_email=feedback.user.email,
            title=feedback.title,
            message=feedback.message,
        )


class BugReportMail(BaseModel):
    user_name: str
    user_email: str
    type: str
    priority: str
    description: str

    @classmethod
    def from_report(cls, bug_report: BugReport) -> "BugReportMail":
        return BugReportMail(
            user_name=bug_report.user.name,
            user_email=bug_report.user.email,
            type=BugType.to_ptBr(bug_report.type),
            priority=BugPriority.to_ptBr(bug_report.priority),
            description=bug_report.description,
        )


class ApiKeyLinkMail(BaseModel):
    """Carries the one-time link, never the key itself."""

    contact_name: str
    client_name: str
    key_name: str
    url: str
    link_expires_at: str
    message: str | None

    @classmethod
    def from_link(
        cls, link: ApiKeyDeliveryLink, url: str, message: str | None
    ) -> "ApiKeyLinkMail":
        client = link.api_key.client
        return cls(
            contact_name=client.contact_name,
            client_name=client.name,
            key_name=link.api_key.name,
            url=url,
            link_expires_at=link.expires_at.strftime("%d/%m/%Y às %H:%M"),
            message=message,
        )


class ApiKeyExpiringMail(BaseModel):
    """Warns the partner contact that a key is about to stop working."""

    contact_name: str
    client_name: str
    key_name: str
    public_id: str
    expires_at: str
    # "hoje", "amanhã" or "em N dias", in calendar days (Brazil time).
    expires_in: str

    @classmethod
    def from_key(cls, key: ApiKey, now: datetime) -> "ApiKeyExpiringMail":
        client = key.client
        return cls(
            contact_name=client.contact_name,
            client_name=client.name,
            key_name=key.name,
            public_id=key.public_id,
            expires_at=key.expires_at.strftime("%d/%m/%Y às %H:%M"),
            expires_in=cls.__expires_in((key.expires_at.date() - now.date()).days),
        )

    @staticmethod
    def __expires_in(days: int) -> str:
        if days <= 0:
            return "hoje"
        if days == 1:
            return "amanhã"
        return f"em {days} dias"


class MobileCommentMail(BaseModel):
    """A message sent from the app's "Fale conosco" (mobile/mobile-comment.html)."""

    comment: str
    email: str | None
    user_id: int | None
    user_name: str | None

    @classmethod
    def from_comment(
        cls, *, comment: str, email: str | None, user: MobileUser | None
    ) -> "MobileCommentMail":
        return cls(
            comment=comment,
            email=email or (user.email if user else None),
            user_id=user.id if user else None,
            user_name=f"{user.given_name} {user.family_name}" if user else None,
        )


class ForumPostReportedMail(BaseModel):
    """An app forum post reached the report threshold
    (mobile/forum-post-reported.html)."""

    post_id: int
    subject: str
    content: str | None
    created_at: str
    author_name: str
    author_email: str
    report_count: int

    @classmethod
    def from_post(cls, post: ForumPost, subject: str) -> "ForumPostReportedMail":
        return cls(
            post_id=post.id,  # type: ignore[arg-type]
            subject=subject,
            content=post.content,
            created_at=post.created_at.strftime("%d/%m/%Y às %H:%M"),
            author_name=f"{post.user.given_name} {post.user.family_name}",
            author_email=post.user.email,
            report_count=post.report_count,
        )
