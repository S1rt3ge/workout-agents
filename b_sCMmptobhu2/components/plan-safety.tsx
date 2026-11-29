import type { WorkoutPlan } from "@/lib/api"

import { Badge } from "@/components/ui/badge"
import { Card } from "@/components/ui/card"

type SafetyDetails = Pick<
  WorkoutPlan,
  "status" | "safety_assessment" | "constraint_summary" | "evidence_references"
>

function evidenceUrl(value?: string | null): string | undefined {
  if (!value) return undefined
  try {
    const url = new URL(value)
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : undefined
  } catch {
    return undefined
  }
}

export function PlanSafety({ plan }: { plan: SafetyDetails }) {
  const assessment = plan.safety_assessment
  const requiresReview = plan.status !== "approved" || assessment?.has_critical_issues ||
    assessment?.issues.some((issue) => issue.severity === "high" || issue.severity === "critical")

  return (
    <Card className="rounded-none border-border bg-card p-6 shadow-none">
      <h2 className="font-heading text-2xl font-bold">Safety review</h2>
      {requiresReview && (
        <div role="alert" className="mt-4 border border-amber-500/40 bg-amber-500/10 p-4 text-sm">
          <p className="font-semibold">Review required before following this plan</p>
          <p className="mt-2 text-muted-foreground">
            Resolve the concerns below with a qualified professional before using the affected exercises.
            {(!assessment || assessment.issues.length === 0) && " The system flagged this plan for review without providing a detailed safety reason."}
          </p>
        </div>
      )}

      {!assessment && (
        <p className="mt-4 text-sm text-muted-foreground">No safety assessment was attached to this plan.</p>
      )}
      {assessment && assessment.issues.length === 0 && !requiresReview && (
        <p className="mt-4 text-sm text-muted-foreground">
          The automated checks reported no issues. This result is limited to the supplied information and the checks performed.
        </p>
      )}
      {assessment && assessment.issues.length > 0 && (
        <ul className="mt-4 space-y-3">
          {assessment.issues.map((issue, index) => (
            <li key={`${issue.exercise_name}-${issue.condition_id ?? index}`} className="border border-border bg-secondary/30 p-4 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <p className="font-semibold">{issue.exercise_name}</p>
                <Badge variant="outline" className="rounded-none capitalize">{issue.severity}</Badge>
              </div>
              {issue.condition_name && <p className="mt-2 font-medium">{issue.condition_name}</p>}
              <p className="mt-2 text-muted-foreground">{issue.reason}</p>
              {issue.recommendation && <p className="mt-2">Recommendation: {issue.recommendation}</p>}
              {issue.evidence_level && <p className="mt-2 text-xs text-muted-foreground">Recorded evidence level: {issue.evidence_level}</p>}
            </li>
          ))}
        </ul>
      )}

      {plan.constraint_summary.length > 0 && (
        <div className="mt-6">
          <h3 className="font-heading text-lg font-bold">Constraints used in this plan</h3>
          <ul className="mt-3 space-y-3">
            {plan.constraint_summary.map((constraint) => (
              <li key={constraint.condition_id} className="border border-border p-4 text-sm">
                <p className="font-semibold">{constraint.canonical_name}</p>
                {constraint.affected_body_parts.length > 0 && <p className="mt-2 text-muted-foreground">Affected areas: {constraint.affected_body_parts.join(", ")}</p>}
                {constraint.movement_restrictions.length > 0 && (
                  <div className="mt-2">
                    <p className="font-medium">Movement restrictions</p>
                    <ul className="mt-1 list-disc space-y-1 pl-5 text-muted-foreground">
                      {constraint.movement_restrictions.map((restriction, index) => <li key={index}>{restriction}</li>)}
                    </ul>
                  </div>
                )}
                {constraint.safe_alternatives.length > 0 && <p className="mt-2 text-muted-foreground">Suggested alternatives: {constraint.safe_alternatives.join(", ")}</p>}
                {constraint.evidence_level && <p className="mt-2 text-xs text-muted-foreground">Recorded evidence level: {constraint.evidence_level}</p>}
              </li>
            ))}
          </ul>
        </div>
      )}

      {plan.evidence_references.length > 0 && (
        <div className="mt-6">
          <h3 className="font-heading text-lg font-bold">References supplied with the plan</h3>
          <ul className="mt-3 space-y-3 text-sm">
            {plan.evidence_references.map((source, index) => {
              const href = evidenceUrl(source.url)
              return (
                <li key={`${source.title}-${index}`} className="border border-border p-4">
                  {href ? (
                    <a href={href} target="_blank" rel="noopener noreferrer" className="font-medium text-primary underline">{source.title}</a>
                  ) : <p className="font-medium">{source.title}</p>}
                  <p className="mt-1 text-muted-foreground">{[source.issuing_body, source.year, source.source_type].filter(Boolean).join(" · ")}</p>
                  {source.recommendation_strength && <p className="mt-2 text-muted-foreground">Recommendation strength: {source.recommendation_strength}</p>}
                  {source.clinical_scope_note && <p className="mt-2 text-muted-foreground">{source.clinical_scope_note}</p>}
                </li>
              )
            })}
          </ul>
        </div>
      )}
    </Card>
  )
}
