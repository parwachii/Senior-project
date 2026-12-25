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
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Annotated

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AfterValidator, BaseModel, Field, StringConstraints

from src import exam
from src.llm import LLMClient, LLMError, OpenAIClient
from src.models import ClassSession, EndReason, ExamLog, Problem, Role, TeacherReview
from src.teacher import MIN_PASSWORD, add_teacher_routes, simple_id

ROOT = Path(__file__).parent.parent
logger = logging.getLogger("exam")

# Some Windows PCs have the wrong type registered for .js, and browsers refuse it.
mimetypes.add_type("text/javascript", ".js")

# No 0/O, 1/I/L: students may have to copy the code by hand.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CODE_LENGTH = 10
SESSION_CODE_LENGTH = 6  # short, because a whole class types it from the board
MAX_ANSWER = 8000
MAX_PARALLEL = 50
CLOCK_SECONDS = 1.0  # how often to look for exams whose time is up
RETRY_SECONDS = 30.0  # wait this long before grading a late exam again after a failure
MAX_FAILURES = 5  # then leave it, so a model that keeps failing doesn't cost more


def new_code(length: int) -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))


class ExamRoom:
    """Holds every web exam and answers up to `parallel` students at once.

    Ollama normally answers one request at a time, so a local model needs only 1.
    Queueing here keeps waiting students from running into the model's time limit.
    """

    def __init__(
        self, problems: dict[str, Problem], client: LLMClient, logs: Path, parallel: int = 1
    ) -> None:
        own = exam.load_teacher_problems(logs)
        # Replaced, never changed in place, so it can be read without the lock.
        self.problems = own | problems
        self._teacher_made = own.keys() - problems.keys()
        self.client = client
        self.logs = logs
        self._exams: dict[str, ExamLog] = {}
        self._queue: list[str] = []  # waiting or being worked on, in order
        self._failed: dict[str, float] = {}  # exam code -> when it failed
        self._failures: Counter[str] = Counter()
        self._lock = Lock()
        self._parallel = parallel
        self._workers = ThreadPoolExecutor(max_workers=parallel)
        self._closing = Event()
        self._sessions: dict[str, ClassSession] = {}
        for path in (logs / "sessions").glob("*.json"):
            try:
                session = ClassSession.model_validate_json(path.read_text(encoding="utf-8"))
                self._sessions[session.code] = session
            except ValueError:
                logger.error("Skipped a class session that can't be read: %s", path.name)

    def warm_up(self) -> None:
        """Load the model now, so the first student does not wait for it."""

        def load() -> None:
            try:
                self.client.complete([{"role": "user", "content": "Reply with: ok"}])
                logger.info("The model is ready.")
            except LLMError as exc:
                logger.error("The model is not working: %s", exc)

        self._workers.submit(load)

    def start_clock(self) -> None:
        """End exams on time from now on, even if the student has closed the page."""
        with self._lock:
            for log in self._read_all("*.json").values():
                if log.ends_at and not exam.is_finished(log) and log.problem_id in self.problems:
                    self._exams.setdefault(log.code, log)

        def run() -> None:
            while not self._closing.wait(CLOCK_SECONDS):
                try:
                    self.end_late_exams()
                except Exception:
                    logger.exception("Could not end an exam on time. Trying again.")

        Thread(target=run, name="exam-clock", daemon=True).start()

    def end_late_exams(self) -> None:
        with self._lock:
            for log in self._exams.values():
                self._end_if_too_late(log)
                if exam.time_is_up(log) and self._has_work(log):
                    self._finish_late(log.code)

    def close(self) -> None:
        self._closing.set()
        # Unfinished work is already saved and continues after a restart.
        self._workers.shutdown(wait=False, cancel_futures=True)

    def start(
        self,
        problem_id: str,
        student: str,
        student_id: str = "",
        session_code: str = "",
        seat: int | None = None,
    ) -> ExamLog:
        minutes = None
        # Checked and saved under one lock, so two quick clicks cannot both start,
        # and a teacher cannot change the problem in between.
        with self._lock:
            problem = self.problems.get(problem_id)
            if problem is None:
                raise HTTPException(404, "That problem does not exist.")
            if session_code:
                session = self._open_session(session_code)
                if problem_id not in session.problem_ids:
                    raise HTTPException(404, "That problem is not part of this class session.")
                self._check_attempts(session, problem_id, student_id)
                minutes = session.minutes
            log = exam.start_exam(
                problem,
                self.client.model,
                student,
                new_code(CODE_LENGTH),
                student_id,
                session_code,
                seat,
                minutes,
            )
            self._store(log)
        return log

    def join(self, session_code: str) -> dict:
        """What a student sees after entering a class code."""
        with self._lock:
            session = self._open_session(session_code)
            return {
                "code": session.code,
                "name": session.name,
                "minutes": session.minutes,
                "problems": [
                    {"id": i, "title": self.problems[i].title}
                    for i in session.problem_ids
                    if i in self.problems
                ],
            }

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
            self._end_if_too_late(log)
            if log.state.end_reason is EndReason.TIME_UP:
                raise HTTPException(409, "Time is up, so this answer arrived too late.")
            if number != self._answers(log) + 1 or not exam.is_students_turn(log):
                raise HTTPException(409, "That answer was already sent.")
            exam.add_answer(log, text, pasted_chars)
            self._store(log)
            self._enqueue(code)
            return self._view(log)

    def retry(self, code: str) -> dict:
        with self._lock:
            log = self._find(code)
            self._failed.pop(code, None)
            if self._has_work(log):
                self._enqueue(code)
            return self._view(log)

    def all_logs(self) -> dict[str, ExamLog]:
        """Every saved exam by file name, including command-line ones. For teachers."""
        with self._lock:
            return self._read_all("*.json")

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
            exam.write_json(log, path)
            if log.code in self._exams:
                self._exams[log.code] = log
            return log

    def all_sessions(self) -> dict[str, ClassSession]:
        with self._lock:
            return dict(self._sessions)

    def create_session(
        self, name: str, problem_ids: list[str], minutes: int | None = None
    ) -> ClassSession:
        if not problem_ids or not set(problem_ids) <= self.problems.keys():
            raise HTTPException(422, "Choose at least one problem from the list.")
        with self._lock:
            code = new_code(SESSION_CODE_LENGTH)
            while code in self._sessions:
                code = new_code(SESSION_CODE_LENGTH)
            session = ClassSession(
                code=code,
                name=name,
                problem_ids=list(dict.fromkeys(problem_ids)),
                minutes=minutes,
                created_at=datetime.now(UTC),
            )
            return self._store_session(session)

    def set_open(self, session_code: str, is_open: bool) -> ClassSession:
        with self._lock:
            session = self._sessions.get(session_code)
            if session is None:
                raise HTTPException(404, "That class session does not exist.")
            return self._store_session(session.model_copy(update={"is_open": is_open}))

    def set_excused(self, exam_id: str, excused: bool) -> ExamLog:
        """Stop counting an exam as the student's attempt, or count it again."""
        with self._lock:
            log = self._read(self._path(exam_id))
            session = self._sessions.get(log.session)
            if session is None:
                raise HTTPException(409, "This exam is not part of a class session.")
            codes = [c for c in session.excused if c != log.code]
            if excused:
                codes.append(log.code)
            self._store_session(session.model_copy(update={"excused": codes}))
            return log

    def list_problems(self) -> list[tuple[Problem, bool, bool]]:
        """Every problem, whether a teacher added it, and whether it can still be changed."""
        with self._lock:
            used = self._used_problems()
            return [
                (p, p.id in self._teacher_made, p.id in self._teacher_made - used)
                for p in self.problems.values()
            ]

    def add_problem(self, problem: Problem) -> Problem:
        """Save a teacher's problem under a new id made from its title."""
        with self._lock:
            # The prefix keeps it apart from files added to problems/ later.
            name = f"custom_{simple_id(problem.title) or 'problem'}"
            taken = self.problems.keys() | self._used_problems()
            number = 1
            while (new_id := name if number == 1 else f"{name}_{number}") in taken:
                number += 1
            return self._store_problem(problem.model_copy(update={"id": new_id}))

    def change_problem(self, problem: Problem) -> Problem:
        with self._lock:
            if problem.id not in self.problems:
                raise HTTPException(404, "That problem does not exist.")
            if problem.id not in self._teacher_made:
                raise HTTPException(409, "This problem is built in. Copy it to make your own.")
            # Its rubric and rules are needed to continue, mark and review those exams.
            if problem.id in self._used_problems():
                raise HTTPException(
                    409, "A student has started this problem, so it can't be changed. Copy it."
                )
            return self._store_problem(problem)

    # The methods below need the lock to be held, except _work.

    def _used_problems(self) -> set[str]:
        return {log.problem_id for log in self._read_all("*.json").values()}

    def _store_problem(self, problem: Problem) -> Problem:
        folder = self.logs / "problems"
        folder.mkdir(parents=True, exist_ok=True)
        exam.write_json(problem, folder / f"{problem.id}.json")
        self.problems = self.problems | {problem.id: problem}
        self._teacher_made = self._teacher_made | {problem.id}
        return problem

    def _open_session(self, session_code: str) -> ClassSession:
        session = self._sessions.get(session_code)
        if session is None:
            raise HTTPException(404, "No class has that code. Check it with your teacher.")
        if not session.is_open:
            raise HTTPException(409, "This class session is closed.")
        return session

    def _store_session(self, session: ClassSession) -> ClassSession:
        folder = self.logs / "sessions"
        folder.mkdir(parents=True, exist_ok=True)
        exam.write_json(session, folder / f"{session.code}.json")
        self._sessions[session.code] = session
        return session

    def _check_attempts(self, session: ClassSession, problem_id: str, student_id: str) -> None:
        for log in self._read_all(f"*_{problem_id}_*.json").values():
            if (
                log.session == session.code
                and log.problem_id == problem_id
                and log.student_id == student_id
                and log.code not in session.excused
            ):
                # The exam code is not given out: anyone can type a classmate's ID.
                raise HTTPException(
                    409,
                    "This student ID has already finished this problem. Ask your teacher if you need another attempt."
                    if exam.is_finished(log)
                    else "This student ID has already started this problem. Continue it below with its exam code, or ask your teacher.",
                )

    def _read_all(self, pattern: str) -> dict[str, ExamLog]:
        # Needs the lock, because Windows cannot replace a file while it is being read.
        logs = {}
        for path in self.logs.glob(pattern):
            try:
                logs[path.stem] = self._read(path)
            except ValueError:
                logger.warning("Skipped a file that is not an exam: %s", path.name)
        return logs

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

    def _end_if_too_late(self, log: ExamLog) -> None:
        if exam.end_if_too_late(self.problems[log.problem_id], log):
            self._store(log)

    def _finish_late(self, code: str) -> None:
        """Continue without the student, who may not be there to press Try again."""
        if code in self._failed:
            if (
                self._failures[code] >= MAX_FAILURES
                or time.monotonic() - self._failed[code] < RETRY_SECONDS
            ):
                return
            del self._failed[code]
        self._enqueue(code)

    @staticmethod
    def _has_work(log: ExamLog) -> bool:
        return not exam.is_students_turn(log) and not exam.is_finished(log)

    @staticmethod
    def _answers(log: ExamLog) -> int:
        return sum(m.role is Role.STUDENT for m in log.transcript)

    def _enqueue(self, code: str) -> None:
        # An exam stays listed until its step is done, so two workers never share one.
        if code not in self._queue:
            self._queue.append(code)
            self._workers.submit(self._work, code)

    def _ahead(self, code: str) -> int:
        """How many students must be answered before this one's turn starts."""
        if code not in self._queue:
            return 0
        return max(0, self._queue.index(code) - self._parallel + 1)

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
                self._failed[code] = time.monotonic()
                self._failures[code] += 1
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
        seconds_left = None
        if log.ends_at and log.state.end_reason is None:
            seconds_left = max(0, (log.ends_at - exam.now()).total_seconds())
        return {
            "code": log.code,
            "student": log.student,
            "student_id": log.student_id,
            "seat": log.seat,
            "session": log.session,
            "title": problem.title,
            "status": status,
            "ahead": self._ahead(log.code),
            "seconds_left": seconds_left,
            "time_up": log.state.end_reason is EndReason.TIME_UP,
            "answers": self._answers(log),
            "max_answers": problem.rules.max_turns,
            "messages": [{"role": m.role, "content": m.content} for m in log.transcript],
            "feedback": log.grade.feedback if log.grade else None,
        }


