"""Checks every file in problems/, so a broken question is caught before an exam."""

from pathlib import Path

import pytest

from src.models import Problem

FILES = sorted((Path(__file__).parent.parent / "problems").glob("*.yaml"))

# Function name and (argument, expected result) pairs for each model answer.
CASES = {
    "count_vowels": ("count_vowels", [("Apple pie", 4), ("", 0), ("AEIOU", 5), ("rhythm", 0)]),
    "even_or_odd": ("even_or_odd", [(4, "even"), (7, "odd"), (0, "even"), (-3, "odd")]),
    "find_max": ("find_max", [([3, 9, 4], 9), ([-5, -2, -8], -2), ([7], 7)]),
    "fizzbuzz": (
        "fizzbuzz",
        [(5, ["1", "2", "Fizz", "4", "Buzz"]), (15, [*"12", "Fizz", "4", "Buzz", "Fizz", *"78",
          "Fizz", "Buzz", "11", "Fizz", "13", "14", "FizzBuzz"])],
    ),
    "palindrome": (
        "is_palindrome",
        [("Level", True), ("apple", False), ("a", True), ("noon", True), ("nose", False)],
    ),
    "remove_duplicates": ("remove_duplicates", [([3, 1, 3, 2, 1], [3, 1, 2]), ([], [])]),
    "sum_to_n": ("sum_to_n", [(4, 10), (3, 6), (1, 1)]),
}


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_problem_is_valid_and_its_model_answer_works(path):
    problem = Problem.from_file(path)
    assert problem.id == path.stem
    assert sum(c.points for c in problem.rubric) == 10
    assert problem.rules.max_turns == 5

    # By convention a model answer is code, a blank line, then notes.
    code = problem.model_answer.split("\n\n")[0]
    name, cases = CASES[problem.id]
    namespace: dict = {}
    exec(code, namespace)
    for argument, expected in cases:
        assert namespace[name](argument) == expected
