"""Problems written on the teacher page: adding, changing, and what students can see."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_exam import PROBLEM, evaluation
from test_sessions import create, try_start
from test_web import WebClient, send, wait_for

from src.exam import load_teacher_problems
from src.models import Problem, Tier
from src.teacher import simple_id
from src.web import ExamRoom, create_app

PASSWORD = "test-only-password"
BUILT_IN = sorted((Path(__file__).parent.parent / "problems").glob("*.yaml"))
NEW = {
    "title": " Double it! ",
    "question": "Write double(n).",
    "model_answer": "def double(n):\n    return n * 2\n\nn + n is also right.",
    "rubric": [
        {"name": "Correctness", "description": "Returns twice n.", "points": 6},
        {"name": "Why it works", "description": "Explains the code.", "points": 4},
    ],
    "tiers": {"hard": "No hints.", "medium": "One part at a time.", "easy": "Use n = 3."},
}


def open_page(logs, client=None):
    """The teacher's browser, signed in, on a freshly started server."""
    room = ExamRoom({PROBLEM.id: PROBLEM}, client or WebClient(), logs)
    web = TestClient(create_app(room, PASSWORD))
    web.post("/api/teacher/sign-in", json={"password": PASSWORD})
    return web


@pytest.fixture
def web(tmp_path):
    return open_page(tmp_path)


def add(web, **changes):
    return web.post("/api/teacher/problems", json=NEW | changes)


def change(web, problem_id, **changes):
    return web.put(f"/api/teacher/problems/{problem_id}", json=NEW | changes)


def listed(web) -> dict[str, dict]:
    return {p["id"]: p for p in web.get("/api/teacher/problems").json()}


def test_a_new_problem_follows_the_project_rules_and_survives_a_restart(web, tmp_path):
    response = add(web)
    assert (response.status_code, response.json()) == (201, {"id": "custom_double_it"})

    problem = load_teacher_problems(tmp_path)["custom_double_it"]
    assert (problem.title, problem.question) == ("Double it!", "Write double(n).")
    assert [(c.id, c.points) for c in problem.rubric] == [("correctness", 6), ("why_it_works", 4)]
    rules = problem.rules
    assert (rules.start_tier, rules.stuck_limit, rules.max_turns) == (Tier.HARD, 2, 5)

    later = listed(open_page(tmp_path))
    assert later["custom_double_it"]["added"] and later["custom_double_it"]["can_edit"]
    assert not later[PROBLEM.id]["added"] and not later[PROBLEM.id]["can_edit"]


def test_a_student_can_take_it_without_seeing_the_answer(tmp_path):
    grade = json.dumps(
        {
            "criteria": [
                {"criterion_id": "correctness", "points": 6, "justification": "SECRET-REASON"},
                {"criterion_id": "why_it_works", "points": 4, "justification": "SECRET-REASON"},
            ],
            "feedback": "Well explained.",
        }
    )
    client = WebClient([evaluation(met=["correctness", "why_it_works"])], [grade])
    with open_page(tmp_path, client) as web:
        problem_id = add(web).json()["id"]
        session = create(web, problems=[problem_id])
        seen = web.get(f"/api/sessions/{session}").text
        code = try_start(web, session, problem_id=problem_id).json()["code"]
        send(web, code)
        view = wait_for(web, code, "finished")
        seen += json.dumps(view)
        assert view["title"] == "Double it!" and view["feedback"] == "Well explained."
        for secret in ("return n * 2", "Returns twice n", "why_it_works", "No hints", "SECRET"):
            assert secret not in seen


def test_problems_need_a_sign_in(web):
    problem_id = add(web).json()["id"]
    web.post("/api/teacher/sign-out")
    assert web.get("/api/teacher/problems").status_code == 401
    assert add(web).status_code == 401
    assert change(web, problem_id).status_code == 401


def test_a_problem_can_be_changed_until_a_student_starts_it(web, tmp_path):
    problem_id = add(web).json()["id"]
    session = create(web, problems=[problem_id])
    assert change(web, problem_id, title="Twice").status_code == 200
    assert listed(web)[problem_id]["title"] == "Twice"  # the id stays the same

    assert try_start(web, session, problem_id=problem_id).status_code == 201
    assert listed(web)[problem_id]["can_edit"] is False
    assert change(web, problem_id, title="Too late").status_code == 409
    assert load_teacher_problems(tmp_path)[problem_id].title == "Twice"


def test_built_in_and_unknown_problems_cannot_be_changed(web, tmp_path):
    assert change(web, PROBLEM.id).status_code == 409
    assert change(web, "nope").status_code == 404
    assert change(web, "a.b").status_code == 404
    assert load_teacher_problems(tmp_path) == {}


def test_problems_with_the_same_title_stay_apart(web):
    ids = [add(web).json()["id"] for _ in range(3)]
    assert ids == ["custom_double_it", "custom_double_it_2", "custom_double_it_3"]


def test_titles_and_names_can_be_in_thai(web, tmp_path):
    rubric = [{"name": "ถูกต้อง", "description": "คืนค่าสองเท่า", "points": 10}]
    problem_id = add(web, title="สองเท่า", rubric=rubric).json()["id"]
    assert problem_id == "custom_problem"
    problem = load_teacher_problems(tmp_path)[problem_id]
    assert (problem.title, problem.rubric[0].id) == ("สองเท่า", "item_1")


def item(name="A", points=5):
    return {"name": name, "description": "Shows it.", "points": points}


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"title": "  "}, "Fill in every box"),
        ({"rubric": [item(" ", 10)]}, "Fill in every box"),
        ({"tiers": {"hard": "x", "medium": "y"}}, "Fill in every box"),
        ({"rubric": []}, "add up to 10"),
        ({"rubric": [item("A", 5), item("B", 4)]}, "add up to 10"),
        ({"rubric": [item("A", 11), item("B", -1)]}, "add up to 10"),
        ({"rubric": [item("Big O"), item("big-o")]}, "different name"),
        ({"tiers": NEW["tiers"] | {"easy": "Say: return n * 2"}}, "part of the model answer"),
    ],
)
def test_mistakes_are_explained_and_nothing_is_saved(web, tmp_path, changes, message):
    response = add(web, **changes)
    assert response.status_code == 422
    assert message in response.json()["detail"]
    assert load_teacher_problems(tmp_path) == {}


@pytest.mark.parametrize("path", BUILT_IN, ids=lambda p: p.stem)
def test_every_built_in_problem_can_be_copied(web, tmp_path, path):
    original = Problem.from_file(path)
    copy = original.model_dump(mode="json", include={"title", "question", "model_answer", "tiers"})
    rubric = [{"name": c.id, "description": c.description, "points": c.points} for c in original.rubric]
    problem_id = add(web, **copy, rubric=rubric).json()["id"]
    saved = load_teacher_problems(tmp_path)[problem_id]
    assert (saved.rubric, saved.rules) == (original.rubric, original.rules)


def test_a_broken_file_does_not_stop_the_server(web, tmp_path):
    add(web)
    (tmp_path / "problems" / "broken.json").write_text("{", encoding="utf-8")
    assert listed(open_page(tmp_path)).keys() == {PROBLEM.id, "custom_double_it"}


@pytest.mark.parametrize("text", ["../../evil", "a/b\\c", "CON", "x" * 200, "a.json"])
def test_ids_are_safe_file_names(text):
    assert set(simple_id(text)) <= set("abcdefghijklmnopqrstuvwxyz0123456789_")
    assert len(simple_id(text)) <= 40
