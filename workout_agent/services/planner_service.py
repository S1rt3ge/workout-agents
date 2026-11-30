"""Service layer that executes LangGraph for plan generation."""

from __future__ import annotations

from typing import Any

from workout_agent.agents.common import log_agent_event
from workout_agent.agents.progression_rules import ADAPTIVE, decide_next_start, progression_mode
from workout_agent.core.state import RuntimeDependencies, build_initial_state
from workout_agent.models.api import GeneratePlanRequest, GeneratePlanResponse
from workout_agent.models.domain import AgentError


class WorkoutPlannerService:
    """Application service facade around the LangGraph execution."""

    def __init__(self, *, graph: Any, runtime_dependencies: RuntimeDependencies) -> None:
        self._graph = graph
        self._runtime_dependencies = runtime_dependencies

    async def generate_plan(self, request: GeneratePlanRequest) -> GeneratePlanResponse:
        """Run the full agent pipeline and return API response model."""

        state = build_initial_state(request, runtime=self._runtime_dependencies)
        if progression_mode(self._runtime_dependencies["settings"]) == ADAPTIVE:
            try:
                await self._load_training_history(state)
            except Exception as exc:
                # Without the history a painful exercise could return, so do not plan blind.
                history_error = AgentError(
                    agent="progress_planner",
                    message="Training history could not be loaded",
                    details=str(exc),
                )
                return GeneratePlanResponse(
                    request_id=state["request_id"], status="failed", errors=[history_error]
                )

        try:
            final_state = await self._graph.ainvoke(state)
        except Exception as exc:  # pragma: no cover - catastrophic graph failures
            await log_agent_event(
                state,
                agent="graph",
                event="failed",
                payload={"message": "Plan generation failed"},
            )
            graph_error = AgentError(
                agent="graph", message="Graph execution failed", details=str(exc)
            )
            return GeneratePlanResponse(
                request_id=state["request_id"],
                status="failed",
                plan=None,
                errors=[*state["errors"], graph_error],
            )

        final_plan = final_state.get("final_plan")
        final_errors = final_state.get("errors", [])

        if final_plan is None:
            status = "failed"
        elif final_errors:
            status = "completed_with_issues"
        else:
            status = "completed"

        return GeneratePlanResponse(
            request_id=final_state["request_id"],
            status=status,
            plan=final_plan,
            errors=final_errors,
        )

    async def _load_training_history(self, state: dict[str, Any]) -> None:
        """v2.0: start from the user's last stored plan and apply their session feedback."""

        user_id = state["user_profile"].user_id
        last_plan, feedback = None, []
        if user_id:
            last_plan = await self._runtime_dependencies[
                "workout_plan_repository"
            ].latest_plan_for_user(user_id)
            feedback = await self._runtime_dependencies["session_log_repository"].list_feedback(
                user_id
            )
        decision = decide_next_start(last_plan, feedback)
        state["plan_context"]["training_history"] = decision.as_dict()
        # Exercises reported painful in PAIN_REMOVE_REPORTS sessions are excluded from selection.
        state["blocked_exercise_ids"] = sorted({*state["blocked_exercise_ids"], *decision.removed})
