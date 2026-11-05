"""The admin's printable PDF reports: today's work, and all tasks.

Completion comes from the blocks people tick off. Ticks are not timestamped, so the
reports show what is finished, not the moment it was finished.
"""
import io
import os
from collections import defaultdict
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Table, TableStyle
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from .models import Assignment, Person, Task

ACCENT = colors.HexColor("#1f6f5c")
LINE = colors.HexColor("#d9d7ce")
MUTED = colors.HexColor("#5f5e55")
GOOD = colors.HexColor("#1f6f5c")
BAD = colors.HexColor("#b3372a")
WARN = colors.HexColor("#93640a")
STATUS_COLOR = {"Done": GOOD, "Completed": GOOD, "Not done": BAD, "Overdue": BAD, "Late": BAD,
                "In progress": WARN}


def _percent(done: float, total: float) -> int:
    return round(100 * done / total) if total else 0


def _hours(value: float) -> str:
    return f"{value:g}h"


def _day(value: date) -> str:
    return f"{value:%a} {value.day} {value:%b %Y}"


def _people(db: Session) -> list[Person]:
    return list(db.scalars(select(Person).order_by(Person.role, Person.name)))


def today_report_data(db: Session, today: date) -> dict:
    """Each person's work planned for today, plus earlier work still unfinished."""
    blocks = list(db.scalars(
        select(Assignment)
        .where(Assignment.person_id.is_not(None),
               or_(Assignment.work_date == today,
                   and_(Assignment.work_date < today, Assignment.done.is_(False))))
        .options(joinedload(Assignment.task))
        .order_by(Assignment.work_date.desc(), Assignment.id)
    ))
    by_person = defaultdict(list)
    for block in blocks:
        by_person[block.person_id].append(block)

    people = []
    for person in _people(db):
        rows, planned, done, overdue = [], 0.0, 0.0, 0.0
        for block in by_person[person.id]:
            if block.work_date == today:
                planned += block.hours
                done += block.hours if block.done else 0
                status = "Done" if block.done else "Not done"
            else:
                overdue += block.hours
                status = "Overdue"
            rows.append({
                "title": block.task.title,
                "hours": block.hours,
                "deadline": block.task.deadline,
                "status": status,
                "planned_for": block.work_date,
            })
        people.append({"name": person.name, "role": person.role, "planned_hours": planned,
                       "done_hours": done, "overdue_hours": overdue,
                       "percent": _percent(done, planned), "rows": rows})

    planned = sum(p["planned_hours"] for p in people)
    done = sum(p["done_hours"] for p in people)
    return {"date": today, "people": people, "planned_hours": planned, "done_hours": done,
            "overdue_hours": sum(p["overdue_hours"] for p in people),
            "percent": _percent(done, planned)}


def _task_row(task: Task, today: date) -> tuple[int | None, dict]:
    """Return the task's current owner and its report row."""
    open_blocks = sorted((a for a in task.assignments if not a.done), key=lambda a: a.work_date)
    done_blocks = sorted((a for a in task.assignments if a.done), key=lambda a: a.work_date)
    latest = open_blocks[0] if open_blocks else done_blocks[-1] if done_blocks else None

    done_hours = task.estimated_hours if task.done else min(
        sum(a.hours for a in done_blocks), task.estimated_hours)
    finish = open_blocks[-1].work_date if open_blocks else None

    if task.done:
        status = "Completed"
    elif task.deadline < today or (finish and finish > task.deadline):
        status = "Late"
    elif done_hours > 0:
        status = "In progress"
    elif open_blocks:
        status = "Not started"
    else:
        status = "Not scheduled"

    return (latest.person_id if latest else None), {
        "title": task.title,
        "deadline": task.deadline,
        "total_hours": task.estimated_hours,
        "done_hours": done_hours,
        "left_hours": task.estimated_hours - done_hours,
        "status": status,
    }


def _totals(rows: list[dict]) -> dict:
    count = defaultdict(int)
    for row in rows:
        count[row["status"]] += 1
    done = sum(r["done_hours"] for r in rows)
    left = sum(r["left_hours"] for r in rows)
    return {"tasks": len(rows), "completed": count["Completed"], "in_progress": count["In progress"],
            "not_started": count["Not started"], "late": count["Late"], "done_hours": done,
            "left_hours": left, "percent": _percent(done, done + left)}


