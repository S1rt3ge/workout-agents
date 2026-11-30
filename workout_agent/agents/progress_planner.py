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
from workout_agent.agents.progression_rules import (
    ADAPTIVE,
    MAX_STEP,
    MIN_PROPOSED_RPE,
    REP_STEP_CAP,
    TIMED_STEP_SECONDS,
    apply_step,
    progression_mode,
    week_rule,
)
from workout_agent.agents.prompts import ADAPTIVE_PROGRESS_PLANNER_PROMPT, PROGRESS_PLANNER_PROMPT
from workout_agent.core.state import AgentState, append_error
from workout_agent.models.domain import ProgressionTarget, WeekPlan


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
    state["plan_context"].pop("progression_metadata", None)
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

    adaptive = progression_mode(state["runtime"]["settings"]) == ADAPTIVE and not strict_llm(state)
    if adaptive:
        history = state["plan_context"].get("training_history") or {}
        start_step = int(history.get("start_step", 0))
        rule_weeks = []
        for week_number in expected:
            step, rpe, deload = week_rule(start_step, week_number)
            rule_weeks.append(
                {"week_number": week_number, "max_step": step, "max_rpe": rpe, "deload": deload}
            )
        output = await call_structured_llm(
            state,
            agent=agent,
            system_prompt=ADAPTIVE_PROGRESS_PLANNER_PROMPT,
            payload={
                "weeks": state["requested_weeks"],
                "experience_level": profile.experience_level,
                "minutes_per_session": profile.availability.minutes_per_session,
                "training_history": history,
                "rule_weeks": rule_weeks,
                "baseline_schedule": schedule[0].model_dump(mode="python"),
            },
            output_model=ProgressPlannerOutput,
            record_error_on_failure=False,
        )
        if output:
            state["plan_context"]["llm_progression_suggestions"] = output.model_dump(mode="python")
        return await _run_adaptive(state, schedule[0], start_step, history, output)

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


async def _run_adaptive(
    state: AgentState,
    baseline: WeekPlan,
    start_step: int,
    history: dict,
    output: ProgressPlannerOutput | None,
) -> AgentState:
    """v2.0: bounded load steps from the carried-over start, deload, feedback adjustments."""

    agent = "progress_planner"
    if any(not day.exercises for day in baseline.days):
        append_error(state, agent=agent, message="Baseline contains an empty training session")
        return state
    minutes = state["user_profile"].availability.minutes_per_session
    painful_once = set(history.get("painful_once", []))
    proposals = {target.week_number: target for target in (output.targets if output else [])}
    weeks: list[WeekPlan] = []
    targets: list[ProgressionTarget] = []
    week_steps: list[int] = []
    block_start = start_step
    for week_number in range(1, state["requested_weeks"] + 1):
        rule_step, rule_rpe, deload = week_rule(start_step, week_number)
        first_of_block = (week_number - 1) % 4 == 0
        step, rpe = rule_step, rule_rpe
        proposal = proposals.get(week_number)
        if proposal and not deload and not first_of_block and proposal.rep_adjustment is not None:
            # A proposed step may slow the increase but never exceed the rule or go backwards.
            step = max(week_steps[-1], min(rule_step, proposal.rep_adjustment))
        if proposal and proposal.target_rpe is not None:
            rpe = max(MIN_PROPOSED_RPE, min(rule_rpe, proposal.target_rpe))
        if deload:
            step = block_start
        elif first_of_block:
            block_start = step
        week = baseline.model_copy(deep=True, update={"week_number": week_number})
        held = []
        for day in week.days:
            day_step = step
            while True:
                trial = [item.model_copy() for item in day.exercises]
                for item in trial:
                    reduced = item.exercise_id.strip().lower() in painful_once
                    if reduced:
                        item.sets = max(1, item.sets - 1)
                    apply_step(item, 0 if reduced else day_step, deload=deload)
                    item.target_rpe = rpe
                fitted = annotate_duration(day.model_copy(update={"exercises": trial}))
                if fitted.estimated_duration_minutes <= minutes or day_step == 0:
                    break
                day_step -= 1
            if day_step < step:
                held.append(f"{day.day_name} held at step {day_step} by the time budget")
            day.exercises = fitted.exercises
            day.estimated_duration_minutes = fitted.estimated_duration_minutes
            if not day.duration_estimate_note:
                day.duration_estimate_note = fitted.duration_estimate_note
            if day.estimated_duration_minutes > minutes:
                append_error(
                    state,
                    agent=agent,
                    message=f"Week {week_number} {day.day_name} exceeds the estimated time budget",
                )
            for item in day.exercises:
                advice = (
                    f"Keep about {10 - rpe:g} repetitions in reserve; stop the exercise on pain."
                )
                if item.exercise_id.strip().lower() in painful_once:
                    advice += " Reported painful once: load reduced to the light baseline."
                item.notes = f"{item.notes} {advice}" if item.notes else advice
        weeks.append(week)
        week_steps.append(step)
        total_sets = sum(item.sets for day in week.days for item in day.exercises)
        base_sets = sum(item.sets for day in weeks[0].days for item in day.exercises)
        note = (
            f"Week {week_number}{' (deload)' if deload else ''}: load step {step} of {MAX_STEP} "
            f"(plan start step {start_step}, history rule '{history.get('rule', 'new_user')}'); "
            f"+{min(step, REP_STEP_CAP)} repetitions or "
            f"+{min(step, REP_STEP_CAP) * TIMED_STEP_SECONDS} s per timed bout versus the "
            f"baseline; {total_sets} scheduled sets; target RPE {rpe:g} (about {10 - rpe:g} "
            "repetitions in reserve). Stop an exercise on pain. No kilogram load is prescribed."
        )
        if deload:
            note += " Deload: start step of the block with 60% of the sets (rounded up)."
        if held:
            note += " " + "; ".join(held) + "."
        targets.append(
            ProgressionTarget(
                week_number=week_number,
                volume_multiplier=total_sets / base_sets,
                intensity_delta_pct=0.0,
                load_adjustment_kg=None,
                rep_adjustment=min(step, REP_STEP_CAP),
                target_rpe=rpe,
                deload=deload,
                notes=note,
            )
        )

    state["weekly_schedule"] = weeks
    state["progression_targets"] = targets
    state["plan_context"]["progression_policy"] = "adaptive_v2"
    state["plan_context"]["progression_metadata"] = {
        "progression_mode": ADAPTIVE,
        "progression_rule": history.get("rule", "new_user"),
        "progression_start_step": start_step,
        "progression_week_steps": ",".join(str(step) for step in week_steps),
        "feedback_removed_exercise_count": len(history.get("removed", [])),
    }
    await log_agent_event(
        state, agent=agent, event="completed", payload={"target_count": len(targets)}
    )
    return state
