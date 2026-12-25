"""Blind marking: nothing leaks on export, and comparisons add up."""

import csv
from datetime import UTC, datetime
from pathlib import Path

import pytest

from src.marking import FIELDS, MarkingError, export, load_problems, read_marks, report
from src.models import CriterionGrade, ExamLog, ExamState, Grade, Message, Role, Tier

PROBLEMS = load_problems(Path(__file__).parent.parent / "problems")


def write_log(folder: Path, name: str, points=(4, 2, 2, 2), graded=True) -> None:
    rubric = PROBLEMS["palindrome"].rubric
    grade = Grade(
        criteria=[
            CriterionGrade(criterion_id=c.id, points=p, justification="SECRET-REASON")
            for c, p in zip(rubric, points)
        ],
        feedback="SECRET-FEEDBACK",
    )
    log = ExamLog(
        problem_id="palindrome",
        model="fake",
        started_at=datetime.now(UTC),
        transcript=[
            Message(role=Role.EXAMINER, tier=Tier.HARD, content="Q"),
            Message(role=Role.STUDENT, tier=Tier.HARD, content="my naïve answer"),
        ],
        state=ExamState(tier=Tier.HARD),
        grade=grade if graded else None,
        score=grade.score if graded else None,
        max_score=10,
    )
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(log.model_dump_json(), encoding="utf-8")


@pytest.fixture
def folders(tmp_path):
    return tmp_path / "logs", tmp_path / "marking"


def fill(out: Path, *points, encoding="utf-8-sig", delimiter=",") -> None:
    """Fill in the first len(points) rows, as Excel would save them."""
    with (out / "marks.csv").open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    for row, value in zip(rows, points):
        row["your_points"] = value
    with (out / "marks.csv").open("w", encoding=encoding, newline="") as file:
        writer = csv.DictWriter(file, FIELDS, delimiter=delimiter)
        writer.writeheader()
        writer.writerows(rows)


def test_export_hides_ai_results_and_personas(folders):
    logs, out = folders
    write_log(logs, "real")
    write_log(logs, "failed", graded=False)
    write_log(logs / "personas" / "stuck", "simulated")
    assert export(logs, PROBLEMS, out, ["stuck"], 24) == 2
    visible = (out / "transcripts.txt").read_text(encoding="utf-8")
    visible += (out / "marks.csv").read_text(encoding="utf-8-sig")
    assert "my naïve answer" in visible
    assert "SECRET" not in visible
    assert "stuck" not in visible


def test_real_exams_take_priority_over_simulated_ones(folders):
    logs, out = folders
    write_log(logs, "real")
    for i in range(5):
        write_log(logs / "personas" / "stuck", f"s{i}")
    export(logs, PROBLEMS, out, ["stuck"], 2)
    assert '"real.json"' in (out / "key.json").read_text()


def test_export_never_overwrites_marks(folders):
    logs, out = folders
    write_log(logs, "real")
    export(logs, PROBLEMS, out, [], 24)
    fill(out, 1)
    before = (out / "marks.csv").read_bytes()
    with pytest.raises(MarkingError, match="not empty"):
        export(logs, PROBLEMS, out, [], 24)
    assert (out / "marks.csv").read_bytes() == before


@pytest.mark.parametrize("delimiter", [",", ";"])
def test_compare_reports_differences(folders, delimiter):
    logs, out = folders
    write_log(logs, "real")
    export(logs, PROBLEMS, out, [], 24)
    fill(out, 1, 2, 2, "1.5", delimiter=delimiter)
    marks, unfinished = read_marks(out, logs)
    assert unfinished == 0
    assert [(m.yours, m.ai) for m in marks] == [(1, 4), (2, 2), (2, 2), (1.5, 2)]
    text = report(marks, unfinished)
    assert "3.5 points higher than you" in text
    assert "you 1, AI 4 of 4" in text
    assert "SECRET-REASON" in text


def test_unfinished_exams_are_skipped(folders):
    logs, out = folders
    write_log(logs, "a")
    write_log(logs, "b")
    export(logs, PROBLEMS, out, [], 24)
    fill(out, 4, 2, 2, 2, 1)
    marks, unfinished = read_marks(out, logs)
    assert (len(marks), unfinished) == (4, 1)
    assert "the same as you" in report(marks, unfinished)
    assert "No exam is fully marked" in report([], 2)


@pytest.mark.parametrize("value", ["5", "-1", "nan", "two"])
def test_invalid_points_are_rejected(folders, value):
    logs, out = folders
    write_log(logs, "real")
    export(logs, PROBLEMS, out, [], 24)
    fill(out, value, 2, 2, 2)
    with pytest.raises(MarkingError, match="exam-01 comparison"):
        read_marks(out, logs)


def test_compare_before_export_explains_what_to_do(folders):
    logs, out = folders
    with pytest.raises(MarkingError, match="Run export first"):
        read_marks(out, logs)
