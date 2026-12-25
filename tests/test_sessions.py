"""Class sessions: joining with a code, one attempt each, opening and closing."""

import csv
import io
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from test_exam import ALL, PROBLEM, evaluation, report
from test_web import WebClient, send, start, wait_for

from src.web import ExamRoom, create_app

PASSWORD = "test-only-password"
OTHER = PROBLEM.model_copy(update={"id": "other", "title": "Other"})
PROBLEMS = {PROBLEM.id: PROBLEM, OTHER.id: OTHER}


@pytest.fixture
def web(tmp_path):
    client = WebClient([evaluation(met=ALL)] * 3, [report()] * 3)
    with TestClient(create_app(ExamRoom(PROBLEMS, client, tmp_path), PASSWORD)) as web:
        web.post("/api/teacher/sign-in", json={"password": PASSWORD})
        yield web


def create(web, name="Section 1", problems=(PROBLEM.id,)) -> str:
    body = {"name": name, "problem_ids": list(problems)}
    response = web.post("/api/teacher/sessions", json=body)
    assert response.status_code == 201
    return response.json()["code"]


def try_start(web, session, student_id="6534458723", problem_id=PROBLEM.id, seat="10"):
    body = {"student_id": student_id, "seat": seat, "session": session}
    return web.post("/api/exams", json=body | {"problem_id": problem_id})


def set_open(web, session, is_open):
    return web.put(f"/api/teacher/sessions/{session}", json={"is_open": is_open})


def set_another(web, exam_code, another):
    (exam,) = [e for e in web.get("/api/teacher/exams").json() if e["id"].endswith(exam_code)]
    return web.put(f"/api/teacher/exams/{exam['id']}/attempt", json={"another": another})


def test_students_see_only_their_sessions_problems(web):
    session = create(web)
    listing = web.get("/api/problems").json()
    assert listing == {"needs_session": True, "problems": []}
    assert web.get(f"/api/sessions/{session}").json() == {
        "code": session,
        "name": "Section 1",
        "minutes": None,
        "problems": [{"id": PROBLEM.id, "title": PROBLEM.title}],
    }
    assert try_start(web, session, problem_id=OTHER.id).status_code == 404
    assert try_start(web, session).status_code == 201


def test_a_class_code_id_and_seat_are_required(web):
    session = create(web)
    assert try_start(web, "").status_code == 403
    assert try_start(web, "WRONG2").status_code == 404
    assert web.get("/api/sessions/WRONG2").status_code == 404
    for bad in ("", "  ", "653445872", "65344587231", "653445872A", "6" * 31):
        assert try_start(web, session, bad).status_code == 422, bad
    assert "10 digits" in try_start(web, session, "123").json()["detail"]
    for bad in ("", "0", "1000", "A1", "1.5"):
        assert try_start(web, session, seat=bad).status_code == 422, bad
    assert web.get("/api/teacher/exams").json() == []


def test_no_class_code_is_needed_when_the_teacher_page_is_off(tmp_path):
    with TestClient(create_app(ExamRoom(PROBLEMS, WebClient(), tmp_path))) as web:
        listing = web.get("/api/problems").json()
        assert not listing["needs_session"] and len(listing["problems"]) == 2
        start(web)


@pytest.mark.parametrize("same_id", ["6534458723", "653445-8723", " 65 3445 8723 ", "๖๕๓๔๔๕๘๗๒๓", "６５３４４５８７２３"])
def test_one_attempt_however_the_id_is_typed(web, same_id):
    session = create(web, problems=PROBLEMS)
    code = try_start(web, session).json()["code"]
    refused = try_start(web, session, same_id)
    assert refused.status_code == 409
    assert "already started" in refused.json()["detail"]
    assert code not in refused.text  # it would let a classmate into this exam

    assert try_start(web, session, "6534458724").status_code == 201
    assert try_start(web, session, problem_id=OTHER.id).status_code == 201
    assert try_start(web, create(web, "Section 2")).status_code == 201


