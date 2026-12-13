from collections.abc import Generator

from sqlmodel import Session, create_engine

from server.config import CONFIG

# imports needed for the engine know the models
# add imports for any new model here
from server.models.database import (  # noqa
    allocation_log_db_model,
    api_access_log_db_model,
    api_client_db_model,
    api_incident_report_db_model,
    api_key_db_model,
    api_key_delivery_link_db_model,
    api_key_rate_limit_db_model,
    bug_report_db_model,
    bug_report_evidence_db_model,
    building_db_model,
    building_permission_db_model,
    calendar_db_model,
    calendar_holiday_category_link,
    class_calendar_link,
    class_db_model,
    classroom_db_model,
    classroom_permission_db_model,
    course_db_model,
    course_options_db_model,
    course_permission_db_model,
    curriculum_db_model,
    curriculum_subject_db_model,
    event_db_model,
    exam_db_model,
    feedback_db_model,
    forum_db_model,
    forum_post_reacts_link,
    forum_post_report_link,
    holiday_category_db_model,
    holiday_db_model,
    institutional_event_db_model,
    intentional_conflict_db_model,
    meeting_db_model,
    mobile_comments_db_model,
    mobile_user_db_model,
    occurrence_db_model,
    occurrence_label_db_model,
    reservation_db_model,
    role_db_model,
    schedule_db_model,
    search_click_daily_db_model,
    search_document_daily_db_model,
    search_document_popularity_db_model,
    search_position_daily_db_model,
    search_query_log_db_model,
    solicitation_db_model,
    subject_building_link,
    subject_db_model,
    user_absence,
    user_building_link,
    user_db_model,
    user_role_db_model,
    user_schedule_db_model,
    user_schedule_entry_db_model,
    user_session_db_model,
)

# Every gunicorn worker gets its own pool: workers x (size + overflow) must
# stay under Postgres' max_connections. pre_ping/recycle drop connections
# Postgres or the network closed (restarts, idle timeouts) instead of
# failing the next request that picks one up.
engine = create_engine(
    f"{CONFIG.db_uri}/{CONFIG.db_database}",
    pool_size=CONFIG.db_pool_size,
    max_overflow=CONFIG.db_max_overflow,
    pool_pre_ping=True,
    pool_recycle=CONFIG.db_pool_recycle_seconds,
)


def get_db() -> Generator[Session, None, None]:
    with Session(engine) as session:
        yield session
