"""Connects the database to the scheduler, and reports on the stored plan."""
from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .llm import choose_substitute_roles
from .models import Assignment, Person, Task
from .scheduler import Job, Worker, build_plan, fair_shares, role_key


def _to_worker(person: Person) -> Worker:
    return Worker(person.id, person.name, person.role, person.hours_per_day,
                  frozenset(person.work_day_list))


def _pending_tasks(db: Session) -> list[Task]:
    query = (select(Task).where(Task.done.is_(False)).options(selectinload(Task.assignments))
             .order_by(Task.deadline, Task.id))
    return list(db.scalars(query))


def _remaining_hours(task: Task) -> float:
    done = sum(a.hours for a in task.assignments if a.done)
    return max(task.estimated_hours - done, 0.0)


def _roles_to_plan(tasks: list[Task], people: list[Person]) -> dict[int, str]:
    """Return the role each task is planned under, always one the team has.

    A task keeps its own role when someone holds it. Otherwise it uses the closest
    role the AI chose, and that choice is saved so plans stay stable. If the AI gave
    no answer, the task goes to the role with the most spare time, so no task is
    left unassigned. Only a team with no people at all leaves tasks unplaced.
    """
    team = {role_key(p.role): p.role for p in people}
    if not team:
        return {task.id: task.required_role for task in tasks}

    def known(role: str | None) -> bool:
        return bool(role) and role_key(role) in team

    missing = [t for t in tasks if not known(t.required_role) and not known(t.substitute_role)]
    if missing:
        choices = choose_substitute_roles(
            [{"id": t.id, "title": t.title, "description": t.description, "role": t.required_role}
             for t in missing],
            sorted(team.values()),
        )
        for task in missing:
            task.substitute_role = choices.get(task.id)

    weekly_hours: dict[str, float] = defaultdict(float)
    for person in people:
        weekly_hours[role_key(person.role)] += person.hours_per_day * len(person.work_day_list)

    planned: dict[str, float] = defaultdict(float)
    roles: dict[int, str] = {}
    for task in tasks:
        role = next((r for r in (task.required_role, task.substitute_role) if known(r)), None)
        if role:
            roles[task.id] = role
            planned[role_key(role)] += task.estimated_hours

    for task in tasks:
        if task.id not in roles:
            emptiest = min(sorted(team), key=lambda key: planned[key] / weekly_hours[key])
            roles[task.id] = team[emptiest]
            planned[emptiest] += task.estimated_hours
    return roles


def generate_plan(db: Session, start: date) -> None:
    """Replace all unfinished assignments with a fresh plan from `start`.

    Ticked-off work is kept: only the remaining hours of each task are planned,
    and a task that has been started stays with the person who started it.
    """
    tasks = _pending_tasks(db)
    people = list(db.scalars(select(Person)))
    roles = _roles_to_plan(tasks, people)
    role_of_person = {p.id: p.role for p in people}

    jobs = []
    for task in tasks:
        started_by = [a.person_id for a in task.assignments
                      if a.done and a.person_id in role_of_person]
        owner_id = started_by[-1] if started_by else None
        keeps_owner = owner_id and role_key(task.required_role) not in map(role_key, role_of_person.values())
        jobs.append(Job(
            id=task.id,
            title=task.title,
            role=role_of_person[owner_id] if keeps_owner else roles[task.id],
            hours=_remaining_hours(task),
            deadline=task.deadline,
            priority=task.priority,
            owner_id=owner_id,
        ))

    plan = build_plan([_to_worker(p) for p in people], jobs, start)

    for task in tasks:
        task.assignments = [a for a in task.assignments if a.done]
    by_id = {task.id: task for task in tasks}
    for item in plan.allocations:
        by_id[item.job_id].assignments.append(
            Assignment(person_id=item.worker_id, work_date=item.day, hours=item.hours)
        )
    db.commit()


def set_block_done(db: Session, block: Assignment, done: bool) -> None:
    """Record work on a block. The task finishes when all its hours are done."""
    block.done = done
    db.flush()
    task = block.task
    done_hours = sum(a.hours for a in task.assignments if a.done)
    task.done = done_hours >= task.estimated_hours - 1e-6
    db.commit()


