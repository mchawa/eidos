"""ArchitecturalContextSlice and TieredContextSlice models, entity projections, and budget-cache facade (CMP-TIERED-CONTEXT-COMPRESSOR)."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

import orjson

from eidos.core.index.context.render import (
    _EXPANDED_REASON_PREFIXES as _EXPANDED_REASON_PREFIXES,
)
from eidos.core.index.context.render import (
    _QUERY_ECHO_COMPACT_LIMITS as _QUERY_ECHO_COMPACT_LIMITS,
)
from eidos.core.index.context.render import (
    _QUERY_ECHO_LIMITS as _QUERY_ECHO_LIMITS,
)
from eidos.core.index.context.render import (
    _STRUCTURAL_STRIP_TABLE as _STRUCTURAL_STRIP_TABLE,
)
from eidos.core.index.context.render import (
    COCHANGE_TIER_CAPS as COCHANGE_TIER_CAPS,
)
from eidos.core.index.context.render import (
    TIER_TOKEN_BUDGETS as TIER_TOKEN_BUDGETS,
)
from eidos.core.index.context.render import (
    _clip_text as _clip_text,
)
from eidos.core.index.context.render import (
    _resolve_decision_render_policy as _resolve_decision_render_policy,
)
from eidos.core.index.context.render import (
    collect_component_decisions as collect_component_decisions,
)
from eidos.core.index.context.render import (
    enforce_token_budget as enforce_token_budget,
)
from eidos.core.index.context.render import (
    estimate_text_tokens as estimate_text_tokens,
)
from eidos.core.index.context.render import (
    format_decisions_markdown as format_decisions_markdown,
)
from eidos.core.index.context.render import (
    project_query as project_query,
)
from eidos.core.index.context.render import (
    project_source_path as project_source_path,
)
from eidos.core.index.context.render import (
    project_tiered_slice_dict as project_tiered_slice_dict,
)
from eidos.core.index.context.render import (
    prune_matched_reasons as prune_matched_reasons,
)
from eidos.core.index.context.render import (
    render_slice_markdown as render_slice_markdown,
)
from eidos.core.workspace.project import normalize_rel_path

STOP_WORDS = {
    "a",
    "about",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "how",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "that",
    "the",
    "this",
    "to",
    "was",
    "what",
    "when",
    "where",
    "which",
    "with",
}


def _tokenize_text(text: str) -> set[str]:
    """Extract lowercased semantic keywords from a text string."""
    words = re.findall(r"[A-Za-z0-9_-]{3,}", text.lower())
    return {w for w in words if w not in STOP_WORDS}


@dataclass
class ArchitecturalContextSlice:
    """Compact architectural subgraph slice containing relevant entities and invariants."""

    query: dict[str, Any] = field(default_factory=dict)
    components: list[dict[str, Any]] = field(default_factory=list)
    contracts: list[dict[str, Any]] = field(default_factory=list)
    capabilities: list[dict[str, Any]] = field(default_factory=list)
    invariants: list[dict[str, Any]] = field(default_factory=list)
    policies: list[dict[str, Any]] = field(default_factory=list)
    memories: list[dict[str, Any]] = field(default_factory=list)
    security: dict[str, Any] | None = None
    co_changed_files: list[dict[str, Any]] = field(default_factory=list)
    matched_reasons: dict[str, list[str]] = field(default_factory=dict)
    provenance_tags: dict[str, dict[str, str]] = field(default_factory=dict)
    tier: str = "guardrails"  # "anchor" | "guardrails" | "deep"
    query_latency_ms: float = 0.0
    token_estimate: int = 0

    def _is_secondary_dependency(self, cid: str) -> bool:
        return self.matched_reasons.get(cid) == ["Internal dependency"]

    def to_dict(self) -> dict[str, Any]:
        """Convert slice to dictionary (omitting empty co_changed_files and absent security)."""
        payload = asdict(self)
        if not payload.get("co_changed_files"):
            payload.pop("co_changed_files", None)
        if payload.get("security") is None:
            payload.pop("security", None)
        return payload

    def to_json(self, indent: int = 2) -> str:
        """Serialize slice to JSON."""
        option = orjson.OPT_INDENT_2 if indent else 0
        return orjson.dumps(self.to_dict(), option=option).decode("utf-8")

    def _project_query(self) -> dict[str, Any]:
        """Return query metadata projected for Markdown/JSON rendering."""
        return dict(self.query) if isinstance(self.query, dict) else {}

    def to_markdown(self) -> str:
        """Render a clean, token-efficient Markdown representation formatted for the requested tier."""
        return render_slice_markdown(self)


@dataclass
class TieredContextSlice(ArchitecturalContextSlice):
    """Token-budgeted architectural slice matching a query, extending ArchitecturalContextSlice."""

    _compact_decisions: bool = False
    _compact_primary_decisions: bool = False
    _compact_prose: bool = False
    _compact_metadata: bool = False
    _drop_anchor_decisions: bool = False
    _compact_memories: bool = False
    _compact_security: bool = False
    _compact_query: bool = False
    _compact_reasons: bool = False
    _compact_source_paths: int = 0

    _STRUCTURAL_STRIP_TABLE = _STRUCTURAL_STRIP_TABLE
    _EXPANDED_REASON_PREFIXES = _EXPANDED_REASON_PREFIXES

    def _project_query(self) -> dict[str, Any]:
        """Bound echoed query.files and query.task so caller inputs never overflow tier token budgets."""
        return project_query(self)

    @staticmethod
    def _clip(text: str, limit: int) -> str:
        return _clip_text(text, limit)

    @classmethod
    def _compact_summary(cls, text: str, limit: int = 120) -> str:
        first_line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
        if ". " in first_line:
            first_sentence = first_line.split(". ", 1)[0].rstrip(".") + "."
            if len(first_sentence) <= limit:
                return first_sentence
        return cls._clip(first_line, limit)

    def _project_decisions(
        self,
        decisions: list[dict[str, Any]],
        *,
        compact: bool = False,
        compact_tail: bool = False,
        is_primary: bool = True,
    ) -> list[dict[str, Any]]:
        projected: list[dict[str, Any]] = []
        heavy_primary_guardrails = (
            self.tier == "guardrails" and self._compact_primary_decisions and is_primary and len(decisions) > 3
        )
        if self.tier == "anchor" and self._compact_decisions:
            max_decs = 1
        elif self.tier == "anchor" and self._compact_prose:
            max_decs = 2
        elif self.tier == "guardrails" and self._compact_prose and compact and not is_primary:
            max_decs = 1
        elif (self.tier == "guardrails" and self._compact_decisions and is_primary) or heavy_primary_guardrails:
            max_decs = 2
        elif self.tier == "guardrails" and self._compact_primary_decisions and is_primary:
            max_decs = 3
        elif self.tier == "deep" and self._compact_primary_decisions and is_primary and len(decisions) > 7:
            max_decs = 7
        else:
            max_decs = len(decisions)
        for dec_idx, d in enumerate(decisions[:max_decs]):
            if not isinstance(d, dict):
                continue
            dtext = str(d.get("decision", "") or "")
            use_compact_entry = (
                self.tier == "anchor" or compact or self._compact_decisions or (compact_tail and dec_idx > 0)
            )
            if use_compact_entry:
                short_dtext = self._compact_summary(dtext, 55 if self._compact_prose else 120)
                opt_limit = 45 if self._compact_prose else 60
                max_anchor_alts = (
                    0
                    if (
                        (self.tier == "anchor" and self._compact_decisions)
                        or ((compact or compact_tail) and self.tier == "guardrails" and self._compact_prose)
                    )
                    else (1 if self._compact_prose else 2)
                )
                alts = [
                    {"option": self._clip(str(a.get("option")).strip(), opt_limit)}
                    for a in (d.get("rejected_alternatives") or [])[:max_anchor_alts]
                    if isinstance(a, dict) and a.get("option")
                ]
                entry: dict[str, Any] = {
                    "id": d.get("id", ""),
                    "title": d.get("title", ""),
                    "decision": short_dtext,
                }
                if alts:
                    entry["rejected_alternatives"] = alts
                projected.append(entry)
            elif self.tier == "guardrails":
                entry = {
                    "id": d.get("id", ""),
                    "title": d.get("title", ""),
                    "decision": self._compact_summary(dtext, 90) if self._compact_prose else self._clip(dtext, 140),
                }
                if not (self._compact_prose and dec_idx > 0):
                    if d.get("graduated_from"):
                        entry["graduated_from"] = d["graduated_from"]
                    if d.get("rationale"):
                        rat = str(d["rationale"])
                        entry["rationale"] = (
                            self._compact_summary(rat, 85) if self._compact_prose else self._clip(rat, 140)
                        )
                    if d.get("rejected_alternatives"):
                        max_alts = 1 if self._compact_prose else 2
                        entry["rejected_alternatives"] = [
                            {
                                "option": self._clip(str(a.get("option", "")), 65 if self._compact_prose else 80),
                                "reason_rejected": (
                                    self._compact_summary(str(a.get("reason_rejected", "")), 65)
                                    if self._compact_prose
                                    else self._clip(str(a.get("reason_rejected", "")), 100)
                                ),
                            }
                            for a in (d.get("rejected_alternatives") or [])[:max_alts]
                            if isinstance(a, dict) and a.get("option")
                        ]
                projected.append(entry)
            else:
                entry = {
                    "id": d.get("id", ""),
                    "title": d.get("title", ""),
                    "decision": self._compact_summary(dtext, 160) if self._compact_prose else dtext,
                }
                if d.get("graduated_from"):
                    entry["graduated_from"] = d["graduated_from"]
                if d.get("rationale"):
                    rat = str(d["rationale"])
                    entry["rationale"] = self._compact_summary(rat, 140) if self._compact_prose else d["rationale"]
                if d.get("rejected_alternatives"):
                    entry["rejected_alternatives"] = [
                        {
                            "option": a.get("option", ""),
                            "reason_rejected": (
                                self._compact_summary(str(a.get("reason_rejected", "")), 100)
                                if self._compact_prose
                                else a.get("reason_rejected", "")
                            ),
                        }
                        for a in (d.get("rejected_alternatives") or [])
                        if isinstance(a, dict) and a.get("option")
                    ]
                projected.append(entry)
        return projected

    def _project_component(self, comp: dict[str, Any], index_in_slice: int = 0) -> dict[str, Any]:
        cid = comp.get("id", "")
        title = comp.get("title", cid)
        out: dict[str, Any] = {
            "id": cid,
            "title": title,
        }
        is_secondary = self._is_secondary_dependency(cid)
        if self.tier == "anchor":
            base_keys: tuple[str, ...] = ("type", "container_type", "runtime", "source_path", "domain", "container")
        elif is_secondary and self._compact_decisions:
            base_keys = ("type", "container")
        elif is_secondary and self._compact_prose:
            base_keys = ("type", "container", "file_path")
        elif is_secondary and len(self.components) > 4:
            base_keys = ("type", "source_path", "domain", "container", "file_path")
        else:
            base_keys = (
                "type",
                "container_type",
                "runtime",
                "source_path",
                "domain",
                "container",
                "file_path",
            )
        for base_key in base_keys:
            if comp.get(base_key):
                out[base_key] = (
                    project_source_path(comp[base_key], tier=self.tier, compact_level=self._compact_source_paths)
                    if base_key == "source_path"
                    else comp[base_key]
                )

        compact_comp = self._compact_decisions and index_in_slice > 0
        if self.tier in ("guardrails", "deep") and not compact_comp and not (is_secondary and len(self.components) > 3):
            if not self._compact_metadata and not is_secondary:
                if comp.get("domain_path") and not (self._compact_prose and index_in_slice > 0):
                    out["domain_path"] = comp["domain_path"]
                if comp.get("design") and not (self._compact_prose and index_in_slice > 0):
                    out["design"] = comp["design"]
            raw_contracts = comp.get("contracts")
            if isinstance(raw_contracts, dict):
                clean_contracts = {k: v for k, v in raw_contracts.items() if v}
                if clean_contracts:
                    out["contracts"] = clean_contracts
            elif raw_contracts:
                out["contracts"] = raw_contracts
            if comp.get("invariants") and not self._compact_prose:
                out["invariants"] = [
                    {"id": inv.get("id", ""), "rule": inv.get("rule", "")}
                    for inv in comp.get("invariants", [])
                    if isinstance(inv, dict)
                ]

        if (
            not is_secondary
            and (not self._compact_decisions or index_in_slice == 0)
            and not (self.tier != "deep" and len(self.components) > 4)
        ):
            decisions = collect_component_decisions(comp)
            if decisions and not (self.tier == "anchor" and self._drop_anchor_decisions):
                compact_decs = (
                    (self.tier == "guardrails" and index_in_slice > 0)
                    or (self._compact_prose and index_in_slice > 0)
                    or self._compact_decisions
                )
                compact_tail = (
                    self._compact_primary_decisions
                    and index_in_slice == 0
                    and not compact_decs
                    and (self.tier != "deep" or len(decisions) > 3)
                )
                out["decisions"] = self._project_decisions(
                    decisions,
                    compact=compact_decs,
                    compact_tail=compact_tail,
                    is_primary=(index_in_slice == 0),
                )

        return out

    def _project_contract(self, ctr: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": ctr.get("id", ""),
            "title": ctr.get("title", ctr.get("id", "")),
            "protocol": ctr.get("protocol", "standard"),
        }
        if ctr.get("container"):
            out["container"] = ctr["container"]
        ctr_path = ctr.get("file_path") or ctr.get("specification_file")
        if self.tier in ("guardrails", "deep") and ctr_path:
            out["path"] = ctr_path
        return out

    def _project_capability(self, cap: dict[str, Any], index_in_slice: int = 0) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": cap.get("id", ""),
            "title": cap.get("title", cap.get("id", "")),
            "domain": cap.get("domain", ""),
            "status": cap.get("status", "active"),
        }
        if self.tier in ("guardrails", "deep"):
            if cap.get("file_path") and not (self._compact_metadata and index_in_slice > 0):
                out["file_path"] = cap["file_path"]
            if not self._compact_metadata and (self.tier == "deep" or not self._compact_prose or index_in_slice == 0):
                raw_biz = cap.get("business")
                biz = raw_biz if isinstance(raw_biz, dict) else {}
                max_refs = 1 if (self.tier == "guardrails" and self._compact_prose) else 10
                personas = [str(p) for p in (biz.get("personas") or []) if p][:max_refs]
                if personas:
                    out["personas"] = personas
                if self.tier == "deep" or not self._compact_prose:
                    policies = [str(p) for p in (biz.get("policies") or []) if p][:max_refs]
                    if policies:
                        out["policies"] = policies
                has_design_comp = any(c.get("design") for c in self.components[:2])
                if self.tier == "deep" or has_design_comp or not self._compact_prose:
                    raw_exp = cap.get("experience")
                    exp = raw_exp if isinstance(raw_exp, dict) else {}
                    skip_exp_keys = (
                        {"clients", "design_systems"}
                        if (self.tier == "guardrails" and self._compact_prose and has_design_comp)
                        else set()
                    )
                    exp_clean = {
                        k: [str(x) for x in v[:max_refs] if x]
                        for k, v in exp.items()
                        if k not in skip_exp_keys and isinstance(v, list) and any(x for x in v)
                    }
                    if exp_clean:
                        out["experience"] = exp_clean
        cap_invs = (cap.get("technical") or {}).get("invariants") or []
        if self.tier in ("guardrails", "deep") and cap_invs and not self._compact_prose:
            out["invariants"] = [
                {"id": inv.get("id", ""), "rule": inv.get("rule", "")} for inv in cap_invs if isinstance(inv, dict)
            ]
        return out

    def _project_invariant(self, inv: dict[str, Any]) -> dict[str, Any]:
        raw_rule = str(inv.get("rule", ""))
        rule_limit = 95 if (self._compact_prose and self._compact_decisions) else 110
        out: dict[str, Any] = {
            "id": inv.get("id", ""),
            "rule": self._compact_summary(raw_rule, rule_limit) if self._compact_prose else raw_rule,
            "has_test_coverage": bool(inv.get("has_test_coverage")),
        }
        tb = inv.get("test_binding")
        if tb and tb != "None":
            out["test_binding"] = tb
        parent_ent = inv.get("source_id")
        if self.tier in ("guardrails", "deep") and parent_ent and not self._compact_prose:
            out["parent_entity"] = parent_ent
        return out

    def _project_policy(self, pol: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": pol.get("id", ""),
            "title": pol.get("title", pol.get("id", "")),
        }
        if pol.get("category"):
            out["category"] = pol["category"]
        if pol.get("severity"):
            out["severity"] = pol["severity"]
        if self.tier in ("guardrails", "deep") and pol.get("file_path"):
            out["file_path"] = pol["file_path"]
        return out

    def _project_memory(self, mem: dict[str, Any]) -> dict[str, Any]:
        summary = str(mem.get("summary") or "")
        freshness = str(mem.get("freshness") or "fresh")
        out: dict[str, Any] = {
            "id": mem.get("id", ""),
            "category": mem.get("category", "feedback"),
            "summary": self._clip(summary, 120) if self._compact_memories else summary,
            "freshness": freshness,
        }
        if self.tier in ("guardrails", "deep") and not self._compact_memories:
            reason = str(mem.get("freshness_reason") or "").strip()
            if freshness != "fresh" and reason:
                out["freshness_reason"] = reason
            if mem.get("file_path") and not self._compact_metadata:
                out["file_path"] = mem["file_path"]
            raw_g = str(mem.get("guidance") or "").strip()
            if raw_g:
                if self.tier == "guardrails":
                    out["guidance"] = self._clip(raw_g, 220)
                else:
                    out["guidance"] = self._clip(raw_g, 300) if self._compact_prose else raw_g
            if self.tier == "deep":
                if mem.get("verified_at"):
                    out["verified_at"] = mem["verified_at"]
                raw_w = str(mem.get("why") or "").strip()
                if raw_w:
                    out["why"] = self._clip(raw_w, 200) if self._compact_prose else raw_w
        return out

    def _project_security(self) -> dict[str, Any] | None:
        sec = self.security
        if not isinstance(sec, dict):
            return None
        raw_env = sec.get("operating_envelope")
        env = dict(raw_env) if isinstance(raw_env, dict) else {}
        raw_crossed = sec.get("crossed_boundaries") or []
        if self._compact_security:
            raw_oos = sec.get("out_of_scope")
            if isinstance(raw_oos, list):
                oos_ids = [str(o.get("id") or "") for o in raw_oos if isinstance(o, dict) and o.get("id")]
            else:
                oos_ids = [str(oid) for oid in (sec.get("out_of_scope_ids") or []) if oid]
            return {
                "id": str(sec.get("id") or ""),
                "file_path": str(sec.get("file_path") or ""),
                "operating_envelope": env,
                "crossed_boundaries": [
                    {
                        "id": str(b.get("id") or ""),
                        "title": str(b.get("title") or ""),
                        "matched_targets": list(b.get("matched_targets") or []),
                    }
                    for b in raw_crossed
                    if isinstance(b, dict)
                ],
                "out_of_scope_ids": oos_ids,
            }
        oos_out: list[dict[str, Any]] = []
        for o in sec.get("out_of_scope") or []:
            if not isinstance(o, dict):
                continue
            entry: dict[str, Any] = {
                "id": str(o.get("id") or ""),
                "threat": str(o.get("threat") or ""),
            }
            if self.tier == "deep":
                entry["reason"] = str(o.get("reason") or "")
                if o.get("delegated_to"):
                    entry["delegated_to"] = str(o["delegated_to"])
            oos_out.append(entry)
        out: dict[str, Any] = {
            "id": str(sec.get("id") or ""),
            "status": str(sec.get("status") or ""),
            "file_path": str(sec.get("file_path") or ""),
            "operating_envelope": env,
            "crossed_boundaries": [
                {
                    "id": str(b.get("id") or ""),
                    "title": str(b.get("title") or ""),
                    "matched_targets": list(b.get("matched_targets") or []),
                    "controls": str(b.get("controls") or ""),
                }
                for b in raw_crossed
                if isinstance(b, dict)
            ],
            "out_of_scope": oos_out,
        }
        if "trusted" in sec and isinstance(sec.get("trusted"), list):
            out["trusted"] = [
                {
                    "id": str(t.get("id") or ""),
                    "subject": str(t.get("subject") or ""),
                    "precondition": str(t.get("precondition") or ""),
                }
                for t in sec["trusted"]
                if isinstance(t, dict)
            ]
        return out

    def _compress_verbose_fields_in_place(self, primary_cids: set[str]) -> bool:
        """Progressively compress verbose prose fields (invariant rules and primary tail decision narratives)
        and, on later calls, secondary governance/design metadata before dropping invariants or policies.
        """
        _ = primary_cids
        if not self._compact_prose:
            self._compact_prose = True
            self._invalidate_budget_cache()
            return True
        if self.tier != "anchor" and not self._compact_primary_decisions:
            self._compact_primary_decisions = True
            self._invalidate_budget_cache()
            return True
        if not self._compact_metadata:
            self._compact_metadata = True
            self._invalidate_budget_cache()
            return True
        return False

    def _project_provenance_tags(self) -> dict[str, dict[str, str]]:
        out: dict[str, dict[str, str]] = {}
        max_guard_tags = 2 if (self.tier == "guardrails" and self._compact_prose and len(self.components) > 3) else None
        for idx_c, c in enumerate(self.components):
            cid = str(c.get("id") or "")
            if not cid or cid not in self.provenance_tags:
                continue
            if self._compact_metadata and idx_c > 0:
                continue
            if max_guard_tags is not None and len(out) >= max_guard_tags and self._is_secondary_dependency(cid):
                continue
            raw_tag = self.provenance_tags[cid]
            entry: dict[str, str] = {
                "provenance": str(raw_tag.get("provenance") or "declared_spec"),
                "confidence": str(raw_tag.get("confidence") or "observed"),
            }
            ev = str(raw_tag.get("evidence") or "")
            if ev and not self._compact_metadata and not self._compact_prose:
                entry["evidence"] = self._clip(ev, 80) if self.tier == "guardrails" else ev
            out[cid] = entry
        return out

    def _project_cochange_entry(self, item: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "file": str(item.get("file") or ""),
            "count": int(item.get("count") or 0),
            "confidence": float(item.get("confidence") or 0.0),
            "lift": float(item.get("lift") or 0.0),
        }
        q_files = self.query.get("files") if isinstance(self.query, dict) else None
        src_file = str(item.get("source_file") or "")
        single_exact = (
            isinstance(q_files, list)
            and len(q_files) == 1
            and normalize_rel_path(str(q_files[0])) == normalize_rel_path(src_file)
        )
        if src_file and not single_exact:
            out["source_file"] = src_file
        return out

    def to_dict(self) -> dict[str, Any]:
        """Project tier-scoped view of matched architectural entities rather than raw frontmatter (DLT-2026-047)."""
        return project_tiered_slice_dict(self)

    @classmethod
    def _estimate_text_tokens(cls, text: str) -> int:
        """Estimate BPE token count weighting structural syntax/punctuation at ~3.0 chars/token and prose at ~4.0 chars/token."""
        return estimate_text_tokens(text, strip_table=cls._STRUCTURAL_STRIP_TABLE)

    def _estimate_tokens(self) -> int:
        return self._estimate_text_tokens(self.to_markdown())

    def _prune_matched_reasons(self) -> None:
        prune_matched_reasons(self)

    def _state_signature(self, budget: int) -> tuple[Any, ...]:
        sec_sig = (
            (
                str(self.security.get("id") or ""),
                len(self.security.get("crossed_boundaries") or ()),
                len(self.security.get("out_of_scope") or ()),
                len(self.security.get("out_of_scope_ids") or ()),
                len(self.security.get("trusted") or ()),
            )
            if isinstance(self.security, dict)
            else None
        )
        return (
            budget,
            self.tier,
            self._compact_decisions,
            self._compact_primary_decisions,
            self._compact_prose,
            self._compact_metadata,
            self._drop_anchor_decisions,
            self._compact_memories,
            self._compact_security,
            self._compact_query,
            self._compact_reasons,
            self._compact_source_paths,
            len(self.components),
            len(self.contracts),
            len(self.capabilities),
            len(self.invariants),
            len(self.policies),
            len(self.memories),
            sec_sig,
            len(self.co_changed_files),
        )

    def _invalidate_budget_cache(self) -> None:
        self.__dict__.pop("_cached_sig", None)
        self.__dict__.pop("_cached_exceeds", None)
        self.__dict__.pop("_md_char_lb", None)
        self.__dict__.pop("_md_tok_lb", None)
        self.__dict__.pop("_json_char_lb", None)
        self.__dict__.pop("_md_ok", None)

    @staticmethod
    def _json_array_item_bytes_ub(proj: dict[str, Any]) -> int:
        """Exact upper bound on UTF-8 JSON bytes removed when ``proj`` is popped from a top-level ``to_dict()`` array."""
        dumped = orjson.dumps(proj, option=orjson.OPT_INDENT_2)
        # Inside a top-level array formatted with OPT_INDENT_2, every line gains 4 spaces of indentation,
        # plus ",\n" between items (or "\n" + "\n  " when the last item collapses "[\n...\n  ]" to "[]").
        return len(dumped) + 4 * (dumped.count(b"\n") + 1) + 8

    def _item_md_and_json_upper_bounds(
        self, lst: list[dict[str, Any]], item: dict[str, Any], idx: int
    ) -> tuple[int, int]:
        cid = str(item.get("id", "") or "")
        id_len = len(cid)
        norm_idx = idx if idx >= 0 else len(lst)
        if lst is self.invariants:
            raw_rule = str(item.get("rule", "") or "")
            rule_len = min(len(raw_rule), 120) if self._compact_prose else len(raw_rule)
            tb = str(item.get("test_binding") or "")
            tb_len = len(tb) if tb and tb != "None" else 0
            md_ub = id_len + rule_len + (tb_len + 24 if tb_len else 0) + 56
            json_ub = self._json_array_item_bytes_ub(self._project_invariant(item))
            return md_ub, json_ub
        if lst is self.capabilities:
            proj_cap = self._project_capability(item, norm_idx)
            json_ub = self._json_array_item_bytes_ub(proj_cap)
            extra_md = 64
            if self.tier == "deep" and not self._compact_metadata:
                raw_biz = item.get("business")
                if isinstance(raw_biz, dict):
                    personas = [str(p) for p in (raw_biz.get("personas") or []) if p]
                    if len(personas) > 10:
                        extra_md += sum(len(p) + 4 for p in personas[10:])
                raw_exp = item.get("experience")
                if isinstance(raw_exp, dict):
                    for k in ("clients", "design_systems", "screens", "flows", "ui_components"):
                        vals = [str(x) for x in (raw_exp.get(k) or []) if x]
                        if len(vals) > 10:
                            extra_md += sum(len(x) + 4 for x in vals[10:])
            return json_ub + extra_md, json_ub
        if lst is self.policies:
            proj_pol = self._project_policy(item)
            json_ub = self._json_array_item_bytes_ub(proj_pol)
            md_ub = max(
                json_ub,
                id_len + len(str(item.get("title", "") or cid)) + len(str(item.get("severity", "") or "")) + 32,
            )
            return md_ub, json_ub
        if lst is self.memories:
            proj_mem = self._project_memory(item)
            json_ub = self._json_array_item_bytes_ub(proj_mem)
            return json_ub + 64, json_ub
        if lst is self.contracts:
            title_len = len(str(item.get("title", "") or cid))
            prot_len = len(str(item.get("protocol", "") or "standard"))
            cnt_len = len(str(item.get("container", "") or "N/A"))
            path_len = len(str(item.get("file_path") or item.get("specification_file") or ""))
            md_ub = id_len + title_len + prot_len + cnt_len + path_len + 80
            json_ub = self._json_array_item_bytes_ub(self._project_contract(item))
            return md_ub, json_ub
        invs_len = 0
        raw_invs = item.get("invariants")
        if self.tier in ("guardrails", "deep") and isinstance(raw_invs, list) and raw_invs:
            invs_len = 64
            for inv in raw_invs:
                if isinstance(inv, dict):
                    irule = str(inv.get("rule", "") or "")
                    irule_len = min(len(irule), 120) if self._compact_prose else len(irule)
                    invs_len += len(str(inv.get("id", "") or "")) + irule_len + 24
        proj = self._project_component(item, norm_idx)
        json_ub = self._json_array_item_bytes_ub(proj)
        raw_sp = project_source_path(
            item.get("source_path", ""),
            tier=self.tier,
            compact_level=self._compact_source_paths,
        )
        pkg_len = sum(len(str(x)) + 2 for x in raw_sp) if isinstance(raw_sp, list) else len(str(raw_sp or ""))
        title_len = len(str(item.get("title", "") or cid))
        fp_len = len(str(item.get("file_path") or ""))
        dom_len = len(str(item.get("domain") or ""))
        dom_path_len = len(str(item.get("domain_path") or ""))
        cnt_len = len(str(item.get("container") or "N/A"))
        ctype_len = len(str(item.get("container_type") or "service"))
        rt_len = len(str(item.get("runtime") or "N/A"))
        stat_len = len(str(item.get("status") or ""))
        md_ub = (
            id_len
            + title_len
            + pkg_len
            + cnt_len
            + ctype_len
            + rt_len
            + (fp_len + 32 if fp_len else 0)
            + (dom_len + 24 if dom_len else 0)
            + (dom_path_len + 32 if (self.tier in ("guardrails", "deep") and dom_path_len) else 0)
            + (stat_len + 32 if (self.tier == "deep" and stat_len) else 0)
            + invs_len
            + 128
        )
        if self.tier in ("guardrails", "deep"):
            if item.get("design"):
                md_ub += len(orjson.dumps(item["design"])) + 64
            if item.get("contracts"):
                md_ub += len(orjson.dumps(item["contracts"])) + 80
        is_secondary = self._is_secondary_dependency(cid)
        if (
            not is_secondary
            and (not self._compact_decisions or norm_idx == 0)
            and not (self.tier != "deep" and len(self.components) > 4)
        ):
            decisions = collect_component_decisions(item)
            if decisions and not (self.tier == "anchor" and self._drop_anchor_decisions):
                compact_decs, compact_tail, max_dec_items = _resolve_decision_render_policy(
                    self.tier,
                    norm_idx,
                    len(decisions),
                    compact_decisions=self._compact_decisions,
                    compact_primary_decisions=self._compact_primary_decisions,
                    compact_prose=self._compact_prose,
                )
                dec_lines = format_decisions_markdown(
                    decisions,
                    tier=self.tier,
                    compact=compact_decs,
                    compact_tail=compact_tail,
                    compact_prose=self._compact_prose,
                    max_items=max_dec_items,
                )
                md_ub += sum(len(ln) + 1 for ln in dec_lines) + 8
        return md_ub, json_ub

    def _pop_item(self, lst: list[dict[str, Any]], idx: int = -1) -> None:
        norm_idx = len(lst) + idx if idx < 0 else idx
        item = lst.pop(idx)
        eid = str(item.get("id", "") or "")
        if (
            (lst is self.memories and not self.memories)
            or (lst is self.capabilities and norm_idx == 0 and self.capabilities)
            or (lst is self.components and (0 <= norm_idx < 2 or len(self.components) in (3, 4)))
        ):
            if eid and not eid.startswith(self._EXPANDED_REASON_PREFIXES):
                self.matched_reasons.pop(eid, None)
            if eid:
                self.provenance_tags.pop(eid, None)
            self._invalidate_budget_cache()
            return
        md_ub, json_ub = self._item_md_and_json_upper_bounds(lst, item, norm_idx)
        reason_ub = 0
        prov_md_ub = 0
        if eid and not eid.startswith(self._EXPANDED_REASON_PREFIXES):
            removed_reasons = self.matched_reasons.pop(eid, None)
            if removed_reasons:
                dumped_r = orjson.dumps({eid: removed_reasons}, option=orjson.OPT_INDENT_2)
                reason_ub = len(dumped_r) + 2 * (dumped_r.count(b"\n") + 1) + 8
        removed_ptag = self.provenance_tags.pop(eid, None) if eid else None
        if removed_ptag:
            dumped_p = orjson.dumps({eid: removed_ptag}, option=orjson.OPT_INDENT_2)
            reason_ub += len(dumped_p) + 2 * (dumped_p.count(b"\n") + 1) + 8
            prov_md_ub = (
                len(str(removed_ptag.get("provenance") or ""))
                + len(str(removed_ptag.get("confidence") or ""))
                + len(str(removed_ptag.get("evidence") or ""))
                + 64
            )
        md_ub += prov_md_ub
        json_ub += reason_ub
        md_lb = self.__dict__.get("_md_char_lb", 0)
        md_tok_lb = self.__dict__.get("_md_tok_lb", 0)
        json_lb = self.__dict__.get("_json_char_lb", 0)
        sig_tail = self._state_signature(0)[1:]
        if md_lb > 0:
            self.__dict__["_md_char_lb"] = max(0, md_lb - md_ub)
            self.__dict__["_md_lb_sig"] = sig_tail
        if md_tok_lb > 0:
            self.__dict__["_md_tok_lb"] = max(0, md_tok_lb - (md_ub // 3 + 1))
            self.__dict__["_md_lb_sig"] = sig_tail
        if json_lb > 0:
            self.__dict__["_json_char_lb"] = max(0, json_lb - json_ub)
            self.__dict__["_md_lb_sig"] = sig_tail
        self.__dict__.pop("_cached_sig", None)

    def _exceeds_budget(self, budget: int) -> bool:
        sig = self._state_signature(budget)
        if self.__dict__.get("_cached_sig") == sig:
            return bool(self.__dict__.get("_cached_exceeds"))
        has_lb_sig = self.__dict__.get("_md_lb_sig") == sig[1:]
        md_lb = self.__dict__.get("_md_char_lb", 0) if has_lb_sig else 0
        md_tok_lb = self.__dict__.get("_md_tok_lb", 0) if has_lb_sig else 0
        json_lb = self.__dict__.get("_json_char_lb", 0) if has_lb_sig else 0
        if md_tok_lb > budget or max(md_lb, json_lb) // 4 > budget:
            self.__dict__["_cached_sig"] = sig
            self.__dict__["_cached_exceeds"] = True
            return True
        if not (has_lb_sig and self.__dict__.get("_md_ok")):
            md_text = self.to_markdown()
            md_len = len(md_text)
            self.__dict__["_md_char_lb"] = md_len
            self.__dict__["_md_lb_sig"] = sig[1:]
            if max(1, md_len // 4) > budget:
                self.__dict__["_md_tok_lb"] = md_len // 4
                self.__dict__["_cached_sig"] = sig
                self.__dict__["_cached_exceeds"] = True
                return True
            md_tokens = self._estimate_text_tokens(md_text)
            self.__dict__["_md_tok_lb"] = md_tokens
            # Reserve 2 tokens headroom for post-enforcement query_latency_ms / token_estimate footer digits
            if md_tokens + 2 > budget:
                self.__dict__["_cached_sig"] = sig
                self.__dict__["_cached_exceeds"] = True
                return True
            self.__dict__["_md_ok"] = True
        else:
            self.__dict__["_md_lb_sig"] = sig[1:]
        d = self.to_dict()
        # Include 24-byte headroom for post-enforcement query_latency_ms and token_estimate float/int formatting
        json_len = len(orjson.dumps(d, option=orjson.OPT_INDENT_2)) + 24
        self.__dict__["_json_char_lb"] = json_len
        exceeds = (json_len // 4) > budget
        self.__dict__["_cached_sig"] = sig
        self.__dict__["_cached_exceeds"] = exceeds
        return exceeds

    def _enforce_token_budget(
        self,
        primary_cids: set[str],
        direct_cap_ids: set[str] | None = None,
        direct_inv_ids: set[str] | None = None,
        direct_pol_ids: set[str] | None = None,
        *,
        tier_budgets: dict[str, int] | None = None,
        cochanged_candidates: list[dict[str, Any]] | None = None,
        direct_task_comp_ids: set[str] | None = None,
        direct_rank_map: dict[str, int] | None = None,
    ) -> None:
        """Enforce rank-ordered token budget truncation for the requested tier across Markdown and JSON (DLT-2026-047)."""
        enforce_token_budget(
            self,
            primary_cids,
            direct_cap_ids=direct_cap_ids,
            direct_inv_ids=direct_inv_ids,
            direct_pol_ids=direct_pol_ids,
            tier_budgets=tier_budgets,
            cochanged_candidates=cochanged_candidates,
            direct_task_comp_ids=direct_task_comp_ids,
            direct_rank_map=direct_rank_map,
        )
