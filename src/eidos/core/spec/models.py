"""Core domain models for Eidos specifications."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

ENTITY_PREFIX_REGISTRY: dict[str, tuple[str, str, str | None]] = {
    "SYS-": ("system", "product/system", "product/system.schema.yaml"),
    "ARCH-": ("architecture", "tech/architecture", "tech/architecture.schema.yaml"),
    "SEC-": ("security", "tech/security", "tech/security.schema.yaml"),
    "DOM-": ("domain", "product/domain", "product/domain.schema.yaml"),
    "CAP-": ("capability", "product/capability", "product/capability.schema.yaml"),
    "PER-": ("persona", "product/persona", "product/persona.schema.yaml"),
    "POL-": ("policy", "product/policy", "product/policy.schema.yaml"),
    "EXP-": ("exploration", "product/exploration", "product/exploration.schema.yaml"),
    "DLT-": ("delta", "delta/mutation", "delta/delta.schema.yaml"),
    "CNT-": ("container", "tech/container", "tech/container.schema.yaml"),
    "CMP-": ("component", "tech/component", "tech/component.schema.yaml"),
    "CTR-": ("contract", "tech/contract", "tech/contract.schema.yaml"),
    "DS-": ("design_system", "design/system", "design/system.schema.yaml"),
    "UIC-": ("ui_component", "design/ui-component", "design/ui-component.schema.yaml"),
    "SCR-": ("screen", "design/screen", "design/screen.schema.yaml"),
    "CLT-": ("client", "design/client", "design/client.schema.yaml"),
    "FLOW-": ("flow", "design/flow", "design/flow.schema.yaml"),
    "MEM-": ("memory", "agent/memory", "agent/memory.schema.yaml"),
    "INV-": ("invariant", "invariant", None),
    "DEC-": ("decision", "decision", None),
}

ENTITY_ID_PREFIXES: tuple[str, ...] = tuple(ENTITY_PREFIX_REGISTRY.keys())

PREFIX_TO_ENTITY_META: dict[str, tuple[str, str]] = {
    prefix: (kind, doc_type)
    for prefix, (kind, doc_type, _schema) in ENTITY_PREFIX_REGISTRY.items()
    if prefix not in ("DLT-", "DEC-")
}

TYPE_TO_SCHEMA_NAME: dict[str, str] = {
    doc_type: schema_rel
    for _prefix, (_kind, doc_type, schema_rel) in ENTITY_PREFIX_REGISTRY.items()
    if schema_rel is not None
}

DOC_TYPE_TO_PREFIX: dict[str, str] = {
    doc_type: prefix for prefix, (_kind, doc_type, _schema) in ENTITY_PREFIX_REGISTRY.items()
}

VALID_SPEC_TYPES: dict[str, str] = {
    alias: doc_type
    for _prefix, (kind, doc_type, schema_rel) in ENTITY_PREFIX_REGISTRY.items()
    if schema_rel is not None
    for alias in (kind, kind.replace("_", "-"), doc_type, *(("mutation",) if kind == "delta" else ()))
}


def resolve_entity_prefix_meta(entity_id_or_path: str) -> tuple[str, str, str] | None:
    """Resolve an entity ID (e.g. 'CMP-DELTA-ENGINE') by prefix to (prefix, entity_kind, spec_doc_type)."""
    cleaned = str(entity_id_or_path or "").strip().upper()
    if "-" not in cleaned:
        return None
    prefix = f"{cleaned.split('-', 1)[0]}-"
    meta = PREFIX_TO_ENTITY_META.get(prefix)
    if meta is None:
        return None
    return prefix, meta[0], meta[1]


_TOP_SPEC_SECTION_DIRS: frozenset[str] = frozenset(
    {
        "memory",
        "domains",
        "design",
        "architecture",
        "policies",
        "personas",
        "explorations",
        "deltas",
    }
)


_DIRECT_TOP_SECTION_PREFIXES: dict[str, str] = {
    "memory": "MEM-",
    "policies": "POL-",
    "personas": "PER-",
    "explorations": "EXP-",
    "deltas": "DLT-",
}


def _prefixed_entity_tuple(pfx: str, token: str) -> tuple[str, str, str]:
    return pfx, ENTITY_PREFIX_REGISTRY[pfx][1], token if token.startswith(pfx) else f"{pfx}{token}"


_RECOGNIZED_SUBDIR_HEADS: frozenset[str] = frozenset(
    {
        "systems",
        "clients",
        "flows",
        "screens",
        "components",
        "containers",
        "contracts",
        "capabilities",
    }
)


def _infer_design_subdir(
    segments: list[str],
    stem_upper: str,
    parent_upper: str,
) -> tuple[str, str, str] | None:
    """Infer design entity tuple anchored on the first child directory under ``design/``."""
    if not segments:
        return None
    head = segments[0]
    rest = segments[1:]
    if head == "systems":
        if "components" in rest[1:] or (rest == ["components"] and stem_upper != "SYSTEM"):
            return _prefixed_entity_tuple("UIC-", stem_upper)
        ds_tok = parent_upper if stem_upper == "SYSTEM" and parent_upper and parent_upper != "SYSTEMS" else stem_upper
        return _prefixed_entity_tuple("DS-", ds_tok)
    if head == "clients":
        if "screens" in rest[1:] or (rest == ["screens"] and stem_upper != "CLIENT"):
            return _prefixed_entity_tuple("SCR-", stem_upper)
        if "flows" in rest[1:] or (rest == ["flows"] and stem_upper != "CLIENT"):
            return _prefixed_entity_tuple("FLOW-", stem_upper)
        clt_tok = parent_upper if stem_upper == "CLIENT" and parent_upper and parent_upper != "CLIENTS" else stem_upper
        return _prefixed_entity_tuple("CLT-", clt_tok)
    if head == "flows":
        return _prefixed_entity_tuple("FLOW-", stem_upper)
    if head == "screens":
        return _prefixed_entity_tuple("SCR-", stem_upper)
    return None


def _infer_architecture_subdir(
    segments: list[str],
    stem_upper: str,
) -> tuple[str, str, str] | None:
    """Infer architecture entity tuple anchored on the first child directory under ``architecture/``."""
    if not segments:
        return None
    head = segments[0]
    if head == "components":
        return _prefixed_entity_tuple("CMP-", stem_upper)
    if head == "containers":
        return _prefixed_entity_tuple("CNT-", stem_upper)
    if head == "contracts":
        return _prefixed_entity_tuple("CTR-", stem_upper)
    return None


def _infer_from_subdir_segments(
    segments: list[str],
    stem_upper: str,
    parent_upper: str,
) -> tuple[str, str, str] | None:
    """Infer ``(prefix, doc_type, inferred_entity_id)`` from normalized spec subdirectory segments."""
    if not segments:
        return None
    start_idx = next((idx for idx, seg in enumerate(segments) if seg in _RECOGNIZED_SUBDIR_HEADS), -1)
    if start_idx == -1:
        return None
    anchored = segments[start_idx:]
    design_hit = _infer_design_subdir(anchored, stem_upper, parent_upper)
    if design_hit is not None:
        return design_hit
    arch_hit = _infer_architecture_subdir(anchored, stem_upper)
    if arch_hit is not None:
        return arch_hit
    if anchored[0] == "capabilities":
        return _prefixed_entity_tuple("CAP-", stem_upper)
    return None


_SPEC_SLUG_PARENT_DIRS: frozenset[str] = _TOP_SPEC_SECTION_DIRS | frozenset(
    {
        "systems",
        "clients",
        "containers",
        "components",
        "contracts",
        "capabilities",
        "screens",
        "flows",
        "archive",
    }
)


def infer_entity_type_from_path(rel_path: str | Path) -> tuple[str, str, str] | None:
    """Infer (prefix, doc_type, inferred_entity_id) from a specification file path."""
    clean_p = str(rel_path or "").strip().replace("\\", "/")
    while clean_p.startswith("./"):
        clean_p = clean_p[2:]
    if not clean_p:
        return None

    raw_parts = [p for p in Path(clean_p).parts if p not in ("", "/", "\\", ".")]
    if not raw_parts:
        return None

    dir_lowers = [p.lower() for p in raw_parts[:-1]]
    spec_root_idx = -1
    if dir_lowers and dir_lowers[0] not in _TOP_SPEC_SECTION_DIRS:
        for idx, seg in enumerate(dir_lowers):
            if seg not in ("eidos", ".spec"):
                continue
            if idx > 0 and dir_lowers[idx - 1] in _SPEC_SLUG_PARENT_DIRS:
                continue
            if idx + 1 < len(dir_lowers) and dir_lowers[idx + 1] in _TOP_SPEC_SECTION_DIRS:
                spec_root_idx = idx
                break
            if idx + 1 == len(dir_lowers) and not any(
                dir_lowers[j] in ("design", "domains", "architecture")
                and j + 1 < idx
                and dir_lowers[j + 1] in ("systems", "clients", "containers", "components", "contracts", "capabilities")
                for j in range(idx)
            ):
                spec_root_idx = idx
                break

    if spec_root_idx >= 0:
        spec_parts = raw_parts[spec_root_idx + 1 :]
    else:
        spec_parts = raw_parts
        if len(spec_parts) > 1 and spec_parts[0].lower() not in _TOP_SPEC_SECTION_DIRS:
            for idx in range(len(spec_parts) - 2, -1, -1):
                if idx > 0 and spec_parts[idx - 1].lower() in _SPEC_SLUG_PARENT_DIRS:
                    continue
                if spec_parts[idx].lower() in _TOP_SPEC_SECTION_DIRS:
                    spec_parts = spec_parts[idx:]
                    break

    if not spec_parts:
        return None

    stem_upper = Path(spec_parts[-1]).stem.upper()
    parent_upper = spec_parts[-2].upper() if len(spec_parts) >= 2 else ""
    dir_parts = [p.lower() for p in spec_parts[:-1]]

    if dir_parts:
        top = dir_parts[0]
        sub = dir_parts[1:]
        direct_pfx = _DIRECT_TOP_SECTION_PREFIXES.get(top)
        if direct_pfx is not None:
            return _prefixed_entity_tuple(direct_pfx, stem_upper)
        if top == "domains":
            if "capabilities" in sub[1:] or (sub == ["capabilities"] and stem_upper != "DOMAIN"):
                return _prefixed_entity_tuple("CAP-", stem_upper)
            dom_tok = (
                parent_upper if stem_upper == "DOMAIN" and parent_upper and parent_upper != "DOMAINS" else stem_upper
            )
            return _prefixed_entity_tuple("DOM-", dom_tok)
        if top == "architecture":
            return _infer_architecture_subdir(sub, stem_upper) or _prefixed_entity_tuple("ARCH-", stem_upper)
        if top == "design":
            design_hit = _infer_design_subdir(sub, stem_upper, parent_upper)
            if design_hit is not None:
                return design_hit
        else:
            sub_hit = _infer_from_subdir_segments(dir_parts, stem_upper, parent_upper)
            if sub_hit is not None:
                return sub_hit

    if stem_upper == "SYSTEM":
        return ("SYS-", "product/system", "SYS-SYSTEM")
    if stem_upper == "SECURITY" and not dir_parts:
        return ("SEC-", "tech/security", "SEC-SECURITY")

    p_meta = resolve_entity_prefix_meta(stem_upper)
    if p_meta is not None:
        return p_meta[0], p_meta[2], stem_upper
    if stem_upper.startswith("DLT-"):
        return ("DLT-", "delta/mutation", stem_upper)
    return None


def _coerce_opt_str(val: Any) -> str | None:
    if isinstance(val, (str, int, float)) and not isinstance(val, bool):
        stripped = str(val).strip()
        return stripped if stripped else None
    return None


def _coerce_req_str(val: Any) -> str:
    if isinstance(val, (str, int, float)) and not isinstance(val, bool):
        return str(val).strip()
    return ""


def _coerce_str_list(val: Any) -> list[str]:
    if not isinstance(val, list):
        return []
    return [s for item in val if (s := _coerce_opt_str(item)) is not None]


def _filter_typed_list(val: Any, allowed_types: type | tuple[type, ...]) -> list[Any]:
    if not isinstance(val, list):
        return []
    return [item for item in val if isinstance(item, allowed_types)]


def _stringify_dict_keys(data: dict[Any, Any]) -> dict[str, Any]:
    """Coerce non-string YAML mapping keys (int/bool/None) to str without overwriting existing str keys."""
    out: dict[str, Any] = {}
    for k, v in data.items():
        if isinstance(k, str):
            out[k] = v
        else:
            sk = "" if k is None else str(k)
            out.setdefault(sk, v)
    return out


class _SpecBaseModel(BaseModel):
    """Base Pydantic model for Eidos specification domain models."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def _coerce_mapping_keys(cls, data: Any) -> Any:
        if isinstance(data, dict) and any(not isinstance(k, str) for k in data):
            return _stringify_dict_keys(data)
        return data


