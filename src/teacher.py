"""Teacher routes: sign in, read exams, approve or change scores, export CSV."""

import csv
import io
import re
import secrets
import time
from collections import defaultdict
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from src.models import (
    ClassSession,
    Criterion,
    EndReason,
    ExamLog,
    ExamRules,
    Problem,
    Role,
    TeacherReview,
    Tier,
)

if TYPE_CHECKING:
    from src.web import ExamRoom

COOKIE = "teacher"
MIN_PASSWORD = 10
MAX_MINUTES = 300
SESSION_SECONDS = 8 * 60 * 60
MAX_FAILURES = 5
LOCKOUT_SECONDS = 60
# The same for every problem, so scores and exam lengths can be compared.
RUBRIC_POINTS = 10
RULES = ExamRules(max_turns=5)

Line = Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]


class SignIns:
    """Signed-in teachers. Kept in memory, so a restart signs everyone out."""

    def __init__(self, password: str) -> None:
        self._password = password.encode()
        self._expires: dict[str, float] = {}
        self._failures: dict[str, list[float]] = defaultdict(list)

    def sign_in(self, password: str, address: str) -> str:
        if not self._password:
            raise HTTPException(503, "The teacher page is off. Set TEACHER_PASSWORD in .env.")
        now = time.monotonic()
        recent = [t for t in self._failures[address] if now - t < LOCKOUT_SECONDS]
        self._failures[address] = recent
        if len(recent) >= MAX_FAILURES:
            raise HTTPException(429, "Too many wrong passwords. Wait a minute and try again.")
        if not secrets.compare_digest(password.encode(), self._password):
            recent.append(now)
            raise HTTPException(401, "Wrong password.")
        del self._failures[address]
        token = secrets.token_urlsafe(32)
        self._expires[token] = now + SESSION_SECONDS
        return token

    def is_valid(self, token: str | None) -> bool:
        return token is not None and self._expires.get(token, 0) > time.monotonic()

    def sign_out(self, token: str | None) -> None:
        self._expires.pop(token or "", None)


class SignIn(BaseModel):
    password: str = Field(max_length=200)


class NewReview(BaseModel):
    points: dict[str, float]
    note: str = Field(default="", max_length=2000)


class NewSession(BaseModel):
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)
    ]
    problem_ids: list[str]
    minutes: int | None = Field(default=None, ge=1, le=MAX_MINUTES)  # none: no time limit


class SessionChange(BaseModel):
    is_open: bool


class AttemptChange(BaseModel):
    another: bool


class NewCriterion(BaseModel):
    name: Line
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
    points: int


class NewProblem(BaseModel):
    title: Line
    question: Text
    model_answer: Text
    rubric: list[NewCriterion]
    tiers: dict[Tier, Text]


def simple_id(text: str) -> str:
    """Plain lower-case letters, digits and underscores, safe in file names and AI replies."""
    return re.sub(r"[^a-z0-9]+", "_", text.lower())[:40].strip("_")


def to_problem(new: NewProblem, problem_id: str = "new") -> Problem:
    """Check a teacher's problem. The messages are shown on the page."""
    texts = [new.title, new.question, new.model_answer, *new.tiers.values()]
    texts += [text for c in new.rubric for text in (c.name, c.description)]
    if not all(texts) or new.tiers.keys() != set(Tier):
        raise HTTPException(422, "Fill in every box.")
    points = [c.points for c in new.rubric]
    if sum(points) != RUBRIC_POINTS or min(points) < 1:
        raise HTTPException(
            422, f"The rubric must add up to {RUBRIC_POINTS} points, with at least 1 for each item."
        )
    ids = [simple_id(c.name) or f"item_{n}" for n, c in enumerate(new.rubric, 1)]
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "Give each rubric item a different name.")
    # The examiner reads the guidance, and must never be given the answer.
    guidance = "\n".join(new.tiers.values())
    for line in map(str.strip, new.model_answer.splitlines()):
        if len(line) >= 10 and line in guidance:
            raise HTTPException(
                422, f'The examiner guidance contains part of the model answer: "{line}"'
            )
    return Problem(
        id=problem_id,
        title=new.title,
        question=new.question,
        model_answer=new.model_answer,
        rubric=[
            Criterion(id=i, description=c.description, points=c.points)
            for i, c in zip(ids, new.rubric)
        ],
        tiers=new.tiers,
        rules=RULES,
    )


def status_of(log: ExamLog) -> str:
    if log.review:
        return "approved"
    if log.grade:
        return "needs_review"
    return "unfinished"


