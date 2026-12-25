"""Compare the AI grader with a human marker.

    python -m src.marking export                           your real exams
    python -m src.marking export --personas average stuck  add simulated ones
    python -m src.marking compare                          after filling in marks.csv

`export` writes transcripts.txt to read and marks.csv to fill in. Neither shows
AI scores or which persona took an exam. key.json links them back to the logs.
"""

import argparse
import csv
import json
import locale
import random
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from src.exam import load_teacher_problems
from src.models import ExamLog, Problem
from src.personas import PERSONAS

ROOT = Path(__file__).parent.parent
FIELDS = ["exam", "problem", "criterion", "description", "max_points", "your_points", "notes"]


class MarkingError(Exception):
    """A problem the marker can fix, shown without a traceback."""


@dataclass(frozen=True)
class Mark:
    exam: str
    criterion: str
    yours: float
    ai: int
    maximum: int
    notes: str
    ai_reason: str


def load_problems(folder: Path) -> dict[str, Problem]:
    return {p.id: p for p in map(Problem.from_file, sorted(folder.glob("*.yaml")))}


def is_markable(log: ExamLog, problems: dict[str, Problem]) -> bool:
    """Graded, and the rubric has not changed since."""
    problem = problems.get(log.problem_id)
    return (
        problem is not None
        and log.grade is not None
        and {c.criterion_id for c in log.grade.criteria} == {c.id for c in problem.rubric}
    )


def export(
    logs: Path, problems: dict[str, Problem], out: Path, personas: list[str], limit: int
) -> int:
    """Write the marking files and return how many exams they contain."""
    if out.exists() and any(out.iterdir()):
        raise MarkingError(f"{out} is not empty. Pass a new folder with --dir to keep your marks.")

    def markable(folder: Path) -> list[tuple[Path, ExamLog]]:
        pairs = [
            (path, ExamLog.model_validate_json(path.read_text(encoding="utf-8")))
            for path in folder.glob("*.json")
        ]
        pairs = [pair for pair in pairs if is_markable(pair[1], problems)]
        random.shuffle(pairs)
        return pairs

    # Real exams first; simulated ones only fill the remaining places.
    simulated = [pair for name in personas for pair in markable(logs / "personas" / name)]
    random.shuffle(simulated)
    chosen = (markable(logs) + simulated)[:limit]
    if not chosen:
        raise MarkingError("no graded exams to mark yet")
    random.shuffle(chosen)
    chosen.sort(key=lambda pair: pair[1].problem_id)  # one problem at a time is easier to mark

    text: list[str] = []
    rows: list[dict] = []
    key: dict[str, str] = {}
    previous = None
    for number, (path, log) in enumerate(chosen, start=1):
        exam = f"exam-{number:02}"
        key[exam] = path.relative_to(logs).as_posix()
        problem = problems[log.problem_id]
        if problem.id != previous:
            previous = problem.id
            rubric = "\n".join(f"- {c.id} ({c.points}): {c.description}" for c in problem.rubric)
            text.append(
                f"{'#' * 70}\nPROBLEM: {problem.title}\n{'#' * 70}\n\n{problem.question}\n"
                f"RUBRIC\n{rubric}\n\nMODEL ANSWER\n{problem.model_answer}"
            )
        turns = "\n\n".join(
            f"{m.role.upper()} ({m.tier}):\n{m.content}" for m in log.transcript[1:]
        )
        text.append(f"{'=' * 30} {exam} {'=' * 30}\n\n{turns}\n")
        rows += [
            {
                "exam": exam,
                "problem": problem.id,
                "criterion": c.id,
                "description": c.description,
                "max_points": c.points,
            }
            for c in problem.rubric
        ]

    out.mkdir(parents=True, exist_ok=True)
    (out / "transcripts.txt").write_text("\n".join(text), encoding="utf-8")
    (out / "key.json").write_text(json.dumps(key, indent=2), encoding="utf-8")
    # The byte order mark makes Excel read the file as UTF-8.
    with (out / "marks.csv").open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return len(chosen)


def read_rows(path: Path) -> list[dict[str, str]]:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:  # Excel's plain "CSV" format uses the Windows code page
        text = raw.decode(locale.getpreferredencoding(False), errors="replace")
    # Excel uses semicolons in some regions.
    delimiter = ";" if text.split("\n", 1)[0].count(";") > 2 else ","
    return list(csv.DictReader(text.splitlines(keepends=True), delimiter=delimiter))


