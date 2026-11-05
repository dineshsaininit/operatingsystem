import io
from datetime import date, timedelta

import pytest
from docx import Document
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app import llm
from app.config import database_url
from app.db import Base, engine
from app.main import app
from app.schemas import TaskDraft

client = TestClient(app)
MONDAY = date(2026, 11, 2)


@pytest.fixture(autouse=True)
def clean_db(monkeypatch):
    # Tests never call a live AI. By default it gives no answer, like an outage.
    monkeypatch.setattr("app.planning.choose_substitute_roles", lambda items, roles: {})
    assert engine.url.get_backend_name() == "sqlite"  # Never wipe a real database.
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    client.cookies.clear()
    assert client.post("/api/login", json={"username": "boss", "password": "boss-password"}).status_code == 200


def person(name="Asha", role="Backend", hours=8):
    return client.post("/api/people", json={
        "name": name, "role": role, "hours_per_day": hours,
        "username": name.lower(), "password": "password-1",
    }).json()


def tasks(*items):
    return client.post("/api/tasks", json=[{
        "title": t[0], "required_role": t[1], "estimated_hours": t[2],
        "deadline": (MONDAY + timedelta(days=t[3])).isoformat(),
    } for t in items]).json()


def plan():
    return client.post("/api/plan", json={"start_date": MONDAY.isoformat()}).json()


def test_plan_splits_work_fairly_and_reports_it():
    person("Asha"), person("Ben")
    person("Cleo", "Designer", 4)
    tasks(("A", "Backend", 8, 4), ("B", "Backend", 8, 4), ("C", "backend", 8, 4), ("D", "Backend", 8, 4),
          ("E", "Designer", 4, 4))
    view = plan()
    assert view["summary"] == {"on_time": 5, "late": 0, "unscheduled": 0, "pending": 5}
    backend = next(w for w in view["workload"] if w["role"] == "Backend")
    assert [p["assigned_hours"] for p in backend["people"]] == [16, 16]
    assert [p["fair_share_hours"] for p in backend["people"]] == [16, 16]


def test_late_task_is_explained():
    person("Asha")
    tasks(("Too big", "Backend", 80, 1))
    row = plan()["tasks"][0]
    assert row["status"] == "late"
    assert row["days_late"] > 0
    assert "Backend" in row["reason"]


def test_task_with_no_matching_role_goes_to_the_role_the_ai_chose(monkeypatch):
    seen = {}

    def choose(items, roles):
        seen.update(items=items, roles=roles)
        return {items[0]["id"]: "Designer"}

    monkeypatch.setattr("app.planning.choose_substitute_roles", choose)
    person("Asha"), person("Cleo", "Designer")
    tasks(("Contract", "Legal", 4, 4), ("Login", "Backend", 4, 4))
    view = plan()

    assert seen["roles"] == ["Backend", "Designer"]
    assert [i["title"] for i in seen["items"]] == ["Contract"]
    row = next(r for r in view["tasks"] if r["title"] == "Contract")
    assert (row["status"], row["owner"]) == ("on_time", "Cleo")
    assert "Legal" in row["note"] and "Designer" in row["note"]
    assert view["summary"]["unscheduled"] == 0
    designer = next(w for w in view["workload"] if w["role"] == "Designer")
    assert designer["people"][0]["assigned_hours"] == 4


def test_every_task_is_assigned_when_the_ai_gives_no_answer():
    person("Asha"), person("Cleo", "Designer")
    tasks(("Busy", "Backend", 30, 11), ("Contract", "Legal", 4, 4), ("Tax", "Finance", 4, 4))
    view = plan()
    assert view["summary"]["unscheduled"] == 0
    rows = {r["title"]: r for r in view["tasks"]}
    # Backend is already busy, so the role with spare time takes these.
    assert rows["Contract"]["owner"] == rows["Tax"]["owner"] == "Cleo"


def test_substitute_choice_is_remembered(monkeypatch):
    calls = []

    def choose(items, roles):
        calls.append(items)
        return {items[0]["id"]: "Designer"}

    monkeypatch.setattr("app.planning.choose_substitute_roles", choose)
    person("Asha"), person("Cleo", "Designer")
    tasks(("Contract", "Legal", 4, 4))
    plan(), plan()
    assert len(calls) == 1


def test_real_role_takes_over_once_someone_has_it(monkeypatch):
    monkeypatch.setattr("app.planning.choose_substitute_roles", lambda items, roles: {items[0]["id"]: "Backend"})
    person("Asha")
    tasks(("Contract", "Legal", 4, 4))
    assert plan()["tasks"][0]["owner"] == "Asha"
    person("Lee", "Legal")
    row = plan()["tasks"][0]
    assert row["owner"] == "Lee"
    assert row["note"] == ""


