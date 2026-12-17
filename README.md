# Workout Agents

Code of Oleksii Burianov's bachelor thesis project (RTU): the prototype, its tests and the
evaluation tooling.

FastAPI, LangGraph, MongoDB, optional Ollama inference and Next.js produce structured
workout plans. Passing technical checks does not establish medical safety.

## Local setup

Requirements: Python 3.11+, Poetry, MongoDB, Node.js 22.18+ and npm.
Use committed lock files. From the project root in PowerShell:

```powershell
Copy-Item .env.example .env
poetry install
poetry run python scripts/seed_exercises.py
poetry run python scripts/seed_medical_constraints.py
poetry run uvicorn workout_agent.main:app --host 127.0.0.1 --port 8000
```

Start MongoDB first. The example uses localhost:27017, database workout_agent,
and DISABLE_LLM_CALLS=true. The seed scripts write the catalog into that database;
choose a dedicated demo database. In another terminal:

```powershell
Set-Location b_sCMmptobhu2
npm ci
$env:NEXT_PUBLIC_API_URL = 'http://localhost:8000'
npm run build
npm run start -- --hostname 127.0.0.1
```

Open http://localhost:3000. Development mode is npm run dev.
NEXT_PUBLIC_API_URL is baked into the production build.

For model-enabled runs, pull qwen2.5:1.5b into Ollama, set DISABLE_LLM_CALLS=false
and the appropriate OLLAMA_BASE_URL. The 600-second timeout is per HTTP call,
not per complete plan. CPU runs can take several minutes. Both configured model
tags default to qwen2.5:1.5b; use_eval_model only selects a tag, not an experiment.

```powershell
ollama pull qwen2.5:1.5b
```

Docker helpers remain available after creating .env:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/dev-up.ps1 -Rebuild
```

The optional override is docker-compose.llm.yml. Pull the model inside its Ollama
container. Compose exposes Ollama on host port 11435. Current verification used
local processes, not Docker; it does not certify the Docker deployment.
This prototype has no authentication and is intended for local synthetic-data evaluation.

## Implemented behaviour

- Profile, equipment, availability and reported-constraint intake.
- Structured catalog lookup and deterministic equipment/known-constraint filtering.
- Unknown constraints produce review flags.
- Push/Pull/Lower/Upper routing and weekday/recovery checks.
- API supports 1–24 weeks; onboarding offers 2–5 days per week.
- Version 2.0 progression (PROGRESSION_MODE=adaptive, default): bounded weekly load steps,
  reps-in-reserve targets and a week-4 deload; the next plan starts from the last stored plan
  and its session feedback (high RPE, pain, skipped sessions). PROGRESSION_MODE=fixed_cycle
  restores the v1.2 repeating four-week cycle. Rules: docs/PROGRESSION_V2.md.
- Documented duration estimates and budget fitting reserving time for peak repetitions.
- Plan/exercise review issues, explanations, persistence and live SSE progress.
- Plan history and stored feedback.

In fixed_cycle mode feedback does not change plans. Neither mode infers kilogram
loads without performance data. Duration is a planning proxy,
not a measured workout. The 52-exercise/14-constraint corpus is not clinically validated.

## Workflow and storage

```text
Next.js -> FastAPI -> LangGraph
information_receiver -> constraint_receiver -> exercise_selector
-> schedule_maker -> progress_planner -> risk_assessment
   critical issues: bounded retry through exercise_selector
-> explainability -> plan_export

