from pathlib import Path

import pytest
from pydantic import ValidationError

from src.models import (
    Action,
    EndReason,
    Evaluation,
    ExamRules,
    ExamState,
    Problem,
    StudentStatus,
    Tier,
)
from src.state_machine import ExamStateMachine

SAMPLE = Path(__file__).parent.parent / "problems" / "remove_duplicates.yaml"


def problem_data(**overrides) -> dict:
    data = {
        "id": "p",
        "title": "P",
        "question": "Q?",
        "model_answer": "A",
        "rubric": [
            {"id": "a", "description": "A", "points": 1},
            {"id": "b", "description": "B", "points": 1},
        ],
        "tiers": {"hard": "h", "medium": "m", "easy": "e"},
    }
    return data | overrides


def machine(**rules) -> ExamStateMachine:
    return ExamStateMachine(Problem.model_validate(problem_data(rules=rules)))


def stuck(*criteria: str) -> Evaluation:
    return Evaluation(status=StudentStatus.STUCK, criteria_met=list(criteria))


def progress(*criteria: str) -> Evaluation:
    return Evaluation(status=StudentStatus.PROGRESSING, criteria_met=list(criteria))


# --- starting state ---


def test_starts_at_hard_by_default():
    m = machine()
    assert m.state == ExamState(tier=Tier.HARD)
    assert not m.is_over


def test_start_tier_is_configurable():
    assert machine(start_tier="medium").state.tier is Tier.MEDIUM


# --- lowering difficulty ---


def test_one_stuck_turn_does_not_lower_difficulty():
    m = machine()
    assert m.apply(stuck()) is Action.CONTINUE
    assert m.state.tier is Tier.HARD


def test_stuck_limit_lowers_one_tier_and_resets_streak():
    m = machine()
    m.apply(stuck())
    assert m.apply(stuck()) is Action.LOWER_DIFFICULTY
    assert m.state.tier is Tier.MEDIUM
    assert m.state.stuck_streak == 0


def test_stuck_limit_is_configurable():
    m = machine(stuck_limit=1)
    assert m.apply(stuck()) is Action.LOWER_DIFFICULTY


def test_progress_resets_streak():
    m = machine()
    actions = [m.apply(e) for e in (stuck(), progress(), stuck())]
    assert actions == [Action.CONTINUE] * 3
    assert m.state.tier is Tier.HARD


def test_meeting_a_new_criterion_counts_as_progress_even_if_marked_stuck():
    m = machine()
    m.apply(stuck())
    assert m.apply(stuck("a")) is Action.CONTINUE
    assert m.state.stuck_streak == 0


def test_repeating_an_already_met_criterion_does_not_reset_streak():
    m = machine()
    m.apply(progress("a"))
    m.apply(stuck("a"))
    assert m.apply(stuck("a")) is Action.LOWER_DIFFICULTY


def test_difficulty_never_goes_back_up():
    m = machine(stuck_limit=1)
    m.apply(stuck())
    for _ in range(5):
        m.apply(progress())
    assert m.state.tier is Tier.MEDIUM


# --- criteria ---


def test_criterion_keeps_the_tier_where_it_was_first_met():
    m = machine(stuck_limit=1)
    m.apply(progress("a"))
    m.apply(stuck())
    m.apply(progress("a", "b"))
    assert m.state.criteria_met == {"a": Tier.HARD, "b": Tier.MEDIUM}


def test_unknown_criterion_is_rejected_without_changing_state():
    m = machine()
    before = m.state.model_copy(deep=True)
    with pytest.raises(ValueError, match="made_up"):
        m.apply(progress("a", "made_up"))
    assert m.state == before


# --- ending ---


def test_ends_when_all_criteria_are_met():
    m = machine()
    assert m.apply(progress("a")) is Action.CONTINUE
    assert m.apply(progress("b")) is Action.END
    assert m.state.end_reason is EndReason.COMPLETED


def test_fully_stuck_student_walks_down_every_tier_then_ends():
    m = machine()
    actions = [m.apply(stuck()) for _ in range(6)]
    assert actions == [
        Action.CONTINUE,
        Action.LOWER_DIFFICULTY,
        Action.CONTINUE,
        Action.LOWER_DIFFICULTY,
        Action.CONTINUE,
        Action.END,
    ]
    assert m.state.tier is Tier.EASY
    assert m.state.end_reason is EndReason.STUCK_AT_EASIEST


def test_ends_at_max_turns():
    m = machine(max_turns=2)
    assert m.apply(progress()) is Action.CONTINUE
    assert m.apply(progress()) is Action.END
    assert m.state.end_reason is EndReason.MAX_TURNS


def test_completion_wins_over_max_turns():
    m = machine(max_turns=1)
    m.apply(progress("a", "b"))
    assert m.state.end_reason is EndReason.COMPLETED


def test_max_turns_wins_over_lowering_difficulty():
    m = machine(max_turns=2)
    m.apply(stuck())
    assert m.apply(stuck()) is Action.END
    assert m.state.tier is Tier.HARD
    assert m.state.end_reason is EndReason.MAX_TURNS


def test_cannot_continue_after_the_end():
    m = machine(max_turns=1)
    m.apply(progress())
    with pytest.raises(RuntimeError):
        m.apply(progress())
    assert m.state.turn == 1


# --- models ---


def test_state_survives_a_json_round_trip():
    m = machine()
    m.apply(progress("a"))
    assert ExamState.model_validate_json(m.state.model_dump_json()) == m.state


def test_running_out_of_time_ends_the_exam_once():
    m = machine()
    m.apply(progress("a"))
    m.run_out_of_time()
    assert (m.state.end_reason, m.state.turn) == (EndReason.TIME_UP, 1)
    with pytest.raises(RuntimeError):
        m.run_out_of_time()
    with pytest.raises(RuntimeError):
        m.apply(progress("b"))


def test_sample_problem_loads():
    problem = Problem.from_file(SAMPLE)
    assert problem.id == "remove_duplicates"
    assert sum(c.points for c in problem.rubric) == 10
    assert problem.rules == ExamRules(start_tier=Tier.HARD, stuck_limit=2, max_turns=5)


def test_sample_model_answer_code_is_correct():
    code = Problem.from_file(SAMPLE).model_answer.split("\n\n")[0]
    namespace: dict = {}
    exec(code, namespace)
    assert namespace["remove_duplicates"]([3, 1, 3, 2, 1]) == [3, 1, 2]


@pytest.mark.parametrize(
    "overrides",
    [
        {"rubric": []},
        {"rubric": [{"id": "a", "description": "A", "points": 1}] * 2},
        {"tiers": {"hard": "h", "easy": "e"}},
        {"rules": {"stuck_limit": 0}},
        {"rules": {"stuck_limt": 2}},
    ],
    ids=["empty rubric", "duplicate ids", "missing tier", "zero limit", "typo key"],
)
def test_invalid_problems_are_rejected(overrides):
    with pytest.raises(ValidationError):
        Problem.model_validate(problem_data(**overrides))