def test_changing_a_tasks_role_forgets_the_old_substitute(monkeypatch):
    calls = []

    def choose(items, roles):
        calls.append(items)
        return {item["id"]: "Backend" for item in items}

    monkeypatch.setattr("app.planning.choose_substitute_roles", choose)
    person("Asha")
    task = tasks(("Contract", "Legal", 4, 4))[0]
    plan()
    client.put(f"/api/tasks/{task['id']}", json={**task, "required_role": "Finance"})
    plan()
    assert len(calls) == 2


def test_started_substitute_task_stays_with_its_owner_if_the_choice_changes():
    person("Asha"), person("Cleo", "Designer")
    tasks(("Contract", "Legal", 16, 11))
    view = plan()
    first = view["assignments"][0]
    client.patch(f"/api/assignments/{first['id']}", json={"done": True})
    tasks(("Filler", "Backend" if first["person_id"] != view["people"][0]["id"] else "Designer", 60, 30))
    view = plan()
    blocks = [a for a in view["assignments"] if a["task_id"] == first["task_id"]]
    assert {a["person_id"] for a in blocks} == {first["person_id"]}


def test_team_member_is_told_when_a_task_is_outside_their_role():
    asha = person("Asha")
    tasks(("Contract", "Legal", 4, 4), ("Login", "Backend", 4, 4))
    plan()
    member = TestClient(app)
    member.post("/api/login", json={"username": "asha", "password": "password-1"})
    items = {t["title"]: t for day in member.get("/api/my/schedule").json()["days"] for t in day["tasks"]}
    assert asha["username"] == "asha"
    assert items["Contract"]["outside_role"] == "Legal"
    assert items["Login"]["outside_role"] is None


def test_tasks_wait_only_when_the_team_is_empty():
    tasks(("Contract", "Legal", 4, 4))
    row = plan()["tasks"][0]
    assert row["status"] == "unscheduled"
    assert "Team tab" in row["reason"]


@pytest.mark.parametrize("reply,expected", [
    ('{"choices": [{"id": 1, "role": "backend"}, {"id": 2, "role": "Legal"}, {"id": 9, "role": "Backend"}]}',
     {1: "Backend"}),
    ('{"choices": "nonsense"}', {}),
    ('{"other": []}', {}),
    ('[]', {}),
])
def test_ai_role_choices_are_checked_against_the_team(monkeypatch, reply, expected):
    monkeypatch.setattr(llm, "_complete", lambda *_, **__: reply)
    items = [{"id": 1, "title": "A", "description": "", "role": "Legal"},
             {"id": 2, "title": "B", "description": "", "role": "Tax"}]
    assert llm.choose_substitute_roles(items, ["Backend"]) == expected


def test_ai_outage_does_not_stop_role_choice(monkeypatch):
    def fail(*_, **__):
        raise llm.LLMError("down")

    monkeypatch.setattr(llm, "_complete", fail)
    assert llm.choose_substitute_roles([{"id": 1, "title": "A", "description": "", "role": "X"}], ["Y"]) == {}


def test_ticking_all_blocks_finishes_the_task():
    person()
    tasks(("Long", "Backend", 12, 4))
    blocks = plan()["assignments"]
    assert len(blocks) == 2
    client.patch(f"/api/assignments/{blocks[0]['id']}", json={"done": True})
    view = client.patch(f"/api/assignments/{blocks[1]['id']}", json={"done": True}).json()
    assert view["summary"]["pending"] == 0
    assert client.get("/api/tasks").json()[0]["done"] is True


def test_replanning_keeps_finished_work_and_owner():
    asha, ben = person("Asha"), person("Ben")
    tasks(("Long", "Backend", 16, 11), ("Other", "Backend", 16, 11))
    view = plan()
    block = view["assignments"][0]
    client.patch(f"/api/assignments/{block['id']}", json={"done": True})
    view = client.post("/api/plan", json={"start_date": (MONDAY + timedelta(days=1)).isoformat()}).json()
    row = next(r for r in view["tasks"] if r["id"] == block["task_id"])
    assert row["remaining_hours"] == 8
    assert {a["person_id"] for a in view["assignments"] if a["task_id"] == block["task_id"]} == {block["person_id"]}
    assert {asha["id"], ben["id"]} == {a["person_id"] for a in view["assignments"]}


def test_removing_person_frees_their_open_work_and_keeps_finished_hours():
    asha = person("Asha")
    tasks(("Long", "Backend", 16, 11))
    block = plan()["assignments"][0]
    client.patch(f"/api/assignments/{block['id']}", json={"done": True})
    assert client.delete(f"/api/people/{asha['id']}").status_code == 204
    ben = person("Ben")
    view = plan()
    assert view["tasks"][0]["remaining_hours"] == 8
    assert {a["person_id"] for a in view["assignments"]} == {ben["id"]}


def test_marking_task_done_removes_its_plan():
    person()
    task = tasks(("One", "Backend", 4, 4))[0]
    plan()
    client.put(f"/api/tasks/{task['id']}", json={**task, "done": True})
    assert client.get("/api/plan").json()["assignments"] == []


