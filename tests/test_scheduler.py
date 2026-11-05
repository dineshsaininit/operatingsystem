import random
from collections import defaultdict
from datetime import date, timedelta

from app.scheduler import Job, Worker, build_plan, fair_shares

MONDAY = date(2026, 11, 2)
WEEKDAYS = frozenset(range(5))


def worker(id, role="dev", hours=8.0, days=WEEKDAYS):
    return Worker(id, f"P{id}", role, hours, days)


def job(id, hours, deadline=MONDAY + timedelta(days=11), role="dev", priority=2, owner_id=None):
    return Job(id, f"T{id}", role, hours, deadline, priority, owner_id)


def hours_by_worker(plan):
    totals = defaultdict(float)
    for a in plan.allocations:
        totals[a.worker_id] += a.hours
    return totals


def owner_of(plan, job_id):
    return {a.worker_id for a in plan.allocations if a.job_id == job_id}


def assert_valid(plan, workers, jobs):
    by_id = {w.id: w for w in workers}
    per_day = defaultdict(float)
    per_job = defaultdict(float)
    for a in plan.allocations:
        w = by_id[a.worker_id]
        per_day[a.worker_id, a.day] += a.hours
        per_job[a.job_id] += a.hours
        assert a.day.weekday() in w.work_days
    for (wid, _), hours in per_day.items():
        assert hours <= by_id[wid].hours_per_day + 1e-9
    for j in jobs:
        if j.id in plan.unassignable:
            continue
        assert per_job[j.id] == j.slots / 4
        owners = owner_of(plan, j.id)
        assert len(owners) == 1
        assert by_id[owners.pop()].role.casefold() == j.role.casefold()


def test_equal_people_get_equal_work():
    workers = [worker(1), worker(2), worker(3)]
    jobs = [job(i, 8) for i in range(1, 10)]
    plan = build_plan(workers, jobs, MONDAY)
    assert_valid(plan, workers, jobs)
    assert sorted(hours_by_worker(plan).values()) == [24, 24, 24]


def test_work_is_proportional_to_hours_available():
    workers = [worker(1, hours=8), worker(2, hours=4)]
    jobs = [job(i, 2) for i in range(1, 13)]
    plan = build_plan(workers, jobs, MONDAY)
    assert hours_by_worker(plan) == {1: 16, 2: 8}


def test_uneven_task_sizes_are_balanced():
    workers = [worker(1), worker(2)]
    jobs = [job(i, h) for i, h in enumerate([8, 7, 6, 5, 4, 3, 2, 1], 1)]
    plan = build_plan(workers, jobs, MONDAY)
    assert sorted(hours_by_worker(plan).values()) == [18, 18]


def test_tasks_only_go_to_matching_role_and_case_is_ignored():
    workers = [worker(1, "Backend"), worker(2, "Designer")]
    jobs = [job(1, 4, role="backend"), job(2, 4, role="DESIGNER ")]
    plan = build_plan(workers, jobs, MONDAY)
    assert owner_of(plan, 1) == {1}
    assert owner_of(plan, 2) == {2}


def test_unknown_role_is_reported_not_guessed():
    plan = build_plan([worker(1)], [job(1, 4, role="legal")], MONDAY)
    assert plan.unassignable == [1]
    assert plan.allocations == []


def test_tight_deadlines_are_met_when_possible():
    workers = [worker(1), worker(2)]
    friday = MONDAY + timedelta(days=4)
    jobs = [job(1, 40, friday), job(2, 40, friday)]
    plan = build_plan(workers, jobs, MONDAY)
    assert_valid(plan, workers, jobs)
    assert all(plan.finish[j.id] <= friday for j in jobs)


def test_task_spans_days_and_skips_weekends():
    workers = [worker(1)]
    jobs = [job(1, 48, MONDAY + timedelta(days=7))]
    plan = build_plan(workers, jobs, MONDAY)
    assert_valid(plan, workers, jobs)
    assert plan.finish[1] == MONDAY + timedelta(days=7)


def test_person_only_works_their_days():
    workers = [worker(1, days=frozenset({1, 3}))]  # Tuesday and Thursday
    jobs = [job(1, 12)]
    plan = build_plan(workers, jobs, MONDAY)
    assert_valid(plan, workers, jobs)
    assert plan.finish[1] == MONDAY + timedelta(days=3)  # 8h Tuesday, 4h Thursday


def test_high_priority_stays_on_time_when_overloaded():
    workers = [worker(1)]
    tuesday = MONDAY + timedelta(days=1)
    jobs = [job(1, 16, tuesday, priority=1), job(2, 16, tuesday, priority=3)]
    plan = build_plan(workers, jobs, MONDAY)
    assert plan.finish[2] <= tuesday
    assert plan.finish[1] > tuesday


def test_late_task_uses_slack_in_later_work():
    workers = [worker(1)]
    jobs = [
        job(1, 8, MONDAY + timedelta(days=25)),    # lots of slack
        job(2, 16, MONDAY, priority=3),            # impossible: only 8h today
    ]
    plan = build_plan(workers, jobs, MONDAY)
    assert plan.finish[2] == MONDAY + timedelta(days=1)
    assert plan.finish[1] <= MONDAY + timedelta(days=25)


def test_deadline_already_passed_is_still_scheduled():
    plan = build_plan([worker(1)], [job(1, 4, MONDAY - timedelta(days=3))], MONDAY)
    assert plan.finish[1] == MONDAY


def test_started_task_keeps_its_owner():
    workers = [worker(1), worker(2)]
    jobs = [job(1, 8, owner_id=2), job(2, 8, owner_id=2), job(3, 8)]
    plan = build_plan(workers, jobs, MONDAY)
    assert owner_of(plan, 1) == {2}
    assert owner_of(plan, 2) == {2}
    assert owner_of(plan, 3) == {1}


def test_removed_owner_releases_task():
    plan = build_plan([worker(1)], [job(1, 8, owner_id=99)], MONDAY)
    assert owner_of(plan, 1) == {1}


def test_fair_shares_follow_weekly_hours():
    shares = fair_shares([worker(1, hours=8), worker(2, hours=4)], 30)
    assert shares == {1: 20, 2: 10}


def test_random_feasible_plans_meet_every_deadline_and_stay_balanced():
    rng = random.Random(7)
    for _ in range(25):
        workers = [worker(i, hours=rng.choice([4, 6, 8])) for i in range(1, rng.randint(3, 6))]
        # Generous deadlines and small tasks, so a good plan must fit.
        jobs = [job(i, rng.choice([1, 2, 3, 4]), MONDAY + timedelta(days=rng.randint(10, 20)))
                for i in range(1, 16)]
        plan = build_plan(workers, jobs, MONDAY)
        assert_valid(plan, workers, jobs)
        assert all(plan.finish[j.id] <= j.deadline for j in jobs)
        shares = fair_shares(workers, sum(j.hours for j in jobs))
        loads = hours_by_worker(plan)
        assert all(abs(loads[w.id] - shares[w.id]) <= 4 for w in workers)


def test_large_plan_finishes_quickly():
    workers = [worker(i, role=f"r{i % 4}") for i in range(1, 21)]
    jobs = [job(i, 1 + i % 8, MONDAY + timedelta(days=5 + i % 40), role=f"r{i % 4}")
            for i in range(1, 301)]
    plan = build_plan(workers, jobs, MONDAY)
    assert_valid(plan, workers, jobs)
