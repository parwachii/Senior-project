"""Deterministic exam flow. No LLM calls: the evaluator judges, this decides.

Rules, applied once per student answer, in this order:
  1. Every rubric criterion met           -> end (completed)
  2. Turn limit reached                   -> end (max_turns)
  3. `stuck_limit` stuck turns in a row   -> drop one tier and reset the streak,
                                             or end if already at the easiest tier
  4. Otherwise                            -> continue

A progressing turn, or one that meets a new criterion, resets the stuck streak.
Difficulty never goes back up, and a met criterion is never taken away.

An exam with a time limit can also end between answers (time_up).
"""

from src.models import (
    Action,
    EndReason,
    Evaluation,
    ExamState,
    Problem,
    StudentStatus,
    Tier,
)

NEXT_EASIER = {Tier.HARD: Tier.MEDIUM, Tier.MEDIUM: Tier.EASY}


class ExamStateMachine:
    def __init__(self, problem: Problem, state: ExamState | None = None) -> None:
        """Start a new exam, or continue one from its saved state."""
        self.rules = problem.rules
        self.criterion_ids = {c.id for c in problem.rubric}
        self.state = state or ExamState(tier=problem.rules.start_tier)

    @property
    def is_over(self) -> bool:
        return self.state.end_reason is not None

    def apply(self, evaluation: Evaluation) -> Action:
        """Record one evaluated student answer and return the next action.

        Raises before changing any state, so a bad evaluation can be retried.
        """
        if self.is_over:
            raise RuntimeError("the exam is already over")
        unknown = set(evaluation.criteria_met) - self.criterion_ids
        if unknown:
            raise ValueError(f"unknown rubric criteria: {sorted(unknown)}")

        state = self.state
        state.turn += 1

        new_criteria = [c for c in evaluation.criteria_met if c not in state.criteria_met]
        for criterion_id in new_criteria:
            state.criteria_met[criterion_id] = state.tier

        if evaluation.status is StudentStatus.STUCK and not new_criteria:
            state.stuck_streak += 1
        else:
            state.stuck_streak = 0

        if state.criteria_met.keys() == self.criterion_ids:
            return self._end(EndReason.COMPLETED)
        if state.turn >= self.rules.max_turns:
            return self._end(EndReason.MAX_TURNS)
        if state.stuck_streak >= self.rules.stuck_limit:
            if state.tier not in NEXT_EASIER:
                return self._end(EndReason.STUCK_AT_EASIEST)
            state.tier = NEXT_EASIER[state.tier]
            state.stuck_streak = 0
            return Action.LOWER_DIFFICULTY
        return Action.CONTINUE

    def run_out_of_time(self) -> None:
        if self.is_over:
            raise RuntimeError("the exam is already over")
        self._end(EndReason.TIME_UP)

    def _end(self, reason: EndReason) -> Action:
        self.state.end_reason = reason
        return Action.END
