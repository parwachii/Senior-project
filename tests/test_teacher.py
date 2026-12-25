"""The teacher page's server: access, reviews and CSV export."""

import csv
import io

import pytest
from test_exam import ALL, PROBLEM, evaluation, report
from test_web import WebClient, saved, send, start, wait_for

from fastapi.testclient import TestClient
from src import teacher
from src.web import ExamRoom, create_app

PASSWORD = "test-only-password"
FULL = {c.id: c.points for c in PROBLEM.rubric}


@pytest.fixture
def web(tmp_path):
    client = WebClient([evaluation(met=ALL)] * 3, [report()] * 3)
    room = ExamRoom({PROBLEM.id: PROBLEM}, client, tmp_path)
    with TestClient(create_app(room, PASSWORD)) as test_client:
        # With the teacher page on, every student needs a class session.
        session = room.create_session("Section 1", [PROBLEM.id])
        test_client.joined = {"session": session.code, "student_id": "6534458723", "seat": "10"}
        yield test_client


def sign_in(web, password=PASSWORD):
    return web.post("/api/teacher/sign-in", json={"password": password})


def finish_exam(web) -> str:
    code = start(web, **web.joined)
    send(web, code, pasted_chars=9)
    wait_for(web, code, "finished")
    return code


def only_exam(web) -> dict:
    (row,) = web.get("/api/teacher/exams").json()
    return row


def review(web, exam_id, points=FULL, note=""):
    body = {"points": points, "note": note}
    return web.put(f"/api/teacher/exams/{exam_id}/review", json=body)


# --- access ---


def test_everything_needs_a_sign_in(web, tmp_path):
    finish_exam(web)
    exam_id = next(tmp_path.glob("*.json")).stem
    assert web.get("/api/teacher/exams").status_code == 401
    assert web.get(f"/api/teacher/exams/{exam_id}").status_code == 401
    assert web.get("/api/teacher/export.csv").status_code == 401
    assert review(web, exam_id).status_code == 401
    assert saved(tmp_path).review is None


def test_sign_in_and_out(web):
    assert sign_in(web, "wrong").status_code == 401
    response = sign_in(web)
    assert response.status_code == 204
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    token = web.cookies.get(teacher.COOKIE)
    assert web.get("/api/teacher/exams").status_code == 200
    web.post("/api/teacher/sign-out")
    web.cookies.set(teacher.COOKIE, token, path="/api/teacher")  # a copied cookie is dead too
    assert web.get("/api/teacher/exams").status_code == 401


def test_password_guessing_is_slowed_down(web, monkeypatch):
    for _ in range(teacher.MAX_FAILURES):
        assert sign_in(web, "wrong").status_code == 401
    assert sign_in(web).status_code == 429
    monkeypatch.setattr(teacher, "LOCKOUT_SECONDS", 0)
    assert sign_in(web).status_code == 204


def test_session_expires(web, monkeypatch):
    monkeypatch.setattr(teacher, "SESSION_SECONDS", 0)
    sign_in(web)
    web.cookies.set(teacher.COOKIE, "made-up", path="/api/teacher")
    assert web.get("/api/teacher/exams").status_code == 401


@pytest.mark.parametrize("password", ["", "anything"])
def test_page_is_off_without_a_password(tmp_path, password):
    room = ExamRoom({PROBLEM.id: PROBLEM}, WebClient(), tmp_path)
    with TestClient(create_app(room)) as web:
        assert sign_in(web, password).status_code == 503
        assert web.get("/api/teacher/exams").status_code == 401


# --- reviews ---


def test_ai_score_is_a_draft_until_approved(web, tmp_path):
    code = finish_exam(web)
    sign_in(web)
    row = only_exam(web)
    assert (row["student"], row["status"]) == ("Ann", "needs_review")
    assert (row["ai_score"], row["final_score"]) == (10, None)

    points = FULL | {"efficiency": 0.5}
    result = review(web, row["id"], points, " copied? ").json()
    assert (result["status"], result["final_score"], result["note"]) == (
        "approved",
        8.5,
        "copied?",
    )
    log = saved(tmp_path)
    assert log.review.points == points
    assert log.score == log.grade.score == 10  # the AI's grade is untouched

    seen_by_student = web.get(f"/api/exams/{code}").text
    assert "copied?" not in seen_by_student and "8.5" not in seen_by_student


def test_details_include_what_a_teacher_needs(web):
    finish_exam(web)
    sign_in(web)
    exam = web.get(f"/api/teacher/exams/{only_exam(web)['id']}").json()
    answer = exam["messages"][1]
    assert (answer["content"], answer["pasted_chars"]) == ("my answer", 9)
    assert answer["ai_note"] == "SECRET-RATIONALE"
    assert exam["model_answer"] == PROBLEM.model_answer
    assert [c["id"] for c in exam["criteria"]] == ALL


@pytest.mark.parametrize(
    "points",
    [{}, FULL | {"extra": 1}, FULL | {"order": 3}, FULL | {"order": -1}],
    ids=["missing", "unknown", "too high", "negative"],
)
def test_bad_points_are_refused(web, tmp_path, points):
    finish_exam(web)
    sign_in(web)
    assert review(web, only_exam(web)["id"], points).status_code == 422
    assert saved(tmp_path).review is None


def test_unfinished_exam_can_be_read_but_not_scored(web):
    start(web, **web.joined)
    sign_in(web)
    row = only_exam(web)
    assert row["status"] == "unfinished"
    assert web.get(f"/api/teacher/exams/{row['id']}").json()["can_score"] is False
    assert review(web, row["id"]).status_code == 409


def test_exam_with_an_outdated_rubric_can_be_read_but_not_scored(web, tmp_path):
    finish_exam(web)
    changed = PROBLEM.model_copy(update={"rubric": PROBLEM.rubric[:2]})
    room = ExamRoom({PROBLEM.id: changed}, WebClient(), tmp_path)
    with TestClient(create_app(room, PASSWORD)) as later:
        sign_in(later)
        exam_id = only_exam(later)["id"]
        assert later.get(f"/api/teacher/exams/{exam_id}").json()["can_score"] is False
        assert review(later, exam_id, {c.id: 0 for c in changed.rubric}).status_code == 409


def test_unknown_exams_and_broken_files(web, tmp_path):
    (tmp_path / "notes.json").write_text("not an exam")
    sign_in(web)
    assert web.get("/api/teacher/exams").json() == []
    for exam_id in ("nope", "..%2fsecret", "a.b"):
        assert web.get(f"/api/teacher/exams/{exam_id}").status_code == 404


# --- export ---


def test_csv_export(web):
    start(web, student='=HYPERLINK("http://x")', **(web.joined | {"student_id": "6534458724"}))
    finish_exam(web)
    sign_in(web)
    finished = next(e for e in web.get("/api/teacher/exams").json() if e["student"] == "Ann")
    review(web, finished["id"], FULL | {"order": 0.5}, "ดีมาก")

    response = web.get("/api/teacher/export.csv")
    assert "attachment" in response.headers["content-disposition"]
    text = response.content.decode("utf-8")
    assert text.startswith("\ufeff")
    rows = {r["student"]: r for r in csv.DictReader(io.StringIO(text[1:]))}
    ann = rows["Ann"]
    assert (ann["final_score"], ann["ai_draft_score"], ann["teacher_note"]) == (
        "8.5",
        "10",
        "ดีมาก",
    )
    unfinished = rows["'=HYPERLINK(\"http://x\")"]  # defused, so Excel shows it as text
    assert (unfinished["final_score"], unfinished["status"]) == ("", "unfinished")