def my_view(db: Session, person: Person) -> dict:
    """One person's own schedule, day by day. Holds nothing about anyone else."""
    today = date.today()
    this_monday = today - timedelta(days=today.weekday())
    blocks = list(db.scalars(
        select(Assignment)
        .where(Assignment.person_id == person.id)
        .options(selectinload(Assignment.task).selectinload(Task.assignments))
        .order_by(Assignment.work_date, Assignment.id)
    ))

    days: dict[date, list[dict]] = defaultdict(list)
    for block in blocks:
        # Keep this week and later, plus anything older that is still unfinished.
        if block.work_date < this_monday and block.done:
            continue
        task = block.task
        last_day = max((a.work_date for a in task.assignments if not a.done), default=None)
        outside_role = role_key(task.required_role) != role_key(person.role)
        days[block.work_date].append({
            "id": block.id,
            "title": task.title,
            "description": task.description,
            "hours": block.hours,
            "done": block.done,
            "priority": task.priority,
            "deadline": task.deadline.isoformat(),
            "late": bool(last_day and last_day > task.deadline),
            "outside_role": task.required_role if outside_role else None,
        })

    return {
        "name": person.name,
        "role": person.role,
        "hours_per_day": person.hours_per_day,
        "today": today.isoformat(),
        "days": [{
            "date": day.isoformat(),
            "hours": sum(item["hours"] for item in items),
            "tasks": items,
        } for day, items in sorted(days.items())],
    }


def plan_view(db: Session) -> dict:
    """Describe the stored plan: the schedule, workload fairness and any problems."""
    people = list(db.scalars(select(Person).order_by(Person.role, Person.name)))
    tasks = _pending_tasks(db)
    names = {p.id: p.name for p in people}
    role_of_person = {p.id: p.role for p in people}

    assignments = []
    task_rows = []
    load: dict[int, float] = defaultdict(float)
    today = date.today()

    for task in tasks:
        open_blocks = [a for a in task.assignments if not a.done]
        remaining = _remaining_hours(task)
        finish = max((a.work_date for a in open_blocks), default=None)
        planned = sum(a.hours for a in open_blocks)
        owner = next((a.person_id for a in open_blocks), None)
        days_late = max((finish - task.deadline).days, 0) if finish else 0
        owner_role = role_of_person.get(owner)

        note = ""
        if owner_role and role_key(owner_role) != role_key(task.required_role):
            note = (f'Asks for "{task.required_role}", so it went to {names[owner]}, '
                    f"the closest role on the team ({owner_role}).")

        if not open_blocks:
            status = "unscheduled"
            reason = ("Not in the plan yet. Generate the plan to schedule it." if people
                      else "Add people on the Team tab so this can be assigned.")
        elif planned + 0.25 <= remaining:
            status = "unscheduled"
            reason = "Changed since the last plan. Generate the plan again."
        elif days_late:
            status = "late"
            reason = (f"Finishes {days_late} day{'s' if days_late != 1 else ''} after the deadline: "
                      f"not enough {owner_role or task.required_role} hours available in time.")
        else:
            status = "on_time"
            reason = ""

        task_rows.append({
            "id": task.id,
            "title": task.title,
            "required_role": task.required_role,
            "deadline": task.deadline.isoformat(),
            "priority": task.priority,
            "remaining_hours": remaining,
            "owner": names.get(owner),
            "finish_date": finish.isoformat() if finish else None,
            "days_late": days_late,
            "status": status,
            "reason": reason,
            "note": note,
        })

        for block in open_blocks:
            if block.person_id is not None:
                load[block.person_id] += block.hours
            assignments.append({
                "id": block.id,
                "task_id": task.id,
                "title": task.title,
                "person_id": block.person_id,
                "date": block.work_date.isoformat(),
                "hours": block.hours,
                "priority": task.priority,
                "deadline": task.deadline.isoformat(),
                "status": status,
                "overdue": block.work_date < today,
            })

    # Fair share compares people within a role, since roles cannot swap tasks.
    teams: dict[str, list[Person]] = defaultdict(list)
    for person in people:
        teams[role_key(person.role)].append(person)

    workload = []
    for members in teams.values():
        total = sum(load[p.id] for p in members)
        shares = fair_shares([_to_worker(p) for p in members], total)
        workload.append({
            "role": members[0].role,
            "total_hours": total,
            "people": [{
                "id": p.id,
                "name": p.name,
                "hours_per_day": p.hours_per_day,
                "assigned_hours": load[p.id],
                "fair_share_hours": round(shares[p.id], 2),
            } for p in members],
        })

    counts = {"on_time": 0, "late": 0, "unscheduled": 0}
    for row in task_rows:
        counts[row["status"]] += 1

    return {
        "people": [{"id": p.id, "name": p.name, "role": p.role} for p in people],
        "assignments": sorted(assignments, key=lambda a: a["date"]),
        "tasks": task_rows,
        "workload": workload,
        "summary": {**counts, "pending": len(task_rows)},
    }