def summary(exam_id: str, log: ExamLog, room: "ExamRoom") -> dict:
    problem = room.problems.get(log.problem_id)
    session = room.all_sessions().get(log.session)
    return {
        "id": exam_id,
        "student": log.student,
        "student_id": log.student_id,
        "seat": log.seat,
        "session": log.session,
        "session_name": session.name if session else "",
        # False once a teacher has allowed another attempt in its place.
        "counts": not session or log.code not in session.excused,
        "title": problem.title if problem else log.problem_id,
        "started_at": log.started_at,
        "finished_at": log.finished_at,
        "status": status_of(log),
        "answers": sum(m.role is Role.STUDENT for m in log.transcript),
        "pasted_chars": sum(m.pasted_chars for m in log.transcript),
        "ai_score": log.score,
        "final_score": log.review.score if log.review else None,
        "max_score": log.max_score,
    }


def detail(exam_id: str, log: ExamLog, room: "ExamRoom") -> dict:
    problem = room.problems.get(log.problem_id)
    session = room.all_sessions().get(log.session)
    graded = {c.criterion_id: c for c in log.grade.criteria} if log.grade else {}
    # The problem file may have been edited or removed since the exam.
    can_score = problem is not None and {c.id for c in problem.rubric} == graded.keys()
    evaluations = iter(log.evaluations)
    messages = []
    for m in log.transcript:
        message = m.model_dump(include={"role", "tier", "content", "at", "pasted_chars"})
        evaluation = next(evaluations, None) if m.role is Role.STUDENT else None
        message["ai_note"] = evaluation.rationale if evaluation else ""
        messages.append(message)
    return summary(exam_id, log, room) | {
        "code": log.code,  # for a student who lost it
        "another_attempt": log.code in session.excused if session else None,
        "time_up": log.state.end_reason is EndReason.TIME_UP,
        "messages": messages,
        "feedback": log.grade.feedback if log.grade else None,
        "error": log.error,
        "model_answer": problem.model_answer if problem else None,
        "note": log.review.note if log.review else "",
        "can_score": can_score,
        "criteria": [
            {
                "id": c.id,
                "description": c.description,
                "max_points": c.points,
                "ai_points": graded[c.id].points,
                "ai_reason": graded[c.id].justification,
                "points": log.review.points.get(c.id) if log.review else None,
            }
            for c in (problem.rubric if can_score else [])
        ],
    }


def check_points(points: dict[str, float], problem: Problem) -> None:
    maximum = {c.id: c.points for c in problem.rubric}
    if points.keys() != maximum.keys():
        raise HTTPException(422, "Give points for every rubric item.")
    for criterion_id, value in points.items():
        if not 0 <= value <= maximum[criterion_id]:  # also refuses NaN
            raise HTTPException(
                422, f"{criterion_id}: points must be from 0 to {maximum[criterion_id]}."
            )


def spreadsheet_safe(text: str) -> str:
    """Stop Excel from running a student's name or a note as a formula."""
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def to_csv(rows: list[dict], notes: dict[str, str]) -> str:
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(
        ["session", "seat", "student_id", "student", "problem", "started_utc", "counts", "status", "final_score", "ai_draft_score"]
        + ["max_score", "answers", "pasted_chars", "teacher_note", "exam_id"]
    )
    for r in rows:
        writer.writerow(
            [
                spreadsheet_safe(r["session_name"] or r["session"]),
                r["seat"],
                r["student_id"],
                spreadsheet_safe(r["student"]),
                spreadsheet_safe(r["title"]),
                f"{r['started_at']:%Y-%m-%d %H:%M}",
                "yes" if r["counts"] else "no",
                r["status"],
                "" if r["final_score"] is None else f"{r['final_score']:g}",
                "" if r["ai_score"] is None else r["ai_score"],
                r["max_score"],
                r["answers"],
                r["pasted_chars"],
                spreadsheet_safe(notes[r["id"]]),
                r["id"],
            ]
        )
    return "\ufeff" + out.getvalue()  # the mark makes Excel read UTF-8


