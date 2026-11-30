"""Deterministic 4-week progression check with scripted feedback (no model, no database).

Usage: python -m experiments.progression_check [--output table.md]

Each scenario generates plan 1 for a synthetic profile in model-off mode, stores scripted
session feedback for it, then generates plan 2 for the same user. Plans, feedback and logs live
in memory. The script prints markdown tables for the thesis.
"""

from __future__ import annotations

import argparse
import asyncio
from types import SimpleNamespace

from experiments.data import PROFILES, request_for, runtime
from workout_agent.agents.planning_rules import _parse_reps
from workout_agent.services.planner_service import WorkoutPlannerService
from workout_agent.services.workout_graph import build_workout_graph

CHECK_PROFILES = ["N02", "N03", "N04", "S04"]


def week_load(week):
    """Total repetitions (upper bound x sets) and timed seconds of one week."""

    reps = seconds = 0
    for day in week.days:
        for item in day.exercises:
            _, upper, timed = _parse_reps(item.reps)
            if timed:
                seconds += item.sets * upper
            else:
                reps += item.sets * upper
    return reps, seconds


def first_exercise(plan):
    return plan.weekly_schedule[0].days[0].exercises[0].exercise_id


def scripted_feedback(scenario, plan):
    """Feedback for every planned session of the plan, as the scenario prescribes."""

    days = len(plan.weekly_schedule[0].days)
    painful = first_exercise(plan)
    entries = []
    for session in range(1, days * plan.weeks + 1):
        entry = {
            "plan_id": plan.plan_id,
            "user_id": plan.user_id,
            "session_number": session,
            "completed": True,
            "perceived_difficulty": 2,
            "notes": None,
        }
        if scenario == "moderate":
            entry["rpe"] = 7.5
        if scenario == "high_rpe" and session == days + 1:
            entry["perceived_difficulty"] = 5
        if scenario == "skipped" and session == 2 * days + 2:
            entry["completed"] = False
        if scenario == "pain_once" and session == 1:
            entry["painful_exercise_ids"] = [painful]
        if scenario == "pain_twice" and session in {1, days + 1}:
            entry["painful_exercise_ids"] = [painful]
        entries.append(entry)
    return [] if scenario == "no_feedback" else entries


async def generate(dependencies, profile, request_id):
    service = WorkoutPlannerService(graph=build_workout_graph(), runtime_dependencies=dependencies)
    response = await service.generate_plan(request_for(profile, request_id, 4))
    if response.plan is None:
        raise RuntimeError(f"{request_id}: {[(e.message, e.details) for e in response.errors]}")
    return response.plan


async def scenario_run(profile, scenario, mode="adaptive"):
    dependencies = runtime(
        SimpleNamespace(stage=None), model="none", deterministic=True, progression_mode=mode
    )
    first = await generate(dependencies, profile, f"{profile['case_id']}-{scenario}-1")
    for entry in scripted_feedback(scenario, first):
        await dependencies["session_log_repository"].save_feedback(**entry)
    second = await generate(dependencies, profile, f"{profile['case_id']}-{scenario}-2")
    return first, second


def steps(plan):
    return plan.metadata.get("progression_week_steps") or ",".join(
        str(target.rep_adjustment) for target in plan.progression_targets
    )


def all_ids(plan):
    return {
        item.exercise_id for week in plan.weekly_schedule for d in week.days for item in d.exercises
    }


async def build_tables():
    profiles = [p for p in PROFILES if p["case_id"] in CHECK_PROFILES]
    table_a = [
        "| profile | budget min | week | step | sets | reps (sets x upper) | timed s | target RPE "
        "| deload | max session min |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for profile in profiles:
        plan, _ = await scenario_run(profile, "no_feedback")
        budget = profile["request"]["user_profile"]["availability"]["minutes_per_session"]
        for week, target in zip(plan.weekly_schedule, plan.progression_targets, strict=True):
            reps, seconds = week_load(week)
            sets = sum(item.sets for d in week.days for item in d.exercises)
            longest = max(d.estimated_duration_minutes for d in week.days)
            step = steps(plan).split(",")[week.week_number - 1]
            table_a.append(
                f"| {profile['case_id']} | {budget} | {week.week_number} | {step} | {sets} "
                f"| {reps} | {seconds} | {target.target_rpe:g} "
                f"| {'yes' if target.deload else 'no'} "
                f"| {longest:.1f} |"
            )

    scenarios = [
        ("easy", "fixed_cycle"),
        ("no_feedback", "adaptive"),
        ("easy", "adaptive"),
        ("moderate", "adaptive"),
        ("high_rpe", "adaptive"),
        ("skipped", "adaptive"),
        ("pain_once", "adaptive"),
        ("pain_twice", "adaptive"),
    ]
    table_b = [
        "| profile | mode | feedback | rule | plan 1 steps | plan 2 steps | plan 2 week-1 reps vs "
        "plan 1 week-1 | plan 2 sessions held by time | painful exercise in plan 2 "
        "| plan 2 status / flags |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for profile in profiles:
        for scenario, mode in scenarios:
            first, second = await scenario_run(profile, scenario, mode)
            painful = first_exercise(first)
            reps_1, _ = week_load(first.weekly_schedule[0])
            reps_2, _ = week_load(second.weekly_schedule[0])
            if not scenario.startswith("pain"):
                present = "-"
            elif painful not in all_ids(second):
                present = f"{painful}: removed"
            else:
                item = next(
                    item
                    for d in second.weekly_schedule[0].days
                    for item in d.exercises
                    if item.exercise_id == painful
                )
                present = f"{painful}: {item.sets}x{item.reps} in week 1"
            held = sum(target.notes.count("held at step") for target in second.progression_targets)
            flags = sum(
                "removed from this plan" in issue.reason
                for issue in second.safety_assessment.issues
            )
            table_b.append(
                f"| {profile['case_id']} | {mode} | {scenario} "
                f"| {second.metadata.get('progression_rule', '-')} | {steps(first)} "
                f"| {steps(second)} | {reps_1} -> {reps_2} | {held} | {present} "
                f"| {second.status}, {flags} pain flag(s) |"
            )
    return table_a, table_b


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", help="Also write the markdown to this file")
    args = parser.parse_args()
    table_a, table_b = asyncio.run(build_tables())
    text = "\n".join(
        [
            "Table A. Plan 1 (new user, model off, PROGRESSION_MODE=adaptive): weekly load.",
            "",
            *table_a,
            "",
            "Table B. Plan 2 after scripted feedback on plan 1 (same user). Steps are the weekly",
            "steps the rules allow; a session whose estimate would exceed the time budget is held",
            "at the highest step that fits (counted in 'held by time').",
            "",
            *table_b,
            "",
        ]
    )
    print(text)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            handle.write(text)


if __name__ == "__main__":
    main()
