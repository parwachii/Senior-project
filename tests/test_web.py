"""The student web page's server, with a fake client."""

import json
import time
from pathlib import Path
from threading import Event

import pytest
from fastapi.testclient import TestClient
from test_exam import ALL, PROBLEM, FakeClient, evaluation, report

from src.llm import LLMError
from src.models import ExamLog
from src.web import ExamRoom, create_app


class WebClient(FakeClient):
    """A FakeClient that can also be slow or broken, and accepts the warm-up call."""

    def __init__(self, evaluator=(), grader=()):
        super().__init__(evaluator, grader)
        self.gate = Event()
        self.gate.set()
        self.broken = False

    def complete(self, messages):
        if messages[0]["role"] != "system":
            return "ok"
        self.gate.wait(5)
        if self.broken:
            raise LLMError("SECRET-PROVIDER-ERROR")
        return super().complete(messages)


@pytest.fixture
def serve(tmp_path):
    opened = []

    def _serve(client) -> TestClient:
        web = TestClient(create_app(ExamRoom({PROBLEM.id: PROBLEM}, client, tmp_path)))
        web.__enter__()  # runs startup and shutdown
        opened.append(web)
        return web

    yield _serve
    for web in opened:
        web.__exit__(None, None, None)


def start(web, **extra) -> str:
    body = {"student": " Ann ", "problem_id": PROBLEM.id, **extra}
    response = web.post("/api/exams", json=body)
    assert response.status_code == 201
    return response.json()["code"]


def send(web, code, number=1, text="my answer", **extra):
    return web.post(f"/api/exams/{code}/answers", json={"text": text, "number": number, **extra})


def wait_for(web, code, *statuses) -> dict:
    for _ in range(300):
        view = web.get(f"/api/exams/{code}").json()
        if view["status"] in statuses:
            return view
        time.sleep(0.01)
    raise AssertionError(f"still {view['status']}")


def saved(folder: Path) -> ExamLog:
    (path,) = folder.glob("*.json")
    return ExamLog.model_validate_json(path.read_text(encoding="utf-8"))


def test_whole_exam(serve, tmp_path):
    web = serve(WebClient([evaluation(), evaluation(met=ALL)], [report()]))
    code = start(web)
    view = web.get(f"/api/exams/{code}").json()
    assert (view["status"], view["student"], view["answers"]) == ("your_turn", "Ann", 0)

    send(web, code, pasted_chars=9)
    view = wait_for(web, code, "your_turn")
    assert [m["role"] for m in view["messages"]] == ["examiner", "student", "examiner"]

    send(web, code, number=2)
    assert wait_for(web, code, "finished")["feedback"] == "Well done."
    log = saved(tmp_path)
    assert (log.student, log.score) == ("Ann", 10)
    assert log.transcript[1].pasted_chars == 9
    assert log.transcript[1].at is not None


def test_students_are_never_sent_hidden_information(serve):
    web = serve(WebClient([evaluation("stuck")] * 2 + [evaluation(met=ALL)], [report()]))
    code = start(web)
    seen = web.get("/api/problems").text
    for number in (1, 2, 3):
        seen += send(web, code, number).text
        seen += json.dumps(wait_for(web, code, "your_turn", "finished"))
    hidden = ["seen = set()", "SECRET-RATIONALE", "because", "tier", "score", "criteria"]
    hidden += [c.description for c in PROBLEM.rubric]
    assert not [h for h in hidden if h in seen]


def test_models_are_not_told_about_times_or_pasting(serve):
    client = WebClient([evaluation(met=ALL)], [report()])
    web = serve(client)
    code = start(web)
    send(web, code, pasted_chars=9)
    wait_for(web, code, "finished")
    assert "pasted" not in json.dumps(client.calls)


def test_same_answer_cannot_be_sent_twice(serve, tmp_path):
    client = WebClient([evaluation()])
    web = serve(client)
    code = start(web)
    client.gate.clear()
    assert send(web, code).json()["status"] == "thinking"
    assert send(web, code).status_code == 409
    client.gate.set()
    wait_for(web, code, "your_turn")
    assert send(web, code, number=1).status_code == 409
    assert len(saved(tmp_path).transcript) == 3


def test_waiting_students_see_how_many_are_ahead(serve):
    client = WebClient([evaluation(), evaluation()])
    web = serve(client)
    first, second = start(web), start(web)
    client.gate.clear()
    send(web, first)
    assert send(web, second).json()["ahead"] == 1
    client.gate.set()
    assert wait_for(web, second, "your_turn")["ahead"] == 0


def test_failure_keeps_the_answer_and_can_be_retried(serve):
    client = WebClient([evaluation()])
    web = serve(client)
    code = start(web)
    client.broken = True
    send(web, code, text="keep me")
    view = wait_for(web, code, "failed")
    assert view["messages"][-1]["content"] == "keep me"
    assert "SECRET-PROVIDER-ERROR" not in json.dumps(view)
    client.broken = False
    web.post(f"/api/exams/{code}/retry")
    assert len(wait_for(web, code, "your_turn")["messages"]) == 3


def test_exam_continues_after_a_restart(serve):
    broken = WebClient()
    broken.broken = True
    web = serve(broken)
    code = start(web)
    send(web, code)
    wait_for(web, code, "failed")

    # A new server knows only what is on disk, and finishes the pending step by itself.
    restarted = serve(WebClient([evaluation(met=ALL)], [report()]))
    assert wait_for(restarted, code, "finished")["student"] == "Ann"


def test_restart_between_evaluating_and_asking_does_not_evaluate_twice(serve, tmp_path):
    class Stops(WebClient):
        def complete(self, messages):
            if "difficulty_guidance" in messages[-1]["content"]:
                raise LLMError("stopped here")
            return super().complete(messages)

    web = serve(Stops([evaluation("stuck")]))
    code = start(web)
    send(web, code)
    wait_for(web, code, "failed")
    client = WebClient()  # has no evaluations left to give
    wait_for(serve(client), code, "your_turn")
    log = saved(tmp_path)
    assert (len(log.evaluations), log.state.turn, len(log.transcript)) == (1, 1, 3)


@pytest.mark.parametrize("code", ["WRONGWRONG", "*", "..", "2222222222", "%2e%2e%2fsecret"])
def test_unknown_codes_are_refused(serve, code):
    web = serve(WebClient())
    start(web)
    assert web.get(f"/api/exams/{code}").status_code == 404


def test_bad_input_is_refused(serve):
    web = serve(WebClient())
    code = start(web)
    assert send(web, code, text="   ").status_code == 422
    assert send(web, code, text="x" * 8001).status_code == 422
    for body in ({"student": " ", "problem_id": PROBLEM.id}, {"student": "Ann"}):
        assert web.post("/api/exams", json=body).status_code == 422
    unknown = {"student": "Ann", "problem_id": "nope"}
    assert web.post("/api/exams", json=unknown).status_code == 404


def test_page_is_served_and_project_files_are_not(serve):
    web = serve(WebClient())
    page = web.get("/")
    assert "Python exam" in page.text
    assert "default-src 'self'" in page.headers["Content-Security-Policy"]
    assert web.get("/app.js").headers["content-type"].startswith("text/javascript")
    for path in ("/.env", "/problems/remove_duplicates.yaml", "/%2e%2e/web.py", "/docs"):
        assert web.get(path).status_code == 404
