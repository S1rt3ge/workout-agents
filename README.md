# Workout Agents

Multi-agent workout planning platform with a FastAPI backend, LangGraph orchestration, MongoDB persistence, Ollama integration, and a Next.js frontend.

The application generates structured workout plans from a user profile, equipment availability, goals, and medical/training constraints. It uses deterministic safety and routing rules around optional local LLM calls so local development stays fast and repeatable.

## One-Command Start

Recommended on Windows PowerShell from the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/dev-up.ps1 -Rebuild
```

This command:
- builds and starts Docker services
- waits for the backend health endpoint
- seeds exercises and medical constraints into MongoDB
- prints the local URLs

After it finishes, open:
- Frontend: `http://localhost:3000`
- Backend: `http://localhost:8000`
- Health: `http://localhost:8000/health`
- Ollama host API: `http://localhost:11435/api/tags`

If the database is already seeded and you only want to start services:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/dev-up.ps1 -Rebuild -SkipSeed
```

Raw Docker equivalent for starting the stack only:

```bash
docker compose up -d --build
```

## Current Runtime Modes

### Fast Local Mode, Default

Default Docker mode uses deterministic fallbacks and skips LLM calls:

```yaml
DISABLE_LLM_CALLS=true
```

This is the recommended local mode because plan generation returns quickly and still executes all 8 backend agents. LLM-capable agents emit `llm_skipped` events, then continue through deterministic logic.

Start default fast mode:

```bash
docker compose up -d --build
```

### Optional LLM Mode

LLM mode is available through a Compose override:

```bash
docker compose -f docker-compose.yml -f docker-compose.llm.yml up -d --build
```

or:

```bash
make docker-up-llm
```

LLM mode uses `qwen2.5:0.5b` by default. It is verified but much slower on CPU. Pull the model into the Ollama container if needed:

```bash
docker compose exec ollama ollama pull qwen2.5:0.5b
```

Ollama is exposed on host port `11435` to avoid conflicts with a native Ollama process on `11434`.

## What The System Does

- Collects user goals, metrics, equipment, injuries, conditions, and restrictions.
- Resolves reported constraints against a structured medical-constraint knowledge base.
- Selects safe exercises from the exercise knowledge base.
- Builds weekly schedules using deterministic Push/Pull/Lower/Upper routing rules.
- Applies progression targets across the requested weeks.
- Runs a safety assessment before export.
- Generates explainability notes and evidence-backed constraint summaries.
- Persists plans, users, feedback, and session events in MongoDB.
- Streams real agent progress to the frontend through Server-Sent Events.

## Architecture

```text
Next.js frontend
  |
  | HTTP + SSE
  v
FastAPI backend
  |
  v
LangGraph StateGraph
  |
  +--> information_receiver
  +--> constraint_receiver
  +--> exercise_selector
  +--> schedule_maker
  +--> progress_planner
  +--> risk_assessment
  |       |
  |       +-- critical issues can route back to exercise_selector
  +--> explainability
  +--> plan_export

External services:
  - MongoDB: users, plans, exercises, medical constraints, session logs
  - Ollama: optional local LLM inference
```

## The 8 Agents

1. `information_receiver`
2. `constraint_receiver`
3. `exercise_selector`
4. `schedule_maker`
5. `progress_planner`
6. `risk_assessment`
7. `explainability`
8. `plan_export`

Every agent writes `started` and `completed` session events. LLM-capable agents also write `llm_skipped` in fast mode or `llm_failure` if optional LLM parsing fails and deterministic fallback is used.

## Frontend Flow

The frontend lives in `b_sCMmptobhu2/`.

Implemented pages:
- `/` landing page
- `/onboarding` user profile and constraints intake
- `/generating` live agent progress screen
- `/plan/[planId]` plan details and feedback
- `/dashboard` saved plan summaries

Generation progress is no longer a fake timer. The page starts generation with a client-generated `request_id`, opens an SSE connection to:

```text
GET /v1/sessions/{request_id}/events/stream
```

and marks agents complete as backend session events arrive.

## Backend API

All API responses use this envelope:

```json
{
  "success": true,
  "data": {},
  "error": null,
  "request_id": "..."
}
```

### System

- `GET /health`

### Plans

- `POST /v1/plans/generate`
- `GET /v1/plans/{plan_id}`
- `GET /v1/users/{user_id}/plans`
- `POST /v1/plans/{plan_id}/feedback`

### Session Events

- `GET /v1/sessions/{request_id}/events`
- `GET /v1/sessions/{request_id}/events/stream`

### Medical Constraints

- `GET /v1/constraints/catalog`
- `GET /v1/constraints/search?q=shoulder%20pain`

## Example Plan Generation Request

```bash
curl -X POST "http://localhost:8000/v1/plans/generate" \
  -H "Content-Type: application/json" \
  -d '{
    "request_id": "demo-request-001",
    "user_profile": {
      "user_id": "demo-user",
      "goals": ["build muscle"],
      "metrics": {
        "age": 29,
        "height_cm": 178,
        "weight_kg": 82,
        "sex": "prefer_not_to_say"
      },
      "availability": {
        "days_per_week": 4,
        "minutes_per_session": 60,
        "preferred_days": []
      },
      "equipment": ["barbell", "dumbbells", "rack", "machines", "cable_machine"],
      "experience_level": "intermediate",
      "notes": null
    },
    "constraints": {
      "injuries": ["strained shoulder"],
      "chronic_conditions": ["dolichosigmoid subcompensated form"],
      "restrictions": ["avoid valsalva", "cannot hold breath under load"],
      "contraindications": []
    },
    "weeks": 4,
    "use_eval_model": false
  }'
