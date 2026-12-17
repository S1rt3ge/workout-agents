"""Agent 2: retrieval-first constraint resolution against medical knowledge."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from workout_agent.agents.common import (
    call_structured_llm,
    constraint_mapping,
    log_agent_event,
    normalize_free_text,
    strict_llm,
    unique_preserve_order,
)
from workout_agent.agents.prompts import CONSTRAINT_CATALOG_PROMPT, CONSTRAINT_RECEIVER_PROMPT
from workout_agent.core.state import AgentState, append_error
from workout_agent.models.domain import ConstraintProfile, MedicalConstraint

KB_LIST_LIMIT = 200


class ConstraintNormalizationOutput(BaseModel):
    """Optional LLM-assisted alias expansion used only for lookup terms."""

    model_config = ConfigDict(extra="ignore")

    normalized_injuries: list[str] = Field(default_factory=list)
    normalized_conditions: list[str] = Field(default_factory=list)
    normalized_restrictions: list[str] = Field(default_factory=list)
    lookup_terms: list[str] = Field(default_factory=list)
    unresolved_flags: list[str] = Field(default_factory=list)

    @field_validator(
        "normalized_injuries",
        "normalized_conditions",
        "normalized_restrictions",
        "lookup_terms",
        "unresolved_flags",
        mode="before",
    )
    @classmethod
    def _coerce_string_list(cls, value: object) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            text = value.strip()
            return [text] if text else []
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        return []


def _coerce_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


class CatalogMapping(BaseModel):
    """Record ids the model chose for one limitation, addressed by its index."""

    model_config = ConfigDict(extra="ignore")

    index: int
    record_ids: list[str] = Field(default_factory=list)

    @field_validator("record_ids", mode="before")
    @classmethod
    def _coerce_ids(cls, value: object) -> list[str]:
        return _coerce_list(value)


class ConstraintCatalogOutput(BaseModel):
    """Catalog mapping (protocol 2.0): limitation index -> knowledge-base record ids."""

    model_config = ConfigDict(extra="ignore")

    mappings: list[CatalogMapping] = Field(default_factory=list)
    unresolved_flags: list[str] = Field(default_factory=list)

    @field_validator("unresolved_flags", mode="before")
    @classmethod
    def _coerce_flags(cls, value: object) -> list[str]:
        return _coerce_list(value)


def _catalog_entry(record: dict) -> dict:
    """id, canonical name, aliases and a one-line description for the model's prompt."""

    parts = ", ".join(record.get("affected_body_parts", [])) or "general"
    restrictions = ", ".join(record.get("movement_restrictions", [])) or "none listed"
    return {
        "id": record["condition_id"],
        "canonical_name": record["canonical_name"],
        "aliases": record.get("aliases", []),
        "description": f"Affects {parts}; restricts {restrictions}.",
    }


def _accept_catalog_mapping(
    output: ConstraintCatalogOutput,
    terms: list[str],
    records_by_id: dict[str, dict],
) -> tuple[dict[str, list[str]], list[str]]:
    """Keep only ids that exist; return term -> accepted ids (every term) and rejected ids."""

    accepted: dict[str, list[str]] = {term: [] for term in terms}
    rejected: list[str] = []
    for item in output.mappings:
        if not 0 <= item.index < len(terms):
            rejected.extend(item.record_ids)
            continue
        for record_id in item.record_ids:
            if record_id not in records_by_id:
                rejected.append(record_id)
            elif record_id not in accepted[terms[item.index]]:
                accepted[terms[item.index]].append(record_id)
    return accepted, unique_preserve_order(rejected)


async def _stored_mappings(state: AgentState, agent: str) -> dict[str, list[str]]:
    """The user's earlier successful mappings: limitation text -> record ids."""

    profile = state["user_profile"]
    if profile is None or not profile.user_id:
        return {}
    try:
        return await state["runtime"]["user_repository"].get_constraint_mappings(profile.user_id)
    except Exception as exc:
        append_error(
            state, agent=agent, message="Stored constraint mappings could not be loaded",
            details=str(exc),
        )
        return {}


async def _store_mappings(state: AgentState, agent: str, mappings: dict[str, list[str]]) -> None:
    profile = state["user_profile"]
    if profile is None or not profile.user_id:
        return
    try:
        await state["runtime"]["user_repository"].save_constraint_mappings(
            profile.user_id, mappings
        )
    except Exception as exc:
        append_error(
            state, agent=agent, message="Constraint mappings could not be stored", details=str(exc)
        )


def _expand_lookup_terms(terms: list[str]) -> list[str]:
    """Add deterministic fallback aliases for common free-text user phrasing."""

    expanded = list(terms)
    joined = " | ".join(terms)

    shoulder_markers = [
        "shoulder hurts",
        "shoulder pain",
        "strained shoulder",
        "shoulder strain",
        "right shoulder",
        "left shoulder",
    ]
    if any(marker in joined for marker in shoulder_markers):
        expanded.extend(
            [
                "shoulder strain",
                "strained shoulder",
                "shoulder pain",
                "shoulder hurts when pressing",
            ]
        )

    breath_holding_markers = [
        "breath holding",
        "breath-holding",
        "hold breath",
        "valsalva",
        "heavy strength training",
    ]
    if any(marker in joined for marker in breath_holding_markers):
        expanded.extend(
            [
                "avoid valsalva",
                "cannot hold breath under load",
                "breath holding restriction",
                "heavy straining",
            ]
        )

    gi_markers = ["dolichosigmoid", "dolichocolon", "subcompensated form"]
    if any(marker in joined for marker in gi_markers):
        expanded.extend(
            [
                "gi symptoms during training",
                "stomach flare",
                "ibs flare",
            ]
        )

    return unique_preserve_order(expanded)


