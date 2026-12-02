"""Agent 8: assemble and persist final structured plan output."""

from __future__ import annotations

from uuid import uuid4

from workout_agent.agents.common import log_agent_event, strict_llm
from workout_agent.agents.exercise_selector import _apply_hard_safety_filter
from workout_agent.agents.planning_rules import annotate_duration
from workout_agent.agents.risk_assessment import constraint_review_issues
from workout_agent.core.state import AgentState, append_error
from workout_agent.models.domain import (
    DecisionExplanation,
    EvidenceSource,
    Exercise,
    ResolvedConstraintSummary,
    SafetyAssessment,
    SafetyIssue,
    WorkoutPlan,
)


def _build_constraint_summary(state: AgentState) -> list[ResolvedConstraintSummary]:
    return [
        ResolvedConstraintSummary(
            condition_id=constraint.condition_id,
            canonical_name=constraint.canonical_name,
            condition_type=constraint.condition_type,
            movement_restrictions=constraint.movement_restrictions,
            safe_alternatives=constraint.safe_alternatives,
            affected_body_parts=constraint.affected_body_parts,
            evidence_level=constraint.evidence_level,
        )
        for constraint in state["resolved_constraints"]
    ]


def _build_evidence_references(state: AgentState) -> list[EvidenceSource]:
    seen: set[tuple[str, str | None, int | None]] = set()
    references: list[EvidenceSource] = []
    for constraint in state["resolved_constraints"]:
        for source in constraint.sources:
            key = (source.title, source.url, source.year)
            if key in seen:
                continue
            seen.add(key)
            references.append(source)
    return references


def _stop_criteria_explanation(state: AgentState) -> DecisionExplanation | None:
    """Carry the matched records' stop rules into the plan (knowledge base 2.0 only)."""

    rules = [
        f"{constraint.canonical_name}: {rule}"
        for constraint in state["resolved_constraints"]
        for rule in constraint.stop_criteria
    ]
    if not rules:
        return None
    return DecisionExplanation(
        decision_id="stop_criteria",
        title="When to stop training",
        rationale=(
            "Stop rules from the knowledge-base records matched to your reported "
            "constraints. They do not replace medical advice."
        ),
        supporting_factors=rules,
    )


def _remove_forbidden_exercises(state: AgentState) -> list[SafetyIssue]:
    """After the repair loop: drop every prescription a resolved (stored or newly mapped)
    condition still forbids, by the same rule as exercise selection, and report each one."""

    catalog = {exercise.exercise_id: exercise for exercise in state["candidate_exercises"]}
    issues: list[SafetyIssue] = []
    weeks = []
    for week in state["weekly_schedule"]:
        days = []
        for day in week.days:
            exercises = [
                catalog.get(item.exercise_id)
                or Exercise(exercise_id=item.exercise_id, name=item.exercise_name)
                for item in day.exercises
            ]
            _, blocked = _apply_hard_safety_filter(exercises, state["resolved_constraints"])
            if not blocked:
                days.append(day)
                continue
            removed = {row["exercise_id"] for row in blocked}
            for row in blocked:
                issues.append(
                    SafetyIssue(
                        exercise_name=row["exercise_name"],
                        reason=(
                            f"Forbidden by {row['canonical_name']} ({row['reason']}) and still in "
                            f"the plan after review; removed from week {week.week_number} "
                            f"{day.day_name}."
                        ),
                        severity="high",
                        recommendation="Review the plan before use.",
                        condition_id=row["condition_id"],
                        condition_name=row["canonical_name"],
                    )
                )
            day = day.model_copy(
                update={"exercises": [i for i in day.exercises if i.exercise_id not in removed]}
            )
            try:
                day = annotate_duration(day, adjustment_note="A forbidden exercise was removed.")
            except ValueError:
                day = day.model_copy(update={"estimated_duration_minutes": None})
            days.append(day)
        weeks.append(week.model_copy(update={"days": days}))
    state["weekly_schedule"] = weeks
    return issues


