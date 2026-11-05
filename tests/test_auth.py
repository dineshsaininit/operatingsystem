from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text

from app import auth, db as db_module
from app.db import Base, SessionLocal, engine, ensure_schema
from app.main import admin as admin_router
from app.main import app
from app.main import my as my_router
from app.models import LoginSession, Person

MONDAY = date.today() - timedelta(days=date.today().weekday())
ADMIN = {"username": "boss", "password": "boss-password"}


def browser():
    return TestClient(app)


@pytest.fixture(autouse=True)
def clean_db():
    assert engine.url.get_backend_name() == "sqlite"
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    auth._failures.clear()


@pytest.fixture
def admin():
    client = browser()
    assert client.post("/api/login", json=ADMIN).status_code == 200
    return client


def add_person(admin, name, password="password-1", role="Backend"):
    response = admin.post("/api/people", json={
        "name": name, "role": role, "hours_per_day": 8,
        "username": name.lower(), "password": password,
    })
    assert response.status_code == 201
    return response.json()


def sign_in(name, password="password-1"):
    client = browser()
    response = client.post("/api/login", json={"username": name, "password": password})
    assert response.status_code == 200
    return client


def plan_two_people(admin):
    asha, ben = add_person(admin, "Asha"), add_person(admin, "Ben")
    admin.post("/api/tasks", json=[
        {"title": title, "required_role": "Backend", "estimated_hours": 8,
         "deadline": (MONDAY + timedelta(days=11)).isoformat(), "description": "details"}
        for title in ("Alpha", "Beta")
    ])
    view = admin.post("/api/plan", json={"start_date": MONDAY.isoformat()}).json()
    return asha, ben, view


ADMIN_ROUTES = [
    ("get", "/api/status"), ("get", "/api/people"), ("post", "/api/people"),
    ("put", "/api/people/1"), ("delete", "/api/people/1"), ("get", "/api/tasks"),
    ("post", "/api/tasks"), ("put", "/api/tasks/1"), ("delete", "/api/tasks/1"),
    ("post", "/api/extract/text"), ("post", "/api/extract/file"), ("get", "/api/plan"),
    ("post", "/api/plan"), ("patch", "/api/assignments/1"),
    ("get", "/api/reports/today.pdf"), ("get", "/api/reports/all.pdf"),
]


def test_route_list_above_covers_every_admin_route():
    def pairs(routes):
        return {(method.lower(), route.path) for route in routes
                for method in getattr(route, "methods", None) or ()
                if getattr(route, "path", "").startswith("/api/")}

    # Anything added directly to the app is reachable without signing in.
    assert pairs(app.routes) == {("post", "/api/login"), ("post", "/api/logout"), ("get", "/api/me")}
    assert pairs(admin_router.routes) == {
        (m, p.replace("/1", "/{person_id}") if "people/" in p else
         p.replace("/1", "/{task_id}") if "tasks/" in p else
         p.replace("/1", "/{assignment_id}")) for m, p in ADMIN_ROUTES}
    assert {path for _, path in pairs(my_router.routes)} == {
        "/api/my/schedule", "/api/my/assignments/{assignment_id}", "/api/my/password"}


@pytest.mark.parametrize("method,path", ADMIN_ROUTES)
def test_admin_routes_refuse_visitors_and_team_members(admin, method, path):
    add_person(admin, "Asha")
    assert getattr(browser(), method)(path).status_code == 401
    assert getattr(sign_in("asha"), method)(path).status_code == 403


@pytest.mark.parametrize("method,path", [
    ("get", "/api/my/schedule"), ("patch", "/api/my/assignments/1"), ("post", "/api/my/password"),
])
def test_my_routes_refuse_visitors(method, path):
    assert getattr(browser(), method)(path).status_code == 401


def test_api_docs_are_not_public():
    client = browser()
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_team_member_sees_only_their_own_tasks(admin):
    asha, ben, view = plan_two_people(admin)
    owner_of = {a["title"]: a["person_id"] for a in view["assignments"]}
    assert set(owner_of.values()) == {asha["id"], ben["id"]}

    schedule = sign_in("asha").get("/api/my/schedule").json()
    titles = {t["title"] for day in schedule["days"] for t in day["tasks"]}
    assert titles == {title for title, pid in owner_of.items() if pid == asha["id"]}
    assert schedule["days"][0]["date"] == MONDAY.isoformat()
    assert schedule["days"][0]["tasks"][0]["description"] == "details"
    assert "Ben" not in str(schedule) and "Asha" in str(schedule)


