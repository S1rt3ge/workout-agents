"""Agent 6: safety gate for candidate workout plan."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from workout_agent.agents.common import (
    call_structured_llm,
    drop_unknown_keys,
    log_agent_event,
    normalize_free_text,
    strict_llm,
)
from workout_agent.agents.planning_rules import estimate_day_minutes
from workout_agent.agents.prompts import RISK_ASSESSMENT_PROMPT
from workout_agent.core.state import AgentState, append_error
from workout_agent.models.domain import MedicalConstraint, SafetyAssessment, SafetyIssue

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def planning_consistency_issues(state: AgentState) -> list[SafetyIssue]:
    """Check time budgets and declared recovery against the actual output calendar.

    Calendar gaps are nominal start-to-start hours, assuming the same local start
    time each day. These checks do not determine clinical recovery requirements.
    """

    profile = state["user_profile"]
    if profile is None:
        return []
    issues: list[SafetyIssue] = []

    def add(reason: str) -> None:
        issues.append(
            SafetyIssue(
                exercise_name="Schedule review",
                reason=reason,
                severity="high",
                recommendation=(
                    "Review the schedule and availability before use; these checks verify "
                    "planning consistency, not medical safety."
                ),
            )
        )

    weeks = state["weekly_schedule"]
    expected_weeks = list(range(1, state["requested_weeks"] + 1))
    if [week.week_number for week in weeks] != expected_weeks:
        add("The schedule does not contain exactly the requested numbered weeks.")
    dated_days = []
    for week in weeks:
        names = [day.day_name for day in week.days]
        if len(names) != profile.availability.days_per_week or len(set(names)) != len(names):
            add(f"Week {week.week_number} does not match the requested distinct training days.")
        for day in week.days:
            label = f"Week {week.week_number} {day.day_name}"
            if day.day_name not in WEEKDAYS:
                add(f"{label}: the weekday is not recognized; recovery cannot be checked.")
            else:
                dated_days.append(((week.week_number - 1) * 7 + WEEKDAYS.index(day.day_name), day))
            if not day.exercises:
                add(f"{label}: the training session has no exercises.")
                continue
            try:
                estimate = estimate_day_minutes(day)
            except ValueError as exc:
                add(f"{label}: duration cannot be estimated. {exc}")
                continue
            if estimate > profile.availability.minutes_per_session:
                add(
                    f"{label}: estimated duration {estimate:g} min exceeds the "
                    f"{profile.availability.minutes_per_session} min session budget."
                )
            if (
                day.estimated_duration_minutes is not None
                and abs(day.estimated_duration_minutes - estimate) > 0.011
            ):
                add(f"{label}: reported duration does not match the actual prescriptions.")

    dated_days.sort(key=lambda item: item[0])
    for (previous_index, previous), (next_index, following) in zip(
        dated_days, dated_days[1:], strict=False
    ):
        nominal_hours = (next_index - previous_index) * 24
        if nominal_hours < previous.recovery_hours_after_day:
            add(
                f"Week {previous_index // 7 + 1} {previous.day_name} to "
                f"week {next_index // 7 + 1} {following.day_name}: the calendar provides "
                f"{nominal_hours} h between session starts but the preceding session declares "
                f"{previous.recovery_hours_after_day} h recovery. Same daily start time assumed; "
                "actual start times and individual recovery are not known."
            )

    targets = state["progression_targets"]
    if targets:
        if [target.week_number for target in targets] != expected_weeks:
            add("Progression targets do not cover the requested numbered weeks exactly once.")
        baseline_sets = (
            sum(item.sets for day in weeks[0].days for item in day.exercises) if weeks else 0
        )
        targets_by_week = {target.week_number: target for target in targets}
        for week in weeks:
            target = targets_by_week.get(week.week_number)
            if target is None or not baseline_sets:
                continue
            total_sets = sum(item.sets for day in week.days for item in day.exercises)
            if abs(target.volume_multiplier - total_sets / baseline_sets) > 0.0001:
                add(
                    f"Week {week.week_number}: progression set-count ratio "
                    "differs from the schedule."
                )
            if target.target_rpe is not None and any(
                item.target_rpe != target.target_rpe for day in week.days for item in day.exercises
            ):
                add(
                    f"Week {week.week_number}: progression RPE differs from exercise prescriptions."
                )
    return issues


def constraint_review_issues(state: AgentState) -> list[SafetyIssue]:
    """Make unresolved input and doctor-first records visible even when no LLM or KB rule
    reports an issue."""

    # Knowledge base 2.0 records marked doctor_first; 1.2 records never set it.
    issues = [
        SafetyIssue(
            exercise_name="Plan-level review",
            reason=(
                f"{constraint.canonical_name}: get medical clearance first. The knowledge base "
                "requires a doctor's or physiotherapist's clearance before training with "
                "this condition."
            ),
            severity="high",
            recommendation="Get medical clearance first, then start this plan.",
            condition_id=constraint.condition_id,
            condition_name=constraint.canonical_name,
            evidence_level=constraint.evidence_level,
        )
        for constraint in state["resolved_constraints"]
        if constraint.doctor_first
    ]
    context = state["plan_context"]
    unresolved = context.get("unresolved_constraints", [])
    needs_review = (
        unresolved
        or context.get("constraint_resolution_warning")
        or "manual_caution_required_for_unresolved_constraints" in context.get("risk_flags", [])
    )
    if not needs_review:
        return issues
    reason = "Reported constraints require manual review."
    if unresolved:
        reason += f" Unresolved input: {', '.join(unresolved)}."
    return [
        SafetyIssue(
            exercise_name="Plan-level review",
            reason=reason,
            severity="high",
            recommendation="Review the unresolved constraints before using this plan.",
        ),
        *issues,
    ]


class RiskAssessmentOutput(BaseModel):
    """Structured risk assessment output."""

    model_config = ConfigDict(extra="ignore")

    has_critical_issues: bool = False
    issues: list[SafetyIssue] = Field(default_factory=list)
    validated_exercises: list[str] = Field(default_factory=list)
    overall_safety_score: float = 0.85

    @field_validator("issues", mode="before")
    @classmethod
    def _known_issue_keys(cls, value: object) -> object:
        return drop_unknown_keys(value, SafetyIssue)


def _safe_fallback_assessment(state: AgentState) -> RiskAssessmentOutput:
    # A skipped or failed review validated nothing; do not claim it did.
    return RiskAssessmentOutput(
        has_critical_issues=False,
        issues=[],
        validated_exercises=[],
        overall_safety_score=0.85,
    )


def _matches_keyword(text: str, keyword: str) -> bool:
    normalized_text = normalize_free_text(text)
    normalized_keyword = normalize_free_text(keyword)
    return bool(normalized_keyword) and normalized_keyword in normalized_text


def _exercise_matches_body_part(exercise_name: str, condition: MedicalConstraint) -> bool:
    normalized_name = normalize_free_text(exercise_name)
    for body_part in condition.affected_body_parts:
        normalized_part = normalize_free_text(body_part)
        if normalized_part and normalized_part in normalized_name:
            return True
    return False


def _issue_from_condition(
    *,
    prescription_name: str,
    condition: MedicalConstraint,
    reason: str,
    severity: str = "critical",
) -> SafetyIssue:
    recommendation = None
    if condition.safe_alternatives:
        recommendation = f"Prefer: {', '.join(condition.safe_alternatives[:3])}."

    return SafetyIssue(
        exercise_name=prescription_name,
        reason=reason,
        severity=severity,
        recommendation=recommendation,
        condition_id=condition.condition_id,
        condition_name=condition.canonical_name,
        evidence_level=condition.evidence_level,
    )


def _rule_based_safety_scan(state: AgentState) -> list[SafetyIssue]:
    resolved_constraints = state["resolved_constraints"]
    if not resolved_constraints:
        return []

    issues: list[SafetyIssue] = []

    for week in state["weekly_schedule"]:
        for day in week.days:
            for prescription in day.exercises:
                normalized_name = normalize_free_text(prescription.exercise_name)
                for condition in resolved_constraints:
                    keyword_matches = [
                        keyword
                        for keyword in condition.contraindicated_exercise_keywords
                        if _matches_keyword(normalized_name, keyword)
                    ]
                    if keyword_matches:
                        issues.append(
                            _issue_from_condition(
                                prescription_name=prescription.exercise_name,
                                condition=condition,
                                reason=(
                                    "Knowledge base restriction matched contraindicated exercise "
                                    f"keyword(s): {', '.join(keyword_matches)}."
                                ),
                            )
                        )
                        continue

                    movement_matches = [
                        restriction
                        for restriction in condition.movement_restrictions
                        if _matches_keyword(normalized_name, restriction)
                    ]
                    if movement_matches:
                        issues.append(
                            _issue_from_condition(
                                prescription_name=prescription.exercise_name,
                                condition=condition,
                                reason=(
                                    "Knowledge base restriction matched movement restriction(s): "
                                    f"{', '.join(movement_matches)}."
                                ),
                                severity="high",
                            )
                        )
                        continue

                    if _exercise_matches_body_part(prescription.exercise_name, condition):
                        issues.append(
                            _issue_from_condition(
                                prescription_name=prescription.exercise_name,
                                condition=condition,
                                reason=(
                                    "Knowledge base flagged likely loading of affected "
                                    "body part(s): "
                                    f"{', '.join(condition.affected_body_parts)}."
                                ),
                                severity="high",
                            )
                        )
    return issues


async def run(state: AgentState) -> AgentState:
    """Validate schedule safety and trigger re-selection loop when needed."""

    agent = "risk_assessment"
    await log_agent_event(state, agent=agent, event="started")
    state["should_reselect_exercises"] = False

    if not state["weekly_schedule"]:
        append_error(state, agent=agent, message="Weekly schedule is missing for risk assessment")
        return state

    llm_output = await call_structured_llm(
        state,
        agent=agent,
        system_prompt=RISK_ASSESSMENT_PROMPT,
        payload={
            "user_profile": state["user_profile"].model_dump(mode="python")
            if state["user_profile"]
            else {},
            "constraints": state["constraints"].model_dump(mode="python")
            if state["constraints"]
            else {},
            "resolved_constraints": [
                constraint.model_dump(mode="python") for constraint in state["resolved_constraints"]
            ],
            "weekly_schedule": [
                week.model_dump(mode="python") for week in state["weekly_schedule"]
            ],
            "existing_risk_flags": state["plan_context"].get("risk_flags", []),
        },
        output_model=RiskAssessmentOutput,
        record_error_on_failure=False,
    )

    review_failed = llm_output is None and not state["runtime"]["settings"].disable_llm_calls
    if llm_output is None:
        llm_output = _safe_fallback_assessment(state)

    # Strict mode keeps only the model's assessment: no rule scan and no retry loop.
    strict = strict_llm(state)
    deterministic_issues = (
        []
        if strict
        else [
            *_rule_based_safety_scan(state),
            *constraint_review_issues(state),
            *planning_consistency_issues(state),
        ]
    )
    llm_issues = llm_output.issues if llm_output else []
    if review_failed:
        # Every model call failed or returned an unusable review: never export "approved".
        llm_issues = [
            *llm_issues,
            SafetyIssue(
                exercise_name="Plan-level review",
                reason="Automated risk review did not complete.",
                severity="high",
                recommendation="Review this plan before use.",
            ),
        ]

    merged_issues: list[SafetyIssue] = []
    seen_keys: set[tuple[str, str, str]] = set()
    for issue in [*llm_issues, *deterministic_issues]:
        key = (
            issue.exercise_name.lower(),
            issue.reason.lower(),
            (issue.condition_id or "").lower(),
        )
        if key in seen_keys:
            continue
        seen_keys.add(key)
        merged_issues.append(issue)

    has_critical = llm_output.has_critical_issues or any(
        issue.severity == "critical" for issue in merged_issues
    )
    assessment = SafetyAssessment(has_critical_issues=has_critical, issues=merged_issues)
    state["safety_assessment"] = assessment

    exceeded_retry_budget = strict or state["risk_retry_count"] >= state["max_risk_retries"]
    if has_critical and not exceeded_retry_budget:
        critical_names = {
            issue.exercise_name.strip().casefold()
            for issue in merged_issues
            if issue.severity == "critical"
        }
        blocked_ids = {
            prescription.exercise_id
            for week in state["weekly_schedule"]
            for day in week.days
            for prescription in day.exercises
            if prescription.exercise_name.strip().casefold() in critical_names
        }
        state["blocked_exercise_ids"] = sorted(
            set(state["blocked_exercise_ids"]).union(blocked_ids)
        )
        state["should_reselect_exercises"] = True
        state["risk_exhausted"] = False
        state["risk_retry_count"] += 1
        await log_agent_event(
            state,
            agent=agent,
            event="critical_issues_detected",
            payload={
                "issues": len(merged_issues),
                "retry_count": state["risk_retry_count"],
                "blocked_exercise_ids": state["blocked_exercise_ids"],
            },
        )
    else:
        state["should_reselect_exercises"] = False
        if has_critical and exceeded_retry_budget:
            state["risk_exhausted"] = True
        else:
            state["risk_exhausted"] = False
        await log_agent_event(
            state,
            agent=agent,
            event="completed",
            payload={
                "issues": len(merged_issues),
                "critical": has_critical,
                "risk_exhausted": state["risk_exhausted"],
            },
        )

    return state