class RejectedAlternativeModel(_SpecBaseModel):
    """Typed architectural rejected alternative."""

    option: str = ""
    reason_rejected: str = ""

    @model_validator(mode="before")
    @classmethod
    def _normalize_input(cls, data: Any) -> dict[str, Any]:
        if isinstance(data, str):
            return {"option": data.strip(), "reason_rejected": ""}
        if not isinstance(data, dict):
            return {}
        raw = dict(data)
        raw["option"] = _coerce_req_str(raw.get("option"))
        raw["reason_rejected"] = _coerce_req_str(raw.get("reason_rejected"))
        return raw


class DecisionModel(_SpecBaseModel):
    """Typed architectural decision model (DEC-*)."""

    id: str = ""
    title: str = ""
    decision: str = ""
    rationale: str = ""
    rejected_alternatives: list[RejectedAlternativeModel] = Field(default_factory=list)
    graduated_from: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_input(cls, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        raw = dict(data)
        for req_k in ("id", "title", "decision", "rationale"):
            raw[req_k] = _coerce_req_str(raw.get(req_k))
        if "graduated_from" in raw:
            raw["graduated_from"] = _coerce_opt_str(raw.get("graduated_from"))
        raw["rejected_alternatives"] = _filter_typed_list(
            raw.get("rejected_alternatives"), (dict, str, RejectedAlternativeModel)
        )
        return raw


class InvariantModel(_SpecBaseModel):
    """Typed capability/policy/container/component invariant model (INV-*)."""

    id: str = ""
    rule: str = ""
    test_binding: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_input(cls, data: Any) -> dict[str, Any]:
        if isinstance(data, str):
            return {"id": data.strip(), "rule": ""}
        if not isinstance(data, dict):
            return {}
        raw = dict(data)
        raw["id"] = _coerce_req_str(raw.get("id"))
        raw["rule"] = _coerce_req_str(raw.get("rule"))
        if "test_binding" in raw:
            raw["test_binding"] = _coerce_opt_str(raw.get("test_binding"))
        return raw

    def effective_test_binding(self) -> str:
        """Return normalized test_binding string."""
        return str(self.test_binding or "").strip()


class CapabilityTechnicalModel(_SpecBaseModel):
    """Typed capability technical binding section."""

    containers: list[str] = Field(default_factory=list)
    components: list[str] = Field(default_factory=list)
    contracts: list[str] = Field(default_factory=list)
    invariants: list[InvariantModel] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _normalize_input(cls, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        raw = dict(data)
        for k in ("containers", "components", "contracts"):
            raw[k] = _coerce_str_list(raw.get(k))
        raw["invariants"] = _filter_typed_list(raw.get("invariants"), (dict, str, InvariantModel))
        return raw


class DeltaIntentModel(_SpecBaseModel):
    """Typed SpecDelta intent metadata."""

    kind: str | None = None
    motivation: str | None = None
    bug_classification: str | None = None
    severity: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_input(cls, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        raw = dict(data)
        for opt_k in ("kind", "motivation", "bug_classification", "severity"):
            if opt_k in raw:
                raw[opt_k] = _coerce_opt_str(raw.get(opt_k))
        return raw


class DeltaMutationModel(_SpecBaseModel):
    """Typed composable SpecDelta mutation entry."""

    operation: str = ""
    target: str = ""
    title: str | None = None
    details: str | None = None
    expect: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _normalize_input(cls, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        raw = dict(data)
        raw["operation"] = _coerce_req_str(raw.get("operation"))
        raw["target"] = _coerce_req_str(raw.get("target"))
        for opt_k in ("title", "details"):
            if opt_k in raw:
                raw[opt_k] = _coerce_opt_str(raw.get(opt_k))
        exp = raw.get("expect")
        raw["expect"] = _stringify_dict_keys(exp) if isinstance(exp, dict) else {}
        return raw


class ImportBoundaryRuleModel(_SpecBaseModel):
    """Typed allow/deny import boundary rule for C4 containers, components, or tiers."""

    allow: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _normalize_input(cls, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        raw = dict(data)
        for k in ("allow", "deny"):
            raw[k] = _coerce_str_list(raw.get(k))
        return raw


class RatchetBaselineEntryModel(_SpecBaseModel):
    """Typed brownfield import-ratchet ceiling entry on ARCH-*.import_boundaries."""

    source: str = ""
    target: str = ""
    max_imports: int = 1
    reason: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_input(cls, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        raw = dict(data)
        raw["source"] = _coerce_req_str(raw.get("source"))
        raw["target"] = _coerce_req_str(raw.get("target"))
        mi = raw.get("max_imports")
        raw["max_imports"] = int(mi) if isinstance(mi, int) and not isinstance(mi, bool) else 1
        if "reason" in raw:
            raw["reason"] = _coerce_opt_str(raw.get("reason"))
        return raw


class ArchitectureImportBoundariesModel(_SpecBaseModel):
    """Typed system-wide executable import boundary governance model on ARCH-*."""

    tier_rules: dict[str, ImportBoundaryRuleModel] = Field(default_factory=dict)
    enforce_declared_containers: bool = False
    ratchet_baseline: list[RatchetBaselineEntryModel] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _normalize_input(cls, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        raw = dict(data)
        tr = raw.get("tier_rules")
        if isinstance(tr, dict):
            raw["tier_rules"] = {
                sk: v
                for k, v in _stringify_dict_keys(tr).items()
                if (sk := k.strip()) and isinstance(v, (dict, ImportBoundaryRuleModel))
            }
        else:
            raw["tier_rules"] = {}
        raw["enforce_declared_containers"] = bool(raw.get("enforce_declared_containers", False))
        raw["ratchet_baseline"] = _filter_typed_list(raw.get("ratchet_baseline"), (dict, RatchetBaselineEntryModel))
        return raw


class OperatingEnvelopeModel(_SpecBaseModel):
    """Typed operating envelope model on tech/security (SEC-*)."""

    deployment_model: list[str] = Field(default_factory=list)
    privilege_model: str = ""
    multi_tenant: bool | None = None
    network_exposure: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_input(cls, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        raw = dict(data)
        raw["deployment_model"] = _coerce_str_list(raw.get("deployment_model"))
        raw["privilege_model"] = _coerce_req_str(raw.get("privilege_model"))
        if "multi_tenant" in raw:
            mt = raw.get("multi_tenant")
            raw["multi_tenant"] = mt if isinstance(mt, bool) else None
        if "network_exposure" in raw:
            raw["network_exposure"] = _coerce_opt_str(raw.get("network_exposure"))
        return raw


class TrustedAssumptionModel(_SpecBaseModel):
    """Typed explicit trust assumption model (TRUST-*) on tech/security."""

    id: str = ""
    subject: str = ""
    precondition: str = ""
    scope: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _normalize_input(cls, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        raw = dict(data)
        for req_k in ("id", "subject", "precondition"):
            raw[req_k] = _coerce_req_str(raw.get(req_k))
        raw["scope"] = _coerce_str_list(raw.get("scope"))
        return raw


class TrustBoundaryModel(_SpecBaseModel):
    """Typed in-scope trust boundary model (TB-*) on tech/security."""

    id: str = ""
    title: str = ""
    untrusted_inputs: list[str] = Field(default_factory=list)
    targets: list[str] = Field(default_factory=list)
    controls: str = ""
    policies: list[str] = Field(default_factory=list)
    invariants: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _normalize_input(cls, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        raw = dict(data)
        for req_k in ("id", "title", "controls"):
            raw[req_k] = _coerce_req_str(raw.get(req_k))
        for list_k in ("untrusted_inputs", "targets", "policies", "invariants"):
            raw[list_k] = _coerce_str_list(raw.get(list_k))
        return raw


class OutOfScopeThreatModel(_SpecBaseModel):
    """Typed out-of-scope threat class model (OOS-*) on tech/security."""

    id: str = ""
    threat: str = ""
    reason: str = ""
    delegated_to: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_input(cls, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        raw = dict(data)
        for req_k in ("id", "threat", "reason"):
            raw[req_k] = _coerce_req_str(raw.get(req_k))
        if "delegated_to" in raw:
            raw["delegated_to"] = _coerce_opt_str(raw.get("delegated_to"))
        return raw


_FRONTMATTER_SCALAR_KEYS = (
    "id",
    "type",
    "title",
    "status",
    "version",
    "domain",
    "tier",
    "container",
    "container_type",
    "runtime",
    "protocol",
    "custom_protocol",
    "specification_file",
    "category",
    "severity",
)


class FrontmatterModel(_SpecBaseModel):
    """Typed Pydantic frontmatter domain model for living specifications (CMP-DOMAIN-MODELS)."""

    id: str | None = None
    type: str | None = None
    title: str | None = None
    status: str | None = None
    version: str | None = None
    domain: str | None = None
    tier: str | None = None
    container: str | None = None
    container_type: str | None = None
    runtime: str | None = None
    protocol: str | None = None
    custom_protocol: str | None = None
    specification_file: str | None = None
    category: str | None = None
    severity: str | None = None
    source_path: list[str] | str | None = None
    import_boundary: ImportBoundaryRuleModel | None = None
    import_boundaries: ArchitectureImportBoundariesModel | None = None
    operating_envelope: OperatingEnvelopeModel | None = None
    trusted: list[TrustedAssumptionModel] = Field(default_factory=list)
    trust_boundaries: list[TrustBoundaryModel] = Field(default_factory=list)
    out_of_scope: list[OutOfScopeThreatModel] = Field(default_factory=list)
    technical: CapabilityTechnicalModel = Field(default_factory=CapabilityTechnicalModel)
    intent: DeltaIntentModel | None = None
    mutations: list[DeltaMutationModel] = Field(default_factory=list)
    decisions: list[DecisionModel] = Field(default_factory=list)
    invariants: list[InvariantModel] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _normalize_input(cls, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        raw = dict(data)
        for scalar_key in _FRONTMATTER_SCALAR_KEYS:
            if scalar_key in raw:
                raw[scalar_key] = _coerce_opt_str(raw.get(scalar_key))
        if "source_path" in raw:
            pval = raw.get("source_path")
            if isinstance(pval, list):
                raw["source_path"] = _coerce_str_list(pval)
            elif _coerce_opt_str(pval) is not None:
                raw["source_path"] = _coerce_opt_str(pval)
            else:
                raw["source_path"] = None
        if "technical" in raw:
            tech_raw = raw.get("technical")
            raw["technical"] = tech_raw if isinstance(tech_raw, (dict, CapabilityTechnicalModel)) else {}
        if "import_boundary" in raw:
            ib_raw = raw.get("import_boundary")
            raw["import_boundary"] = ib_raw if isinstance(ib_raw, (dict, ImportBoundaryRuleModel)) else None
        if "import_boundaries" in raw:
            ibs_raw = raw.get("import_boundaries")
            raw["import_boundaries"] = (
                ibs_raw if isinstance(ibs_raw, (dict, ArchitectureImportBoundariesModel)) else None
            )
        if "operating_envelope" in raw:
            oe_raw = raw.get("operating_envelope")
            raw["operating_envelope"] = oe_raw if isinstance(oe_raw, (dict, OperatingEnvelopeModel)) else None
        if "trusted" in raw:
            raw["trusted"] = _filter_typed_list(raw.get("trusted"), (dict, TrustedAssumptionModel))
        if "trust_boundaries" in raw:
            raw["trust_boundaries"] = _filter_typed_list(raw.get("trust_boundaries"), (dict, TrustBoundaryModel))
        if "out_of_scope" in raw:
            raw["out_of_scope"] = _filter_typed_list(raw.get("out_of_scope"), (dict, OutOfScopeThreatModel))
        if "intent" in raw:
            intent_raw = raw.get("intent")
            raw["intent"] = intent_raw if isinstance(intent_raw, (dict, DeltaIntentModel)) else None
        if "mutations" in raw:
            raw["mutations"] = _filter_typed_list(raw.get("mutations"), (dict, DeltaMutationModel))
        if "decisions" in raw:
            raw["decisions"] = _filter_typed_list(raw.get("decisions"), (dict, DecisionModel))
        if "invariants" in raw:
            raw["invariants"] = _filter_typed_list(raw.get("invariants"), (dict, str, InvariantModel))
        return raw

    def source_paths(self) -> list[str]:
        """Return normalized list of top-level source_path strings."""
        if isinstance(self.source_path, str) and self.source_path.strip():
            return [self.source_path.strip()]
        if isinstance(self.source_path, list):
            return list(dict.fromkeys(str(p).strip() for p in self.source_path if str(p).strip()))
        return []

    def effective_domain(self) -> str:
        """Return normalized domain string."""
        return str(self.domain or "").strip()

    def all_invariants(self) -> list[InvariantModel]:
        """Return all invariants declared at top level or under technical.invariants."""
        collected: list[InvariantModel] = [inv for inv in self.invariants if inv.id]
        if self.technical and self.technical.invariants:
            collected.extend(inv for inv in self.technical.invariants if inv.id)
        return collected

    def all_decisions(self) -> list[DecisionModel]:
        """Return all architectural decisions declared at top level."""
        return list(self.decisions)


@dataclass
class SpecDocument:
    """Represents a parsed Markdown specification document with its YAML frontmatter metadata."""

    file_path: Path
    frontmatter: dict[str, Any]
    body: str
    doc_type: str
    doc_id: str
    schema_ref: str | None = None
    title: str | None = None
    errors: list[str] = field(default_factory=list)
    _model: FrontmatterModel | None = None

    @property
    def parse_errors(self) -> list[str]:
        return self.errors

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0

    def as_model(self) -> FrontmatterModel:
        """Return the frontmatter parsed into a typed Pydantic FrontmatterModel with fault-tolerant coercion."""
        if self._model is None:
            try:
                self._model = FrontmatterModel.model_validate(self.frontmatter or {})
            except ValidationError:
                self._model = FrontmatterModel.model_construct()
        return self._model

    @property
    def model(self) -> FrontmatterModel:
        """Convenience property returning the typed Pydantic FrontmatterModel."""
        return self.as_model()


class _SchemaErrorsMap(dict[str, list[str]]):
    """Repo-relative schema error mapping with fallback .get() lookup for resolved Path strings."""

    def get(self, key: Any, default: Any = None, /) -> Any:
        if key in self:
            return self[key]
        if isinstance(key, str) and ("/" in key or "\\" in key):
            norm = key.replace("\\", "/")
            if norm.startswith("/") or (len(norm) > 2 and norm[1] == ":"):
                for k, v in self.items():
                    if k and not k.startswith("/") and norm.endswith(f"/{k}"):
                        return v
        return default


@dataclass
class ValidationReport:
    """Consolidated validation report for all specifications in a repository."""

    documents: list[SpecDocument] = field(default_factory=list)
    schema_errors: dict[str, list[str]] = field(default_factory=_SchemaErrorsMap)
    broken_references: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    entity_index: dict[str, SpecDocument] = field(default_factory=dict)

    @property
    def total_docs(self) -> int:
        return len(self.documents)

    @property
    def valid_docs(self) -> int:
        return len([d for d in self.documents if d.is_valid])

    @property
    def invalid_docs(self) -> int:
        return self.total_docs - self.valid_docs

    @property
    def is_clean(self) -> bool:
        return self.invalid_docs == 0 and len(self.broken_references) == 0 and len(self.schema_errors) == 0