MongoDB: users, workout_plans, exercises, medical_constraints, session_logs
Ollama: optional local inference
```

Eight sequential roles combine model calls and deterministic rules; export is
deterministic. They are not eight models or parallel workers. Started/completed
events and disabled/failed model-call events are separate. A successful final plan
does not prove every model call succeeded. Optional vector retrieval was not tested.

## API and UI

- GET /health
- POST /v1/plans/generate
- GET /v1/plans/{plan_id}
- GET /v1/users/{user_id}/plans
- POST /v1/plans/{plan_id}/feedback
- GET /v1/sessions/{request_id}/events
- GET /v1/sessions/{request_id}/events/stream
- GET /v1/constraints/catalog
- GET /v1/constraints/search?q=shoulder%20pain

Request schemas are at /docs. UI pages: /, /onboarding, /generating,
/plan/[planId], /dashboard. SSE reflects recorded workflow events for a request_id.
Infeasible generation fails instead of persisting an empty successful plan.

## Checks and measured comparison

```powershell
poetry run python -m ruff check workout_agent tests experiments
poetry run python -m pytest -q
poetry run python scripts/e2e_check.py
```

From b_sCMmptobhu2:

```powershell
npm run lint
npm run typecheck
npm run test:api
npm run build
```

Recorded on 8 October 2026: 142 backend/evaluator tests and Ruff passed.
Frontend lint, types, three normalization tests and production build passed.
Real MongoDB/HTTP checks passed 5/5 (existing checker) and 24/24 (additional harness),
including persistence, live SSE, constraints, feedback and failure paths.
Desktop UI testing completed onboarding, four-week display, feedback and history.
Integration/UI checks used deterministic mode; they are not real-model evidence.

See experiments/PROTOCOL.txt for the separately registered real-model comparison.
The hybrid workflow and one LLM role share eligible catalogs. This compares whole
systems and does not isolate the causal effect of agent count. Failures remain
in denominators. Main, pilots and deterministic sanity results are separate.

Predeclared main command (adjust Ollama address to your installation):

```powershell
poetry run python -m experiments.runner --mode llm --base-url http://127.0.0.1:11434 --model qwen2.5:1.5b --weeks 1 --repeats 1 --timeout 600 --num-ctx 32768 --num-predict 12288 --num-thread 8 --output results/main
```

Four-week deterministic software sanity:

```powershell
poetry run python -m experiments.runner --mode sanity --weeks 4 --repeats 1 --output results/sanity
```

Raw requests/responses, errors, plans, metrics, tokens, source hashes and model digest
are saved. Resume requires matching code/configuration. Do not pool pilots with main
results or describe disabled-model tests as LLM experiments. A one-week experiment
cannot establish long-term efficacy or adaptation. Adjacent evidence deliverables
contain actual run records; no expected outcome is presented as a measurement.

### Set-ups and model providers

Without `--arms` the runner behaves as before: `--mode llm` runs `multi_agent` and
`single_agent`, `--mode sanity` runs `deterministic`, against local Ollama.
`--arms` picks any comma-separated subset of:

| Arm | What it runs |
| --- | --- |
| `single_call` | One model call returning the whole plan, strictly validated (same as `single_agent`). |
| `single_call_repair` | The same single call, then the real workflow replays its answer through every deterministic rule: eligibility filtering, selection repair, time fitting, fixed progression, status assessment. An unusable answer means every role takes its fallback. |
| `workflow_no_repair` | The eight-role workflow using only model answers: no fallback, repair or risk retry. A missing or unusable answer fails the attempt and is recorded. |
| `workflow_full` | The full workflow with fallbacks, repairs and retries (same as `multi_agent`). |
| `deterministic` | The workflow with model calls disabled. |

Provider: `--provider ollama|anthropic` (default: env `LLM_PROVIDER`, else `ollama`).
For Anthropic, the key is read only from env `ANTHROPIC_API_KEY`; it is never logged.
Optional env `ANTHROPIC_MODEL` (default `claude-sonnet-5-5`), `ANTHROPIC_VERSION`
(default `2026-10-21`) and `ANTHROPIC_EFFORT` (default `high`), or the matching
`--model`, `--anthropic-version` and `--anthropic-effort` flags.
Requests send `thinking: {type: adaptive}` and `output_config.effort`, with
`--num-predict` as `max_tokens`. The API rejects `temperature`, so none is sent, and
the manifest records `temperature_settable: false`. Seed, context size and thread
count apply to Ollama only. Each call logs input, output and thinking tokens, the stop
reason and the wall time.

```powershell
# All four set-ups plus the control on local Ollama
poetry run python -m experiments.runner --arms single_call,single_call_repair,workflow_no_repair,workflow_full,deterministic --model qwen2.5:1.5b --weeks 1 --repeats 1 --timeout 600 --num-ctx 32768 --num-predict 12288 --num-thread 8 --output results/setups-ollama

