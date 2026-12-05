"""Core domain models for Eidos specifications."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

ENTITY_PREFIX_REGISTRY: dict[str, tuple[str, str, str | None]] = {
    "SYS-": ("system", "product/system", "product/system.schema.yaml"),
    "ARCH-": ("architecture", "tech/architecture", "tech/architecture.schema.yaml"),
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
    for idx, seg in enumerate(dir_lowers):
        if seg in ("eidos", ".spec") and (idx + 1 == len(dir_lowers) or dir_lowers[idx + 1] in _TOP_SPEC_SECTION_DIRS):
            spec_root_idx = idx
            break
    if spec_root_idx < 0:
        for idx in range(len(dir_lowers) - 1, -1, -1):
            if dir_lowers[idx] in ("eidos", ".spec"):
                spec_root_idx = idx
                break

    if spec_root_idx >= 0:
        spec_parts = raw_parts[spec_root_idx + 1 :]
    else:
        spec_parts = raw_parts
        if len(spec_parts) > 1 and spec_parts[0].lower() not in _TOP_SPEC_SECTION_DIRS:
            for idx in range(len(spec_parts) - 2, -1, -1):
                if idx > 0 and spec_parts[idx - 1].lower() in ("domains", "systems", "clients"):
                    continue
                if spec_parts[idx].lower() in _TOP_SPEC_SECTION_DIRS:
                    spec_parts = spec_parts[idx:]
                    break

    if not spec_parts:
        return None

    stem_upper = Path(spec_parts[-1]).stem.upper()
    parent_upper = spec_parts[-2].upper() if len(spec_parts) >= 2 else ""
    dir_parts = [p.lower() for p in spec_parts[:-1]]

    def _prefixed(pfx: str, token: str) -> tuple[str, str, str]:
        return pfx, ENTITY_PREFIX_REGISTRY[pfx][1], token if token.startswith(pfx) else f"{pfx}{token}"

    if dir_parts:
        top = dir_parts[0]
        sub = dir_parts[1:]
        if top == "memory":
            return _prefixed("MEM-", stem_upper)
        if top == "domains":
            if "capabilities" in sub:
                return _prefixed("CAP-", stem_upper)
            dom_tok = (
                parent_upper if stem_upper == "DOMAIN" and parent_upper and parent_upper != "DOMAINS" else stem_upper
            )
            return _prefixed("DOM-", dom_tok)
        if top == "design":
            if "systems" in sub and "components" in sub:
                return _prefixed("UIC-", stem_upper)
            if "systems" in sub:
                ds_tok = (
                    parent_upper
                    if stem_upper == "SYSTEM" and parent_upper and parent_upper != "SYSTEMS"
                    else stem_upper
                )
                return _prefixed("DS-", ds_tok)
            if "screens" in sub:
                return _prefixed("SCR-", stem_upper)
            if "flows" in sub:
                return _prefixed("FLOW-", stem_upper)
            if "clients" in sub:
                clt_tok = (
                    parent_upper
                    if stem_upper == "CLIENT" and parent_upper and parent_upper != "CLIENTS"
                    else stem_upper
                )
                return _prefixed("CLT-", clt_tok)
        if top == "architecture":
            if "components" in sub:
                return _prefixed("CMP-", stem_upper)
            if "containers" in sub:
                return _prefixed("CNT-", stem_upper)
            if "contracts" in sub:
                return _prefixed("CTR-", stem_upper)
            return _prefixed("ARCH-", stem_upper)
        if top == "policies":
            return _prefixed("POL-", stem_upper)
        if top == "personas":
            return _prefixed("PER-", stem_upper)
        if top == "explorations":
            return _prefixed("EXP-", stem_upper)
        if top == "deltas":
            return _prefixed("DLT-", stem_upper)

        if "systems" in dir_parts and "components" in dir_parts:
            return _prefixed("UIC-", stem_upper)
        if "systems" in dir_parts:
            ds_tok = (
                parent_upper if stem_upper == "SYSTEM" and parent_upper and parent_upper != "SYSTEMS" else stem_upper
            )
            return _prefixed("DS-", ds_tok)
        if "screens" in dir_parts:
            return _prefixed("SCR-", stem_upper)
        if "flows" in dir_parts:
            return _prefixed("FLOW-", stem_upper)
        if "clients" in dir_parts:
            clt_tok = (
                parent_upper if stem_upper == "CLIENT" and parent_upper and parent_upper != "CLIENTS" else stem_upper
            )
            return _prefixed("CLT-", clt_tok)
        if "components" in dir_parts:
            return _prefixed("CMP-", stem_upper)
        if "containers" in dir_parts:
            return _prefixed("CNT-", stem_upper)
        if "contracts" in dir_parts:
            return _prefixed("CTR-", stem_upper)
        if "capabilities" in dir_parts:
            return _prefixed("CAP-", stem_upper)

    if stem_upper == "SYSTEM":
        return ("SYS-", "product/system", "SYS-SYSTEM")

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


class _SpecBaseModel(BaseModel):
    """Base Pydantic model for Eidos specification domain models."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)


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
        alts = raw.get("rejected_alternatives")
        raw["rejected_alternatives"] = (
            [a for a in alts if isinstance(a, (dict, str, RejectedAlternativeModel))] if isinstance(alts, list) else []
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
        cnts = raw.get("containers")
        raw["containers"] = [str(c).strip() for c in cnts if _coerce_opt_str(c)] if isinstance(cnts, list) else []
        cmps = raw.get("components")
        raw["components"] = [str(c).strip() for c in cmps if _coerce_opt_str(c)] if isinstance(cmps, list) else []
        ctrs = raw.get("contracts")
        raw["contracts"] = [str(c).strip() for c in ctrs if _coerce_opt_str(c)] if isinstance(ctrs, list) else []
        invs = raw.get("invariants")
        raw["invariants"] = (
            [i for i in invs if isinstance(i, (dict, str, InvariantModel))] if isinstance(invs, list) else []
        )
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
        raw["expect"] = dict(exp) if isinstance(exp, dict) else {}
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
            vals = raw.get(k)
            raw[k] = [str(v).strip() for v in vals if _coerce_opt_str(v)] if isinstance(vals, list) else []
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
                str(k).strip(): v
                for k, v in tr.items()
                if str(k).strip() and isinstance(v, (dict, ImportBoundaryRuleModel))
            }
        else:
            raw["tier_rules"] = {}
        raw["enforce_declared_containers"] = bool(raw.get("enforce_declared_containers", False))
        rb = raw.get("ratchet_baseline")
        raw["ratchet_baseline"] = (
            [r for r in rb if isinstance(r, (dict, RatchetBaselineEntryModel))] if isinstance(rb, list) else []
        )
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
                raw["source_path"] = [str(p).strip() for p in pval if _coerce_opt_str(p)]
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
        if "intent" in raw:
            intent_raw = raw.get("intent")
            raw["intent"] = intent_raw if isinstance(intent_raw, (dict, DeltaIntentModel)) else None
        if "mutations" in raw:
            muts_raw = raw.get("mutations")
            raw["mutations"] = (
                [m for m in muts_raw if isinstance(m, (dict, DeltaMutationModel))] if isinstance(muts_raw, list) else []
            )
        if "decisions" in raw:
            decs_raw = raw.get("decisions")
            raw["decisions"] = (
                [d for d in decs_raw if isinstance(d, (dict, DecisionModel))] if isinstance(decs_raw, list) else []
            )
        if "invariants" in raw:
            invs_raw = raw.get("invariants")
            raw["invariants"] = (
                [i for i in invs_raw if isinstance(i, (dict, str, InvariantModel))]
                if isinstance(invs_raw, list)
                else []
            )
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
    """Represents a parsed AsciiDoc document with its YAML frontmatter metadata."""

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
