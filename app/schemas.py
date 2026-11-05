import re
from datetime import date
from typing import Annotated

from pydantic import (AfterValidator, BaseModel, ConfigDict, Field, StringConstraints,
                      field_validator)

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class PersonIn(BaseModel):
    name: Name
    role: Name
    hours_per_day: float = Field(gt=0, le=24)
    work_days: list[int] = Field(default=[0, 1, 2, 3, 4], min_length=1, max_length=7)

    @field_validator("work_days")
    @classmethod
    def valid_days(cls, days: list[int]) -> list[int]:
        if any(d < 0 or d > 6 for d in days):
            raise ValueError("work_days must be numbers from 0 (Monday) to 6 (Sunday)")
        return sorted(set(days))


def _clean_username(value: str) -> str:
    value = value.strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{3,60}", value):
        raise ValueError("use 3 to 60 letters, numbers, dots, dashes or underscores")
    return value


Username = Annotated[str, AfterValidator(_clean_username)]
Password = Annotated[str, Field(min_length=8, max_length=128)]


class PersonCreate(PersonIn):
    username: Username
    password: Password


class PersonUpdate(PersonIn):
    username: Username | None = None
    password: Password | None = None  # Left out, the password stays the same.


class PersonOut(BaseModel):
    id: int
    name: str
    role: str
    hours_per_day: float
    work_days: list[int]
    username: str | None


class LoginRequest(BaseModel):
    username: str = Field(max_length=60)
    password: str = Field(max_length=128)


class PasswordChange(BaseModel):
    current_password: str = Field(max_length=128)
    new_password: Password


class TaskIn(BaseModel):
    title: Title
    description: str = Field(default="", max_length=5000)
    required_role: Name
    estimated_hours: float = Field(gt=0, le=2000)
    deadline: date
    priority: int = Field(default=2, ge=1, le=3)
    source: str = Field(default="manual", max_length=255)


class TaskUpdate(TaskIn):
    done: bool = False


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    description: str
    required_role: str
    estimated_hours: float
    deadline: date
    priority: int
    done: bool
    source: str


class TaskDraft(BaseModel):
    """A task read by the LLM, waiting for the admin to review it."""

    title: Title
    description: str = ""
    required_role: str = ""
    estimated_hours: float | None = Field(default=None, gt=0, le=2000)
    hours_were_estimated: bool = True
    deadline: date | None = None
    priority: int = Field(default=2, ge=1, le=3)


class ExtractText(BaseModel):
    text: str = Field(min_length=1, max_length=120_000)


class PlanRequest(BaseModel):
    start_date: date | None = None


class AssignmentUpdate(BaseModel):
    done: bool
