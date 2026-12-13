import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlmodel import Session

from server.models.database.building_db_model import Building
from server.models.database.calendar_db_model import Calendar
from server.models.database.class_db_model import Class
from server.models.database.group_db_model import Group
from server.models.database.subject_db_model import Subject
from server.models.database.user_db_model import User
from server.services.janus_crawler.crawler import JanusCrawler
from server.services.jupiter_crawler.crawler import JupiterCrawler
from server.utils.must_be_int import must_be_int
from tests.factories.base.class_base_factory import ClassBaseFactory
from tests.factories.base.subject_base_factory import SubjectBaseFactory
from tests.factories.model.building_model_factory import BuildingModelFactory
from tests.factories.model.class_model_factory import ClassModelFactory
from tests.factories.model.subject_model_factory import SubjectModelFactory
from tests.factories.request.subject_request_factory import SubjectRequestFactory

URL_PREFIX = "/subjects"


def test_get_subject_by_id_with_admin_user(
    building: Building, session: Session, client: TestClient
) -> None:
    factory = SubjectModelFactory(building=building, session=session)
    created = factory.create_and_refresh()

    response = client.get(f"{URL_PREFIX}/{created.id}")
    subject = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert subject["id"] == created.id
    assert subject["code"] == created.code
    assert subject["name"] == created.name
    assert subject["type"] == created.type.value


def test_get_subject_by_id_with_restricted_user(
    building: Building, session: Session, restricted_client: TestClient
) -> None:
    factory = SubjectModelFactory(building=building, session=session)
    created = factory.create_and_refresh()

    response = restricted_client.get(f"{URL_PREFIX}/{created.id}")
    subject = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert subject["id"] == created.id
    assert subject["code"] == created.code
    assert subject["name"] == created.name
    assert subject["type"] == created.type.value


def test_get_subject_by_id_with_common_user(
    building: Building, session: Session, common_client: TestClient
) -> None:
    factory = SubjectModelFactory(building=building, session=session)
    created = factory.create_and_refresh()

    response = common_client.get(f"{URL_PREFIX}/{created.id}")

    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_get_subject_by_id_with_public_client(
    building: Building, session: Session, public_client: TestClient
) -> None:
    factory = SubjectModelFactory(building=building, session=session)
    created = factory.create_and_refresh()

    response = public_client.get(f"{URL_PREFIX}/{created.id}")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_create_subject_with_admin_user(building: Building, client: TestClient) -> None:
    factory = SubjectRequestFactory(building_ids=[must_be_int(building.id)])
    input = factory.create_input()
    response = client.post(URL_PREFIX, json=input.model_dump())
    subject = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert subject["name"] == input.name
    assert subject["code"] == input.code


def test_create_subject_with_restricted_user(
    building: Building, group: Group, restricted_client: TestClient
) -> None:
    factory = SubjectRequestFactory(building_ids=[must_be_int(building.id)])
    input = factory.create_input()
    response = restricted_client.post(URL_PREFIX, json=input.model_dump())
    subject = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert subject["name"] == input.name
    assert subject["code"] == input.code


def test_create_subject_with_used_code(
    subject: Subject, building: Building, group: Group, restricted_client: TestClient
) -> None:
    factory = SubjectRequestFactory(building_ids=[must_be_int(building.id)])
    input = factory.create_input(code=subject.code)
    response = restricted_client.post(URL_PREFIX, json=input.model_dump())

    assert response.status_code == status.HTTP_409_CONFLICT


def test_create_subject_with_code_used_on_other_building(
    building: Building,
    group: Group,
    admin_user: User,
    session: Session,
    restricted_client: TestClient,
) -> None:
    other_building = BuildingModelFactory(admin_user, session).create_and_refresh()
    existing = SubjectModelFactory(
        building=other_building, session=session
    ).create_and_refresh()
    factory = SubjectRequestFactory(building_ids=[must_be_int(building.id)])
    input = factory.create_input(code=existing.code)

    response = restricted_client.post(URL_PREFIX, json=input.model_dump())
    detail = response.json()["detail"]

    assert response.status_code == status.HTTP_409_CONFLICT
    assert detail["error"] == "SUBJECT_ALREADY_EXISTS"
    assert detail["message"] == f"A disciplina {existing.code} já existe"
    assert detail["subject_id"] == existing.id
    assert detail["subject_code"] == existing.code
    assert detail["subject_name"] == existing.name
    assert detail["building_ids"] == [other_building.id]
    assert detail["building_names"] == [other_building.name]