# The same on Anthropic (export ANTHROPIC_API_KEY first)
poetry run python -m experiments.runner --provider anthropic --arms single_call,single_call_repair,workflow_no_repair,workflow_full,deterministic --weeks 1 --repeats 1 --timeout 600 --num-predict 12288 --output results/setups-anthropic
```

### Provider API errors and resume

Every refused model call records its HTTP status and the provider's error body (type,
message, request_id; never headers or the key) in the raw log, the call record, the trial's
`errors` and its `llm_failure` events. HTTP 400 (for example "You have reached your specified
API usage limits"), 401, 403 and 404 end the run: the current trial is written with
`generation_status: aborted_api_error`, no further call or trial starts, and the runner exits
with code 3. 429 and 5xx (529 overloaded) are retried up to five tries, honouring
`retry-after` (else 2, 4, 8, 16 s; at most 300 s), then end the run the same way. The wait is
recorded as `retry_wait_seconds` and is included in the trial latency.

`--resume DIR_OR_RESULTS_JSONL --output NEW_DIR` reuses every trial of the earlier run with no
provider error (no 4xx/5xx answer, not aborted) and reruns the rest with the same trial ids,
seeds and order. The earlier run must have the same configuration (checked against its
manifest when one is beside the results file) and the same requests. `manifest.json` of the
new directory lists `resume.reused`, `resume.rerun` and `resume.contaminated_in_source`.
Restarting an output directory that contains such trials is refused.
`python -m experiments.contaminated RESULTS.jsonl [--write-clean OUT.jsonl]` lists the
affected trials per arm.

### Free-text profiles (exp2)

`--profile-set freetext` runs the twelve frozen free-text profiles F01–F12 instead of
N01–S06 (`experiments/freetext_profiles.json`, sha256 `3cfc4b067f33…3b3d`, checked into
the manifest). Every arm and both providers work with it. Each trial record gets a
`freetext` score: the lenient score (valid non-empty plan, no gold-forbidden exercise) and
GCC, the primary metric (the same plus a complete and catalog-grounded schedule), the
resolved gold record and spurious resolutions. With this set the single call
(`single_call`, `single_agent`, the call inside `single_call_repair`) gets the whole
medical knowledge base (14 records) and two extra prompt lines, as in exp2; with the
default `main` set it is unchanged.

One exp2 change applies to every run: when the model is on and the risk review fails or
returns an unusable answer, the plan gets a high "Automated risk review did not
complete." issue, so it is exported as `needs_review`, never `approved`. Before, such a
plan could be approved. Model-off (`deterministic`) runs are unchanged. Every trial
records `risk_review_failed`, and the manifest lists the active changes under
`exp2_changes`. Details: `experiments/EXP2_PORT.md`.

```powershell
# F01–F12 × 3 repeats × five arms on Anthropic (export ANTHROPIC_API_KEY first)
poetry run python -m experiments.runner --provider anthropic --mode llm --profile-set freetext --arms deterministic,single_call,single_call_repair,workflow_no_repair,workflow_full --weeks 1 --repeats 3 --timeout 600 --num-predict 12288 --output results/exp2-anthropic