def all_tasks_report_data(db: Session, today: date) -> dict:
    """Every task, grouped under the person who owns it now."""
    tasks = db.scalars(select(Task).options(selectinload(Task.assignments))
                       .order_by(Task.deadline, Task.id)).all()
    by_owner: dict[int | None, list[dict]] = defaultdict(list)
    for task in tasks:
        owner, row = _task_row(task, today)
        by_owner[owner].append(row)

    people = []
    for person in _people(db):
        rows = by_owner.pop(person.id, [])
        people.append({"name": person.name, "role": person.role, "rows": rows, **_totals(rows)})

    # What remains has no owner, or belonged to someone who has since been removed.
    no_owner = [row for rows in by_owner.values() for row in rows]
    every_row = [row for p in people for row in p["rows"]] + no_owner
    return {"date": today, "people": people, "no_owner": no_owner,
            "no_owner_totals": _totals(no_owner), "totals": _totals(every_row)}


def _font_names() -> tuple[str, str]:
    """Use Arial where it exists: it covers far more characters, such as the rupee sign."""
    folder = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    regular, bold = folder / "arial.ttf", folder / "arialbd.ttf"
    if regular.exists() and bold.exists():
        if "ReportFont" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("ReportFont", str(regular)))
            pdfmetrics.registerFont(TTFont("ReportFont-Bold", str(bold)))
        return "ReportFont", "ReportFont-Bold"
    return "Helvetica", "Helvetica-Bold"


class _Styles:
    def __init__(self):
        self.font, self.bold = _font_names()
        self.title = ParagraphStyle("title", fontName=self.bold, fontSize=19, leading=23)
        self.subtitle = ParagraphStyle("subtitle", fontName=self.font, fontSize=10.5, leading=14,
                                       textColor=MUTED, spaceAfter=10)
        self.heading = ParagraphStyle("heading", fontName=self.bold, fontSize=12, leading=15,
                                      textColor=ACCENT, spaceBefore=12, spaceAfter=4)
        self.note = ParagraphStyle("note", fontName=self.font, fontSize=9.5, leading=13, textColor=MUTED)
        self.cell = ParagraphStyle("cell", fontName=self.font, fontSize=9.5, leading=12)
        self.total = ParagraphStyle("total", fontName=self.bold, fontSize=9.5, leading=12)
        self.head = ParagraphStyle("head", fontName=self.bold, fontSize=8.5, leading=11, textColor=MUTED)

    def text(self, value, style=None) -> Paragraph:
        return Paragraph(escape(str(value)), style or self.cell)

    def status(self, value: str) -> Paragraph:
        color = STATUS_COLOR.get(value)
        style = self.cell if color is None else ParagraphStyle(
            f"status-{value}", parent=self.cell, fontName=self.bold, textColor=color)
        return self.text(value, style)


def _table(styles: _Styles, header: list[str], rows: list[list], widths: list[float],
           total_row: bool = False) -> Table:
    table = Table([[styles.text(h, styles.head) for h in header], *rows],
                  colWidths=[w * mm for w in widths], repeatRows=1)
    commands = [
        ("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE),
        ("LINEBELOW", (0, 0), (-1, 0), 1, MUTED),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ]
    if total_row:
        commands.append(("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#f0efe9")))
    table.setStyle(TableStyle(commands))
    return table


def _render(styles: _Styles, title: str, story: list, generated: date) -> bytes:
    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(styles.font, 8)
        canvas.setFillColor(MUTED)
        canvas.drawString(doc.leftMargin, 9 * mm, f"{title} · {_day(generated)}")
        canvas.drawRightString(doc.pagesize[0] - doc.rightMargin, 9 * mm, f"Page {canvas.getPageNumber()}")
        canvas.restoreState()

    buffer = io.BytesIO()
    SimpleDocTemplate(buffer, pagesize=landscape(A4), title=title, author="Task Assigner",
                      leftMargin=20 * mm, rightMargin=20 * mm, topMargin=16 * mm,
                      bottomMargin=16 * mm).build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()


