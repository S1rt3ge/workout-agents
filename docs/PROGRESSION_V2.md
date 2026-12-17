# Progression and feedback, version 2.0 (R2, R3, R4)

`PROGRESSION_MODE` selects the policy. `fixed_cycle` reproduces v1.2 exactly: a repeating
0/+1/+2/0 repetition cycle, RPE 7/7/7.5/6, deload at ceil(60%) of the sets, feedback unused.
`adaptive` is version 2.0 and the application default (`core/config.py`). The experiment runner
keeps `fixed_cycle` unless `--progression-mode adaptive` is given; such a run is labelled
protocol `2.0` in its manifest. A settings object without the field (the v1.2 harness and tests)
uses `fixed_cycle`. With `strict_llm` (arm `workflow_no_repair`) the model's own targets are
applied as before in both modes.

All thresholds are constants in `workout_agent/agents/progression_rules.py`.

## Load steps (R3)

A load step is applied to the schedule maker's fitted baseline prescription (light start: step 0).

| step | repetition-based work | timed bout | sets |
|---|---|---|---|
| 0 | baseline (e.g. 6-10) | baseline | baseline |
| 1-4 (`REP_STEP_CAP`) | +1 repetition per step | +5 s per step (`TIMED_STEP_SECONDS`) | baseline |
| 5 (`MAX_STEP`, `EXTRA_SET_FROM_STEP`) | +4 repetitions | +20 s | +1, at most 5 (`MAX_SETS`) |

No kilogram or percentage load is prescribed (no starting loads are known).

Each four-week block: start step S, S+1, S+2, then a deload week at step S with
ceil(60%) of the sets (`DELOAD_SET_FRACTION`). A later block of the same plan starts one step
higher. Steps never exceed `MAX_STEP`.

| week of block | step | reps in reserve | target RPE |
|---|---|---|---|
| 1 | S | 4 | 6 |
| 2 | S+1 | 3.5 | 6.5 |
| 3 | S+2 | 3 | 7 |
| 4 (deload) | S | 5 | 5 |

Every prescription carries "Keep about N repetitions in reserve; stop the exercise on pain."

Bounds applied by code:
- Time budget: a session whose estimate would exceed `minutes_per_session` is held at the highest
  step that fits; the week's target notes name the held sessions.
- Model proposals (progress planner role): the first week of each block and every deload week
  stay at the rule; another week's proposed step (`rep_adjustment`) is accepted only between the
  previous week's step and the rule step; a proposed target RPE is clamped to [5, rule RPE].
  Kilogram and percentage proposals are ignored.

## Carry-over and feedback (R2, R4)

Before the graph runs, the planner service loads the user's last stored plan and all their stored
session feedback (`session_logs`, `event_type: plan_feedback`). If they cannot be loaded, the
generation fails rather than plan without the pain history. A session maps to plan week
`(session_number - 1) // days_per_week + 1`. Session RPE is the reported `rpe`, otherwise
`perceived_difficulty` 1/2/3/4/5 maps to RPE 4/5.5/7/8.5/10.

Start step S of the new plan, first matching rule wins:

| rule | condition (feedback on the last plan) | S |
|---|---|---|
| `new_user` | no stored plan | 0 |
| `no_feedback` | no feedback on the last plan | the last plan's start step |
| `reduce` | any session RPE >= 8.5 (`HIGH_RPE`), or pain reported without an exercise | step of the first such week - 1 (min 0) |
| `repeat_week` | any session logged as not completed | step of the first such week |
| `progress` | every session completed, RPE <= 7 (`EASY_RPE`), no pain, no skipped exercise | highest trained non-deload step + 1 |
| `hold` | otherwise (moderate effort, skipped exercises, exercise pain) | highest trained non-deload step |

Per exercise, counted over the user's whole feedback history (sessions, not mentions):
- reported painful in 1 session: kept at step 0 with one set fewer (min 1) in every week, with a
  note;
- reported painful in 2 sessions (`PAIN_REMOVE_REPORTS`): excluded from selection (the selector
  picks other exercises) and flagged in the safety assessment (moderate: "consult a physician or
  physiotherapist if the pain persists").

Feedback API (`POST /v1/plans/{plan_id}/feedback`) has new optional fields: `rpe` (1-10), `pain`,
`painful_exercise_ids`, `skipped_exercise_ids` (at most 20 each). Older payloads stay valid.

Plans built in adaptive mode record `progression_mode`, `progression_rule`,
`progression_start_step`, `progression_week_steps` and `feedback_removed_exercise_count` in
`metadata`; a fixed-cycle plan has none of them, and its applied `rep_adjustment` per week is read
as its step when the next plan is adaptive.

## Limits

- Prototype coaching rules after one practising trainer's plans, not clinically validated.
- A skipped session is only one logged as not completed; unlogged sessions are not inferred.
- The schedule maker fits the baseline with room for two steps, so at short session budgets
  steps above 2 are often held by time: the load stops rising at the budget.

Evaluation: `python -m experiments.progression_check` (deterministic, model off); its output is
in `experiments/progression_check_result.md`.
