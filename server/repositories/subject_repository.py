from fastapi import HTTPException, status
from sqlalchemy.exc import NoResultFound
from sqlmodel import Session, col, select

from server.deps.authenticate import BuildingDep
from server.deps.interval_dep import QueryInterval
from server.models.database.calendar_db_model import Calendar
from server.models.database.class_db_model import Class
from server.models.database.subject_building_link import SubjectBuildingLink
from server.models.database.subject_db_model import Subject
from server.models.http.requests.subject_request_models import (
    SubjectRegister,
    SubjectUpdate,
)
from server.models.http.responses.subject_response_models import SubjectCrawlResponse
from server.repositories.building_repository import BuildingRepository
from server.repositories.calendar_repository import CalendarRepository
from server.services.janus_crawler.crawler import JanusCrawler
from server.services.jupiter_crawler.crawler import JupiterCrawler
from server.utils.common_utils import clean_strings
from server.utils.enums.crawler_enums import CrawlerType
from server.utils.enums.subject_type import SubjectType
from server.utils.must_be_int import must_be_int


class SubjectRepository:
    @staticmethod
    def get_all(*, session: Session) -> list[Subject]:
        statement = select(Subject).where(col(Subject.id) > 0)
        subjects = session.exec(statement).all()
        return list(subjects)

    @staticmethod
    def get_all_on_interval(
        *, interval: QueryInterval, session: Session
    ) -> list[Subject]:
        statement = select(Subject).join(
            Class, col(Class.subject_id) == col(Subject.id)
        )
        if interval.today:
            statement = statement.where(
                col(Class.end_date) >= interval.today
            ).distinct()

        if interval.start and interval.end:
            statement = statement.where(
                col(Class.start_date) >= interval.start,
                col(Class.end_date) <= interval.end,
            ).distinct()
        subjects = session.exec(statement).all()
        return list(subjects)

    @staticmethod
    def get_all_on_buildings(
        *, building_ids: list[int], session: Session
    ) -> list[Subject]:
        statement = (
            select(Subject)
            .join(SubjectBuildingLink)
            .where(col(SubjectBuildingLink.building_id).in_(building_ids))
            .distinct()
        )
        subjects = session.exec(statement).all()
        return list(subjects)

    @staticmethod
    def get_by_id(*, id: int, session: Session) -> Subject:
        statement = select(Subject).where(col(Subject.id) == id)
        try:
            subject = session.exec(statement).one()
            return subject
        except NoResultFound:
            raise SubjectNotFound()

    @staticmethod
    def get_by_id_on_buildings(
        *, id: int, building_ids: list[int], session: Session
    ) -> Subject:
        statement = (
            select(Subject)
            .join(SubjectBuildingLink)
            .where(col(SubjectBuildingLink.building_id).in_(building_ids))
            .where(col(Subject.id) == id)
        )
        try:
            subject = session.exec(statement).one()
            return subject
        except NoResultFound:
            raise SubjectNotFound()

    @staticmethod
    def get_by_ids(*, ids: list[int], session: Session) -> list[Subject]:
        statement = select(Subject).where(col(Subject.id).in_(ids))
        subjects = session.exec(statement).all()
        return list(subjects)

    @staticmethod
    def get_by_code(*, code: str, session: Session) -> Subject:
        statement = select(Subject).where(col(Subject.code) == code)
        try:
            subject = session.exec(statement).one()
            return subject
        except NoResultFound:
            raise SubjectNotFound()

    @staticmethod
    def get_by_codes(*, codes: list[str], session: Session) -> list[Subject]:
        statement = select(Subject).where(col(Subject.code).in_(codes))
        subjects = session.exec(statement).all()
        return list(subjects)

    @staticmethod
    def create(*, input: SubjectRegister, session: Session) -> Subject:
        new_subject = Subject(
            buildings=BuildingRepository.get_by_ids(
                ids=input.building_ids, session=session
            ),
            name=input.name,
            code=input.code,
            professors=input.professors,
            type=input.type,
            class_credit=input.class_credit,
            work_credit=input.work_credit,
        )
        session.add(new_subject)
        return new_subject

    @staticmethod
    def __update_crawled_subject_core_data(
        old: Subject, new: Subject, session: Session
    ) -> None:
        old.name = new.name
        old.professors = new.professors
        old.type = new.type
        old.class_credit = new.class_credit
        old.work_credit = new.work_credit

    @staticmethod
    async def __crawl_subject(
        subject_code: str, type: CrawlerType, calendars: list[Calendar] = []
    ) -> Subject:
        if type == CrawlerType.JANUS:
            subject = await JanusCrawler.crawl_subject_static(subject_code, calendars)
        else:
            subject = await JupiterCrawler.crawl_subject_static(subject_code, calendars)
        # Jupiter/Janus pages may have blank cells (e.g. a schedule without a
        # professor): never save empty or untrimmed names.
        subject.professors = clean_strings(subject.professors)
        for class_ in subject.classes:
            class_.professors = clean_strings(class_.professors)
        return subject

    @staticmethod
    async def crawler_create_many(
        subjects_codes: list[str],
        calendar_ids: list[int],
        session: Session,
        building: BuildingDep,
        type: CrawlerType,
        include_classes: bool = True,
    ) -> SubjectCrawlResponse:
        """Crawl subjects from Jupiter/Janus and save them on the building.

        With include_classes=False only the subject itself is created/updated
        and linked to the building; its classes are left untouched.

        Class codes carry the year/semester (e.g. 2027101), so the counts in
        the result only consider the classes returned by this crawl, not every
        class the subject has from previous offerings.
        """
        calendars = (
            CalendarRepository.get_by_ids(ids=calendar_ids, session=session)
            if include_classes
            else []
        )
        errors: list[str] = []
        sucess: list[str] = []
        failed: list[str] = []
        for subject_code in subjects_codes:
            try:
                old = SubjectRepository.get_by_code(code=subject_code, session=session)
            except SubjectNotFound:
                old = None

            try:
                subject = await SubjectRepository.__crawl_subject(
                    subject_code, type, calendars
                )
            except Exception as e:  # noqa: E722
                print(e)
                errors.append(
                    f"Falha ao obter informações da disciplina {subject_code}"
                )
                failed.append(subject_code)
                continue

            crawled_codes = set([class_.code for class_ in subject.classes])
            new_codes: set[str] = set()
            existing_codes: set[str] = set()
            added_to_building = False
            if old is not None:
                if include_classes:
                    old_codes = set([class_.code for class_ in old.classes])
                    new_codes = crawled_codes - old_codes
                    existing_codes = crawled_codes & old_codes
                    # Copy first: assigning class_.subject removes it from
                    # subject.classes (back_populates) while iterating.
                    new_classes = [
                        class_ for class_ in subject.classes if class_.code in new_codes
                    ]
                    for class_ in new_classes:
                        class_.subject_id = must_be_int(old.id)
                        class_.subject = old
                        session.add(class_)

                SubjectRepository.__update_crawled_subject_core_data(
                    old, subject, session
                )
                if building not in old.buildings:
                    added_to_building = True
                    old.buildings.append(building)
                session.add(old)
            else:
                if include_classes:
                    new_codes = crawled_codes
                else:
                    subject.classes = []
                subject.buildings = [building]
                session.add(subject)

            try:
                session.commit()
            except Exception as e:  # noqa: E722
                print(e)
                session.reset()
                errors.append(
                    f"Erro ao salvar informações da disciplina {subject_code}"
                )
                failed.append(subject_code)
                continue

            sucess.append(
                SubjectRepository.__crawl_success_message(
                    subject_code=subject_code,
                    building_name=building.name,
                    is_new=old is None,
                    added_to_building=added_to_building,
                    include_classes=include_classes,
                    new_classes=len(new_codes),
                    existing_classes=len(existing_codes),
                )
            )

        return SubjectCrawlResponse(
            codes=subjects_codes, sucess=sucess, failed=failed, errors=errors
        )

    @staticmethod
    def __crawl_success_message(
        *,
        subject_code: str,
        building_name: str,
        is_new: bool,
        added_to_building: bool,
        include_classes: bool,
        new_classes: int,
        existing_classes: int,
    ) -> str:
        if is_new:
            status = f"disciplina cadastrada no prédio {building_name}"
        elif added_to_building:
            status = f"disciplina adicionada ao prédio {building_name}"
        else:
            status = "dados da disciplina atualizados"
        if not include_classes:
            return f"{subject_code} - {status}"
        classes = f"{new_classes} turmas novas cadastradas"
        if existing_classes > 0:
            classes += f", {existing_classes} já estavam cadastradas"
        return f"{subject_code} - {status}; {classes}"

    @staticmethod
    def __update_crawled_class_core_data(
        class_: Class, crawled: Class, session: Session
    ) -> None:
        class_.code = crawled.code
        class_.professors = crawled.professors
        class_.type = crawled.type
        class_.vacancies = crawled.vacancies
        class_.updated_at = crawled.updated_at
        session.add(class_)

    @staticmethod
    async def crawler_update_many(
        subject_codes: list[str],
        session: Session,
        type: CrawlerType = CrawlerType.JUPITER,
    ) -> SubjectCrawlResponse:
        errors: list[str] = []
        sucess: list[str] = []
        failed: list[str] = []
        for subject_code in subject_codes:
            try:
                subject = SubjectRepository.get_by_code(
                    code=subject_code, session=session
                )
            except SubjectNotFound:
                errors.append(f"Disciplina {subject_code} não encontrada")
                failed.append(subject_code)
                continue

            try:
                updated = await SubjectRepository.__crawl_subject(subject_code, type)
            except Exception as e:  # noqa: E722
                print(e)
                session.reset()
                errors.append(f"Erro ao obter informações da disciplina {subject_code}")
                failed.append(subject_code)
                continue

            # Class codes carry the year/semester, so only the classes of the
            # current offering (the ones Jupiter/Janus returned) are matched.
            crawled_by_code = {class_.code: class_ for class_ in updated.classes}
            matched = [
                class_ for class_ in subject.classes if class_.code in crawled_by_code
            ]
            for class_ in matched:
                SubjectRepository.__update_crawled_class_core_data(
                    class_, crawled_by_code[class_.code], session
                )
            SubjectRepository.__update_crawled_subject_core_data(
                subject, updated, session
            )
            session.add(subject)
            not_registered = len(crawled_by_code) - len(matched)

            try:
                session.commit()
                message = f"{subject_code} - {len(matched)} turmas atualizadas"
                if not_registered > 0:
                    message += (
                        f", {not_registered} turmas do oferecimento atual ainda "
                        "não cadastradas (use Importar para cadastrá-las)"
                    )
                sucess.append(message)
            except Exception as e:  # noqa: E722
                print(e)
                session.reset()
                errors.append(
                    f"Erro ao salvar informações da disciplina {subject_code}"
                )
                failed.append(subject_code)

        return SubjectCrawlResponse(
            codes=subject_codes,
            sucess=sucess,
            failed=failed,
            errors=errors,
            update=True,
        )

    @staticmethod
    def __update_subject_core_data(subject: Subject, input: SubjectUpdate) -> None:
        subject.name = input.name
        subject.code = input.code
        subject.professors = input.professors
        subject.type = input.type
        subject.class_credit = input.class_credit
        subject.work_credit = input.work_credit

    @staticmethod
    def update(*, id: int, input: SubjectUpdate, session: Session) -> Subject:
        subject = SubjectRepository.get_by_id(id=id, session=session)
        subject.buildings = BuildingRepository.get_by_ids(
            ids=input.building_ids, session=session
        )
        SubjectRepository.__update_subject_core_data(subject=subject, input=input)
        session.add(subject)
        return subject

    @staticmethod
    def add_buildings(
        *, subject: Subject, building_ids: list[int], session: Session
    ) -> Subject:
        """Adds buildings to the subject, skipping the ones already linked."""
        current_ids = {building.id for building in subject.buildings}
        new_ids = [id for id in dict.fromkeys(building_ids) if id not in current_ids]
        if new_ids:
            subject.buildings.extend(
                BuildingRepository.get_by_ids(ids=new_ids, session=session)
            )
            session.add(subject)
        return subject

    @staticmethod
    def delete(*, id: int, session: Session) -> None:
        subject = SubjectRepository.get_by_id(id=id, session=session)
        session.delete(subject)

    @staticmethod
    def create_general_forum(*, id: int, name: str, session: Session) -> Subject:
        new_subject = Subject(
            id=id,
            name=name,
            code="",
            professors=[],
            type=SubjectType.OTHER,
            work_credit=0,
            class_credit=0,
        )
        session.add(new_subject)
        session.commit()
        session.refresh(new_subject)
        return new_subject

    @staticmethod
    def get_by_name(*, name: str, session: Session) -> Subject:
        statement = select(Subject).where(Subject.name == name)
        try:
            subject = session.exec(statement).one()
            return subject
        except NoResultFound:
            raise SubjectNotFound()


class SubjectNotFound(HTTPException):
    def __init__(self) -> None:
        super().__init__(status.HTTP_404_NOT_FOUND, "Disciplina não encontrada")


class SubjectNotExists(HTTPException):
    def __init__(self, subject_info: str) -> None:
        super().__init__(
            status.HTTP_404_NOT_FOUND, f"Disciplina {subject_info} não existe"
        )


class SubjectCreationError(HTTPException):
    def __init__(self, subjects: list, errors: list[str]) -> None:
        super().__init__(
            status.HTTP_400_BAD_REQUEST,
            detail={
                "subjects": subjects,
                "errors": errors,
                "message": f"Erro ao criar as seguintes disciplinas: {', '.join(subjects)}",
            },
        )
