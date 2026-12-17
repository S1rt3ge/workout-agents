import assert from "node:assert/strict"
import test from "node:test"

import { EQUIPMENT_OPTIONS, generatePlan, normalizePlan } from "../lib/api.ts"

function basePlan() {
  return {
    plan_id: "test-plan",
    status: "needs_review",
    created_at: "2026-10-08T12:00:00Z",
    weeks: 1,
    weekly_schedule: [],
    progression_targets: [],
    explanations: [],
  }
}

test("normalization retains safety findings, constraints and references from the API", () => {
  const raw = {
    ...basePlan(),
    weekly_schedule: [{ week_number: 1, days: [{ day_name: "Monday", exercises: [], estimated_duration_minutes: 42.5, duration_estimate_note: "Estimate includes prescribed work and rest." }] }],
    safety_assessment: {
      has_critical_issues: true,
      issues: [{ exercise_name: "Press", severity: "critical", reason: "Reported restriction", recommendation: "Review before use" }],
    },
    constraint_summary: [{ condition_id: "shoulder", canonical_name: "Shoulder restriction", condition_type: "injury", movement_restrictions: ["Avoid overhead loading"], safe_alternatives: ["Supported row"], affected_body_parts: ["shoulder"] }],
    evidence_references: [{ title: "Reference", url: "https://example.com/reference", year: 2025 }],
  }
  const plan = normalizePlan(raw)
  assert.deepEqual(plan.safety_assessment, raw.safety_assessment)
  assert.deepEqual(plan.constraint_summary, raw.constraint_summary)
  assert.deepEqual(plan.evidence_references, raw.evidence_references)
  assert.deepEqual(plan.weekly_schedule, raw.weekly_schedule)
  assert.equal(plan.status, "needs_review")
})

test("older plans without an assessment do not acquire a clean safety result", () => {
  const plan = normalizePlan(basePlan())
  assert.equal(plan.safety_assessment, null)
  assert.deepEqual(plan.constraint_summary, [])
  assert.deepEqual(plan.evidence_references, [])
})

test("equipment selections use catalog identifiers without inferring equipment", async (t) => {
  const payloads = []
  t.mock.method(globalThis, "fetch", async (_url, init) => {
    payloads.push(JSON.parse(init.body))
    return new globalThis.Response(JSON.stringify({ success: true, data: basePlan(), error: null, request_id: "test" }))
  })
  const request = {
    user_id: "test", goals: "Build muscle", age: 28, weight_kg: 75, height_cm: 175,
    fitness_level: "beginner", training_days_per_week: 3, session_duration_minutes: 45,
    available_equipment: ["Dumbbells"], injuries: [], conditions: [], restrictions: [],
  }
  await generatePlan(request)
  assert.deepEqual(payloads[0].user_profile.equipment, ["dumbbells"])

  await generatePlan({ ...request, available_equipment: EQUIPMENT_OPTIONS })
  assert.deepEqual(new Set(payloads[1].user_profile.equipment), new Set([
    "barbell", "bench", "bodyweight", "cable_machine", "dumbbells", "jump_rope",
    "kettlebell", "machines", "mat", "pull_up_bar", "rack", "resistance_band",
    "rowing_machine", "stationary_bike", "treadmill",
  ]))
})
