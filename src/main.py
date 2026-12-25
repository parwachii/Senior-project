"""Command line entry point: python -m src.main problems/remove_duplicates.yaml"""

import argparse
import sys
from pathlib import Path

import yaml
from dotenv import load_dotenv

from src.exam import StudentQuit, run_exam, save_log
from src.llm import LLMError, OpenAIClient
from src.models import ExamLog, Problem

ROOT = Path(__file__).parent.parent


def read_answer() -> str:
    """Read a multi-line answer, since code contains line breaks and blank lines."""
    while True:
        print("\nYour answer:")
        lines: list[str] = []
        while True:
            try:
                line = input()
            except EOFError:
                raise StudentQuit from None
            if line.strip() == "/quit":
                raise StudentQuit
            if line.strip() == ".":
                break
            lines.append(line)
        if answer := "\n".join(lines).strip():
            return answer
        print("Please type an answer first.")


def print_result(log: ExamLog) -> None:
    if log.grade is None:
        print(f"\nNo grade: {log.error}")
        return
    print(f"\nScore: {log.score}/{log.max_score}")
    for c in log.grade.criteria:
        print(f"- {c.criterion_id}: {c.points} - {c.justification}")
    print(f"\n{log.grade.feedback}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Take an adaptive Python exam.")
    parser.add_argument("problem", type=Path, help="YAML or JSON problem file")
    args = parser.parse_args(argv)

    # Don't crash on characters an old Windows code page can't show.
    sys.stdout.reconfigure(errors="replace")
    load_dotenv(ROOT / ".env")
    try:
        problem = Problem.from_file(args.problem)
        client = OpenAIClient.from_env()
    except (OSError, ValueError, yaml.YAMLError, LLMError) as exc:
        print(f"Cannot start: {exc}", file=sys.stderr)
        return 1

    print(f"{problem.title}\n")
    print("Finish each answer with a line containing only a dot (.). Type /quit to stop.")
    log = run_exam(problem, client, read_answer, lambda text: print(f"\nExaminer: {text}"))
    path = save_log(log, ROOT / "logs")
    print_result(log)
    print(f"\nSaved to {path}")
    return 0 if log.grade else 1


if __name__ == "__main__":
    sys.exit(main())
