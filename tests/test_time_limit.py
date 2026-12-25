"""Class sessions with a time limit, using a clock the tests can move."""

import json
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from test_exam import ALL, PROBLEM, evaluation, report
from test_web import WebClient, send, wait_for

from src import exam
from src import web as web_module
from src.llm import LLMError
from src.models import ClassSession, EndReason, ExamLog
from src.web import ExamRoom, create_app

PASSWORD = "test-only-password"
MINUTE = 60


class Clock:
    def __init__(self):
        self.time = exam.now()

    def move(self, seconds):
        self.time += timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(exam, "now", lambda: clock.time)
    return clock


class School:
    """Servers that share one folder, so a second one is like a restart."""

    def __init__(self, folder):
        self.folder = folder
        self.opened = []

    def serve(self, client):
        room = ExamRoom({PROBLEM.id: PROBLEM}, client, self.folder)
        web = TestClient(create_app(room, PASSWORD))
        web.__enter__()
        web.room = room
        web.post("/api/teacher/sign-in", json={"password": PASSWORD})
        self.opened.append(web)
        return web

    def close(self):
        for web in self.opened:
            web.__exit__(None, None, None)
        self.opened.clear()

    def saved(self, code) -> ExamLog:
        (path,) = self.folder.glob(f"*_{code}.json")
        return ExamLog.model_validate_json(path.read_text(encoding="utf-8"))

    def wait_until_graded(self, code) -> ExamLog:
        """Reads only the saved exams, because opening the exam's page would also continue it."""
        for _ in range(300):
            (log,) = [x for x in self.opened[-1].room.all_logs().values() if x.code == code]
            if log.grade:
                return log
            time.sleep(0.01)
        raise AssertionError("never graded")


@pytest.fixture
def school(tmp_path, monkeypatch, clock):
    monkeypatch.setattr(web_module, "CLOCK_SECONDS", 0.01)
    school = School(tmp_path)
    yield school
    school.close()


def create(web, minutes=30) -> str:
    body = {"name": "Quiz", "problem_ids": [PROBLEM.id], "minutes": minutes}
    response = web.post("/api/teacher/sessions", json=body)
    assert response.status_code == 201
    assert response.json()["minutes"] == minutes
    return response.json()["code"]


def start(web, session, student_id="1234567890") -> str:
    body = {"student_id": student_id, "seat": "10", "session": session, "problem_id": PROBLEM.id}
    response = web.post("/api/exams", json=body)
    assert response.status_code == 201
    return response.json()["code"]


def view(web, code) -> dict:
    return web.get(f"/api/exams/{code}").json()


def test_each_student_has_their_own_clock(school, clock):
    web = school.serve(WebClient())
    session = create(web)
    assert web.get(f"/api/sessions/{session}").json()["minutes"] == 30
    clock.move(100 * MINUTE)  # a session can be made long before the lesson
    first = start(web, session)
    clock.move(10 * MINUTE)
    second = start(web, session, "1234567891")
    assert view(web, first)["seconds_left"] == 20 * MINUTE
    assert view(web, second)["seconds_left"] == 30 * MINUTE


def test_without_a_limit_an_exam_never_ends_by_itself(school, clock):
    web = school.serve(WebClient())
    code = start(web, create(web, None))
    clock.move(400 * 24 * 60 * MINUTE)
    web.room.end_late_exams()
    shown = view(web, code)
    assert (shown["status"], shown["seconds_left"], shown["time_up"]) == ("your_turn", None, False)


def test_exam_is_ended_and_graded_even_if_the_page_is_closed(school, clock):
    web = school.serve(WebClient([evaluation()], [report(correctness=1)]))
    code = start(web, create(web))
    send(web, code, text="half an answer")
    wait_for(web, code, "your_turn")
    clock.move(30 * MINUTE + 11)
    log = school.wait_until_graded(code)  # nobody opens the page
    assert log.state.end_reason is EndReason.TIME_UP
    assert 0 < log.score < log.max_score
    assert log.finished_at == clock.time
    shown = view(web, code)
    assert (shown["status"], shown["seconds_left"], shown["time_up"]) == ("finished", None, True)
    (row,) = web.get("/api/teacher/exams").json()
    assert row["status"] == "needs_review"
    assert web.get(f"/api/teacher/exams/{row['id']}").json()["time_up"] is True


def test_exam_goes_on_until_the_grace_period_is_over(school, clock):
    web = school.serve(WebClient())
    code = start(web, create(web))
    clock.move(30 * MINUTE + 9)
    web.room.end_late_exams()
    shown = view(web, code)
    assert (shown["status"], shown["seconds_left"]) == ("your_turn", 0)


def test_last_answer_sent_when_time_runs_out_counts(school, clock):
    client = WebClient([evaluation()], [report()])
    web = school.serve(client)
    code = start(web, create(web))
    clock.move(30 * MINUTE + 2)
    assert send(web, code, text="typed until the end").status_code == 200
    log = school.wait_until_graded(code)
    assert [m.content for m in log.transcript[1:]] == ["typed until the end"]
    assert log.state.end_reason is EndReason.TIME_UP
    assert client.sent_to("examiner") == []  # no question that nobody could answer
    assert "typed until the end" in json.dumps(client.sent_to("grader"))


