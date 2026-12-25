"""Student and teacher web pages: python -m src.web

Students are sent only the conversation and written feedback. The model answer,
rubric, scores and difficulty tier stay on the server.
"""

import argparse
import logging
import mimetypes
import os
import re
import secrets
import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from typing import Annotated

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints

from src import exam
from src.llm import LLMClient, LLMError, OpenAIClient
from src.models import ExamLog, Problem, Role, TeacherReview
from src.teacher import MIN_PASSWORD, add_teacher_routes

ROOT = Path(__file__).parent.parent
logger = logging.getLogger("exam")

# Some Windows PCs have the wrong type registered for .js, and browsers refuse it.
mimetypes.add_type("text/javascript", ".js")

# No 0/O, 1/I/L: students may have to copy the code by hand.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CODE_LENGTH = 10
MAX_ANSWER = 8000


class ExamRoom:
    """Holds every web exam and works through the model calls one at a time.

    One worker, because one GPU answers one request at a time anyway. Queueing
    here keeps waiting students from running into the model's time limit.
    """

    def __init__(self, problems: dict[str, Problem], client: LLMClient, logs: Path) -> None:
        self.problems = problems
        self.client = client
        self.logs = logs
        self._exams: dict[str, ExamLog] = {}
        self._queue: list[str] = []  # waiting or being worked on, in order
        self._failed: set[str] = set()
        self._lock = Lock()
        self._worker = ThreadPoolExecutor(max_workers=1)

    def warm_up(self) -> None:
        """Load the model now, so the first student does not wait for it."""

        def load() -> None:
            try:
                self.client.complete([{"role": "user", "content": "Reply with: ok"}])
                logger.info("The model is ready.")
            except LLMError as exc:
                logger.error("The model is not working: %s", exc)

        self._worker.submit(load)

    def close(self) -> None:
        # Unfinished work is already saved and continues after a restart.
        self._worker.shutdown(wait=False, cancel_futures=True)

    def start(self, problem_id: str, student: str) -> ExamLog:
        problem = self.problems.get(problem_id)
        if problem is None:
            raise HTTPException(404, "That problem does not exist.")
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        log = exam.start_exam(problem, self.client.model, student, code)
        with self._lock:
            self._store(log)
        return log

    def view(self, code: str) -> dict:
        """Everything a student may see about their exam."""
        with self._lock:
            log = self._find(code)
            # After a restart nothing is queued, so pick up where the exam stopped.
            if self._has_work(log) and code not in self._failed:
                self._enqueue(code)
            return self._view(log)

    def answer(self, code: str, text: str, number: int, pasted_chars: int) -> dict:
        with self._lock:
            log = self._find(code)
            if number != self._answers(log) + 1 or not exam.is_students_turn(log):
                raise HTTPException(409, "That answer was already sent.")
            exam.add_answer(log, text, pasted_chars)
            self._store(log)
            self._enqueue(code)
            return self._view(log)

    def retry(self, code: str) -> dict:
        with self._lock:
            log = self._find(code)
            self._failed.discard(code)
            if self._has_work(log):
                self._enqueue(code)
            return self._view(log)

    def all_logs(self) -> dict[str, ExamLog]:
        """Every saved exam by file name, including command-line ones. For teachers."""
        logs = {}
        # Locked, because Windows cannot replace a file while it is being read.
        with self._lock:
            for path in self.logs.glob("*.json"):
                try:
                    logs[path.stem] = self._read(path)
                except ValueError:
                    logger.warning("Skipped a file that is not an exam: %s", path.name)
        return logs

    def one_log(self, exam_id: str) -> ExamLog:
        with self._lock:
            return self._read(self._path(exam_id))

    def save_review(self, exam_id: str, review: TeacherReview) -> ExamLog:
        with self._lock:
            path = self._path(exam_id)
            log = self._read(path)
            # A finished exam has no more model work that could overwrite the review.
            if not exam.is_finished(log):
                raise HTTPException(409, "Only finished exams can be scored.")
            log.review = review
            exam.write_log(log, path)
            if log.code in self._exams:
                self._exams[log.code] = log
            return log

    # The methods below need the lock to be held, except _work.

    def _path(self, exam_id: str) -> Path:
        path = self.logs / f"{exam_id}.json"
        if not re.fullmatch(r"[\w-]+", exam_id) or not path.is_file():
            raise HTTPException(404, "That exam does not exist.")
        return path

    @staticmethod
    def _read(path: Path) -> ExamLog:
        return ExamLog.model_validate_json(path.read_text(encoding="utf-8"))

    def _find(self, code: str) -> ExamLog:
        if log := self._exams.get(code):
            return log
        # Checked before use in a file pattern.
        if re.fullmatch(f"[{CODE_ALPHABET}]{{{CODE_LENGTH}}}", code):
            for path in self.logs.glob(f"*_{code}.json"):
                log = self._read(path)
                if log.problem_id in self.problems:
                    self._exams[code] = log
                    return log
        raise HTTPException(404, "No exam has that code.")

    def _store(self, log: ExamLog) -> None:
        self._exams[log.code] = log
        exam.save_log(log, self.logs)

    @staticmethod
    def _has_work(log: ExamLog) -> bool:
        return not exam.is_students_turn(log) and not exam.is_finished(log)

    @staticmethod
    def _answers(log: ExamLog) -> int:
        return sum(m.role is Role.STUDENT for m in log.transcript)

    def _enqueue(self, code: str) -> None:
        if code not in self._queue:
            self._queue.append(code)
            self._worker.submit(self._work, code)

    def _work(self, code: str) -> None:
        def publish(changed: ExamLog) -> None:
            with self._lock:
                self._store(changed.model_copy(deep=True))

        with self._lock:
            # Work on a copy, so students never read a half-finished step.
            log = self._exams[code].model_copy(deep=True)
        failed = False
        try:
            problem = self.problems[log.problem_id]
            exam.respond(problem, self.client, log, publish)
            exam.grade_if_over(problem, self.client, log, publish)
        except Exception:
            # Students get a retry button; the details are for whoever runs the server.
            logger.exception("Exam %s stopped", code)
            failed = True
        with self._lock:
            if failed:
                self._failed.add(code)
            self._queue.remove(code)

    def _view(self, log: ExamLog) -> dict:
        problem = self.problems[log.problem_id]
        if exam.is_finished(log):
            status = "finished"
        elif exam.is_students_turn(log):
            status = "your_turn"
        elif log.code in self._failed:
            status = "failed"
        elif log.state.end_reason is not None:
            status = "grading"
        else:
            status = "thinking"
        return {
            "code": log.code,
            "student": log.student,
            "title": problem.title,
            "status": status,
            "ahead": self._queue.index(log.code) if log.code in self._queue else 0,
            "answers": self._answers(log),
            "max_answers": problem.rules.max_turns,
            "messages": [{"role": m.role, "content": m.content} for m in log.transcript],
            "feedback": log.grade.feedback if log.grade else None,
        }