def tidy_number(text: str) -> str:
    """Remove spaces and dashes, and turn Thai or full-width digits into 0-9."""
    digits = (str(unicodedata.decimal(c)) if c.isdecimal() else c for c in text)
    return re.sub(r"[\s-]", "", "".join(digits))


Number = Annotated[str, StringConstraints(max_length=30), AfterValidator(tidy_number)]


class NewExam(BaseModel):
    student: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=80)
    ] = ""  # not asked for in a class session, where the ID and seat are used
    problem_id: str
    student_id: Number = ""
    seat: Number = ""
    session: str = ""


class NewAnswer(BaseModel):
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_ANSWER)
    ]
    number: int  # which answer this is, so a double click cannot send it twice
    pasted_chars: int = Field(default=0, ge=0)


def create_app(room: ExamRoom, teacher_password: str = "") -> FastAPI:
    """Without a teacher password, the teacher page stays switched off.

    Class sessions are made there, so without it anyone can practise any problem.
    With it, students need a class code.
    """
    needs_session = bool(teacher_password)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        room.warm_up()
        room.start_clock()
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
    def list_problems() -> dict:
        shown = [] if needs_session else room.problems.values()
        return {
            "needs_session": needs_session,
            "problems": [{"id": p.id, "title": p.title} for p in shown],
        }

    @app.get("/api/sessions/{code}")
    def join(code: str) -> dict:
        return room.join(code)

    @app.post("/api/exams", status_code=201)
    def start(new: NewExam) -> dict:
        if needs_session and not new.session:
            raise HTTPException(403, "Enter your class code first.")
        if not new.session:
            if not new.student:
                raise HTTPException(422, "Please enter your name.")
            return {"code": room.start(new.problem_id, new.student).code}
        if not re.fullmatch(r"[0-9]{10}", new.student_id):
            raise HTTPException(422, "Your student ID must be exactly 10 digits.")
        if not re.fullmatch(r"0*[1-9][0-9]{0,2}", new.seat):
            raise HTTPException(422, "Your seat number must be from 1 to 999.")
        log = room.start(
            new.problem_id, new.student, new.student_id, new.session, int(new.seat)
        )
        return {"code": log.code}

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


def parallel_from_env() -> int:
    """How many students to answer at once. Without the setting, one."""
    text = os.environ.get("LLM_PARALLEL", "").strip() or "1"
    if not re.fullmatch(r"[0-9]{1,3}", text) or not 1 <= int(text) <= MAX_PARALLEL:
        raise ValueError(f"LLM_PARALLEL must be a whole number from 1 to {MAX_PARALLEL}")
    return int(text)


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
        parallel = parallel_from_env()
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
    print(f"Students answered at once: {parallel}")
    print("Press Ctrl+C to stop.", flush=True)
    room = ExamRoom({p.id: p for p in found}, client, ROOT / "logs", parallel)
    app = create_app(room, password)
    uvicorn.run(
        app,
        host="0.0.0.0" if args.lan else "127.0.0.1",
        port=args.port,
        log_level="warning",  # also keeps exam codes out of the console
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