def test_team_member_can_tick_their_own_block_only(admin):
    asha, _, view = plan_two_people(admin)
    mine = next(a for a in view["assignments"] if a["person_id"] == asha["id"])
    theirs = next(a for a in view["assignments"] if a["person_id"] != asha["id"])
    client = sign_in("asha")

    assert client.patch(f"/api/my/assignments/{theirs['id']}", json={"done": True}).status_code == 404
    assert client.patch(f"/api/my/assignments/99999", json={"done": True}).status_code == 404
    result = client.patch(f"/api/my/assignments/{mine['id']}", json={"done": True})
    assert result.status_code == 200
    assert result.json()["days"][0]["tasks"][0]["done"] is True
    assert admin.get("/api/plan").json()["summary"]["pending"] == 1
    client.patch(f"/api/my/assignments/{mine['id']}", json={"done": False})
    assert admin.get("/api/plan").json()["summary"]["pending"] == 2


def test_passwords_are_hashed_and_never_returned(admin):
    person = add_person(admin, "Asha", "secret-password")
    assert "password" not in str(person)
    assert "password_hash" not in str(admin.get("/api/people").json())
    with SessionLocal() as db:
        stored = db.scalar(select(Person.password_hash))
    assert "secret-password" not in stored and stored.startswith("scrypt$")
    assert auth.verify_password("secret-password", stored)
    assert not auth.verify_password("wrong", stored)
    assert not auth.verify_password("x", "not-a-hash")


def test_session_cookie_is_protected_and_token_is_not_stored():
    client = browser()
    response = client.post("/api/login", json=ADMIN)
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie
    token = client.cookies[auth.COOKIE_NAME]
    with SessionLocal() as db:
        assert db.get(LoginSession, token) is None
        assert db.get(LoginSession, auth._token_hash(token)) is not None


def test_wrong_logins_fail_the_same_way(admin):
    add_person(admin, "Asha")
    client = browser()
    for username, password in [("asha", "nope-nope"), ("nobody", "nope-nope"), ("boss", "nope-nope")]:
        response = client.post("/api/login", json={"username": username, "password": password})
        assert (response.status_code, response.json()["detail"]) == (401, "Wrong username or password.")


def test_username_is_not_case_sensitive(admin):
    add_person(admin, "Asha")
    assert browser().post("/api/login", json={"username": " ASHA ", "password": "password-1"}).status_code == 200


def test_repeated_failures_lock_the_account_for_a_while(admin):
    add_person(admin, "Asha")
    client = browser()
    for _ in range(auth.MAX_FAILURES):
        assert client.post("/api/login", json={"username": "asha", "password": "wrong-one"}).status_code == 401
    good = {"username": "asha", "password": "password-1"}
    assert client.post("/api/login", json=good).status_code == 429
    auth._failures["asha"] = (auth.MAX_FAILURES, auth.time.monotonic() - auth.LOCKOUT_SECONDS - 1)
    assert client.post("/api/login", json=good).status_code == 200


def test_person_with_no_login_cannot_sign_in():
    with SessionLocal() as db:
        db.add(Person(name="Old", role="x", hours_per_day=8))
        db.commit()
    assert browser().post("/api/login", json={"username": "old", "password": "password-1"}).status_code == 401


def test_admin_can_give_older_person_a_login(admin):
    with SessionLocal() as db:
        db.add(Person(name="Old", role="x", hours_per_day=8))
        db.commit()
    person = admin.get("/api/people").json()[0]
    assert person["username"] is None
    body = {**person, "password": "password-1"}
    assert admin.put(f"/api/people/{person['id']}", json=body).status_code == 400
    body["username"] = "old"
    assert admin.put(f"/api/people/{person['id']}", json=body).status_code == 200
    sign_in("old")


def test_admin_password_reset_signs_person_out(admin):
    person = add_person(admin, "Asha")
    client = sign_in("asha")
    admin.put(f"/api/people/{person['id']}", json={**person, "password": "new-password"})
    assert client.get("/api/my/schedule").status_code == 401
    assert browser().post("/api/login", json={"username": "asha", "password": "password-1"}).status_code == 401
    sign_in("asha", "new-password")