def today_report_pdf(db: Session, today: date) -> bytes:
    data = today_report_data(db, today)
    s = _Styles()
    story = [
        Paragraph("Today's Task Completion Report", s.title),
        Paragraph(escape(_day(today)), s.subtitle),
        Paragraph("Summary", s.heading),
    ]
    rows = [[s.text(p["name"]), s.text(p["role"]), s.text(_hours(p["planned_hours"])),
             s.text(_hours(p["done_hours"])),
             s.text(_hours(p["planned_hours"] - p["done_hours"])),
             s.text(f'{p["percent"]}%'), s.text(_hours(p["overdue_hours"]))] for p in data["people"]]
    rows.append([s.text("All people", s.total), s.text("", s.total),
                 s.text(_hours(data["planned_hours"]), s.total), s.text(_hours(data["done_hours"]), s.total),
                 s.text(_hours(data["planned_hours"] - data["done_hours"]), s.total),
                 s.text(f'{data["percent"]}%', s.total), s.text(_hours(data["overdue_hours"]), s.total)])
    story.append(_table(s, ["Person", "Role", "Planned today", "Done", "Not done", "Complete",
                            "Overdue from earlier"], rows, [58, 62, 26, 22, 24, 22, 43], total_row=True))

    for person in data["people"]:
        heading = Paragraph(f'{escape(person["name"])} · {escape(person["role"])}', s.heading)
        if not person["rows"]:
            story.append(KeepTogether([heading, s.text("No tasks planned for today.", s.note)]))
            continue
        rows = [[s.text(r["title"]),
                 s.text(_hours(r["hours"])),
                 s.text("Today" if r["planned_for"] == today else _day(r["planned_for"])),
                 s.text(_day(r["deadline"])),
                 s.status(r["status"])] for r in person["rows"]]
        table = _table(s, ["Task", "Hours", "Planned for", "Deadline", "Status"], rows, [122, 18, 36, 36, 45])
        if len(rows) < 12:
            story.append(KeepTogether([heading, table]))
        else:
            story.extend([heading, table])
    return _render(s, "Today's Task Completion Report", story, today)


def all_tasks_report_pdf(db: Session, today: date) -> bytes:
    data = all_tasks_report_data(db, today)
    s = _Styles()
    story = [
        Paragraph("All Tasks Completion Report", s.title),
        Paragraph(f"As of {escape(_day(today))}", s.subtitle),
        Paragraph("Summary", s.heading),
    ]

    def summary(name, role, t, style=None):
        return [s.text(name, style), s.text(role, style), s.text(t["tasks"], style), s.text(t["completed"], style),
                s.text(t["in_progress"], style), s.text(t["not_started"], style), s.text(t["late"], style),
                s.text(_hours(t["done_hours"]), style), s.text(_hours(t["left_hours"]), style),
                s.text(f'{t["percent"]}%', style)]

    rows = [summary(p["name"], p["role"], p) for p in data["people"]]
    if data["no_owner"]:
        rows.append(summary("No current owner", "", data["no_owner_totals"]))
    rows.append(summary("All people", "", data["totals"], s.total))
    story.append(_table(s, ["Person", "Role", "Tasks", "Completed", "In progress", "Not started", "Late",
                            "Hours done", "Hours left", "Complete"], rows,
                        [50, 53, 16, 21, 21, 21, 14, 19, 18, 24], total_row=True))

    def section(title, task_rows):
        heading = Paragraph(title, s.heading)
        if not task_rows:
            story.append(KeepTogether([heading, s.text("No tasks assigned.", s.note)]))
            return
        rows = [[s.text(r["title"]), s.text(_day(r["deadline"])), s.text(_hours(r["total_hours"])),
                 s.text(_hours(r["done_hours"])), s.text(_hours(r["left_hours"])),
                 s.status(r["status"])] for r in task_rows]
        table = _table(s, ["Task", "Deadline", "Hours", "Done", "Left", "Status"], rows, [130, 36, 18, 18, 18, 37])
        if len(rows) < 12:
            story.append(KeepTogether([heading, table]))
        else:
            story.extend([heading, table])

    for person in data["people"]:
        section(f'{escape(person["name"])} · {escape(person["role"])}', person["rows"])
    if data["no_owner"]:
        section("No current owner", data["no_owner"])
    return _render(s, "All Tasks Completion Report", story, today)