def test_a_finished_attempt_counts_too(web):
    session = create(web)
    code = try_start(web, session).json()["code"]
    send(web, code)
    wait_for(web, code, "finished")
    assert "already finished" in try_start(web, session).json()["detail"]


def test_clicking_start_many_times_at_once_makes_one_exam(web):
    session = create(web)
    with ThreadPoolExecutor(8) as pool:
        codes = [r.status_code for r in pool.map(lambda _: try_start(web, session), range(8))]
    assert sorted(codes) == [201] + [409] * 7


def test_teacher_can_allow_another_attempt_and_take_it_back(web):
    session = create(web)
    first = try_start(web, session).json()["code"]
    assert set_another(web, first, True).json()["another_attempt"] is True
    assert set_another(web, first, False).json()["another_attempt"] is False
    assert try_start(web, session).status_code == 409

    set_another(web, first, True)
    assert try_start(web, session).status_code == 201
    assert try_start(web, session).status_code == 409  # one more, not unlimited
    # The first is kept, but marked, so a teacher knows which score to use.
    exams = web.get("/api/teacher/exams").json()
    assert {e["id"].endswith(first): e["counts"] for e in exams} == {True: False, False: True}
    assert ",no," in web.get("/api/teacher/export.csv").text


def test_closing_stops_new_exams_but_started_ones_can_finish(web):
    session = create(web)
    code = try_start(web, session).json()["code"]
    assert set_open(web, session, False).json()["is_open"] is False
    assert web.get(f"/api/sessions/{session}").status_code == 409
    assert try_start(web, session, "6534458724").status_code == 409
    send(web, code)
    wait_for(web, code, "finished")
    set_open(web, session, True)
    assert try_start(web, session, "6534458724").status_code == 201


def test_sessions_and_attempts_survive_a_restart(web, tmp_path):
    session = create(web)
    closed = create(web, "Old")
    set_open(web, closed, False)
    first = try_start(web, session).json()["code"]
    set_another(web, first, True)
    try_start(web, session, "6534458724")
    (tmp_path / "sessions" / "broken.json").write_text("{")

    with TestClient(create_app(ExamRoom(PROBLEMS, WebClient(), tmp_path), PASSWORD)) as later:
        assert try_start(later, closed).status_code == 409
        assert try_start(later, session, "6534458724").status_code == 409
        assert try_start(later, session).status_code == 201


def test_bad_sessions_are_refused(web):
    for name, problems in ((" ", [PROBLEM.id]), ("A", []), ("A", ["nope"]), ("A" * 81, ["other"])):
        body = {"name": name, "problem_ids": problems}
        assert web.post("/api/teacher/sessions", json=body).status_code == 422
    assert set_open(web, "WRONG2", False).status_code == 404


def test_session_routes_need_a_sign_in(web):
    session = create(web)
    code = try_start(web, session).json()["code"]
    exam_id = web.get("/api/teacher/exams").json()[0]["id"]
    web.post("/api/teacher/sign-out")
    assert web.get("/api/teacher/sessions").status_code == 401
    body = {"name": "X", "problem_ids": [PROBLEM.id]}
    assert web.post("/api/teacher/sessions", json=body).status_code == 401
    assert set_open(web, session, False).status_code == 401
    attempt = web.put(f"/api/teacher/exams/{exam_id}/attempt", json={"another": True})
    assert attempt.status_code == 401
    assert web.get(f"/api/exams/{code}").status_code == 200


def test_csv_can_be_one_session_or_all(web):
    one, two = create(web, "B class"), create(web, "A class")
    a, b, c = "6500000001", "6500000002", "6500000003"
    for session, student_id, seat in ((one, a, "10"), (two, c, "1"), (one, b, "๐9")):
        assert try_start(web, session, student_id, seat=seat).status_code == 201

    def export(query=""):
        response = web.get("/api/teacher/export.csv" + query)
        rows = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
        return [(r["session"], r["seat"], r["student_id"]) for r in rows]

    assert export() == [("A class", "1", c), ("B class", "9", b), ("B class", "10", a)]
    assert export(f"?session={one}") == [("B class", "9", b), ("B class", "10", a)]
    assert export("?session=nope%0d%0aX") == []