```

Inspect live events for that request:

```bash
curl http://localhost:8000/v1/sessions/demo-request-001/events
```

or stream them:

```bash
curl -N http://localhost:8000/v1/sessions/demo-request-001/events/stream
```

## Safety And Routing Rules

The deterministic scheduler enforces movement-day integrity because LLM output alone can misroute exercises.

Examples covered by tests:
- `Rear Delt Fly` routes to Pull, not Push.
- `Leg Curl Machine` routes to Lower, not Pull.
- Push days prioritize triceps and avoid being all chest work.
- Pull days require vertical pulling and rear-delt/upper-back coverage where available.
- Pressure/hernia/GI restrictions remove heavy squat, deadlift, high-pressure core, and HIIT patterns.
- Shoulder restrictions remove loaded overhead pressing and lateral-raise style movements.

Routing tests live in:

```text
tests/test_schedule_routing.py
```

## Repository Layout

```text
.
├── workout_agent/                 # FastAPI backend package
│   ├── agents/                    # 8 LangGraph agent implementations
│   ├── api/                       # routes, schemas, dependencies
│   ├── core/                      # config and shared AgentState
│   ├── db/                        # MongoDB connection and repositories
│   ├── models/                    # Pydantic API and domain models
│   └── services/                  # runtime, planner service, graph, Ollama client
├── b_sCMmptobhu2/                 # Next.js frontend application
├── scripts/                       # seed, e2e, smoke, Docker helper scripts
├── tests/                         # pytest tests
├── docs/                          # medical/evidence notes
├── Dockerfile                     # backend image
├── docker-compose.yml             # default fast local stack
├── docker-compose.llm.yml         # optional LLM override
├── Makefile
└── README.md
```

## Useful Commands

### Docker

Start everything with build, health wait, and DB seed:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/dev-up.ps1 -Rebuild
```

Stop everything:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/dev-down.ps1
```

Show backend logs:

```bash
docker compose logs -f backend
```

Seed manually:

```bash
docker compose exec backend python scripts/seed_exercises.py
docker compose exec backend python scripts/seed_medical_constraints.py
```

### Backend Local Development Without Docker

```bash
poetry install
poetry run uvicorn workout_agent.main:app --reload --host 0.0.0.0 --port 8000
```

For local non-Docker mode you need MongoDB on `localhost:27017` and, if LLM calls are enabled, Ollama on `localhost:11434`.

### Frontend Local Development Without Docker

```bash
cd b_sCMmptobhu2
npm install
npm run dev
```

Frontend expects:

```text
NEXT_PUBLIC_API_URL=http://localhost:8000
```

## Verification

Backend lint:

```bash
python -m ruff check workout_agent tests
```

Backend tests:

```bash
python -m pytest tests/test_schedule_routing.py
```

Backend compile check:

```bash
python -m compileall workout_agent tests
```

API end-to-end check:

```bash
python scripts/e2e_check.py
```

Frontend lint:

```bash
cd b_sCMmptobhu2
npm run lint
```

Frontend build:

```bash
cd b_sCMmptobhu2
npm run build
```

Dependency audit:

```bash
cd b_sCMmptobhu2
npm audit --audit-level=moderate
```

Current verified status:
- backend Ruff passes
- routing pytest passes
- frontend ESLint passes
- frontend production build passes
- `npm audit` reports `0 vulnerabilities`
- API e2e reports `5/5 checks passed`
- Docker stack runs backend, frontend, MongoDB, and Ollama

## Docker Services And Ports

| Service | Container port | Host port | Purpose |
| --- | ---: | ---: | --- |
| `frontend` | `3000` | `3000` | Next.js app |
| `backend` | `8000` | `8000` | FastAPI API |
| `mongo` | `27017` | `27017` | MongoDB persistence |
| `ollama` | `11434` | `11435` | Optional local LLM runtime |

Persistent volumes:
- `mongo_data`
- `ollama_data`

## Troubleshooting

### Port 11434 Is Already Used

This is expected if native Ollama is running locally. Docker exposes container Ollama on `11435`, so Compose should still start.

### Backend Healthy But Plans Have No Exercises

Seed the knowledge bases:

```bash
docker compose exec backend python scripts/seed_exercises.py
docker compose exec backend python scripts/seed_medical_constraints.py
```

### LLM Mode Is Slow

Use default fast mode. It runs all agents and skips only LLM calls:

```bash
docker compose up -d --build
```

Use LLM mode only when you intentionally want to test local model behavior:

```bash
docker compose -f docker-compose.yml -f docker-compose.llm.yml up -d --build
```

### Git Dubious Ownership On Windows

If Git reports dubious ownership, run commands with a per-command safe directory flag instead of changing global config:

```bash
git -c safe.directory=D:/projects/thesis/workout-agents status
```

## Engineering Highlights

- 8-stage LangGraph workflow instead of one monolithic prompt.
- Typed Pydantic contracts at API, domain, and agent-output boundaries.
- Fast deterministic local mode for reliable demos and development.
- Optional Ollama-backed LLM mode for local model experimentation.
- Real-time frontend progress via Server-Sent Events.
- Medical-constraint knowledge base with evidence metadata.
- Deterministic safety filters and route-correction rules for workout quality.
- Dockerized full stack with MongoDB and Ollama services.
- Repeatable lint, test, build, audit, and e2e checks.

## Limitations

- LLM mode is functional but slow on CPU, especially inside Docker.
- The exercise knowledge base is intentionally small and seeded for demo/local use.
- Feedback is persisted, but adaptive re-planning from feedback is not fully implemented yet.
- There is no authentication layer yet.

## License

No license file is currently included in this repository.
