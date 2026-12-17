export interface APIResponse<T> {
  success: boolean
  data: T | null
  error: string | null
  request_id: string
}

export interface GeneratePlanRequest {
  request_id?: string
  user_id: string
  goals: string
  age: number
  weight_kg: number
  height_cm: number
  fitness_level: "beginner" | "intermediate" | "advanced"
  training_days_per_week: number
  session_duration_minutes: number
  available_equipment: string[]
  injuries: string[]
  conditions: string[]
  restrictions: string[]
}

export interface ExercisePrescription {
  exercise_id?: string
  exercise_name?: string
  exerciseName?: string
  sets?: number
  reps?: string
  rest_seconds?: number
  target_rpe?: number | null
  notes?: string | null
}

export interface DayPlan {
  day_name?: string
  dayName?: string
  focus?: string
  recovery_hours_after_day?: number
  estimated_duration_minutes?: number | null
  duration_estimate_note?: string | null
  exercises: ExercisePrescription[]
}

export interface WeekPlan {
  week_number?: number
  weekNumber?: number
  days: DayPlan[]
}

export interface ProgressionTarget {
  week_number: number
  volume_multiplier: number
  intensity_delta_pct: number
  load_adjustment_kg?: number | null
  rep_adjustment?: number | null
  target_rpe?: number | null
  deload?: boolean
  notes?: string | null
}

export interface SafetyIssue {
  exercise_name: string
  reason: string
  severity: "low" | "moderate" | "high" | "critical"
  recommendation?: string | null
  condition_id?: string | null
  condition_name?: string | null
  evidence_level?: string | null
}

export interface SafetyAssessment {
  has_critical_issues: boolean
  issues: SafetyIssue[]
}

export interface ConstraintSummary {
  condition_id: string
  canonical_name: string
  condition_type: string
  movement_restrictions: string[]
  safe_alternatives: string[]
  affected_body_parts: string[]
  evidence_level?: string | null
}

export interface EvidenceSource {
  title: string
  url?: string | null
  year?: number | null
  issuing_body?: string | null
  source_type?: string | null
  recommendation_strength?: string | null
  clinical_scope_note?: string | null
}

export interface WorkoutPlan {
  plan_id: string
  status: "approved" | "needs_review" | "failed"
  created_at: string
  week_number: number
  weekly_schedule: WeekPlan[] | Record<string, DayPlan[]>
  progression_targets: ProgressionTarget[]
  safety_assessment: SafetyAssessment | null
  constraint_summary: ConstraintSummary[]
  evidence_references: EvidenceSource[]
  explanations: string[]
}

interface RawWorkoutPlan extends Omit<WorkoutPlan, "week_number" | "explanations" | "safety_assessment" | "constraint_summary" | "evidence_references"> {
  week_number?: number
  weeks?: number
  safety_assessment?: SafetyAssessment | null
  constraint_summary?: ConstraintSummary[]
  evidence_references?: EvidenceSource[]
  explanations?: Array<string | { rationale: string }>
}

export interface UserPlanSummary {
  plan_id: string
  status: string
  created_at: string
  week_number: number
}

export interface FeedbackRequest {
  session_number: number
  completed: boolean
  perceived_difficulty: number
  notes?: string
}

export interface SessionEvent {
  request_id: string
  agent: string
  event: string
  payload: Record<string, unknown>
  timestamp: string
}

const API_BASE_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"

const EQUIPMENT_MAP: Record<string, string[]> = {
  Barbell: ["barbell"],
  Dumbbells: ["dumbbells"],
  Rack: ["rack"],
  Bench: ["bench"],
  "Exercise mat": ["mat"],
  "Pull-up bar": ["pull_up_bar"],
  Cables: ["cable_machine"],
  "Resistance bands": ["resistance_band"],
  "Bodyweight only": ["bodyweight"],
  Kettlebell: ["kettlebell"],
  Machines: ["machines"],
  "Jump rope": ["jump_rope"],
  "Rowing machine": ["rowing_machine"],
  "Stationary bike": ["stationary_bike"],
  Treadmill: ["treadmill"],
}

export const EQUIPMENT_OPTIONS = Object.keys(EQUIPMENT_MAP)