def _raw_constraint_terms(constraints: ConstraintProfile) -> list[str]:
    return unique_preserve_order(
        [
            *constraints.injuries,
            *constraints.chronic_conditions,
            *constraints.restrictions,
            *constraints.contraindications,
        ]
    )


def _merge_constraint_lists(
    constraints: ConstraintProfile,
    output: ConstraintNormalizationOutput | None,
) -> ConstraintProfile:
    if output is None:
        return constraints

    return constraints.model_copy(
        update={
            "injuries": unique_preserve_order(constraints.injuries + output.normalized_injuries),
            "chronic_conditions": unique_preserve_order(
                constraints.chronic_conditions + output.normalized_conditions
            ),
            "restrictions": unique_preserve_order(
                constraints.restrictions + output.normalized_restrictions
            ),
            "contraindications": unique_preserve_order(constraints.contraindications),
        }
    )


def _build_lookup_terms(
    constraints: ConstraintProfile,
    output: ConstraintNormalizationOutput | None,
    *,
    expand: bool = True,
) -> list[str]:
    source_terms = _raw_constraint_terms(constraints)
    llm_terms: list[str] = []
    if output is not None:
        llm_terms = [
            *output.lookup_terms,
            *output.normalized_injuries,
            *output.normalized_conditions,
            *output.normalized_restrictions,
        ]

    normalized_terms = [normalize_free_text(value) for value in [*source_terms, *llm_terms]]
    deduplicated = unique_preserve_order([term for term in normalized_terms if term])
    return _expand_lookup_terms(deduplicated) if expand else deduplicated


def _to_medical_constraints(records: list[dict]) -> list[MedicalConstraint]:
    return [MedicalConstraint.model_validate(record) for record in records]


def _summarize_resolved_constraints(
    state: AgentState,
    resolved_constraints: list[MedicalConstraint],
) -> None:
    all_affected_parts = unique_preserve_order(
        [part for constraint in resolved_constraints for part in constraint.affected_body_parts]
    )
    all_restrictions = unique_preserve_order(
        [
            movement
            for constraint in resolved_constraints
            for movement in constraint.movement_restrictions
        ]
    )
    all_safe_alternatives = unique_preserve_order(
        [option for constraint in resolved_constraints for option in constraint.safe_alternatives]
    )
    all_keywords = unique_preserve_order(
        [
            keyword
            for constraint in resolved_constraints
            for keyword in constraint.contraindicated_exercise_keywords
        ]
    )

    state["plan_context"]["affected_body_parts"] = all_affected_parts
    state["plan_context"]["movement_restrictions"] = all_restrictions
    state["plan_context"]["safe_alternatives"] = all_safe_alternatives
    state["plan_context"]["knowledge_based_contraindications"] = all_keywords
    state["plan_context"]["resolved_condition_ids"] = [
        constraint.condition_id for constraint in resolved_constraints
    ]


def _build_constraint_evidence(resolved_constraints: list[MedicalConstraint]) -> list[dict]:
    evidence_rows: list[dict] = []
    for constraint in resolved_constraints:
        evidence_rows.append(
            {
                "condition_id": constraint.condition_id,
                "canonical_name": constraint.canonical_name,
                "evidence_level": constraint.evidence_level,
                "risk_level": constraint.risk_level,
                "sources": [source.model_dump(mode="python") for source in constraint.sources],
            }
        )
    return evidence_rows


