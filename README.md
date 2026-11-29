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
- Actual repetition/RPE changes in repeating four-week cycles, including deloads.
- Documented duration estimates and budget fitting reserving time for peak repetitions.
- Plan/exercise review issues, explanations, persistence and live SSE progress.
- Plan history and stored feedback.

Feedback does not automatically change plans. Progression is predefined and does
not infer kilogram loads without performance data. Duration is a planning proxy,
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

## Files and limits

workout_agent/ contains application code; tests/ software checks; experiments/ the
comparison; scripts/ seed and operational helpers; b_sCMmptobhu2/ the frontend.

Limits: small corpus, incomplete constraint coverage, no clinical/user study,
no authentication, no automatic feedback adaptation, no verified vector deployment.
Model, hardware and schema choices limit generalization. The original repository
does not supply a license file.
