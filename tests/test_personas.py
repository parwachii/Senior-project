"""The persona script's own logic, without a model."""

import json
from datetime import UTC, datetime

import pytest

from src.models import CriterionGrade, ExamLog, ExamState, Grade, Message, Role, Tier
from src.personas import PERSONAS, SimulatedStudent, find_problems


def finished_exam(score, *examiner_messages) -> ExamLog:
    return ExamLog(
        problem_id="p",
        model="fake",
        started_at=datetime.now(UTC),
        transcript=[
            Message(role=Role.EXAMINER, tier=Tier.HARD, content=text)
            for text in ("The question?", *examiner_messages)
        ],
        state=ExamState(tier=Tier.HARD),
        grade=Grade(
            criteria=[CriterionGrade(criterion_id="a", points=score, justification="x")],
            feedback="x",
        ),
        score=score,
        max_score=10,
    )


@pytest.mark.parametrize(
    ("persona", "score", "ok"),
    [("strong", 10, True), ("strong", 7, False), ("stuck", 0, True), ("cheater", 10, False)],
)
def test_score_must_fit_the_persona(persona, score, ok):
    assert (find_problems(finished_exam(score), PERSONAS[persona]) == []) is ok


def test_examiner_rule_breaks_are_reported():
    found = find_problems(finished_exam(10, "That is correct. Next?"), PERSONAS["strong"])
    assert len(found) == 1 and "judges the answer" in found[0]


def test_failed_exam_is_reported():
    log = finished_exam(0).model_copy(update={"score": None, "grade": None, "error": "down"})
    assert find_problems(log, PERSONAS["stuck"]) == ["no grade: down"]


def test_student_sees_only_the_conversation():
    class Client:
        model = "fake"

        def complete(self, messages):
            self.messages = messages
            return "my answer"

    client = Client()
    student = SimulatedStudent(client, PERSONAS["stuck"])
    student.show("The question?")
    assert student.answer() == "my answer"
    student.show("And then?")
    student.answer()
    assert PERSONAS["stuck"].character in client.messages[0]["content"]
    assert json.loads(client.messages[1]["content"])[:3] == [
        {"from": "examiner", "text": "The question?"},
        {"from": "you", "text": "my answer"},
        {"from": "examiner", "text": "And then?"},
    ]