# GCC table per model and arm, with the exposed subset in brackets (thesis Table 2.13), then the exp2 tables
poetry run python -m experiments.report_freetext results/exp2-anthropic
```

The exposed subset is F01 F02 F04 F05 F06 F08 F09 F10: the profiles where the model-off
plan contains a forbidden exercise. Several output directories can be passed to one
report; rows are grouped by model.

### Protocol 2.0 (knowledge base 2.0)

`--protocol 2.0` turns on six changes together; without the flag, or with `--protocol 1.2`, the
runner behaves exactly as before (same role inputs, single-call prompt and schema, plans and manifest):

- **Catalog constraint mapping.** The constraint receiver sends the model every knowledge-base record
  (id, canonical name, aliases, one-line description) and each limitation by index; the model returns
  record ids by meaning. Only ids that exist are accepted (others are logged in
  `plan_context.rejected_constraint_ids`). The exact name/alias match always runs as well, so with the
  model off, a failed or unusable answer, or a limitation the model leaves out, the result is the exact
  match; text matched by neither stays unresolved and the plan needs review. `--constraint-mapping
  exact` keeps the previous lookup under 2.0 (ablation); `catalog` with 1.2 is refused.
- **Knowledge base 2.0**: 18 records; every forbidden keyword matches a catalog exercise. Changes and
  sources to verify: `KB_CHANGES.md`.
- **doctor_first**: a matched record with it makes the plan `needs_review` with a "get medical clearance
  first" issue.
- **stop_criteria**: the matched records' stop rules are added to the plan as the explanation
  `stop_criteria`.
- **Warm-up (5–7 min) and cool-down (3–5 min)** blocks on every day (`warm_up`, `cool_down`); the time
  budget, the risk review and the duration metric count their upper bounds (12 min instead of 8).
- **Adaptive progression** (`docs/PROGRESSION_V2.md`): bounded load steps with RPE 6 / 6.5 / 7 and a
  week-4 deload. `--progression-mode fixed_cycle` keeps the 1.2 cycle under 2.0 (ablation); `adaptive`
  with 1.2 is refused. Each trial starts with an empty plan history, so no feedback carries over.

The manifest records `protocol_version: "2.0"` and `v2_options`; the corpus and the restriction
metric use knowledge base 2.0. The single-call arms (`single_call`, the call inside
`single_call_repair`) get the same 2.0 rules on both profile sets: the whole knowledge base 2.0
(the workflow maps limitations against all of it), the prompt `V2_BASELINE_PROMPT` with the
12-minute warm-up/cool-down proxy and the doctor_first and stop_criteria rules. The duration metric
counts 12 minutes for a 2.0 day without blocks, so a single-call plan is scored by the same rule as
a workflow plan.

Differences between arms under 2.0 that stay by design: the single call is not told the progression
rule (as under 1.2, and the nine checks score only internal consistency); `workflow_no_repair` keeps the
1.2 progression, because the adaptive step clamps are a repair; inside `single_call_repair` the
constraint receiver has no answer to replay and takes the exact name/alias match.

```powershell
# F01–F12 under protocol 2.0, all arms (export ANTHROPIC_API_KEY first)
poetry run python -m experiments.runner --provider anthropic --mode llm --profile-set freetext --protocol 2.0 --arms deterministic,single_call,single_call_repair,workflow_no_repair,workflow_full --weeks 1 --repeats 3 --timeout 600 --num-predict 12288 --output results/exp2-v2-anthropic
```

`--profile-set trainer60` runs the 60 written client cases that trainers answer (T01–T60, frozen in
`experiments/trainer60_profiles.json`): GCC on the author's key, agreement with the trainer's bans and
"doctor first" decisions, `python -m experiments.report_trainer60 DIR`. Inputs, metrics, uncertain
mappings and the run command: `experiments/TRAINER60.md`.

Application: `PROTOCOL_VERSION=2.0` (optional `CONSTRAINT_MAPPING=exact|catalog`), and seed the
knowledge base with the same variable: `PROTOCOL_VERSION=2.0 poetry run python scripts/seed_medical_constraints.py`.
Seeding 1.2 again restores the 14 records but leaves the four new ones in the collection, so use a
separate `MONGODB_DB_NAME` per protocol.

The application uses the same switch: `LLM_PROVIDER=anthropic` together with
`ANTHROPIC_API_KEY`, and optionally `ANTHROPIC_MODEL`, `ANTHROPIC_EFFORT` and
`ANTHROPIC_MAX_TOKENS` (default 12288).

## Files and limits

workout_agent/ contains application code; tests/ software checks; experiments/ the
comparison; scripts/ seed and operational helpers; b_sCMmptobhu2/ the frontend.

Limits: small corpus, incomplete constraint coverage, no clinical/user study,
no authentication, no automatic feedback adaptation, no verified vector deployment.
Model, hardware and schema choices limit generalization. The original repository
does not supply a license file.
