"""Turns people and tasks into a day-by-day plan. Has no database or web code.

The problem is solved in two stages, one role at a time (a person has one role,
so roles never compete for the same people):

1. Who does what. CP-SAT gives each task one owner. It first maximises the
   priority-weighted number of tasks that can meet their deadline, then, keeping
   that result, spreads the work so everyone is as close to their fair share as
   possible. A fair share is proportional to weekly hours, so someone working
   4h a day gets half the work of someone working 8h.

2. When. Each person works through their tasks earliest-deadline-first, which
   is guaranteed to meet every deadline stage 1 selected, because stage 1 only
   selects sets of tasks that fit the person's capacity before each deadline.

Separating the stages keeps the model small: its size depends on tasks x people
rather than tasks x people x days, so large plans still solve in seconds.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta

from ortools.sat.python import cp_model

SLOTS_PER_HOUR = 4  # Work is planned in 15-minute slots to keep the maths integer.
PRIORITY_WEIGHT = {1: 1, 2: 3, 3: 9}
SOLVE_SECONDS = 5.0


@dataclass(frozen=True)
class Worker:
    id: int
    name: str
    role: str
    hours_per_day: float
    work_days: frozenset[int]  # 0 = Monday ... 6 = Sunday

    def slots_on(self, day: date) -> int:
        if day.weekday() not in self.work_days:
            return 0
        return math.floor(self.hours_per_day * SLOTS_PER_HOUR + 1e-9)

    @property
    def weekly_slots(self) -> int:
        return math.floor(self.hours_per_day * SLOTS_PER_HOUR + 1e-9) * len(self.work_days)


@dataclass(frozen=True)
class Job:
    id: int
    title: str
    role: str
    hours: float
    deadline: date
    priority: int = 2
    owner_id: int | None = None  # Set when work has started, so it keeps its owner.

    @property
    def slots(self) -> int:
        return math.ceil(self.hours * SLOTS_PER_HOUR - 1e-9)


@dataclass(frozen=True)
class Allocation:
    job_id: int
    worker_id: int
    day: date
    hours: float


@dataclass
class Plan:
    allocations: list[Allocation] = field(default_factory=list)
    finish: dict[int, date] = field(default_factory=dict)  # job id -> last working day
    unassignable: list[int] = field(default_factory=list)  # job ids nobody can do


def role_key(role: str) -> str:
    return " ".join(role.split()).casefold()


def fair_shares(workers: list[Worker], total_hours: float) -> dict[int, float]:
    """Split hours between people in one role in proportion to their weekly hours."""
    weight = sum(w.weekly_slots for w in workers)
    if not weight:
        return {w.id: 0.0 for w in workers}
    return {w.id: total_hours * w.weekly_slots / weight for w in workers}


def _capacity(worker: Worker, start: date, end: date) -> int:
    days = (end - start).days + 1
    return sum(worker.slots_on(start + timedelta(i)) for i in range(max(days, 0)))


def _assign(workers: list[Worker], jobs: list[Job], start: date) -> dict[int, tuple[int, bool]]:
    """Stage 1: return {job id: (worker id, expected on time)} for one role."""
    model = cp_model.CpModel()
    ids = {w.id for w in workers}
    assigned, on_time = {}, {}

    for job in jobs:
        candidates = [job.owner_id] if job.owner_id in ids else list(ids)
        for wid in candidates:
            assigned[job.id, wid] = model.new_bool_var(f"assign_{job.id}_{wid}")
            on_time[job.id, wid] = model.new_bool_var(f"ontime_{job.id}_{wid}")
            model.add_implication(on_time[job.id, wid], assigned[job.id, wid])
        model.add_exactly_one(assigned[job.id, wid] for wid in candidates)

    # A set of tasks fits a person exactly when, for every deadline, the tasks
    # due by then fit in the hours they have before it.
    deadlines = sorted({job.deadline for job in jobs})
    for worker in workers:
        for deadline in deadlines:
            model.add(
                sum(
                    job.slots * on_time[job.id, worker.id]
                    for job in jobs
                    if job.deadline <= deadline and (job.id, worker.id) in on_time
                )
                <= _capacity(worker, start, deadline)
            )

    priority = {job.id: job.priority for job in jobs}
    value = sum(PRIORITY_WEIGHT[priority[job_id]] * var for (job_id, _), var in on_time.items())
    model.maximize(value)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = SOLVE_SECONDS
    solver.parameters.random_seed = 1
    if solver.solve(model) not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError("The planner could not find a schedule.")

    # Keep the deadline result and even out the workload. Multiplying through by
    # the total weight keeps "distance from fair share" an exact integer.
    model.add(value >= round(solver.objective_value))
    for var in [*assigned.values(), *on_time.values()]:
        model.add_hint(var, solver.value(var))

    total = sum(job.slots for job in jobs)
    total_weight = sum(w.weekly_slots for w in workers)
    limit = total * total_weight
    deviations = []
    for worker in workers:
        load = sum(job.slots * assigned[job.id, worker.id]
                   for job in jobs if (job.id, worker.id) in assigned)
        gap = load * total_weight - total * worker.weekly_slots
        deviation = model.new_int_var(0, limit, f"dev_{worker.id}")
        model.add(deviation >= gap)
        model.add(deviation >= -gap)
        deviations.append(deviation)
    worst = model.new_int_var(0, limit, "worst")
    model.add_max_equality(worst, deviations)
    model.minimize(len(workers) * worst + sum(deviations))

    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError("The planner could not balance the schedule.")

    result = {}
    for (job_id, wid), var in assigned.items():
        if solver.value(var):
            result[job_id] = (wid, bool(solver.value(on_time[job_id, wid])))
    return result


def _fill(worker: Worker, order: list[Job], start: date) -> dict[int, list[tuple[date, int]]]:
    """Give the worker's days to jobs in order, finishing each before the next."""
    placed: dict[int, list[tuple[date, int]]] = {}
    day, free = start, worker.slots_on(start)
    for job in order:
        placed[job.id] = []
        left = job.slots
        while left:
            while not free:
                day += timedelta(1)
                free = worker.slots_on(day)
            used = min(left, free)
            placed[job.id].append((day, used))
            left -= used
            free -= used
    return placed