async def run(state: AgentState) -> AgentState:
    """Build final WorkoutPlan object and persist to MongoDB."""

    agent = "plan_export"
    await log_agent_event(state, agent=agent, event="started")
    state["final_plan"] = None

    profile = state["user_profile"]
    # Strict mode keeps the model's plan as it is (no deterministic repair).
    removed_issues = [] if strict_llm(state) else _remove_forbidden_exercises(state)
    failure = None
    if profile is None:
        failure = "User profile is missing"
    elif not state["weekly_schedule"]:
        failure = "Weekly schedule is missing"
    elif any(
        not week.days or any(not day.exercises for day in week.days)
        for week in state["weekly_schedule"]
    ):
        failure = "Weekly schedule contains an empty training week or session"
    if failure:
        append_error(state, agent=agent, message=failure)
        await log_agent_event(state, agent=agent, event="failed", payload={"message": failure})
        return state

    safety_assessment = (state["safety_assessment"] or SafetyAssessment()).model_copy(deep=True)
    safety_assessment.issues.extend(removed_issues)
    # Strict mode exports the model's assessment without the deterministic review issue.
    for issue in [] if strict_llm(state) else constraint_review_issues(state):
        if issue not in safety_assessment.issues:
            safety_assessment.issues.append(issue)
    # v2.0: an exercise reported painful in two sessions was removed; keep it visible.
    for exercise_id in state["plan_context"].get("training_history", {}).get("removed", []):
        safety_assessment.issues.append(
            SafetyIssue(
                exercise_name=exercise_id,
                reason="Reported painful in two or more sessions; removed from this plan.",
                severity="moderate",
                recommendation="If the pain persists, consult a physician or physiotherapist.",
            )
        )
    if state["safety_assessment"] is None:
        safety_assessment.issues.append(
            SafetyIssue(
                exercise_name="Plan-level review",
                reason="The safety assessment was not completed.",
                severity="high",
                recommendation="Review this plan before use.",
            )
        )
    state["safety_assessment"] = safety_assessment
    status = "approved"
    if safety_assessment.has_critical_issues:
        status = "needs_review"
    elif any(issue.severity in {"high", "critical"} for issue in safety_assessment.issues):
        status = "needs_review"
    if state["errors"]:
        status = "needs_review" if status == "approved" else status

    stop_rules = _stop_criteria_explanation(state)
    if stop_rules and stop_rules not in state["explanations"]:
        state["explanations"] = [*state["explanations"], stop_rules]

    final_plan = WorkoutPlan(
        plan_id=str(uuid4()),
        request_id=state["request_id"],
        user_id=profile.user_id,
        weeks=state["requested_weeks"],
        weekly_schedule=state["weekly_schedule"],
        progression_targets=state["progression_targets"],
        safety_assessment=safety_assessment,
        constraint_summary=_build_constraint_summary(state),
        evidence_references=_build_evidence_references(state),
        explanations=state["explanations"],
        status=status,
        metadata={
            "training_style": state["plan_context"].get("training_style", "balanced"),
            "risk_retry_count": state["risk_retry_count"],
            "error_count": len(state["errors"]),
            "blocked_exercise_count": len(state["blocked_exercise_ids"]),
            "resolved_constraint_count": len(state["resolved_constraints"]),
            **state["plan_context"].get("progression_metadata", {}),
        },
    )

    plan_repo = state["runtime"]["workout_plan_repository"]
    try:
        await plan_repo.save_plan(final_plan)
    except Exception as exc:
        append_error(
            state,
            agent=agent,
            message="Failed to persist final workout plan",
            details=str(exc),
        )
        await log_agent_event(
            state,
            agent=agent,
            event="failed",
            payload={"message": "Failed to persist final workout plan"},
        )
        return state

    state["final_plan"] = final_plan

    await log_agent_event(
        state,
        agent=agent,
        event="completed",
        payload={"plan_id": final_plan.plan_id, "status": final_plan.status},
    )
    return state