def test_editing_person_without_password_keeps_it(admin):
    person = add_person(admin, "Asha")
    client = sign_in("asha")
    admin.put(f"/api/people/{person['id']}", json={**person, "hours_per_day": 6})
    assert client.get("/api/my/schedule").json()["hours_per_day"] == 6
    sign_in("asha")


def test_person_changes_their_own_password(admin):
    add_person(admin, "Asha")
    here, elsewhere = sign_in("asha"), sign_in("asha")
    wrong = here.post("/api/my/password", json={"current_password": "bad", "new_password": "new-password"})
    assert wrong.status_code == 400
    change = {"current_password": "password-1", "new_password": "new-password"}
    assert here.post("/api/my/password", json=change).status_code == 204
    assert here.get("/api/my/schedule").status_code == 200
    assert elsewhere.get("/api/my/schedule").status_code == 401
    sign_in("asha", "new-password")


def test_removed_person_is_signed_out(admin):
    person = add_person(admin, "Asha")
    client = sign_in("asha")
    admin.delete(f"/api/people/{person['id']}")
    assert client.get("/api/my/schedule").status_code == 401


def test_logout_ends_the_session():
    client = browser()
    client.post("/api/login", json=ADMIN)
    token = client.cookies[auth.COOKIE_NAME]
    assert client.post("/api/logout").status_code == 204
    client.cookies.set(auth.COOKIE_NAME, token)
    assert client.get("/api/me").status_code == 401


def test_expired_session_is_refused():
    client = browser()
    client.post("/api/login", json=ADMIN)
    with SessionLocal() as db:
        db.scalar(select(LoginSession)).expires_at = auth._utc_now() - timedelta(minutes=1)
        db.commit()
    assert client.get("/api/me").status_code == 401


@pytest.mark.parametrize("username", ["asha", "BOSS"])
def test_duplicate_or_admin_username_is_refused(admin, username):
    add_person(admin, "Asha")
    response = admin.post("/api/people", json={
        "name": "X", "role": "Y", "hours_per_day": 8, "username": username, "password": "password-1",
    })
    assert response.status_code == 409


def test_cannot_rename_onto_another_username(admin):
    add_person(admin, "Asha")
    ben = add_person(admin, "Ben")
    assert admin.put(f"/api/people/{ben['id']}", json={**ben, "username": "asha"}).status_code == 409


def test_older_database_gains_login_columns_and_keeps_its_people(tmp_path, monkeypatch):
    old = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with old.begin() as conn:
        conn.execute(text("CREATE TABLE people (id INTEGER PRIMARY KEY, name VARCHAR(120), role VARCHAR(120), "
                          "hours_per_day FLOAT, work_days VARCHAR(20))"))
        conn.execute(text("INSERT INTO people VALUES (1, 'Old', 'x', 8, '0,1')"))
    monkeypatch.setattr(db_module, "engine", old)

    ensure_schema()
    ensure_schema()  # Safe to run on every start.

    with old.connect() as conn:
        assert {"username", "password_hash"} <= {c["name"] for c in inspect(conn).get_columns("people")}
        assert conn.execute(text("SELECT name, username FROM people")).all() == [("Old", None)]
        assert "login_sessions" in inspect(conn).get_table_names()
        assert "substitute_role" in {c["name"] for c in inspect(conn).get_columns("tasks")}


def test_older_tasks_table_gains_substitute_column_and_keeps_its_rows(tmp_path, monkeypatch):
    old = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Base.metadata.create_all(old)
    with old.begin() as conn:
        conn.execute(text("ALTER TABLE tasks DROP COLUMN substitute_role"))
        conn.execute(text("INSERT INTO tasks (title, description, required_role, estimated_hours, deadline, "
                          "priority, done, source) VALUES ('Old', '', 'x', 1, '2026-11-06', 2, 0, 'manual')"))
    monkeypatch.setattr(db_module, "engine", old)

    ensure_schema()

    with old.connect() as conn:
        assert conn.execute(text("SELECT title, substitute_role FROM tasks")).all() == [("Old", None)]
