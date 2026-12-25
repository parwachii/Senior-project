"""Teacher routes: sign in, read exams, approve or change scores, export CSV."""

import csv
import io
import secrets
import time
from collections import defaultdict
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field

from src.models import ExamLog, Problem, Role, TeacherReview

if TYPE_CHECKING:
    from src.web import ExamRoom

COOKIE = "teacher"
MIN_PASSWORD = 10
SESSION_SECONDS = 8 * 60 * 60
MAX_FAILURES = 5
LOCKOUT_SECONDS = 60


class Sessions:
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


def status_of(log: ExamLog) -> str:
    if log.review:
        return "approved"
    if log.grade:
        return "needs_review"
    return "unfinished"


def summary(exam_id: str, log: ExamLog, problems: dict[str, Problem]) -> dict:
    problem = problems.get(log.problem_id)
    return {
        "id": exam_id,
        "student": log.student,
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


def detail(exam_id: str, log: ExamLog, problems: dict[str, Problem]) -> dict:
    problem = problems.get(log.problem_id)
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
    return summary(exam_id, log, problems) | {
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
        ["student", "problem", "started_utc", "status", "final_score", "ai_draft_score"]
        + ["max_score", "answers", "pasted_chars", "teacher_note", "exam_id"]
    )
    for r in rows:
        writer.writerow(
            [
                spreadsheet_safe(r["student"]),
                spreadsheet_safe(r["title"]),
                f"{r['started_at']:%Y-%m-%d %H:%M}",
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
    sessions = Sessions(password)

    def signed_in(request: Request) -> None:
        if not sessions.is_valid(request.cookies.get(COOKIE)):
            raise HTTPException(401, "Please sign in.")

    teacher_only = [Depends(signed_in)]

    def rows() -> tuple[list[dict], dict[str, str]]:
        logs = room.all_logs()
        items = [summary(exam_id, log, room.problems) for exam_id, log in logs.items()]
        items.sort(key=lambda r: r["started_at"], reverse=True)
        return items, {i: log.review.note if log.review else "" for i, log in logs.items()}

    @app.post("/api/teacher/sign-in", status_code=204)
    def sign_in(body: SignIn, request: Request, response: Response) -> None:
        address = request.client.host if request.client else ""
        # Not marked "secure", because the page runs on plain HTTP on a local network.
        response.set_cookie(
            COOKIE,
            sessions.sign_in(body.password, address),
            max_age=SESSION_SECONDS,
            httponly=True,
            samesite="strict",
            path="/api/teacher",
        )

    @app.post("/api/teacher/sign-out", status_code=204)
    def sign_out(request: Request, response: Response) -> None:
        sessions.sign_out(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE, path="/api/teacher")

    @app.get("/api/teacher/exams", dependencies=teacher_only)
    def list_exams() -> list[dict]:
        return rows()[0]

    @app.get("/api/teacher/exams/{exam_id}", dependencies=teacher_only)
    def read_exam(exam_id: str) -> dict:
        return detail(exam_id, room.one_log(exam_id), room.problems)

    @app.put("/api/teacher/exams/{exam_id}/review", dependencies=teacher_only)
    def review_exam(exam_id: str, body: NewReview) -> dict:
        log = room.one_log(exam_id)
        if not detail(exam_id, log, room.problems)["can_score"]:
            raise HTTPException(409, "This exam can't be scored.")
        check_points(body.points, room.problems[log.problem_id])
        review = TeacherReview(
            points=body.points, note=body.note.strip(), reviewed_at=datetime.now(UTC)
        )
        return detail(exam_id, room.save_review(exam_id, review), room.problems)

    @app.get("/api/teacher/export.csv", dependencies=teacher_only)
    def export() -> Response:
        name = f"exam-scores-{datetime.now():%Y-%m-%d}.csv"
        return Response(
            to_csv(*rows()),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )
