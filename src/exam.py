"""Runs an exam one saved step at a time, so it can stop and continue anywhere.

The log is the whole exam: what to do next is worked out from it, never from
memory. Calling `respond` or `grade_if_over` again after a failure or restart
picks up at the step that was not finished.
"""

import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import BaseModel

from src import agents
from src.llm import LLMClient, LLMError
from src.models import Action, CriterionGrade, ExamLog, Grade, Message, Problem, Role
from src.state_machine import ExamStateMachine

OnChange = Callable[[ExamLog], None]
logger = logging.getLogger("exam")

# When the time runs out, the page sends what the student has typed. This lets it arrive.
GRACE = timedelta(seconds=10)


class StudentQuit(Exception):
    """Raised by the answer callback when the student stops early."""


def now() -> datetime:
    return datetime.now(UTC)


def start_exam(
    problem: Problem,
    model: str,
    student: str = "",
    code: str = "",
    student_id: str = "",
    session: str = "",
    seat: int | None = None,
    minutes: int | None = None,
) -> ExamLog:
    started_at = now()
    state = ExamStateMachine(problem).state
    return ExamLog(
        student=student,
        student_id=student_id,
        seat=seat,
        session=session,
        code=code,
        problem_id=problem.id,
        model=model,
        started_at=started_at,
        ends_at=started_at + timedelta(minutes=minutes) if minutes else None,
        transcript=[
            Message(
                role=Role.EXAMINER,
                tier=state.tier,
                content=problem.question.strip(),
                at=started_at,
            )
        ],
        state=state,
        max_score=sum(c.points for c in problem.rubric),
    )


def is_students_turn(log: ExamLog) -> bool:
    return log.state.end_reason is None and log.transcript[-1].role is Role.EXAMINER


def is_finished(log: ExamLog) -> bool:
    return log.grade is not None


def time_is_up(log: ExamLog) -> bool:
    return log.ends_at is not None and now() >= log.ends_at


def end_if_too_late(problem: Problem, log: ExamLog) -> bool:
    """End an exam that is still waiting for an answer after its time and the grace period."""
    if not is_students_turn(log) or log.ends_at is None or now() < log.ends_at + GRACE:
        return False
    ExamStateMachine(problem, log.state).run_out_of_time()
    return True


def add_answer(log: ExamLog, answer: str, pasted_chars: int = 0) -> None:
    if not is_students_turn(log):
        raise RuntimeError("it is not the student's turn")
    log.transcript.append(
        Message(
            role=Role.STUDENT,
            tier=log.state.tier,
            content=answer,
            at=now(),
            pasted_chars=pasted_chars,
        )
    )


def respond(
    problem: Problem, client: LLMClient, log: ExamLog, on_change: OnChange = lambda _: None
) -> None:
    """Evaluate the latest answer, then ask the next question unless the exam is over."""
    if is_students_turn(log):
        return
    answers = sum(m.role is Role.STUDENT for m in log.transcript)
    if len(log.evaluations) < answers:
        evaluation = agents.evaluate(client, problem, log.transcript)
        ExamStateMachine(problem, log.state).apply(evaluation)
        log.evaluations.append(evaluation)
        on_change(log)
    if log.state.end_reason is None and time_is_up(log):
        # The answer counts, but there is no time left for another question.
        ExamStateMachine(problem, log.state).run_out_of_time()
        on_change(log)
    if log.state.end_reason is None:
        # The answer was given at the old tier, so a difference means it just dropped.
        lowered = log.state.tier is not log.transcript[-1].tier
        content = agents.examine(
            client,
            problem.question,
            problem.tiers[log.state.tier],
            Action.LOWER_DIFFICULTY if lowered else Action.CONTINUE,
            log.transcript,
        )
        log.transcript.append(
            Message(
                role=Role.EXAMINER, tier=log.state.tier, content=content, at=now()
            )
        )
        on_change(log)


def grade_if_over(
    problem: Problem, client: LLMClient, log: ExamLog, on_change: OnChange = lambda _: None
) -> None:
    if log.state.end_reason is None or is_finished(log):
        return
    if any(m.role is Role.STUDENT for m in log.transcript):
        grade = agents.grade(client, problem, log.transcript)
    else:
        grade = no_answer_grade(problem)
    log.grade = grade
    log.score = grade.score
    log.finished_at = now()
    on_change(log)


def no_answer_grade(problem: Problem) -> Grade:
    """Zero without asking a model, which might mark the model answer instead."""
    return Grade(
        criteria=[
            CriterionGrade(criterion_id=c.id, points=0, justification="No answer was sent.")
            for c in problem.rubric
        ],
        feedback="The time ran out before you sent an answer.",
    )


def run_exam(
    problem: Problem,
    client: LLMClient,
    get_answer: Callable[[], str],
    show: Callable[[str], None],
) -> ExamLog:
    """Run a whole exam in one go, for the command line and simulated students.

    Always returns a log, so an exam that fails or is abandoned is not lost.
    """
    log = start_exam(problem, client.model)
    try:
        show(log.transcript[-1].content)
        while log.state.end_reason is None:
            add_answer(log, get_answer())
            respond(problem, client, log)
            if log.state.end_reason is None:
                show(log.transcript[-1].content)
        show("That's the end of the exam. Grading...")
        grade_if_over(problem, client, log)
    except LLMError as exc:
        log.error = str(exc)
    except (StudentQuit, KeyboardInterrupt):
        log.error = "stopped by the student"
    log.finished_at = now()
    return log


def save_log(log: ExamLog, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    name = f"{log.started_at:%Y%m%dT%H%M%S_%f}_{log.problem_id}"
    path = directory / f"{name}{'_' + log.code if log.code else ''}.json"
    write_json(log, path)
    return path


def load_teacher_problems(logs: Path) -> dict[str, Problem]:
    """Problems written on the teacher page. A broken file must not stop the others."""
    problems = {}
    for path in sorted((logs / "problems").glob("*.json")):
        try:
            problem = Problem.model_validate_json(path.read_text(encoding="utf-8"))
            problems[problem.id] = problem
        except ValueError:
            logger.error("Skipped a problem that can't be read: %s", path.name)
    return problems


def write_json(data: BaseModel, path: Path) -> None:
    # Replace in one step, so a crash while saving cannot leave half a file.
    temporary = path.with_suffix(".tmp")
    temporary.write_text(data.model_dump_json(indent=2), encoding="utf-8")
    os.replace(temporary, path)