def test_editing_hours_is_flagged_until_replanned():
    person()
    task = tasks(("One", "Backend", 4, 4))[0]
    plan()
    client.put(f"/api/tasks/{task['id']}", json={**task, "estimated_hours": 8})
    assert client.get("/api/plan").json()["tasks"][0]["status"] == "unscheduled"


@pytest.mark.parametrize("body", [
    {"name": "", "role": "x", "hours_per_day": 8},
    {"name": "x", "role": "x", "hours_per_day": 0},
    {"name": "x", "role": "x", "hours_per_day": 25},
    {"name": "x", "role": "x", "hours_per_day": 8, "work_days": []},
    {"name": "x", "role": "x", "hours_per_day": 8, "work_days": [7]},
    {"name": "x", "role": "x", "hours_per_day": 8, "username": "a b"},
    {"name": "x", "role": "x", "hours_per_day": 8, "password": "short"},
])
def test_bad_person_is_rejected(body):
    full = {"username": "valid", "password": "password-1", **body}
    assert client.post("/api/people", json=full).status_code == 422


def docx_bytes():
    document = Document()
    document.add_paragraph("Intro text")
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Build login"
    table.rows[0].cells[1].text = "Backend"
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def xlsx_bytes():
    workbook = Workbook()
    workbook.active.append(["Build login", "Backend", 8])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


@pytest.mark.parametrize("name,data", [
    ("t.docx", docx_bytes()), ("t.xlsx", xlsx_bytes()), ("t.txt", b"Build login Backend"),
    ("t.csv", b"Build login,Backend\n"),
])
def test_upload_reads_text_from_each_format(monkeypatch, name, data):
    seen = {}

    def fake(text, roles):
        seen["text"] = text
        return [TaskDraft(title="Build login")]

    monkeypatch.setattr("app.main.extract_tasks", fake)
    response = client.post("/api/extract/file", files={"file": (name, data)})
    assert response.status_code == 200
    assert "Build login" in seen["text"] and "Backend" in seen["text"]


@pytest.mark.parametrize("name,data", [
    ("t.exe", b"x"), ("t.pdf", b"not a pdf"), ("t.txt", b"   "), ("t.txt", b"x" * (10 * 1024 * 1024 + 1)),
])
def test_bad_upload_gets_clear_error(name, data):
    response = client.post("/api/extract/file", files={"file": (name, data)})
    assert response.status_code == 400
    assert response.json()["detail"]


def test_extraction_cleans_and_merges_llm_output(monkeypatch):
    replies = iter([
        '{"tasks": [{"title": "Login", "required_role": "BACKEND", "estimated_hours": 5, "deadline": "2026-11-20"},'
        ' {"title": "No hours", "required_role": "Backend", "estimated_hours": -3},'
        ' {"required_role": "Backend"}]}',
        '{"tasks": [{"title": "login", "required_role": "Backend"}, {"title": "Logo", "required_role": "Art"}]}',
    ])
    monkeypatch.setattr(llm, "_complete", lambda *_: next(replies))
    drafts = llm.extract_tasks("a" * 12_000 + "\n" + "b" * 100, ["Backend"], MONDAY)
    assert [(d.title, d.required_role) for d in drafts] == [("Login", "Backend"), ("Logo", "Art")]


def test_prompt_calendar_has_correct_weekdays():
    prompt = llm.build_system_prompt(["Backend"], date(2026, 11, 4))  # a Wednesday
    assert "This week: Mon 2026-11-02" in prompt
    assert "Fri 2026-11-06" in prompt
    assert "Next week: Mon 2026-11-09" in prompt
    assert "Fri 2026-11-13" in prompt


def test_provider_failure_falls_through(monkeypatch):
    calls = []

    def post(url, **_):
        calls.append(url)
        request = llm.httpx.Request("POST", url)
        if len(calls) == 1:
            return llm.httpx.Response(429, request=request)
        return llm.httpx.Response(200, request=request, json={
            "choices": [{"message": {"content": '{"tasks": []}'}}]})

    monkeypatch.setenv("GROQ_API_KEY", "x")
    monkeypatch.setenv("MISTRAL_API_KEY", "x")
    monkeypatch.setattr(llm.httpx, "post", post)
    assert llm._complete("system", "text") == '{"tasks": []}'
    assert len(calls) == 2


@pytest.mark.parametrize("raw,expected", [
    ("postgresql://u:p@ep-x.neon.tech/db?sslmode=require&channel_binding=require",
     "postgresql+psycopg://u:p@ep-x.neon.tech/db?sslmode=require&channel_binding=require"),
    ("postgres://u:p@h/db", "postgresql+psycopg://u:p@h/db"),
    ("psql 'postgresql://u:p@h/db?sslmode=require'", "postgresql+psycopg://u:p@h/db?sslmode=require"),
])
def test_neon_url_forms(monkeypatch, raw, expected):
    monkeypatch.setenv("DATABASE_URL", raw)
    assert database_url() == expected