def test_answer_after_the_grace_period_is_refused(school, clock, monkeypatch):
    monkeypatch.setattr(web_module, "CLOCK_SECONDS", 60)  # so only the answer itself ends it
    web = school.serve(WebClient())
    code = start(web, create(web))
    clock.move(30 * MINUTE + 11)
    response = send(web, code, text="too late")
    assert (response.status_code, "Time is up" in response.json()["detail"]) == (409, True)
    assert len(school.saved(code).transcript) == 1
    assert wait_for(web, code, "finished")["time_up"] is True


def test_time_that_runs_out_while_the_ai_is_thinking(school, clock):
    client = WebClient([evaluation()], [report()])
    web = school.serve(client)
    code = start(web, create(web))
    client.gate.clear()
    send(web, code)
    clock.move(60 * MINUTE)
    time.sleep(0.05)  # the clock must leave an exam alone while it is being worked on
    assert view(web, code)["status"] == "thinking"
    client.gate.set()
    log = school.wait_until_graded(code)
    assert (len(log.transcript), len(log.evaluations)) == (2, 1)
    assert log.state.end_reason is EndReason.TIME_UP


def test_finishing_in_the_last_moment_is_not_running_out_of_time(school, clock):
    web = school.serve(WebClient([evaluation(met=ALL)], [report()]))
    code = start(web, create(web))
    clock.move(30 * MINUTE + 2)
    send(web, code)
    assert school.wait_until_graded(code).state.end_reason is EndReason.COMPLETED


def test_no_answer_scores_zero_without_asking_the_ai(school, clock):
    client = WebClient()
    web = school.serve(client)
    code = start(web, create(web))
    clock.move(30 * MINUTE + 11)
    log = school.wait_until_graded(code)
    assert (log.score, client.calls) == (0, [])
    assert {c.criterion_id for c in log.grade.criteria} == set(ALL)
    assert "before you sent an answer" in view(web, code)["feedback"]
    (row,) = web.get("/api/teacher/exams").json()
    assert web.get(f"/api/teacher/exams/{row['id']}").json()["can_score"] is True


def test_restart_keeps_the_end_time_and_ends_exams_by_itself(school, clock):
    web = school.serve(WebClient())
    code = start(web, create(web))
    school.close()
    clock.move(10 * MINUTE)
    web = school.serve(WebClient())
    assert view(web, code)["seconds_left"] == 20 * MINUTE
    school.close()
    clock.move(60 * MINUTE)
    school.serve(WebClient())  # nobody opens the exam
    assert school.wait_until_graded(code).state.end_reason is EndReason.TIME_UP


def test_restart_grades_an_answer_that_was_waiting_for_the_ai(school, clock):
    broken = WebClient()
    broken.broken = True
    web = school.serve(broken)
    code = start(web, create(web))
    send(web, code, text="waiting")
    wait_for(web, code, "failed")
    school.close()
    clock.move(60 * MINUTE)
    school.serve(WebClient([evaluation()], [report()]))
    log = school.wait_until_graded(code)
    assert (log.transcript[-1].content, log.score) == ("waiting", log.max_score)


def test_failed_grading_is_tried_again_without_the_student(school, clock, monkeypatch):
    monkeypatch.setattr(web_module, "RETRY_SECONDS", 0.01)
    monkeypatch.setattr(web_module, "MAX_FAILURES", 10_000)
    client = WebClient([evaluation()], [report()])
    web = school.serve(client)
    code = start(web, create(web))
    client.broken = True
    send(web, code)
    clock.move(60 * MINUTE)
    time.sleep(0.05)
    client.broken = False
    assert school.wait_until_graded(code).score == 10


def test_an_exam_that_keeps_failing_is_left_for_the_student_or_teacher(
    school, clock, monkeypatch
):
    class Broken(WebClient):
        tries = 0

        def complete(self, messages):
            if messages[0]["role"] == "system":
                self.tries += 1
                raise LLMError("still broken")
            return "ok"

    monkeypatch.setattr(web_module, "RETRY_SECONDS", 0)
    client = Broken()
    web = school.serve(client)
    code = start(web, create(web))
    clock.move(30 * MINUTE + 2)
    send(web, code)
    time.sleep(0.5)
    assert client.tries == web_module.MAX_FAILURES
    assert view(web, code)["status"] == "failed"
    web.post(f"/api/exams/{code}/retry")
    wait_for(web, code, "failed")
    assert client.tries == web_module.MAX_FAILURES + 1


@pytest.mark.parametrize("minutes", [0, -5, 301, 2.5, "soon"])
def test_bad_limits_are_refused(school, minutes):
    web = school.serve(WebClient())
    body = {"name": "Quiz", "problem_ids": [PROBLEM.id], "minutes": minutes}
    assert web.post("/api/teacher/sessions", json=body).status_code == 422


def test_sessions_and_exams_saved_before_limits_existed_still_load(school):
    web = school.serve(WebClient())
    session = create(web, None)
    code = start(web, session)
    school.close()
    for path in [*school.folder.glob("*.json"), *(school.folder / "sessions").glob("*.json")]:
        data = json.loads(path.read_text(encoding="utf-8"))
        data.pop("minutes", None)
        data.pop("ends_at", None)
        path.write_text(json.dumps(data), encoding="utf-8")
    web = school.serve(WebClient())
    assert view(web, code)["seconds_left"] is None
    assert ClassSession.model_validate(web.room.all_sessions()[session]).minutes is None