def read_marks(folder: Path, logs: Path) -> tuple[list[Mark], int]:
    """Return the marks for fully marked exams, and how many exams are unfinished."""
    try:
        key = json.loads((folder / "key.json").read_text(encoding="utf-8"))
        rows = read_rows(folder / "marks.csv")
    except FileNotFoundError as exc:
        raise MarkingError(f"{exc.filename} not found. Run export first.") from exc
    if not rows or not set(FIELDS) <= rows[0].keys():
        raise MarkingError(f"marks.csv must keep its columns: {', '.join(FIELDS)}")

    by_exam: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        by_exam[row["exam"]].append(row)

    marks: list[Mark] = []
    unfinished = 0
    for exam, path in key.items():
        exam_rows = by_exam.get(exam, [])
        log = ExamLog.model_validate_json((logs / path).read_text(encoding="utf-8"))
        ai = {c.criterion_id: c for c in log.grade.criteria}
        if sorted(r["criterion"] for r in exam_rows) != sorted(ai):
            raise MarkingError(f"{exam}: rows are missing, repeated or renamed in marks.csv")
        if not all((r["your_points"] or "").strip() for r in exam_rows):
            unfinished += 1
            continue
        for row in exam_rows:
            maximum = int(row["max_points"])
            where = f"{exam} {row['criterion']}"
            try:
                yours = float(row["your_points"])
            except ValueError:
                raise MarkingError(f"{where}: '{row['your_points']}' is not a number") from None
            if not 0 <= yours <= maximum:
                raise MarkingError(f"{where}: points must be from 0 to {maximum}")
            grade = ai[row["criterion"]]
            marks.append(
                Mark(
                    exam,
                    row["criterion"],
                    yours,
                    grade.points,
                    maximum,
                    (row["notes"] or "").strip(),
                    grade.justification,
                )
            )
    return marks, unfinished


def report(marks: list[Mark], unfinished: int) -> str:
    if not marks:
        return "No exam is fully marked yet. Fill in every your_points cell for at least one."
    totals: dict[str, list[float]] = defaultdict(lambda: [0, 0, 0])
    for m in marks:
        for i, value in enumerate((m.yours, m.ai, m.maximum)):
            totals[m.exam][i] += value

    lines = [f"{'Exam':10}{'You':>6}{'AI':>6}{'Diff':>7}"]
    for exam, (yours, ai, maximum) in totals.items():
        lines.append(f"{exam:10}{yours:6g}{ai:6g}{ai - yours:+7g}  (out of {maximum:g})")

    differences = [ai - yours for yours, ai, _ in totals.values()]
    count = len(differences)
    average = sum(differences) / count
    direction = "higher than" if average > 0 else "lower than" if average < 0 else "the same as"
    amount = f"{abs(average):.1f} points " if average else ""
    middle = sum(0.2 * m <= y <= 0.8 * m for y, _, m in totals.values())
    lines += [
        "",
        f"Exams compared:        {count}" + (f" ({unfinished} unfinished)" if unfinished else ""),
        f"Same total:            {sum(d == 0 for d in differences)} of {count}",
        f"Within 1 point:        {sum(abs(d) <= 1 for d in differences)} of {count}",
        f"Average gap:           {sum(map(abs, differences)) / count:.1f} points",
        f"Overall, the AI marks: {amount}{direction} you on average",
        f"Middling exams:        {middle} (you gave 20-80%)",
    ]
    if count < 20 or middle < 5:
        lines.append("Treat this as a first look: aim for 20+ exams, with at least 5 middling ones.")

    disagreements = sorted(
        (m for m in marks if m.ai != m.yours), key=lambda m: -abs(m.ai - m.yours) / m.maximum
    )
    if disagreements:
        lines += ["", "Biggest disagreements:"]
    for m in disagreements[:10]:
        lines.append(f"- {m.exam} {m.criterion}: you {m.yours:g}, AI {m.ai} of {m.maximum}")
        lines.append(f"    AI:  {m.ai_reason}")
        if m.notes:
            lines.append(f"    You: {m.notes}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare the AI's grades with your own.")
    commands = parser.add_subparsers(dest="command", required=True)
    export_parser = commands.add_parser("export", help="write transcripts to mark")
    export_parser.add_argument(
        "--personas", nargs="+", choices=PERSONAS, default=[], help="add simulated exams"
    )
    export_parser.add_argument("--limit", type=int, default=24, help="most exams (default 24)")
    compare_parser = commands.add_parser("compare", help="compare your marks with the AI's")
    for command in (export_parser, compare_parser):
        command.add_argument("--dir", type=Path, default=ROOT / "marking", help="marking folder")
    args = parser.parse_args(argv)

    sys.stdout.reconfigure(errors="replace")
    logs = ROOT / "logs"
    try:
        if args.command == "export":
            problems = load_teacher_problems(logs) | load_problems(ROOT / "problems")
            count = export(logs, problems, args.dir, args.personas, args.limit)
            print(f"Exported {count} exams to {args.dir}")
            print("Read transcripts.txt and fill in your_points in marks.csv.")
            print("Don't open key.json or the logs until you finish: they show the answers.")
        else:
            print(report(*read_marks(args.dir, logs)))
    except (MarkingError, OSError, ValueError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