def test_add_subject_buildings_with_restricted_user(
    building: Building,
    group: Group,
    admin_user: User,
    session: Session,
    restricted_client: TestClient,
) -> None:
    other_building = BuildingModelFactory(admin_user, session).create_and_refresh()
    existing = SubjectModelFactory(
        building=other_building, session=session
    ).create_and_refresh()
    name = existing.name

    response = restricted_client.post(
        f"{URL_PREFIX}/{existing.id}/buildings",
        json={"building_ids": [building.id]},
    )
    subject = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert set(subject["building_ids"]) == {other_building.id, building.id}
    assert subject["name"] == name

    response = restricted_client.get(f"{URL_PREFIX}/{existing.id}")
    assert response.status_code == status.HTTP_200_OK


def test_add_subject_buildings_already_linked_is_noop(
    subject: Subject, building: Building, group: Group, restricted_client: TestClient
) -> None:
    response = restricted_client.post(
        f"{URL_PREFIX}/{subject.id}/buildings",
        json={"building_ids": [building.id, building.id]},
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["building_ids"] == [building.id]


def test_add_subject_buildings_to_building_without_access(
    subject: Subject,
    group: Group,
    admin_user: User,
    session: Session,
    restricted_client: TestClient,
) -> None:
    other_building = BuildingModelFactory(admin_user, session).create_and_refresh()

    response = restricted_client.post(
        f"{URL_PREFIX}/{subject.id}/buildings",
        json={"building_ids": [other_building.id]},
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN
    session.refresh(subject)
    assert other_building not in subject.buildings


def test_add_subject_buildings_with_empty_list(
    subject: Subject, group: Group, restricted_client: TestClient
) -> None:
    response = restricted_client.post(
        f"{URL_PREFIX}/{subject.id}/buildings", json={"building_ids": []}
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_add_subject_buildings_with_common_user(
    subject: Subject, building: Building, common_client: TestClient
) -> None:
    response = common_client.post(
        f"{URL_PREFIX}/{subject.id}/buildings",
        json={"building_ids": [building.id]},
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_add_subject_buildings_with_public_user(
    subject: Subject, building: Building, public_client: TestClient
) -> None:
    response = public_client.post(
        f"{URL_PREFIX}/{subject.id}/buildings",
        json={"building_ids": [building.id]},
    )

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_create_subject_with_common_user(
    building: Building, common_client: TestClient
) -> None:
    factory = SubjectRequestFactory(building_ids=[must_be_int(building.id)])
    input = factory.create_input()
    response = common_client.post(URL_PREFIX, json=input.model_dump())

    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_create_subject_with_public_user(
    building: Building, session: Session, public_client: TestClient
) -> None:
    factory = SubjectModelFactory(building=building, session=session)
    created = factory.create_and_refresh()

    response = public_client.get(f"{URL_PREFIX}/{created.id}")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_update_subject_with_admin_user(
    building: Building, session: Session, client: TestClient
) -> None:
    factory = SubjectModelFactory(building=building, session=session)
    subject = factory.create_and_refresh()

    request_factory = SubjectRequestFactory(building_ids=[must_be_int(building.id)])
    input = request_factory.update_input()

    response = client.put(f"{URL_PREFIX}/{subject.id}", json=input.model_dump())
    updated = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert updated["name"] == input.name
    assert updated["code"] == input.code


def test_update_subject_with_restricted_user(
    building: Building, session: Session, group: Group, restricted_client: TestClient
) -> None:
    factory = SubjectModelFactory(building=building, session=session)
    subject = factory.create_and_refresh()

    request_factory = SubjectRequestFactory(building_ids=[must_be_int(building.id)])
    input = request_factory.update_input()

    response = restricted_client.put(
        f"{URL_PREFIX}/{subject.id}", json=input.model_dump()
    )
    updated = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert updated["name"] == input.name
    assert updated["code"] == input.code


def test_update_subject_with_used_code(
    subject: Subject,
    building: Building,
    session: Session,
    group: Group,
    restricted_client: TestClient,
) -> None:
    factory = SubjectModelFactory(building=building, session=session)
    new_subject = factory.create_and_refresh()

    request_factory = SubjectRequestFactory(building_ids=[must_be_int(building.id)])
    input = request_factory.update_input(code=subject.code)

    response = restricted_client.put(
        f"{URL_PREFIX}/{new_subject.id}", json=input.model_dump()
    )
    assert response.status_code == status.HTTP_409_CONFLICT


def test_update_subject_adding_building_without_access(
    building: Building,
    group: Group,
    admin_user: User,
    session: Session,
    restricted_client: TestClient,
) -> None:
    other_building = BuildingModelFactory(admin_user, session).create_and_refresh()
    subject = SubjectModelFactory(
        building=building, session=session
    ).create_and_refresh()

    request_factory = SubjectRequestFactory(
        building_ids=[must_be_int(building.id), must_be_int(other_building.id)]
    )
    input = request_factory.update_input()

    response = restricted_client.put(
        f"{URL_PREFIX}/{subject.id}", json=input.model_dump()
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN
    session.refresh(subject)
    assert [b.id for b in subject.buildings] == [building.id]


def test_update_shared_subject_removing_building_without_access(
    building: Building,
    group: Group,
    admin_user: User,
    session: Session,
    restricted_client: TestClient,
) -> None:
    other_building = BuildingModelFactory(admin_user, session).create_and_refresh()
    subject = SubjectModelFactory(
        building=building, session=session
    ).create_and_refresh(buildings=[building, other_building])

    request_factory = SubjectRequestFactory(building_ids=[must_be_int(building.id)])
    input = request_factory.update_input()

    response = restricted_client.put(
        f"{URL_PREFIX}/{subject.id}", json=input.model_dump()
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN
    session.refresh(subject)
    assert {b.id for b in subject.buildings} == {building.id, other_building.id}


def test_update_shared_subject_keeping_other_buildings(
    building: Building,
    group: Group,
    admin_user: User,
    session: Session,
    restricted_client: TestClient,
) -> None:
    other_building = BuildingModelFactory(admin_user, session).create_and_refresh()
    subject = SubjectModelFactory(
        building=building, session=session
    ).create_and_refresh(buildings=[building, other_building])

    request_factory = SubjectRequestFactory(
        building_ids=[must_be_int(building.id), must_be_int(other_building.id)]
    )
    input = request_factory.update_input()

    response = restricted_client.put(
        f"{URL_PREFIX}/{subject.id}", json=input.model_dump()
    )

    assert response.status_code == status.HTTP_200_OK
    assert set(response.json()["building_ids"]) == {building.id, other_building.id}


def test_update_subject_with_common_user(
    building: Building, session: Session, common_client: TestClient
) -> None:
    factory = SubjectModelFactory(building=building, session=session)
    subject = factory.create_and_refresh()

    request_factory = SubjectRequestFactory(building_ids=[must_be_int(building.id)])
    input = request_factory.update_input()

    response = common_client.put(f"{URL_PREFIX}/{subject.id}", json=input.model_dump())

    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_update_subject_with_public_user(
    building: Building, session: Session, public_client: TestClient
) -> None:
    factory = SubjectModelFactory(building=building, session=session)
    subject = factory.create_and_refresh()

    request_factory = SubjectRequestFactory(building_ids=[must_be_int(building.id)])
    input = request_factory.update_input()

    response = public_client.put(f"{URL_PREFIX}/{subject.id}", json=input.model_dump())

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_delete_subject_with_admin_user(
    building: Building, session: Session, client: TestClient
) -> None:
    factory = SubjectModelFactory(building=building, session=session)
    subject = factory.create_and_refresh()

    response = client.delete(f"{URL_PREFIX}/{subject.id}")
    assert response.status_code == status.HTTP_204_NO_CONTENT

    response = client.get(f"{URL_PREFIX}/{subject.id}")
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_delete_subject_with_restricted_user(
    building: Building, session: Session, group: Group, restricted_client: TestClient
) -> None:
    factory = SubjectModelFactory(building=building, session=session)
    subject = factory.create_and_refresh()

    response = restricted_client.delete(f"{URL_PREFIX}/{subject.id}")
    assert response.status_code == status.HTTP_204_NO_CONTENT

    response = restricted_client.get(f"{URL_PREFIX}/{subject.id}")
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_delete_subject_with_common_user(
    building: Building, session: Session, common_client: TestClient
) -> None:
    factory = SubjectModelFactory(building=building, session=session)
    subject = factory.create_and_refresh()

    response = common_client.delete(
        f"{URL_PREFIX}/{subject.id}",
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_delete_subject_with_public_user(
    building: Building, session: Session, public_client: TestClient
) -> None:
    factory = SubjectModelFactory(building=building, session=session)
    subject = factory.create_and_refresh()

    response = public_client.delete(
        f"{URL_PREFIX}/{subject.id}",
    )

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


# ---------------------------------------------------------------------------
# Crawler (Jupiter/Janus) — the external crawler is mocked, no network access.
# ---------------------------------------------------------------------------


def _crawled_subject(code: str, class_codes: list[str], name: str) -> Subject:
    subject = Subject(**{**SubjectBaseFactory().get_base_defaults(), "code": code})
    subject.name = name
    subject.classes = [
        Class(**{**ClassBaseFactory().get_base_defaults(), "code": class_code})
        for class_code in class_codes
    ]
    return subject


def _mock_crawler(
    monkeypatch: pytest.MonkeyPatch,
    crawler: type[JupiterCrawler] | type[JanusCrawler],
    class_codes: list[str],
    name: str = "Nome vindo do Júpiter",
) -> list[str]:
    calls: list[str] = []

    async def fake_crawl(
        subject_code: str,
        calendars: list[Calendar] = [],
        page_content: bytes | None = None,
    ) -> Subject:
        calls.append(subject_code)
        return _crawled_subject(subject_code, class_codes, name)

    monkeypatch.setattr(crawler, "crawl_subject_static", fake_crawl)
    return calls


def test_crawl_subject_counts_only_current_offering_classes(
    building: Building,
    group: Group,
    session: Session,
    restricted_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing = SubjectModelFactory(
        building=building, session=session
    ).create_and_refresh()
    class_factory = ClassModelFactory(subject=existing, session=session)
    # Previous offerings (class codes carry the year/semester)
    class_factory.create_and_refresh(code="2025105")
    class_factory.create_and_refresh(code="2026101")
    # Current offering, already registered
    class_factory.create_and_refresh(code="2027101")
    _mock_crawler(monkeypatch, JupiterCrawler, ["2027101", "2027102", "2027103"])

    response = restricted_client.post(
        f"{URL_PREFIX}/crawl",
        json={"subject_codes": [existing.code], "calendar_ids": [], "type": "jupiter"},
        headers={"building-id": str(building.id)},
    )
    data = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert data["failed"] == []
    assert data["sucess"] == [
        f"{existing.code} - dados da disciplina atualizados; "
        "2 turmas novas cadastradas, 1 já estavam cadastradas"
    ]
    session.refresh(existing)
    assert sorted(c.code for c in existing.classes) == [
        "2025105",
        "2026101",
        "2027101",
        "2027102",
        "2027103",
    ]


def test_crawl_subject_only_creates_subject_without_classes(
    building: Building,
    group: Group,
    session: Session,
    restricted_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_crawler(monkeypatch, JupiterCrawler, ["2027101", "2027102"])

    response = restricted_client.post(
        f"{URL_PREFIX}/crawl",
        json={
            "subject_codes": ["PCC3100"],
            "type": "jupiter",
            "include_classes": False,
        },
        headers={"building-id": str(building.id)},
    )
    data = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert data["sucess"] == [
        f"PCC3100 - disciplina cadastrada no prédio {building.name}"
    ]
    response = restricted_client.get(URL_PREFIX)
    created = next(s for s in response.json() if s["code"] == "PCC3100")
    assert created["building_ids"] == [building.id]
    assert session.get(Subject, created["id"]).classes == []  # type: ignore[union-attr]


def test_crawl_subject_only_adds_existing_subject_to_building(
    building: Building,
    group: Group,
    admin_user: User,
    session: Session,
    restricted_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other_building = BuildingModelFactory(admin_user, session).create_and_refresh()
    existing = SubjectModelFactory(
        building=other_building, session=session
    ).create_and_refresh()
    ClassModelFactory(subject=existing, session=session).create_and_refresh(
        code="2027101"
    )
    _mock_crawler(monkeypatch, JupiterCrawler, ["2027101", "2027102"], name="Novo nome")

    response = restricted_client.post(
        f"{URL_PREFIX}/crawl",
        json={
            "subject_codes": [existing.code],
            "type": "jupiter",
            "include_classes": False,
        },
        headers={"building-id": str(building.id)},
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["sucess"] == [
        f"{existing.code} - disciplina adicionada ao prédio {building.name}"
    ]
    session.refresh(existing)
    assert {b.id for b in existing.buildings} == {other_building.id, building.id}
    assert existing.name == "Novo nome"
    assert [c.code for c in existing.classes] == ["2027101"]


def test_crawl_subject_with_janus_uses_janus_crawler(
    building: Building,
    group: Group,
    restricted_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jupiter_calls = _mock_crawler(monkeypatch, JupiterCrawler, [])
    janus_calls = _mock_crawler(monkeypatch, JanusCrawler, [])

    response = restricted_client.post(
        f"{URL_PREFIX}/crawl",
        json={"subject_codes": ["PEF5737"], "type": "janus", "include_classes": False},
        headers={"building-id": str(building.id)},
    )

    assert response.status_code == status.HTTP_200_OK
    assert janus_calls == ["PEF5737"]
    assert jupiter_calls == []


def test_update_crawl_matches_only_current_offering_classes(
    building: Building,
    group: Group,
    session: Session,
    restricted_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing = SubjectModelFactory(
        building=building, session=session
    ).create_and_refresh()
    class_factory = ClassModelFactory(subject=existing, session=session)
    old_class = class_factory.create_and_refresh(code="2026101", vacancies=10)
    current = class_factory.create_and_refresh(code="2027101", vacancies=10)
    janus_calls = _mock_crawler(monkeypatch, JanusCrawler, ["2027101", "2027102"])
    jupiter_calls = _mock_crawler(monkeypatch, JupiterCrawler, [])

    response = restricted_client.patch(
        f"{URL_PREFIX}/crawl",
        json={"subject_codes": [existing.code], "type": "janus"},
    )
    data = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert janus_calls == [existing.code]
    assert jupiter_calls == []
    assert data["failed"] == []
    assert data["sucess"] == [
        f"{existing.code} - 1 turmas atualizadas, 1 turmas do oferecimento atual "
        "ainda não cadastradas (use Importar para cadastrá-las)"
    ]
    session.refresh(old_class)
    session.refresh(current)
    assert old_class.code == "2026101"
    assert old_class.vacancies == 10
    assert current.code == "2027101"


def test_update_crawl_subject_from_building_without_access(
    group: Group,
    admin_user: User,
    session: Session,
    restricted_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other_building = BuildingModelFactory(admin_user, session).create_and_refresh()
    other = SubjectModelFactory(
        building=other_building, session=session
    ).create_and_refresh()
    name = other.name
    calls = _mock_crawler(monkeypatch, JupiterCrawler, [], name="Outro nome")

    response = restricted_client.patch(
        f"{URL_PREFIX}/crawl",
        json={"subject_codes": [other.code], "type": "jupiter"},
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert calls == []
    session.refresh(other)
    assert other.name == name


def test_update_crawl_with_one_subject_without_access_updates_none(
    subject: Subject,
    group: Group,
    admin_user: User,
    session: Session,
    restricted_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other_building = BuildingModelFactory(admin_user, session).create_and_refresh()
    other = SubjectModelFactory(
        building=other_building, session=session
    ).create_and_refresh()
    calls = _mock_crawler(monkeypatch, JupiterCrawler, [])

    response = restricted_client.patch(
        f"{URL_PREFIX}/crawl",
        json={"subject_codes": [subject.code, other.code], "type": "jupiter"},
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert calls == []


def test_update_crawl_shared_subject_with_restricted_user(
    building: Building,
    group: Group,
    admin_user: User,
    session: Session,
    restricted_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other_building = BuildingModelFactory(admin_user, session).create_and_refresh()
    shared = SubjectModelFactory(
        building=other_building, session=session
    ).create_and_refresh(buildings=[other_building, building])
    _mock_crawler(monkeypatch, JupiterCrawler, [], name="Nome atualizado")

    response = restricted_client.patch(
        f"{URL_PREFIX}/crawl",
        json={"subject_codes": [shared.code], "type": "jupiter"},
    )

    assert response.status_code == status.HTTP_200_OK
    session.refresh(shared)
    assert shared.name == "Nome atualizado"


def test_update_crawl_with_admin_user(
    group: Group,
    admin_user: User,
    session: Session,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other_building = BuildingModelFactory(admin_user, session).create_and_refresh()
    other = SubjectModelFactory(
        building=other_building, session=session
    ).create_and_refresh()
    _mock_crawler(monkeypatch, JupiterCrawler, [])

    response = client.patch(
        f"{URL_PREFIX}/crawl",
        json={"subject_codes": [other.code], "type": "jupiter"},
    )

    assert response.status_code == status.HTTP_200_OK


def test_update_crawl_with_common_user(
    subject: Subject, common_client: TestClient
) -> None:
    response = common_client.patch(
        f"{URL_PREFIX}/crawl",
        json={"subject_codes": [subject.code], "type": "jupiter"},
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_crawl_cleans_subject_codes(
    building: Building,
    group: Group,
    restricted_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _mock_crawler(monkeypatch, JupiterCrawler, [])

    response = restricted_client.post(
        f"{URL_PREFIX}/crawl",
        json={
            "subject_codes": [" mac2166 ", "", "  ", "MAC2166", "PCC3100"],
            "type": "jupiter",
            "include_classes": False,
        },
        headers={"building-id": str(building.id)},
    )

    assert response.status_code == status.HTTP_200_OK
    assert calls == ["MAC2166", "PCC3100"]
    assert response.json()["codes"] == ["MAC2166", "PCC3100"]


def test_crawl_with_only_empty_subject_codes(
    building: Building, group: Group, restricted_client: TestClient
) -> None:
    response = restricted_client.post(
        f"{URL_PREFIX}/crawl",
        json={"subject_codes": ["", " "], "type": "jupiter"},
        headers={"building-id": str(building.id)},
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_update_crawl_with_only_empty_subject_codes(
    group: Group, restricted_client: TestClient
) -> None:
    response = restricted_client.patch(
        f"{URL_PREFIX}/crawl", json={"subject_codes": [""], "type": "jupiter"}
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_crawl_never_saves_empty_professors(
    building: Building,
    group: Group,
    session: Session,
    restricted_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_crawl(
        subject_code: str,
        calendars: list[Calendar] = [],
        page_content: bytes | None = None,
    ) -> Subject:
        subject = _crawled_subject(subject_code, ["2027101", "2027102"], "Nome")
        subject.professors = ["", " Ana Souza ", "Ana Souza", "  "]
        subject.classes[0].professors = [""]
        subject.classes[1].professors = [" Beto Lima", ""]
        return subject

    monkeypatch.setattr(JupiterCrawler, "crawl_subject_static", fake_crawl)

    response = restricted_client.post(
        f"{URL_PREFIX}/crawl",
        json={"subject_codes": ["PCC3100"], "type": "jupiter"},
        headers={"building-id": str(building.id)},
    )

    assert response.status_code == status.HTTP_200_OK
    created = next(
        s for s in restricted_client.get(URL_PREFIX).json() if s["code"] == "PCC3100"
    )
    subject = session.get(Subject, created["id"])
    assert subject is not None
    assert subject.professors == ["Ana Souza"]
    assert sorted((c.code, c.professors) for c in subject.classes) == [
        ("2027101", []),
        ("2027102", ["Beto Lima"]),
    ]