async def run(state: AgentState) -> AgentState:
    """Resolve user-reported constraints through structured medical knowledge."""

    agent = "constraint_receiver"
    await log_agent_event(state, agent=agent, event="started")

    constraints = state["constraints"] or ConstraintProfile()
    raw_terms = _raw_constraint_terms(constraints)

    repository = state["runtime"]["medical_constraint_repository"]
    mapping = constraint_mapping(state)
    normalization_output: ConstraintNormalizationOutput | None = None
    catalog_output: ConstraintCatalogOutput | None = None
    records_by_id: dict[str, dict] = {}
    # Catalog mode maps each limitation text once and stores the result with the user. Later
    # plans reuse it and send only new text; a failed call keeps the stored conditions.
    stored = await _stored_mappings(state, agent) if mapping == "catalog" else {}
    new_terms = [term for term in raw_terms if term not in stored]
    if (raw_terms or stored) and mapping == "catalog":
        records_by_id = {
            record["condition_id"]: record
            for record in await repository.list_constraints(limit=KB_LIST_LIMIT)
        }
    if new_terms and mapping == "catalog":
        catalog_output = await call_structured_llm(
            state,
            agent=agent,
            system_prompt=CONSTRAINT_CATALOG_PROMPT,
            payload={
                "limitations": [
                    {"index": index, "text": term} for index, term in enumerate(new_terms)
                ],
                "knowledge_base": [_catalog_entry(record) for record in records_by_id.values()],
            },
            output_model=ConstraintCatalogOutput,
            record_error_on_failure=False,
        )
    elif raw_terms:
        normalization_output = await call_structured_llm(
            state,
            agent=agent,
            system_prompt=CONSTRAINT_RECEIVER_PROMPT,
            payload={"constraints": constraints.model_dump(mode="python")},
            output_model=ConstraintNormalizationOutput,
            record_error_on_failure=False,
        )

    normalized_constraints = _merge_constraint_lists(constraints, normalization_output)
    lookup_terms = _build_lookup_terms(
        normalized_constraints, normalization_output, expand=not strict_llm(state)
    )

    # The exact name/alias match always runs: it is the whole answer in exact mode and the
    # deterministic floor in catalog mode (model off, failed, or silent on a limitation).
    matched_records = await repository.find_by_aliases_or_names(lookup_terms)
    rejected_ids: list[str] = []
    if catalog_output is not None:
        accepted, rejected_ids = _accept_catalog_mapping(catalog_output, new_terms, records_by_id)
        stored = {**stored, **accepted}
        await _store_mappings(state, agent, stored)
    # Every stored condition counts, also for text no longer in the request: never dropped.
    stored_ids = unique_preserve_order([i for ids in stored.values() for i in ids])
    catalog_records = [records_by_id[i] for i in stored_ids if i in records_by_id]
    rejected_ids = unique_preserve_order(
        rejected_ids + [i for i in stored_ids if i not in records_by_id]
    )
    model_mapped = {index for index, term in enumerate(raw_terms) if stored.get(term)}
    matched_ids = {record["condition_id"] for record in matched_records}
    matched_records = [
        *matched_records,
        *(record for record in catalog_records if record["condition_id"] not in matched_ids),
    ]
    resolved_constraints = _to_medical_constraints(matched_records)

    resolved_terms = {
        normalize_free_text(term)
        for record in matched_records
        for term in [
            record["condition_id"],
            record["canonical_name"],
            *record.get("aliases", []),
        ]
        if normalize_free_text(term)
    }
    # Extra lookup aliases are search aids, not additional user-reported conditions.
    # Keep unmatched original text, including text our lookup normalizer cannot handle.
    unresolved_terms = [
        term
        for index, term in enumerate(raw_terms)
        if index not in model_mapped
        and (not normalize_free_text(term) or normalize_free_text(term) not in resolved_terms)
    ]

    state["constraints"] = normalized_constraints.model_copy(
        update={
            "contraindications": unique_preserve_order(
                normalized_constraints.contraindications
                + [
                    keyword
                    for constraint in resolved_constraints
                    for keyword in constraint.contraindicated_exercise_keywords
                ]
            )
        }
    )
    state["resolved_constraints"] = resolved_constraints
    state["constraint_lookup_terms"] = lookup_terms
    state["constraint_evidence"] = _build_constraint_evidence(resolved_constraints)

    _summarize_resolved_constraints(state, resolved_constraints)

    model_output = normalization_output or catalog_output
    risk_flags = list(model_output.unresolved_flags) if model_output else []
    if mapping == "catalog":
        state["plan_context"]["constraint_mapping"] = mapping
        state["plan_context"]["rejected_constraint_ids"] = rejected_ids
    if unresolved_terms:
        warning = (
            "Some reported constraints were not matched directly in the medical knowledge base. "
            "Manual review is required before using this plan."
        )
        state["plan_context"]["constraint_resolution_warning"] = warning
        state["plan_context"]["unresolved_constraints"] = unresolved_terms
        risk_flags.append("manual_caution_required_for_unresolved_constraints")
    else:
        state["plan_context"].pop("constraint_resolution_warning", None)
        state["plan_context"]["unresolved_constraints"] = []

    state["plan_context"]["risk_flags"] = unique_preserve_order(risk_flags)

    if raw_terms and not resolved_constraints:
        state["plan_context"]["constraint_resolution_warning"] = (
            "No reported constraints were resolved from the medical knowledge base. "
            "The plan should be treated with manual caution review."
        )
        state["plan_context"]["unresolved_constraints"] = raw_terms
        state["plan_context"]["risk_flags"] = unique_preserve_order(
            state["plan_context"].get("risk_flags", [])
            + ["manual_caution_required_for_unresolved_constraints"]
        )

    await log_agent_event(
        state,
        agent=agent,
        event="completed",
        payload={
            "lookup_terms": len(lookup_terms),
            "resolved_constraints": len(resolved_constraints),
            "unresolved_constraints": len(state["plan_context"].get("unresolved_constraints", [])),
            **(
                {
                    "model_mapped_constraints": len(model_mapped),
                    "rejected_ids": len(rejected_ids),
                    "reused_mappings": len(raw_terms) - len(new_terms),
                }
                if mapping == "catalog"
                else {}
            ),
        },
    )
    return state
