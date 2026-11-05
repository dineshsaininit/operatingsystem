import io
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import select

from app.db import Base, SessionLocal, engine
from app.main import app
from app.models import Assignment, Person, Task
from app.reports import all_tasks_report_data, all_tasks_report_pdf, today_report_data, today_report_pdf

MONDAY = date(2026, 11, 2)
TUESDAY = MONDAY + timedelta(days=1)
FRIDAY = MONDAY + timedelta(days=4)


@pytest.fixture(autouse=True)
def clean_db():
    assert engine.url.get_backend_name() == "sqlite"
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


def add_person(db, name, role="Backend"):
    person = Person(name=name, role=role, hours_per_day=8)
    db.add(person)
    db.flush()
    return person


def add_task(db, title, hours=8, deadline=FRIDAY, role="Backend", done=False):
    task = Task(title=title, required_role=role, estimated_hours=hours, deadline=deadline, done=done)
    db.add(task)
    db.flush()
    return task


def block(db, task, person, day=MONDAY, hours=8, done=False):
    db.add(Assignment(task_id=task.id, person_id=person.id if person else None, work_date=day,
                      hours=hours, done=done))
    db.flush()


def pdf_text(content):
    assert content.startswith(b"%PDF")
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(content)).pages)


def test_today_report_counts_done_and_not_done(db):
    asha, ben = add_person(db, "Asha"), add_person(db, "Ben")
    one, two = add_task(db, "One"), add_task(db, "Two")
    block(db, one, asha, hours=3, done=True)
    block(db, two, asha, hours=5)
    block(db, two, ben, day=TUESDAY)  # Not today, so it stays out.
    data = today_report_data(db, MONDAY)

    a = next(p for p in data["people"] if p["name"] == "Asha")
    assert (a["planned_hours"], a["done_hours"], a["percent"]) == (8, 3, 38)
    assert {r["title"]: r["status"] for r in a["rows"]} == {"One": "Done", "Two": "Not done"}
    assert next(p for p in data["people"] if p["name"] == "Ben")["rows"] == []
    assert (data["planned_hours"], data["done_hours"]) == (8, 3)


def test_today_report_shows_unfinished_earlier_work_separately(db):
    asha = add_person(db, "Asha")
    task = add_task(db, "Old")
    block(db, task, asha, day=MONDAY, hours=4)
    block(db, task, asha, day=MONDAY, hours=2, done=True)  # Finished earlier: not shown.
    data = today_report_data(db, TUESDAY)
    person = data["people"][0]
    assert [r["status"] for r in person["rows"]] == ["Overdue"]
    assert (person["overdue_hours"], person["planned_hours"], person["percent"]) == (4, 0, 0)


def test_all_tasks_report_gives_each_task_the_right_status(db):
    asha = add_person(db, "Asha")
    finished = add_task(db, "Finished", hours=8, done=True)
    block(db, finished, asha, done=True)
    started = add_task(db, "Started", hours=8)
    block(db, started, asha, hours=3, done=True)
    block(db, started, asha, day=TUESDAY, hours=5)
    block(db, add_task(db, "Waiting", hours=4), asha, day=TUESDAY, hours=4)
    block(db, add_task(db, "Slipping", hours=4, deadline=MONDAY), asha, day=TUESDAY, hours=4)
    add_task(db, "Missed", hours=2, deadline=MONDAY - timedelta(days=1))
    add_task(db, "Unplaced", hours=2)

    data = all_tasks_report_data(db, MONDAY)
    person = data["people"][0]
    assert {r["title"]: r["status"] for r in person["rows"]} == {
        "Finished": "Completed", "Started": "In progress", "Waiting": "Not started", "Slipping": "Late"}
    assert {r["title"]: r["status"] for r in data["no_owner"]} == {"Missed": "Late", "Unplaced": "Not scheduled"}
    assert (person["completed"], person["in_progress"], person["not_started"], person["late"]) == (1, 1, 1, 1)
    assert (person["done_hours"], person["left_hours"], person["percent"]) == (11, 13, 46)
    assert data["totals"]["tasks"] == 6


def test_task_marked_done_by_admin_counts_as_fully_done(db):
    task = add_task(db, "Manual", hours=6, done=True)
    data = all_tasks_report_data(db, MONDAY)
    row = data["no_owner"][0]
    assert (row["status"], row["done_hours"], row["left_hours"]) == ("Completed", 6, 0)
    assert task.title == row["title"]


def test_removed_persons_finished_work_stays_in_the_report(db):
    task = add_task(db, "History", hours=8, done=True)
    block(db, task, None, done=True)
    data = all_tasks_report_data(db, MONDAY)
    assert data["no_owner"][0]["title"] == "History"
    assert "History" in pdf_text(all_tasks_report_pdf(db, MONDAY))


def test_reports_list_every_person_and_task_in_the_pdf(db):
    asha, ben = add_person(db, "Asha", "Backend"), add_person(db, "Ben Designer", "Design")
    block(db, add_task(db, "Build login"), asha, done=True)
    db.commit()
    today = pdf_text(today_report_pdf(db, MONDAY))
    everything = pdf_text(all_tasks_report_pdf(db, MONDAY))
    for text in (today, everything):
        assert "Asha" in text and "Ben Designer" in text and "Build login" in text and "100%" in text
    assert "No tasks planned for today." in today and "Done" in today
    assert "Completed" in everything
    assert ben.name in everything


@pytest.mark.parametrize("title", ["Fix <b>bold</b> & co", "Pay ₹500 vendor", "A & B < C > D", "<para>"])
def test_special_characters_in_titles_cannot_break_the_pdf(db, title):
    asha = add_person(db, "Asha & <Co>")
    block(db, add_task(db, title), asha)
    db.commit()
    assert title.split()[0].strip("<>") in pdf_text(today_report_pdf(db, MONDAY))
    all_tasks_report_pdf(db, MONDAY)


def test_empty_database_still_gives_valid_reports(db):
    assert pdf_text(today_report_pdf(db, MONDAY))
    assert pdf_text(all_tasks_report_pdf(db, MONDAY))


def test_long_task_list_runs_over_several_pages(db):
    asha = add_person(db, "Asha")
    for i in range(70):
        block(db, add_task(db, f"Task number {i}"), asha, hours=1)
    db.commit()
    content = all_tasks_report_pdf(db, MONDAY)
    assert len(PdfReader(io.BytesIO(content)).pages) > 1
    assert "Task number 69" in pdf_text(content)


@pytest.mark.parametrize("path,name", [
    ("/api/reports/today.pdf", "todays-task-report"), ("/api/reports/all.pdf", "all-tasks-report"),
])
def test_report_downloads_are_private_pdfs(path, name):
    client = TestClient(app)
    client.post("/api/login", json={"username": "boss", "password": "boss-password"})
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert name in response.headers["content-disposition"]
    assert response.headers["cache-control"] == "no-store"
    assert response.content.startswith(b"%PDF")


def test_reports_read_without_changing_data(db):
    asha = add_person(db, "Asha")
    block(db, add_task(db, "One"), asha)
    db.commit()
    today_report_pdf(db, MONDAY)
    all_tasks_report_pdf(db, MONDAY)
    assert not db.dirty and not db.new and not db.deleted
    assert db.scalar(select(Assignment.done)) is False