function normalizeEquipment(items: string[]): string[] {
  return Array.from(
    new Set(
      items.flatMap((item) => EQUIPMENT_MAP[item] ?? [item.trim().toLowerCase().replace(/\s+/g, "_")])
    )
  )
}

export function normalizePlan(raw: RawWorkoutPlan): WorkoutPlan {
  return {
    plan_id: raw.plan_id,
    status: raw.status,
    created_at: raw.created_at,
    week_number: raw.week_number ?? raw.weeks ?? 0,
    weekly_schedule: raw.weekly_schedule ?? {},
    progression_targets: raw.progression_targets ?? [],
    safety_assessment: raw.safety_assessment ?? null,
    constraint_summary: raw.constraint_summary ?? [],
    evidence_references: raw.evidence_references ?? [],
    explanations: Array.isArray(raw.explanations)
      ? raw.explanations.map((item) =>
          typeof item === "string" ? item : item?.rationale ?? JSON.stringify(item)
        )
      : [],
  }
}

function mapGenerateRequestToBackend(req: GeneratePlanRequest) {
  return {
    request_id: req.request_id,
    user_profile: {
      user_id: req.user_id,
      goals: req.goals
        .split(",")
        .map((goal) => goal.trim())
        .filter(Boolean),
      metrics: {
        age: req.age,
        weight_kg: req.weight_kg,
        height_cm: req.height_cm,
        sex: "prefer_not_to_say",
      },
      availability: {
        days_per_week: req.training_days_per_week,
        minutes_per_session: req.session_duration_minutes,
        preferred_days: [],
      },
      equipment: normalizeEquipment(req.available_equipment),
      experience_level: req.fitness_level,
      notes: null,
    },
    constraints: {
      injuries: req.injuries,
      chronic_conditions: req.conditions,
      restrictions: req.restrictions,
      contraindications: [],
    },
    weeks: 4,
    use_eval_model: false,
  }
}

async function request<T>(
  path: string,
  init?: RequestInit,
  transform?: (data: any) => T
): Promise<APIResponse<T>> {
  try {
    const response = await fetch(`${API_BASE_URL}${path}`, {
      ...init,
      headers: {
        "Content-Type": "application/json",
        ...(init?.headers ?? {}),
      },
      cache: "no-store",
    })

    const payload = (await response.json()) as APIResponse<any>
    const normalizedData = payload.data
      ? transform
        ? transform(payload.data)
        : (payload.data as T)
      : null

    return {
      success: payload.success,
      data: normalizedData,
      error: payload.error,
      request_id: payload.request_id,
    }
  } catch (error) {
    return {
      success: false,
      data: null,
      error: error instanceof Error ? error.message : "Unknown API error",
      request_id: "client-error",
    }
  }
}

export async function generatePlan(
  req: GeneratePlanRequest
): Promise<APIResponse<WorkoutPlan>> {
  return request<WorkoutPlan>(
    "/v1/plans/generate",
    {
      method: "POST",
      body: JSON.stringify(mapGenerateRequestToBackend(req)),
    },
    normalizePlan
  )
}

export async function getPlan(planId: string): Promise<APIResponse<WorkoutPlan>> {
  return request<WorkoutPlan>(`/v1/plans/${planId}`, undefined, normalizePlan)
}

export async function getSessionEvents(
  requestId: string
): Promise<APIResponse<SessionEvent[]>> {
  return request<SessionEvent[]>(`/v1/sessions/${requestId}/events`)
}

export function getSessionEventsStreamUrl(requestId: string): string {
  return `${API_BASE_URL}/v1/sessions/${encodeURIComponent(requestId)}/events/stream`
}

export async function getUserPlans(
  userId: string
): Promise<APIResponse<UserPlanSummary[]>> {
  return request<UserPlanSummary[]>(
    `/v1/users/${userId}/plans`,
    undefined,
    (items: any[]) =>
      (items ?? []).map((item) => ({
        plan_id: item.plan_id,
        status: item.status,
        created_at: item.created_at,
        week_number: item.week_number,
      }))
  )
}

export async function submitFeedback(
  planId: string,
  feedback: FeedbackRequest
): Promise<APIResponse<{ log_id: string }>> {
  return request<{ log_id: string }>(`/v1/plans/${planId}/feedback`, {
    method: "POST",
    body: JSON.stringify(feedback),
  })
}
