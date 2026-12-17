"""Agent 7: produce human-readable justifications."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from workout_agent.agents.common import (
    ModelAnswerError,
    call_structured_llm,
    drop_unknown_keys,
    log_agent_event,
    strict_llm,
    unique_preserve_order,
)
from workout_agent.agents.prompts import EXPLAINABILITY_PROMPT
from workout_agent.core.state import AgentState, append_error
from workout_agent.models.domain import DecisionExplanation, MedicalConstraint


class ExplainabilityOutput(BaseModel):
    """Structured explainability output."""

    model_config = ConfigDict(extra="ignore")

    explanations: list[DecisionExplanation] = Field(default_factory=list)

    @field_validator("explanations", mode="before")
    @classmethod
    def _known_explanation_keys(cls, value: object) -> object:
        return drop_unknown_keys(value, DecisionExplanation)


def _fallback_explanations(state: AgentState) -> list[DecisionExplanation]:
    profile = state["user_profile"]
    constraints = state["constraints"]
    if profile is None:
        return []

    selected_names = unique_preserve_order(
        [
            exercise.exercise_name
            for week in state["weekly_schedule"]
            for day in week.days
            for exercise in day.exercises
        ]
    )
    primary_goal = state["plan_context"].get("primary_goal") or profile.goals[0]
    assessment = state["safety_assessment"]
    safety_issues = assessment.issues if assessment else []
    first_week = state["weekly_schedule"][:1]
    schedule_details = [
        f"{day.focus}: {', '.join(exercise.exercise_name for exercise in day.exercises[:5])}"
        for week in first_week
        for day in week.days
    ]
    progression_targets = state["progression_targets"]
    constraints_used = []
    if constraints:
        constraints_used = [
            *constraints.injuries,
            *constraints.chronic_conditions,
            *constraints.restrictions,
            *constraints.contraindications,
        ]
    progression_summary = []
    for target in progression_targets:
        progression_summary.append(
            f"Week {target.week_number}: {target.intensity_delta_pct:+.1f}% intensity, "
            f"{target.load_adjustment_kg or 0.0:+.1f} kg, "
            f"{target.rep_adjustment or 0:+d} reps"
            + (", deload target" if target.deload else "")
        )

    result = [
        DecisionExplanation(
            decision_id="goal_alignment",
            title="Goal-oriented exercise selection",
            rationale=(
                f"Your stated primary goal is {primary_goal}. "
                "The planner used your goals and experience level as inputs to exercise selection."
            ),
            supporting_factors=[*profile.goals, f"Experience level: {profile.experience_level}"],
        ),
        DecisionExplanation(
            decision_id="exercise_selection",
            title="Exercises in your schedule",
            rationale=(
                f"Your schedule includes {', '.join(selected_names[:4])}. "
                f"These are the movements assigned for your {primary_goal} plan."
                if selected_names
                else "No exercises have been assigned to your schedule."
            ),
            supporting_factors=selected_names[:5],
        ),
        DecisionExplanation(
            decision_id="schedule_fit",
            title="Weekly schedule",
            rationale=(
                f"You requested {profile.availability.days_per_week} training days per week. "
                f"Your first week contains {len(first_week[0].days) if first_week else 0} "
                "scheduled sessions."
            ),
            supporting_factors=[
                *schedule_details,
                f"Requested session duration: {profile.availability.minutes_per_session} minutes",
            ],
        ),
        DecisionExplanation(
            decision_id="progression_strategy",
            title="Progression approach",
            rationale=(
                f"Your requested plan spans {state['requested_weeks']} weeks and includes "
                f"{len(progression_targets)} weekly progression targets. "
                "Review these targets alongside the scheduled exercise prescriptions."
            ),
            supporting_factors=progression_summary,
        ),
    ]

    result.append(
        DecisionExplanation(
            decision_id="safety_screening",
            title="Automated review record",
            rationale=(
                f"The automated review recorded {len(safety_issues)} issues for your plan."
                if assessment is not None
                else "No automated safety assessment is available for your plan."
            ),
            supporting_factors=constraints_used[:5]
            if constraints_used
            else ["No constraints reported"],
        )
    )

    if safety_issues:
        result.append(
            DecisionExplanation(
                decision_id="risk_review",
                title="Risk review summary",
                rationale=(
                    f"The automated review flagged {len(safety_issues)} concerns about "
                    "the plan or its exercises. Review each issue and its recommendation "
                    "before using the affected parts of the plan."
                ),
                supporting_factors=[issue.exercise_name for issue in safety_issues[:4]],
            )
        )

    return result


def _constraint_explanations(
    resolved_constraints: list[MedicalConstraint],
) -> list[DecisionExplanation]:
    if not resolved_constraints:
        return []

    explanations: list[DecisionExplanation] = []
    for constraint in resolved_constraints[:3]:
        guidance = [f"A knowledge-base profile was retrieved for {constraint.canonical_name}."]
        if constraint.movement_restrictions:
            guidance.append(
                "It lists movement restrictions: "
                f"{', '.join(constraint.movement_restrictions[:3])}."
            )
        if constraint.safe_alternatives:
            guidance.append(
                "Its suggested alternatives include "
                f"{', '.join(constraint.safe_alternatives[:3])}."
            )
        explanations.append(
            DecisionExplanation(
                decision_id=f"constraint_{constraint.condition_id}",
                title=f"Retrieved guidance for {constraint.canonical_name}",
                rationale=" ".join(guidance),
                supporting_factors=unique_preserve_order(
                    [
                        f"Condition ID: {constraint.condition_id}",
                        *(f"Affected area: {part}" for part in constraint.affected_body_parts[:3]),
                        *(
                            [f"Evidence level: {constraint.evidence_level}"]
                            if constraint.evidence_level
                            else []
                        ),
                    ]
                ),
            )
        )

    return explanations


def _merge_explanations(
    primary: list[DecisionExplanation],
    secondary: list[DecisionExplanation],
) -> list[DecisionExplanation]:
    merged: list[DecisionExplanation] = []
    seen_ids: set[str] = set()
    for item in [*primary, *secondary]:
        if item.decision_id in seen_ids:
            continue
        seen_ids.add(item.decision_id)
        merged.append(item)
    return merged


async def run(state: AgentState) -> AgentState:
    """Generate final rationale entries for major plan decisions."""

    agent = "explainability"
    await log_agent_event(state, agent=agent, event="started")

    profile = state["user_profile"]
    if profile is None:
        append_error(state, agent=agent, message="User profile is missing")
        return state

    output = await call_structured_llm(
        state,
        agent=agent,
        system_prompt=EXPLAINABILITY_PROMPT,
        payload={
            "requested_weeks": state["requested_weeks"],
            "user_profile": profile.model_dump(mode="python"),
            "constraints": state["constraints"].model_dump(mode="python")
            if state["constraints"]
            else {},
            "candidate_exercises": [
                exercise.model_dump(mode="python") for exercise in state["candidate_exercises"]
            ],
            "weekly_schedule": [
                week.model_dump(mode="python") for week in state["weekly_schedule"]
            ],
            "scheduled_exercise_names": unique_preserve_order(
                [
                    exercise.exercise_name
                    for week in state["weekly_schedule"]
                    for day in week.days
                    for exercise in day.exercises
                ]
            ),
            "progression_targets": [
                target.model_dump(mode="python") for target in state["progression_targets"]
            ],
            "resolved_constraints": [
                constraint.model_dump(mode="python") for constraint in state["resolved_constraints"]
            ],
            "safety_assessment": (
                state["safety_assessment"].model_dump(mode="python")
                if state["safety_assessment"]
                else {}
            ),
        },
        output_model=ExplainabilityOutput,
        temperature=0.3,
        record_error_on_failure=False,
    )
    if strict_llm(state):
        if not (output and output.explanations):
            raise ModelAnswerError(f"{agent}: the model answer has no explanations")
        explanations = output.explanations
    else:
        explanations = (
            output.explanations
            if output and output.explanations
            else _fallback_explanations(state)
        )
        explanations = _merge_explanations(
            explanations,
            _constraint_explanations(state["resolved_constraints"]),
        )
    if not explanations:
        append_error(state, agent=agent, message="No explanations were generated")
        return state

    state["explanations"] = explanations
    await log_agent_event(
        state,
        agent=agent,
        event="completed",
        payload={"explanation_count": len(explanations)},
    )
    return state