def _sequence(worker: Worker, jobs: list[tuple[Job, bool]], start: date) -> list[Job]:
    """Stage 2: order one person's work.

    Tasks that can meet their deadline go earliest-deadline-first. Tasks that
    will be late are then moved as early as possible without breaking any of
    those deadlines, so they are not left waiting behind work with plenty of slack.
    """
    promised = sorted((j for j, ok in jobs if ok), key=lambda j: (j.deadline, -j.priority, j.id))
    late = sorted((j for j, ok in jobs if not ok), key=lambda j: (-j.priority, j.deadline, j.id))

    def keeps_promises(order: list[Job]) -> bool:
        placed = _fill(worker, order, start)
        return all(placed[j.id][-1][0] <= j.deadline for j in promised)

    order = promised
    earliest = 0
    for job in late:
        for index in range(earliest, len(order) + 1):
            candidate = order[:index] + [job] + order[index:]
            if keeps_promises(candidate):
                order = candidate
                earliest = index + 1
                break
    return order


def build_plan(workers: list[Worker], jobs: list[Job], start: date) -> Plan:
    plan = Plan()
    teams: dict[str, list[Worker]] = {}
    for worker in workers:
        if worker.weekly_slots > 0:
            teams.setdefault(role_key(worker.role), []).append(worker)

    work: dict[str, list[Job]] = {}
    for job in jobs:
        if job.slots <= 0:
            continue
        key = role_key(job.role)
        if key in teams:
            work.setdefault(key, []).append(job)
        else:
            plan.unassignable.append(job.id)

    for key, role_jobs in work.items():
        owners = _assign(teams[key], role_jobs, start)
        for worker in teams[key]:
            mine = [(job, owners[job.id][1]) for job in role_jobs if owners[job.id][0] == worker.id]
            order = _sequence(worker, mine, start)
            for job_id, days in _fill(worker, order, start).items():
                plan.finish[job_id] = days[-1][0]
                plan.allocations.extend(
                    Allocation(job_id, worker.id, day, slots / SLOTS_PER_HOUR)
                    for day, slots in days
                )
    return plan
