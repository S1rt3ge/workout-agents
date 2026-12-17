"""Agent 5: apply a bounded, auditable four-week prescription cycle."""

from __future__ import annotations

import math

from pydantic import BaseModel, Field

from workout_agent.agents.common import (
    ModelAnswerError,
    call_structured_llm,
    log_agent_event,
    strict_llm,
)
from workout_agent.agents.planning_rules import adjust_reps, annotate_duration
from workout_agent.agents.prompts import PROGRESS_PLANNER_PROMPT
from workout_agent.core.state import AgentState, append_error
from workout_agent.models.domain import ProgressionTarget


class ProgressPlannerOutput(BaseModel):
    """LLM suggestions retained as reviewable context; numeric rules remain bounded."""

    targets: list[ProgressionTarget] = Field(default_factory=list)


def cycle_phase(week: int) -> int:
    return (week - 1) % 4 + 1


async def run(state: AgentState) -> AgentState:
    """Apply each weekly target to prescriptions and summarize the actual set ratio.

    The four-week cycle repeats without automatically escalating load. It is a
    prototype planning policy, not a claim of optimal or medically safe progression.
    No starting load or performance feedback is available to calculate kilograms.
    """

    agent = "progress_planner"
    state["progression_targets"] = []
    state["plan_context"].pop("llm_progression_suggestions", None)
    await log_agent_event(state, agent=agent, event="started")
    profile = state["user_profile"]
    if profile is None:
        append_error(state, agent=agent, message="User profile is missing")
        return state
    schedule = state["weekly_schedule"]
    if not schedule or any(not week.days for week in schedule):
        append_error(state, agent=agent, message="Weekly schedule is missing for progression")
        return state
    expected = list(range(1, state["requested_weeks"] + 1))
    if [week.week_number for week in schedule] != expected:
        append_error(
            state, agent=agent, message="Schedule weeks do not match the requested horizon"
        )
        return state

    output = await call_structured_llm(
        state,
        agent=agent,
        system_prompt=PROGRESS_PLANNER_PROMPT,
        payload={
            "weeks": state["requested_weeks"],
            "experience_level": profile.experience_level,
            "minutes_per_session": profile.availability.minutes_per_session,
            "numeric_policy": {
                "repeat_every_weeks": 4,
                "rep_increments": [0, 1, 2, 0],
                "target_rpe": [7.0, 7.0, 7.5, 6.0],
                "deload_sets": "ceil(0.6 * baseline sets), at least 1",
                "external_load_increment": None,
            },
            "baseline_schedule": schedule[0].model_dump(mode="python"),
        },
        output_model=ProgressPlannerOutput,
        record_error_on_failure=False,
    )
    if output:
        # Unverified model recommendations cannot override applied numeric constraints.
        state["plan_context"]["llm_progression_suggestions"] = output.model_dump(mode="python")

    baseline = schedule[0].model_copy(deep=True)
    baseline_sets = sum(item.sets for day in baseline.days for item in day.exercises)
    if not baseline_sets or any(not day.exercises for day in baseline.days):
        append_error(state, agent=agent, message="Baseline contains an empty training session")
        return state

    # Strict mode applies the model's own weekly targets instead of the fixed cycle.
    model_targets = {}
    if strict_llm(state):
        suggested = output.targets if output else []
        if sorted(target.week_number for target in suggested) != expected:
            raise ModelAnswerError(f"{agent}: targets must cover weeks {expected} once each")
        model_targets = {target.week_number: target for target in suggested}

    targets = []
    progressed_weeks = []
    for week_number in expected:
        phase = cycle_phase(week_number)
        rep_increment = (0, 1, 2, 0)[phase - 1]
        rpe = (7.0, 7.0, 7.5, 6.0)[phase - 1]
        model_target = model_targets.get(week_number)
        if model_target:
            rep_increment = model_target.rep_adjustment or 0
            rpe = model_target.target_rpe
        week = baseline.model_copy(deep=True, update={"week_number": week_number})
        for day in week.days:
            for prescription in day.exercises:
                prescription.reps = adjust_reps(prescription.reps, rep_increment)
                prescription.target_rpe = rpe
                if model_target:
                    prescription.sets = round(prescription.sets * model_target.volume_multiplier)
                elif phase == 4:
                    prescription.sets = max(1, math.ceil(prescription.sets * 0.6))
            annotated = annotate_duration(day)
            day.estimated_duration_minutes = annotated.estimated_duration_minutes
            # Preserve the baseline fitting explanation together with the same assumptions.
            if not day.duration_estimate_note:
                day.duration_estimate_note = annotated.duration_estimate_note
            if day.estimated_duration_minutes > profile.availability.minutes_per_session:
                append_error(
                    state,
                    agent=agent,
                    message=f"Week {week_number} {day.day_name} exceeds the estimated time budget",
                )
        if model_target:
            targets.append(model_target)
            progressed_weeks.append(week)
            continue
        total_sets = sum(item.sets for day in week.days for item in day.exercises)
        cycle = (week_number - 1) // 4 + 1
        note = (
            f"Week {week_number}, cycle {cycle}, phase {phase}: "
            f"{total_sets} scheduled sets; {rep_increment:+d} repetitions versus baseline "
            f"for repetition-based exercises; timed bouts unchanged; target RPE {rpe:g}. "
            "No kilogram or percentage load increase is prescribed because starting loads "
            "and completed-session performance are unknown."
        )
        if phase == 4:
            note += " Deload uses ceil(60% of each baseline set count), with a minimum of one set."
        if cycle > 1:
            note += " This cycle repeats the initial baseline; it does not adapt from feedback."
        targets.append(
            ProgressionTarget(
                week_number=week_number,
                volume_multiplier=total_sets / baseline_sets,
                intensity_delta_pct=0.0,
                load_adjustment_kg=None,
                rep_adjustment=rep_increment,
                target_rpe=rpe,
                deload=phase == 4,
                notes=note,
            )
        )
        progressed_weeks.append(week)

    state["weekly_schedule"] = progressed_weeks
    state["progression_targets"] = targets
    state["plan_context"]["progression_policy"] = (
        "model_targets" if model_targets else "four_week_cycle_v1"
    )
    await log_agent_event(
        state, agent=agent, event="completed", payload={"target_count": len(targets)}
    )
    return state