class NewExam(BaseModel):
    student: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)
    ]
    problem_id: str


class NewAnswer(BaseModel):
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_ANSWER)
    ]
    number: int  # which answer this is, so a double click cannot send it twice
    pasted_chars: int = Field(default=0, ge=0)


def create_app(room: ExamRoom, teacher_password: str = "") -> FastAPI:
    """Without a teacher password, the teacher page stays switched off."""

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        room.warm_up()
        yield
        room.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/problems")
    def list_problems() -> list[dict]:
        return [{"id": p.id, "title": p.title} for p in room.problems.values()]

    @app.post("/api/exams", status_code=201)
    def start(new: NewExam) -> dict:
        return {"code": room.start(new.problem_id, new.student).code}

    @app.get("/api/exams/{code}")
    def view(code: str) -> dict:
        return room.view(code)

    @app.post("/api/exams/{code}/answers")
    def answer(code: str, new: NewAnswer) -> dict:
        return room.answer(code, new.text, new.number, new.pasted_chars)

    @app.post("/api/exams/{code}/retry")
    def retry(code: str) -> dict:
        return room.retry(code)

    static = Path(__file__).parent / "static"

    @app.get("/teacher")
    def teacher_page() -> FileResponse:
        return FileResponse(static / "teacher.html")

    add_teacher_routes(app, room, teacher_password)
    app.mount("/", StaticFiles(directory=static, html=True))
    return app


def lan_address() -> str:
    """This computer's address on the local network. Sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            return probe.getsockname()[0]
        except OSError:
            return "this computer's IP address"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the student web page.")
    parser.add_argument("--lan", action="store_true", help="let other computers connect")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    logger.setLevel(logging.INFO)
    load_dotenv(ROOT / ".env")
    try:
        found = [Problem.from_file(p) for p in sorted((ROOT / "problems").glob("*.yaml"))]
        client = OpenAIClient.from_env()
    except (OSError, ValueError, LLMError) as exc:
        print(f"Cannot start: {exc}", file=sys.stderr)
        return 1

    password = os.environ.get("TEACHER_PASSWORD", "")
    if password and len(password) < MIN_PASSWORD:
        print(f"Cannot start: TEACHER_PASSWORD needs {MIN_PASSWORD}+ characters", file=sys.stderr)
        return 1

    print(f"Students: http://localhost:{args.port}")
    if password:
        print(f"Teacher:  http://localhost:{args.port}/teacher")
    else:
        print("Teacher page is off. To use it, set TEACHER_PASSWORD in .env.")
    if args.lan:
        print(f"Other computers: http://{lan_address()}:{args.port}")
    print("Press Ctrl+C to stop.", flush=True)
    app = create_app(ExamRoom({p.id: p for p in found}, client, ROOT / "logs"), password)
    uvicorn.run(
        app,
        host="0.0.0.0" if args.lan else "127.0.0.1",
        port=args.port,
        log_level="warning",  # also keeps exam codes out of the console
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