def add_teacher_routes(app: FastAPI, room: "ExamRoom", password: str) -> None:
    sign_ins = SignIns(password)

    def signed_in(request: Request) -> None:
        if not sign_ins.is_valid(request.cookies.get(COOKIE)):
            raise HTTPException(401, "Please sign in.")

    teacher_only = [Depends(signed_in)]

    def rows() -> tuple[list[dict], dict[str, str]]:
        logs = room.all_logs()
        items = [summary(exam_id, log, room) for exam_id, log in logs.items()]
        items.sort(key=lambda r: r["started_at"], reverse=True)
        return items, {i: log.review.note if log.review else "" for i, log in logs.items()}

    def show_session(session: ClassSession) -> dict:
        titles = [room.problems[i].title for i in session.problem_ids if i in room.problems]
        shown = {"code", "name", "minutes", "is_open", "created_at"}
        return session.model_dump(include=shown) | {"problems": titles}

    @app.post("/api/teacher/sign-in", status_code=204)
    def sign_in(body: SignIn, request: Request, response: Response) -> None:
        address = request.client.host if request.client else ""
        # Not marked "secure", because the page runs on plain HTTP on a local network.
        response.set_cookie(
            COOKIE,
            sign_ins.sign_in(body.password, address),
            max_age=SESSION_SECONDS,
            httponly=True,
            samesite="strict",
            path="/api/teacher",
        )

    @app.post("/api/teacher/sign-out", status_code=204)
    def sign_out(request: Request, response: Response) -> None:
        sign_ins.sign_out(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE, path="/api/teacher")

    @app.get("/api/teacher/exams", dependencies=teacher_only)
    def list_exams() -> list[dict]:
        return rows()[0]

    @app.get("/api/teacher/exams/{exam_id}", dependencies=teacher_only)
    def read_exam(exam_id: str) -> dict:
        return detail(exam_id, room.one_log(exam_id), room)

    @app.put("/api/teacher/exams/{exam_id}/review", dependencies=teacher_only)
    def review_exam(exam_id: str, body: NewReview) -> dict:
        log = room.one_log(exam_id)
        if not detail(exam_id, log, room)["can_score"]:
            raise HTTPException(409, "This exam can't be scored.")
        check_points(body.points, room.problems[log.problem_id])
        review = TeacherReview(
            points=body.points, note=body.note.strip(), reviewed_at=datetime.now(UTC)
        )
        return detail(exam_id, room.save_review(exam_id, review), room)

    @app.put("/api/teacher/exams/{exam_id}/attempt", dependencies=teacher_only)
    def change_attempt(exam_id: str, body: AttemptChange) -> dict:
        return detail(exam_id, room.set_excused(exam_id, body.another), room)

    @app.get("/api/teacher/sessions", dependencies=teacher_only)
    def list_sessions() -> dict:
        found = sorted(room.all_sessions().values(), key=lambda s: s.created_at, reverse=True)
        return {
            "sessions": [show_session(s) for s in found],
            "problems": [{"id": p.id, "title": p.title} for p in room.problems.values()],
        }

    @app.post("/api/teacher/sessions", status_code=201, dependencies=teacher_only)
    def create_session(body: NewSession) -> dict:
        return show_session(room.create_session(body.name, body.problem_ids, body.minutes))

    @app.put("/api/teacher/sessions/{code}", dependencies=teacher_only)
    def change_session(code: str, body: SessionChange) -> dict:
        return show_session(room.set_open(code, body.is_open))

    @app.get("/api/teacher/problems", dependencies=teacher_only)
    def list_problems() -> list[dict]:
        return [
            p.model_dump(exclude={"rules"}) | {"added": added, "can_edit": can_edit}
            for p, added, can_edit in room.list_problems()
        ]

    @app.post("/api/teacher/problems", status_code=201, dependencies=teacher_only)
    def add_problem(body: NewProblem) -> dict:
        return {"id": room.add_problem(to_problem(body)).id}

    @app.put("/api/teacher/problems/{problem_id}", dependencies=teacher_only)
    def change_problem(problem_id: str, body: NewProblem) -> dict:
        if not re.fullmatch(r"[\w-]+", problem_id):
            raise HTTPException(404, "That problem does not exist.")
        return {"id": room.change_problem(to_problem(body, problem_id)).id}

    @app.get("/api/teacher/export.csv", dependencies=teacher_only)
    def export(session: str = "") -> Response:
        items, notes = rows()
        items = [r for r in items if not session or r["session"] == session]
        # Code as well as name, so two sessions with the same name stay apart.
        items.sort(
            key=lambda r: (
                r["session_name"],
                r["session"],
                r["seat"] or 0,
                r["student_id"],
                r["title"],
            )
        )
        # An unknown code matches nothing, so only a real one is put in the header.
        suffix = f"-{session}" if items and session else ""
        name = f"exam-scores{suffix}-{datetime.now():%Y-%m-%d}.csv"
        return Response(
            to_csv(items, notes),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )
