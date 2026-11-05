import logging
import os
from datetime import date

from fastapi import APIRouter, Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import (COOKIE_NAME, Viewer, admin_username, authenticate, current_viewer, end_person_sessions,
                   end_session, hash_password, require_admin, require_person, start_session,
                   verify_password)
from .config import BASE_DIR
from .db import ensure_schema, get_db, url
from .documents import MAX_UPLOAD_BYTES, DocumentError, extract_text
from .llm import LLMError, available_providers, extract_tasks
from .models import Assignment, Person, Task
from .planning import generate_plan, my_view, plan_view, set_block_done
from .reports import all_tasks_report_pdf, today_report_pdf
from .schemas import (AssignmentUpdate, ExtractText, LoginRequest, PasswordChange, PersonCreate,
                      PersonOut, PersonUpdate, PlanRequest, TaskDraft, TaskIn, TaskOut, TaskUpdate)

ensure_schema()
if not os.getenv("ADMIN_PASSWORD"):
    logging.getLogger(__name__).error("ADMIN_PASSWORD is not set in .env, so the admin cannot sign in.")

# The interactive API docs are off: they would list every route to anyone.
app = FastAPI(title="Task Assigner", docs_url=None, redoc_url=None, openapi_url=None)
admin = APIRouter(prefix="/api", dependencies=[Depends(require_admin)])
my = APIRouter(prefix="/api/my")


def get_or_404(db: Session, model, item_id: int):
    item = db.get(model, item_id)
    if item is None:
        raise HTTPException(404, f"{model.__name__} not found")
    return item


def person_out(person: Person) -> PersonOut:
    return PersonOut(id=person.id, name=person.name, role=person.role,
                     hours_per_day=person.hours_per_day, work_days=person.work_day_list,
                     username=person.username)


def team_roles(db: Session) -> list[str]:
    return sorted(set(db.scalars(select(Person.role))))


def clear_unfinished_blocks(db: Session, condition) -> None:
    for block in db.scalars(select(Assignment).where(Assignment.done.is_(False), condition)):
        db.delete(block)


def check_username_free(db: Session, username: str, person_id: int | None = None) -> None:
    owner = db.scalar(select(Person).where(Person.username == username))
    if username == admin_username() or (owner and owner.id != person_id):
        raise HTTPException(409, f'The username "{username}" is already taken.')


# Signing in

