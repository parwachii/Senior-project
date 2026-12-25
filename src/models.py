"""Data shapes shared across the exam simulator."""

from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    """Reject unknown keys, so typos in problem files fail loudly."""

    model_config = ConfigDict(extra="forbid")


class Tier(StrEnum):
    HARD = "hard"
    MEDIUM = "medium"
    EASY = "easy"


class Criterion(StrictModel):
    id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    points: int = Field(gt=0)


class ExamRules(StrictModel):
    start_tier: Tier = Tier.HARD
    stuck_limit: int = Field(default=2, ge=1)
    max_turns: int = Field(default=12, ge=1)


class Problem(StrictModel):
    """An instructor-authored question, loaded from YAML or JSON."""

    id: str = Field(pattern=r"^[\w-]+$")  # used in log file names
    title: str = Field(min_length=1)
    question: str = Field(min_length=1)
    model_answer: str = Field(min_length=1)
    rubric: list[Criterion] = Field(min_length=1)
    tiers: dict[Tier, str]
    rules: ExamRules = Field(default_factory=ExamRules)

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        ids = [c.id for c in self.rubric]
        if len(ids) != len(set(ids)):
            raise ValueError("rubric criterion ids must be unique")
        missing = [t.value for t in Tier if t not in self.tiers]
        if missing:
            raise ValueError(f"tiers is missing: {', '.join(missing)}")
        return self

    @classmethod
    def from_file(cls, path: str | Path) -> Self:
        # YAML is a superset of JSON for our purposes, so one parser covers both.
        return cls.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


class StudentStatus(StrEnum):
    PROGRESSING = "progressing"
    STUCK = "stuck"


class Evaluation(StrictModel):
    """The hidden evaluator's judgement of one student answer."""

    status: StudentStatus
    criteria_met: list[str] = Field(default_factory=list)
    rationale: str = ""


class Action(StrEnum):
    """What the examiner should do next."""

    CONTINUE = "continue"
    LOWER_DIFFICULTY = "lower_difficulty"
    END = "end"


class EndReason(StrEnum):
    COMPLETED = "completed"  # every rubric criterion was met
    STUCK_AT_EASIEST = "stuck_at_easiest"
    MAX_TURNS = "max_turns"
    TIME_UP = "time_up"


class ExamState(StrictModel):
    """Live exam progress. Serializable, so it can go straight into the log."""

    tier: Tier
    turn: int = 0
    stuck_streak: int = 0
    # Criterion id -> tier at which it was first met, so the log shows
    # how much support the student needed.
    criteria_met: dict[str, Tier] = Field(default_factory=dict)
    end_reason: EndReason | None = None


class Role(StrEnum):
    EXAMINER = "examiner"
    STUDENT = "student"


class Message(StrictModel):
    role: Role
    tier: Tier  # difficulty in force when this was said
    content: str
    # For a teacher to review; never sent to a model.
    at: datetime | None = None
    pasted_chars: int = 0


class CriterionGrade(StrictModel):
    criterion_id: str
    points: int = Field(ge=0)
    justification: str = Field(min_length=1)


class Grade(StrictModel):
    """The post-exam grader's report."""

    criteria: list[CriterionGrade]
    feedback: str = Field(min_length=1)

    @property
    def score(self) -> int:
        # Added up here because models are unreliable at arithmetic.
        return sum(c.points for c in self.criteria)


class TeacherReview(StrictModel):
    """A teacher's approved points. The AI's grade is kept beside it, unchanged."""

    points: dict[str, float]  # criterion id -> points
    note: str = ""
    reviewed_at: datetime

    @property
    def score(self) -> float:
        return sum(self.points.values())


class ClassSession(StrictModel):
    """A quiz a teacher opens for one class. Students join it with its code."""

    code: str
    name: str
    problem_ids: list[str]
    minutes: int | None = None  # time for each exam, from when the student starts it
    is_open: bool = True  # closing stops new exams; started ones can be finished
    created_at: datetime
    # Exams a teacher chose not to count, which gives the student another attempt.
    excused: list[str] = Field(default_factory=list)  # exam codes


class ExamLog(StrictModel):
    """Everything saved to logs/ for one exam, finished or not."""

    student: str = ""
    student_id: str = ""
    seat: int | None = None
    session: str = ""  # code of the class session, if there was one
    code: str = ""  # lets a web student get back to their exam
    problem_id: str
    model: str
    started_at: datetime
    ends_at: datetime | None = None  # when the time runs out, if there is a limit
    finished_at: datetime | None = None
    transcript: list[Message] = Field(default_factory=list)
    evaluations: list[Evaluation] = Field(default_factory=list)
    state: ExamState
    grade: Grade | None = None
    score: int | None = None  # the AI's score, a draft until there is a review
    max_score: int
    review: TeacherReview | None = None
    # Why there is no grade: the student quit, or a model call failed.
    error: str | None = None