@app.post("/api/login")
def login(body: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    is_admin, person = authenticate(db, body.username, body.password)
    start_session(db, request, response, person)
    return {"is_admin": is_admin, "name": "Admin" if is_admin else person.name}


@app.post("/api/logout", status_code=204)
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    end_session(db, request, response)


@app.get("/api/me")
def me(viewer: Viewer = Depends(current_viewer)):
    return {"is_admin": viewer.is_admin, "name": "Admin" if viewer.is_admin else viewer.person.name}


# A team member's own page

@my.get("/schedule")
def my_schedule(person: Person = Depends(require_person), db: Session = Depends(get_db)):
    return my_view(db, person)


@my.patch("/assignments/{assignment_id}")
def update_my_assignment(assignment_id: int, body: AssignmentUpdate,
                         person: Person = Depends(require_person), db: Session = Depends(get_db)):
    block = db.get(Assignment, assignment_id)
    # Someone else's block gets the same answer as one that doesn't exist.
    if block is None or block.person_id != person.id:
        raise HTTPException(404, "Task not found")
    set_block_done(db, block, body.done)
    return my_view(db, person)


@my.post("/password", status_code=204)
def change_my_password(body: PasswordChange, request: Request,
                       person: Person = Depends(require_person), db: Session = Depends(get_db)):
    if not verify_password(body.current_password, person.password_hash or ""):
        raise HTTPException(400, "Your current password is wrong.")
    person.password_hash = hash_password(body.new_password)
    end_person_sessions(db, person.id, keep_token=request.cookies.get(COOKIE_NAME))
    db.commit()


# Admin: status

@admin.get("/status")
def status():
    return {
        "database": "SQLite (local file)" if url.startswith("sqlite") else "Neon Postgres",
        "ai_providers": [p["name"] for p in available_providers()],
        "today": date.today(),
    }


# Admin: team

@admin.get("/people", response_model=list[PersonOut])
def list_people(db: Session = Depends(get_db)):
    return [person_out(p) for p in db.scalars(select(Person).order_by(Person.role, Person.name))]


@admin.post("/people", response_model=PersonOut, status_code=201)
def add_person(body: PersonCreate, db: Session = Depends(get_db)):
    check_username_free(db, body.username)
    person = Person(name=body.name, role=body.role, hours_per_day=body.hours_per_day,
                    work_days=",".join(map(str, body.work_days)), username=body.username,
                    password_hash=hash_password(body.password))
    db.add(person)
    db.commit()
    return person_out(person)


@admin.put("/people/{person_id}", response_model=PersonOut)
def update_person(person_id: int, body: PersonUpdate, db: Session = Depends(get_db)):
    person = get_or_404(db, Person, person_id)
    if body.username:
        check_username_free(db, body.username, person_id)
        person.username = body.username
    if body.password:
        if not person.username:
            raise HTTPException(400, "Set a username for this person first.")
        person.password_hash = hash_password(body.password)
        end_person_sessions(db, person_id)
    person.name, person.role = body.name, body.role
    person.hours_per_day = body.hours_per_day
    person.work_days = ",".join(map(str, body.work_days))
    db.commit()
    return person_out(person)


@admin.delete("/people/{person_id}", status_code=204)
def delete_person(person_id: int, db: Session = Depends(get_db)):
    person = get_or_404(db, Person, person_id)
    end_person_sessions(db, person_id)
    clear_unfinished_blocks(db, Assignment.person_id == person_id)
    for block in db.scalars(select(Assignment).where(Assignment.person_id == person_id,
                                                     Assignment.done.is_(True))):
        block.person_id = None  # Keeps the hours already completed on the task.
    db.delete(person)
    db.commit()


# Admin: tasks

@admin.get("/tasks", response_model=list[TaskOut])
def list_tasks(db: Session = Depends(get_db)):
    return list(db.scalars(select(Task).order_by(Task.done, Task.deadline, Task.id)))


@admin.post("/tasks", response_model=list[TaskOut], status_code=201)
def add_tasks(body: list[TaskIn], db: Session = Depends(get_db)):
    tasks = [Task(**item.model_dump()) for item in body]
    db.add_all(tasks)
    db.commit()
    return tasks


@admin.put("/tasks/{task_id}", response_model=TaskOut)
def update_task(task_id: int, body: TaskUpdate, db: Session = Depends(get_db)):
    task = get_or_404(db, Task, task_id)
    if body.required_role != task.required_role:
        task.substitute_role = None
    for field, value in body.model_dump().items():
        setattr(task, field, value)
    if task.done:
        clear_unfinished_blocks(db, Assignment.task_id == task_id)
    db.commit()
    return task


@admin.delete("/tasks/{task_id}", status_code=204)
def delete_task(task_id: int, db: Session = Depends(get_db)):
    db.delete(get_or_404(db, Task, task_id))
    db.commit()


# Admin: reading tasks with AI

@admin.post("/extract/text", response_model=list[TaskDraft])
def extract_from_text(body: ExtractText, db: Session = Depends(get_db)):
    try:
        return extract_tasks(body.text, team_roles(db))
    except LLMError as exc:
        raise HTTPException(502, str(exc)) from exc


@admin.post("/extract/file", response_model=list[TaskDraft])
def extract_from_file(file: UploadFile = File(...), db: Session = Depends(get_db)):
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    try:
        text = extract_text(file.filename or "", data)
        return extract_tasks(text, team_roles(db))
    except DocumentError as exc:
        raise HTTPException(400, str(exc)) from exc
    except LLMError as exc:
        raise HTTPException(502, str(exc)) from exc


# Admin: plan

@admin.get("/plan")
def get_plan(db: Session = Depends(get_db)):
    return plan_view(db)


@admin.post("/plan")
def create_plan(body: PlanRequest, db: Session = Depends(get_db)):
    generate_plan(db, body.start_date or date.today())
    return plan_view(db)


@admin.patch("/assignments/{assignment_id}")
def update_assignment(assignment_id: int, body: AssignmentUpdate, db: Session = Depends(get_db)):
    set_block_done(db, get_or_404(db, Assignment, assignment_id), body.done)
    return plan_view(db)


# Admin: printable reports

def pdf_response(content: bytes, name: str) -> Response:
    return Response(content, media_type="application/pdf", headers={
        "Content-Disposition": f'inline; filename="{name}-{date.today().isoformat()}.pdf"',
        "Cache-Control": "no-store",
    })


@admin.get("/reports/today.pdf")
def today_report(db: Session = Depends(get_db)):
    return pdf_response(today_report_pdf(db, date.today()), "todays-task-report")


@admin.get("/reports/all.pdf")
def all_tasks_report(db: Session = Depends(get_db)):
    return pdf_response(all_tasks_report_pdf(db, date.today()), "all-tasks-report")


app.include_router(admin)
app.include_router(my)
app.mount("/", StaticFiles(directory=BASE_DIR / "static", html=True), name="static")
