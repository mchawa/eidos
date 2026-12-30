"""Deterministic Hypothesis stateful and pure-seam PBTs for Eidos lifecycles and Portal seams.

Covers:
1. Tier 1 #3: ``SpecDeltaLifecycleStateMachine`` (``RuleBasedStateMachine``) exercising
   ``create_delta`` (including collision pressure across active + archive dirs and invalid IDs),
   ``set_delta_status`` (valid + illegal transitions), ``apply_delta`` (satisfied + unsatisfied
   ``expect:`` ``body.contains`` / ``body.not_contains`` / ``frontmatter`` post-conditions),
   ``delete_delta(force=...)``, ``archive_deltas`` (dry-run + commit + idempotence),
   ``list_deltas``, and ``get_delta_status_summary``.
2. Tier 1 #4: ``MemoryLifecycleStateMachine`` (``RuleBasedStateMachine``) exercising
   ``add_memory``, ``update_memory``, ``verify_memory``, ``promote_memory``,
   ``archive_memory``, ``list_memories``, ``search_memories``, ``show_memory``, and
   ``audit_memories`` against a simulated ``current_day`` clock (zero wall-clock coupling)
   and dynamic deletion/restoration of anchored source files.
3. Pure Portal Seams PBTs (200 examples each, deterministic):
   - ``assemble_portal_spec_items(documents, repo_root_resolved)``
     (``src/eidos/portal/generator.py``)
   - ``compact_portal_payload(data)``
     (``src/eidos/portal/builder.py``)
"""

from __future__ import annotations

import atexit
import contextlib
import copy
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st
from hypothesis.stateful import Bundle, RuleBasedStateMachine, initialize, invariant, precondition, rule

from eidos.core.index.graph import graph_index as _graph_index_mod
from eidos.core.index.graph import storage_caches as _storage_caches_mod
from eidos.core.lifecycle.archiver import _sequence_sort_key, archive_deltas
from eidos.core.lifecycle.catalog import _render_spec
from eidos.core.lifecycle.delta_engine import (
    ACTIVE_DELTA_STATUSES,
    VALID_DELTA_STATUSES,
    apply_delta,
    create_delta,
    delete_delta,
    get_delta_status_summary,
    list_deltas,
    set_delta_status,
)
from eidos.core.lifecycle.memory import (
    add_memory,
    archive_memory,
    audit_memories,
    list_memories,
    promote_memory,
    search_memories,
    show_memory,
    update_memory,
    verify_memory,
)
from eidos.core.lifecycle.memory.format import _derive_memory_summary
from eidos.core.spec.models import SpecDocument
from eidos.core.spec.parser import parse_spec_file
from eidos.core.spec.validator import SpecValidator
from eidos.portal.builder import (
    _MAX_SPEC_CHUNK_BASE_LEN,
    _SLIM_FRONTMATTER_DROP_KEYS,
    _WINDOWS_RESERVED_STEMS,
    _normalize_chunk_frontmatter,
    compact_portal_payload,
)
from eidos.portal.explorations import _coerce_portal_str
from eidos.portal.generator import assemble_portal_spec_items
from tests._helpers import init_git_repo, inv_id, write_minimal_eidos, write_text

_STATEFUL_SETTINGS = settings(
    max_examples=50,
    stateful_step_count=15,
    deadline=None,
    derandomize=True,
)
_PURE_PBT_SETTINGS = settings(
    max_examples=200,
    deadline=None,
    derandomize=True,
)


def _evict_temp_caches(tmp_root: Path) -> None:
    """Close and evict ArchitecturalIndex handles and parsed-spec cache entries under ``tmp_root``."""
    try:
        resolved_root = tmp_root.resolve()
    except OSError:
        resolved_root = tmp_root

    to_close: list[Any] = []
    with _graph_index_mod._INDEX_LOCK:
        for key in list(_graph_index_mod._INDEX_INSTANCES):
            inst = _graph_index_mod._INDEX_INSTANCES.get(key)
            if inst is None:
                continue
            inst_root = getattr(inst, "eidos_dir", None) or getattr(inst, "db_path", None)
            with contextlib.suppress(OSError, ValueError):
                if inst_root is not None and Path(inst_root).resolve().is_relative_to(resolved_root):
                    _graph_index_mod._INDEX_INSTANCES.pop(key, None)
                    if _graph_index_mod._INDEX_INSTANCE is inst:
                        _graph_index_mod._INDEX_INSTANCE = None
                    to_close.append(inst)
    for inst in to_close:
        with contextlib.suppress(Exception):
            inst.close()

    for cached_path in list(_storage_caches_mod._PARSED_SPEC_MEM_CACHE):
        with contextlib.suppress(OSError, ValueError):
            if cached_path.is_relative_to(resolved_root):
                _storage_caches_mod._PARSED_SPEC_MEM_CACHE.pop(cached_path, None)


# =============================================================================
# 1. Tier 1 #3: SpecDelta Lifecycle Stateful Machine
# =============================================================================

_DELTA_TITLES_ST = st.sampled_from(
    [
        "Add Cache Layer",
        "Refactor: Query Engine #1",
        "Fix 'Quoted' Schema Guard",
        "Tighten Auth Boundary [v2]",
        "Streamline Portal Build",
        "Hardening Sync Pipeline",
    ]
)
_DELTA_RAW_IDS_ST = st.sampled_from(
    [
        "auto",
        "auto-slug",
        "DLT-2026-001",
        "DLT-2026-002",
        "custom-work",
    ]
)
_DELTA_KINDS_ST = st.sampled_from(["feature", "enabler", "bug"])
_DELTA_MUTATION_MODES_ST = st.sampled_from(["empty", "marker_alpha", "marker_beta", "forbid_beta"])
_DELTA_STATUS_CANDIDATES_ST = st.sampled_from(
    [
        "proposed",
        "in_review",
        "approved",
        "applied",
        "rejected",
        "bogus",
        "archived",
        "",
    ]
)
_DELTA_MARKERS_ST = st.sampled_from(["MARKER_ALPHA", "MARKER_BETA"])
_DELTA_INVALID_RAW_IDS_ST = st.sampled_from(["../escape", "sub/dir", "win\\sep", "bad\x00id", "ctrl\nid"])


@dataclass
class _DeltaModel:
    doc_id: str
    title: str
    kind: str
    status: str
    is_archived: bool
    path: Path
    mutation_mode: str  # "empty" | "marker_alpha" | "marker_beta" | "forbid_beta"


class SpecDeltaLifecycleStateMachine(RuleBasedStateMachine):
    """Stateful model-based verification of the SpecDelta lifecycle and archive engine."""

    delta_ids: Bundle[str] = Bundle("delta_ids")

    def __init__(self) -> None:
        super().__init__()
        self._tmp_root = Path(tempfile.mkdtemp(prefix="eidos_pbt_delta_"))
        self.eidos_dir = write_minimal_eidos(self._tmp_root, system_id="SYS-PBT", title="PBT Delta Repo")
        self.deltas: dict[str, _DeltaModel] = {}
        self.active_markers: set[str] = {"MARKER_ALPHA"}
        self.referenced_delta_ids: set[str] = set()
        self._validator = SpecValidator()

        self._cnt_path = self.eidos_dir / "architecture" / "containers" / "cnt-core.md"
        self._dom_path = self.eidos_dir / "domains" / "core" / "domain.md"
        self._write_core_container()
        self._write_core_domain()
        # Verify empty-workspace baseline before seeding the first delta
        assert list_deltas(self.eidos_dir, include_archived=True) == []
        empty_summary = get_delta_status_summary(self.eidos_dir, include_archived=True)
        assert (
            empty_summary["total"] == 0 and empty_summary["active_count"] == 0 and empty_summary["archived_count"] == 0
        )

    def teardown(self) -> None:
        _evict_temp_caches(self._tmp_root)
        shutil.rmtree(self._tmp_root, ignore_errors=True)

    def _write_core_container(self) -> None:
        marker_lines = "\n".join(f"- Active marker: {m}" for m in sorted(self.active_markers))
        body = (
            "# Container: Core\n\n"
            "## Architectural Boundary\n\n"
            "Core container governing PBT SpecDelta target verification.\n"
        )
        if marker_lines:
            body = f"{body}\n{marker_lines}\n"
        write_text(
            self._cnt_path,
            "---\n"
            "type: tech/container\n"
            "id: CNT-CORE\n"
            "title: Core Container\n"
            "status: active\n"
            "container_type: library\n"
            "runtime: Python 3.12\n"
            "---\n"
            f"{body}",
        )

    def _write_core_domain(self) -> None:
        refs_block = "\n".join(f"- Related delta: {did}" for did in sorted(self.referenced_delta_ids))
        body = "# Domain: Core\n\n## Domain Vision\n\nCore PBT domain.\n"
        if refs_block:
            body = f"{body}\n{refs_block}\n"
        write_text(
            self._dom_path,
            "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\n---\n" + body,
        )

    def _is_expect_satisfied(self, model: _DeltaModel) -> bool:
        if model.mutation_mode == "empty":
            return False
        if model.mutation_mode == "marker_alpha":
            return "MARKER_ALPHA" in self.active_markers
        if model.mutation_mode == "marker_beta":
            return "MARKER_BETA" in self.active_markers
        if model.mutation_mode == "forbid_beta":
            return "MARKER_BETA" not in self.active_markers
        return False

    def _attach_mutations(self, file_path: Path, mutation_mode: str) -> None:
        if mutation_mode == "empty":
            return
        parsed = parse_spec_file(file_path)
        fm = dict(parsed.frontmatter or {})
        if mutation_mode == "forbid_beta":
            expect_body: dict[str, Any] = {"not_contains": "MARKER_BETA"}
            details = "Forbid MARKER_BETA marker on CNT-CORE."
        else:
            required_marker = "MARKER_ALPHA" if mutation_mode == "marker_alpha" else "MARKER_BETA"
            expect_body = {"contains": required_marker}
            details = f"Require {required_marker} marker on CNT-CORE."

        fm["mutations"] = [
            {
                "operation": "modify",
                "target": "CNT-CORE",
                "details": details,
                "expect": {
                    "frontmatter": {"status": "active"},
                    "body": expect_body,
                },
            }
        ]
        rendered = _render_spec(fm, parsed.body)
        file_path.write_text(rendered, encoding="utf-8")
        re_parsed = parse_spec_file(file_path)
        errs = self._validator.validate_document(re_parsed)
        assert not errs, f"Attached mutation failed schema validation: {errs}"

    def _create_and_register(
        self,
        *,
        raw_id: str,
        title: str,
        kind: str,
        slug_suffix: bool,
        mutation_mode: str,
    ) -> str:
        created_path = create_delta(
            self.eidos_dir,
            raw_id=raw_id,
            title=title,
            kind=kind,
            slug_suffix=slug_suffix,
        )
        assert created_path.is_file()
        assert created_path.parent.resolve() == (self.eidos_dir / "deltas").resolve()

        doc = parse_spec_file(created_path)
        assert doc.doc_type == "delta/mutation"
        doc_id = str(doc.doc_id)
        # Collision-free across BOTH active and archive directories
        assert doc_id not in self.deltas, f"Collision: create_delta reused existing ID {doc_id}"
        assert str(doc.frontmatter.get("status")) == "proposed"

        self._attach_mutations(created_path, mutation_mode)
        self.deltas[doc_id] = _DeltaModel(
            doc_id=doc_id,
            title=title,
            kind=kind,
            status="proposed",
            is_archived=False,
            path=created_path.resolve(),
            mutation_mode=mutation_mode,
        )
        return doc_id

    @initialize(
        target=delta_ids,
        raw_id=_DELTA_RAW_IDS_ST,
        title=_DELTA_TITLES_ST,
        kind=_DELTA_KINDS_ST,
        slug_suffix=st.booleans(),
        mutation_mode=_DELTA_MUTATION_MODES_ST,
    )
    def init_first_delta(
        self,
        raw_id: str,
        title: str,
        kind: str,
        slug_suffix: bool,
        mutation_mode: str,
    ) -> str:
        return self._create_and_register(
            raw_id=raw_id,
            title=title,
            kind=kind,
            slug_suffix=slug_suffix,
            mutation_mode=mutation_mode,
        )

    @rule(
        target=delta_ids,
        raw_id=_DELTA_RAW_IDS_ST,
        title=_DELTA_TITLES_ST,
        kind=_DELTA_KINDS_ST,
        slug_suffix=st.booleans(),
        mutation_mode=_DELTA_MUTATION_MODES_ST,
    )
    def create_delta_rule(
        self,
        raw_id: str,
        title: str,
        kind: str,
        slug_suffix: bool,
        mutation_mode: str,
    ) -> str:
        return self._create_and_register(
            raw_id=raw_id,
            title=title,
            kind=kind,
            slug_suffix=slug_suffix,
            mutation_mode=mutation_mode,
        )

    @precondition(lambda self: bool(self.deltas))
    @rule(
        target=delta_ids,
        existing_id=delta_ids,
        mutation_mode=_DELTA_MUTATION_MODES_ST,
    )
    def create_delta_colliding_with_existing_rule(self, existing_id: str, mutation_mode: str) -> str:
        """Pass an existing active or archived delta's exact ID and title to prove collision-free re-hashing."""
        existing = self.deltas.get(existing_id)
        title = existing.title if existing is not None else "Collision Probe"
        kind = existing.kind if existing is not None else "enabler"
        return self._create_and_register(
            raw_id=existing_id,
            title=title,
            kind=kind,
            slug_suffix=False,
            mutation_mode=mutation_mode,
        )

    @rule(bad_raw_id=_DELTA_INVALID_RAW_IDS_ST)
    def create_delta_rejects_invalid_raw_id(self, bad_raw_id: str) -> None:
        deltas_dir = self.eidos_dir / "deltas"
        before_files = set(deltas_dir.rglob("*.md")) if deltas_dir.is_dir() else set()
        with pytest.raises(ValueError):
            create_delta(self.eidos_dir, raw_id=bad_raw_id, title="Rejected Delta")
        after_files = set(deltas_dir.rglob("*.md")) if deltas_dir.is_dir() else set()
        assert after_files == before_files

    @rule(marker=_DELTA_MARKERS_ST)
    def toggle_target_marker(self, marker: str) -> None:
        if marker in self.active_markers:
            self.active_markers.remove(marker)
        else:
            self.active_markers.add(marker)
        self._write_core_container()

    @precondition(lambda self: bool(self.deltas))
    @rule(delta_id=delta_ids)
    def toggle_reference_to_delta(self, delta_id: str) -> None:
        if delta_id not in self.deltas:
            return
        if delta_id in self.referenced_delta_ids:
            self.referenced_delta_ids.remove(delta_id)
        else:
            self.referenced_delta_ids.add(delta_id)
        self._write_core_domain()

    @rule(
        delta_id=delta_ids,
        new_status=_DELTA_STATUS_CANDIDATES_ST,
        lowercase_lookup=st.booleans(),
    )
    def set_delta_status_rule(self, delta_id: str, new_status: str, lowercase_lookup: bool) -> None:
        lookup_key = delta_id.lower() if lowercase_lookup else delta_id
        norm_status = new_status.strip().lower()
        ok, msg, ret_path, old_status = set_delta_status(self.eidos_dir, lookup_key, new_status)

        if norm_status not in VALID_DELTA_STATUSES:
            assert ok is False, f"Invalid status {new_status!r} unexpectedly accepted: {msg}"
            assert ret_path is None and old_status is None
            if delta_id in self.deltas:
                actual_doc = parse_spec_file(self.deltas[delta_id].path)
                assert str(actual_doc.frontmatter.get("status")) == self.deltas[delta_id].status
            return

        if delta_id not in self.deltas:
            assert ok is False, f"Deleted/missing delta {delta_id} unexpectedly transitioned: {msg}"
            return

        model = self.deltas[delta_id]
        prev_status = model.status

        if model.is_archived:
            assert ok is False, f"Archived delta {delta_id} unexpectedly transitioned to {norm_status}: {msg}"
            assert old_status == prev_status
            actual_doc = parse_spec_file(model.path)
            assert str(actual_doc.frontmatter.get("status")) == prev_status
            return

        if norm_status == "applied" and prev_status != "applied":
            can_apply = (
                prev_status != "rejected" and model.mutation_mode != "empty" and self._is_expect_satisfied(model)
            )
            if not can_apply:
                assert ok is False, (
                    f"Illegal transition {prev_status} -> applied succeeded for {delta_id} "
                    f"(mode={model.mutation_mode}, markers={self.active_markers}): {msg}"
                )
                assert old_status == prev_status
                actual_doc = parse_spec_file(model.path)
                assert str(actual_doc.frontmatter.get("status")) == prev_status
                return

        assert ok is True, f"Valid transition {prev_status} -> {norm_status} failed for {delta_id}: {msg}"
        assert old_status == prev_status
        model.status = norm_status
        actual_doc = parse_spec_file(model.path)
        assert str(actual_doc.frontmatter.get("status")) == norm_status

    @rule(delta_id=delta_ids, verify=st.booleans(), lowercase_lookup=st.booleans())
    def apply_delta_rule(self, delta_id: str, verify: bool, lowercase_lookup: bool) -> None:
        lookup_key = delta_id.lower() if lowercase_lookup else delta_id
        ok, msg, _ret_path = apply_delta(self.eidos_dir, lookup_key, verify=verify)

        if delta_id not in self.deltas:
            assert ok is False, f"apply_delta succeeded on missing delta {delta_id}: {msg}"
            return

        model = self.deltas[delta_id]
        prev_status = model.status

        if model.is_archived:
            assert ok is False, f"apply_delta succeeded on archived delta {delta_id}: {msg}"
            assert str(parse_spec_file(model.path).frontmatter.get("status")) == prev_status
            return

        if prev_status == "rejected":
            assert ok is False, f"apply_delta succeeded on rejected delta {delta_id}: {msg}"
            assert str(parse_spec_file(model.path).frontmatter.get("status")) == "rejected"
            return

        if model.mutation_mode == "empty":
            assert ok is False, f"apply_delta succeeded on zero-mutation delta {delta_id}: {msg}"
            assert str(parse_spec_file(model.path).frontmatter.get("status")) == prev_status
            return

        if verify and not self._is_expect_satisfied(model):
            assert ok is False, f"apply_delta(verify=True) succeeded despite unsatisfied expect on {delta_id}: {msg}"
            assert str(parse_spec_file(model.path).frontmatter.get("status")) == prev_status
            return

        assert ok is True, f"apply_delta failed unexpectedly for {delta_id} (verify={verify}): {msg}"
        model.status = "applied"
        assert str(parse_spec_file(model.path).frontmatter.get("status")) == "applied"

    @rule(delta_id=delta_ids, force=st.booleans())
    def delete_delta_rule(self, delta_id: str, force: bool) -> None:
        ok, msg, refs = delete_delta(self.eidos_dir, delta_id, force=force)

        if delta_id not in self.deltas:
            assert ok is False, f"delete_delta succeeded on missing delta {delta_id}: {msg}"
            assert refs == []
            return

        model = self.deltas[delta_id]
        is_referenced = delta_id in self.referenced_delta_ids

        if is_referenced and not force:
            assert ok is False, f"delete_delta(force=False) deleted referenced delta {delta_id}: {msg}"
            assert len(refs) >= 1
            assert model.path.exists()
            return

        assert ok is True, f"delete_delta failed unexpectedly for {delta_id} (force={force}): {msg}"
        assert not model.path.exists()
        self.deltas.pop(delta_id)

    @rule()
    def delete_living_spec_rejected(self) -> None:
        ok, msg, refs = delete_delta(self.eidos_dir, "CNT-CORE", force=True)
        assert ok is False, f"delete_delta must never delete a living spec: {msg}"
        assert refs == []
        assert self._cnt_path.exists()

    @rule(keep_recent=st.integers(min_value=-1, max_value=4), dry_run=st.booleans())
    def archive_deltas_rule(self, keep_recent: int, dry_run: bool) -> None:
        if keep_recent < 0:
            with pytest.raises(ValueError, match="keep_recent"):
                archive_deltas(
                    self.eidos_dir,
                    keep_recent=keep_recent,
                    include_explorations=False,
                    dry_run=dry_run,
                )
            return

        non_archived_terminal = sorted(
            [m for m in self.deltas.values() if not m.is_archived and m.status in ("applied", "rejected")],
            key=lambda m: _sequence_sort_key(m.doc_id, "DLT"),
        )
        active_non_archived_count = sum(
            1 for m in self.deltas.values() if not m.is_archived and m.status in ACTIVE_DELTA_STATUSES
        )

        if keep_recent == 0:
            expected_to_archive = non_archived_terminal
            expected_retained: list[_DeltaModel] = []
        elif len(non_archived_terminal) > keep_recent:
            expected_to_archive = non_archived_terminal[:-keep_recent]
            expected_retained = non_archived_terminal[-keep_recent:]
        else:
            expected_to_archive = []
            expected_retained = non_archived_terminal

        report = archive_deltas(
            self.eidos_dir,
            keep_recent=keep_recent,
            include_explorations=False,
            dry_run=dry_run,
        )
        drep = report["deltas"]
        assert drep["archived_ids"] == [m.doc_id for m in expected_to_archive]
        assert drep["retained_ids"] == [m.doc_id for m in expected_retained]
        assert drep["archived_count"] == len(expected_to_archive)
        assert drep["retained_terminal_count"] == len(expected_retained)
        assert drep["active_retained_count"] == active_non_archived_count

        if dry_run:
            for m in expected_to_archive:
                assert m.path.exists(), f"dry_run archive must not remove {m.path}"
        else:
            archive_dir = self.eidos_dir / "deltas" / "archive"
            for m in expected_to_archive:
                assert not m.path.exists(), f"Archived delta source still exists at {m.path}"
                matched_arch = [
                    p for p in archive_dir.glob("*.md") if p.is_file() and str(parse_spec_file(p).doc_id) == m.doc_id
                ]
                assert len(matched_arch) == 1, f"Expected 1 archived file for {m.doc_id}, got {matched_arch}"
                arch_doc = parse_spec_file(matched_arch[0])
                arch_errs = self._validator.validate_document(arch_doc)
                assert not arch_errs, f"Slim archived delta {m.doc_id} failed validation: {arch_errs}"
                assert str(arch_doc.frontmatter.get("status")) == m.status
                m.is_archived = True
                m.path = matched_arch[0].resolve()

            # Archiving again with the same keep_recent is idempotent
            idem = archive_deltas(
                self.eidos_dir,
                keep_recent=keep_recent,
                include_explorations=False,
                dry_run=True,
            )
            assert idem["deltas"]["archived_count"] == 0

    @invariant()
    def invariant_collision_free_ids_across_active_and_archive(self) -> None:
        deltas_dir = self.eidos_dir / "deltas"
        archive_dir = deltas_dir / "archive"
        active_files = sorted(deltas_dir.glob("*.md")) if deltas_dir.is_dir() else []
        archive_files = sorted(archive_dir.glob("*.md")) if archive_dir.is_dir() else []

        active_ids: list[str] = []
        for p in active_files:
            doc = parse_spec_file(p)
            assert doc.doc_type == "delta/mutation"
            active_ids.append(str(doc.doc_id))

        archive_ids: list[str] = []
        for p in archive_files:
            doc = parse_spec_file(p)
            assert doc.doc_type == "delta/mutation"
            archive_ids.append(str(doc.doc_id))

        assert len(active_ids) == len(set(active_ids)), f"Duplicate IDs in active deltas/: {active_ids}"
        assert len(archive_ids) == len(set(archive_ids)), f"Duplicate IDs in deltas/archive/: {archive_ids}"
        assert set(active_ids).isdisjoint(set(archive_ids)), (
            f"ID collision across active and archive dirs: {set(active_ids) & set(archive_ids)}"
        )
        assert set(active_ids) == {k for k, m in self.deltas.items() if not m.is_archived}
        assert set(archive_ids) == {k for k, m in self.deltas.items() if m.is_archived}

    @invariant()
    def invariant_list_and_summary_match_model(self) -> None:
        # 1. list_deltas(include_archived=False)
        listed_non_arch = list_deltas(self.eidos_dir, include_archived=False)
        expected_non_arch = {k: m for k, m in self.deltas.items() if not m.is_archived}
        assert {d["id"] for d in listed_non_arch} == set(expected_non_arch.keys())
        for d in listed_non_arch:
            m = expected_non_arch[d["id"]]
            assert d["status"] == m.status, f"list_deltas status mismatch for {m.doc_id}: {d['status']} != {m.status}"
            assert d["kind"] == m.kind
            assert d["is_archived"] is False
            assert d["is_active"] is (m.status in ACTIVE_DELTA_STATUSES)

        # 2. list_deltas(include_archived=True)
        listed_all = list_deltas(self.eidos_dir, include_archived=True)
        assert {d["id"] for d in listed_all} == set(self.deltas.keys())
        for d in listed_all:
            m = self.deltas[d["id"]]
            assert d["status"] == m.status, (
                f"list_deltas(all) status mismatch for {m.doc_id}: {d['status']} != {m.status}"
            )
            assert d["is_archived"] is m.is_archived
            assert d["is_active"] is (m.status in ACTIVE_DELTA_STATUSES)

        # 3. list_deltas(status_filter="active", include_archived=False)
        listed_active = list_deltas(self.eidos_dir, status_filter="active", include_archived=False)
        assert {d["id"] for d in listed_active} == {
            k for k, m in self.deltas.items() if not m.is_archived and m.status in ACTIVE_DELTA_STATUSES
        }

        # 4. get_delta_status_summary(include_archived=False & True)
        expected_archived_count = sum(1 for m in self.deltas.values() if m.is_archived)
        for inc_arch in (False, True):
            summary = get_delta_status_summary(self.eidos_dir, include_archived=inc_arch)
            scope = self.deltas if inc_arch else expected_non_arch
            assert summary["total"] == len(scope)
            assert summary["archived_count"] == expected_archived_count
            assert summary["active_count"] == sum(1 for m in scope.values() if m.status in ACTIVE_DELTA_STATUSES)
            for st_key in VALID_DELTA_STATUSES:
                actual_st_ids = {d["id"] for d in summary["by_status"][st_key]}
                expected_st_ids = {k for k, m in scope.items() if m.status == st_key}
                assert actual_st_ids == expected_st_ids, (
                    f"Summary mismatch for status={st_key} (include_archived={inc_arch}): "
                    f"{actual_st_ids} != {expected_st_ids}"
                )

    @rule(status_filter=st.sampled_from(list(VALID_DELTA_STATUSES)), include_archived=st.booleans())
    def check_list_deltas_status_filter(self, status_filter: str, include_archived: bool) -> None:
        filtered = list_deltas(self.eidos_dir, status_filter=status_filter, include_archived=include_archived)
        expected = {
            k for k, m in self.deltas.items() if m.status == status_filter and (include_archived or not m.is_archived)
        }
        assert {d["id"] for d in filtered} == expected


SpecDeltaLifecycleStateMachine.TestCase.settings = _STATEFUL_SETTINGS
TestSpecDeltaLifecycle = SpecDeltaLifecycleStateMachine.TestCase


# =============================================================================
# 2. Tier 1 #4: Memory Lifecycle & TTL Stateful Machine
# =============================================================================

_MEM_TEMPLATE_DIR: Path | None = None
_MEM_FIXTURE_INV_ID = inv_id("PBT-MEM-001")
_MEM_VALID_PROMOTE_TARGETS: tuple[tuple[str, str], ...] = (
    ("decision", "DEC-PBT-MEM-001"),
    ("invariant", _MEM_FIXTURE_INV_ID),
    ("policy", "POL-PBT-001"),
)
_MEM_PATH_TO_INFERRED_ENTITY: dict[str, str] = {
    "src/core/alpha.py": "CMP-ALPHA",
    "src/core/beta.py": "CMP-BETA",
}
_MEM_CATALOG_ENTITIES: frozenset[str] = frozenset({"CNT-CORE", "CMP-ALPHA", "CMP-BETA", "DOM-CORE", "POL-PBT-001"})
_MEM_CATEGORIES_ST = st.sampled_from(["feedback", "project", "reference"])
_MEM_INITIAL_STATUS_ST = st.sampled_from(["active", "draft"])
_MEM_TITLE_TEMPLATES_ST = st.sampled_from(
    [
        "Guard {tok} workflow",
        "Fix: {tok} #1 [wal]",
        "Note 'quoted' {tok}: check",
    ]
)
_MEM_ENTITY_CHOICES_ST = st.sampled_from(
    [
        [],
        ["CMP-ALPHA"],
        ["CMP-BETA"],
        ["CNT-CORE"],
        ["CMP-GHOST"],  # Missing entity -> deterministically stale
        ["CMP-ALPHA", "CNT-CORE"],
    ]
)
_MEM_PATH_CHOICES_ST = st.sampled_from(
    [
        [],
        ["src/core/alpha.py"],
        ["src/core/beta.py"],
        ["src/core/alpha.py", "src/core/beta.py"],
    ]
)
_MEM_EXPIRES_OFFSET_ST = st.one_of(
    st.none(),
    st.sampled_from([-10, -1, 0, 1, 7, 30, 90]),
)
_MEM_SOURCE_FILES_ST = st.sampled_from(["src/core/alpha.py", "src/core/beta.py"])
_MEM_PROMOTE_TARGET_ST = st.sampled_from(list(_MEM_VALID_PROMOTE_TARGETS))


def _cleanup_mem_template() -> None:
    global _MEM_TEMPLATE_DIR
    if _MEM_TEMPLATE_DIR is not None:
        shutil.rmtree(_MEM_TEMPLATE_DIR, ignore_errors=True)
        _MEM_TEMPLATE_DIR = None


atexit.register(_cleanup_mem_template)


def _get_memory_repo_template() -> Path:
    """Create a 1-commit Git+Eidos template repo once so state-machine examples clone via fast copytree."""
    global _MEM_TEMPLATE_DIR
    if _MEM_TEMPLATE_DIR is not None and _MEM_TEMPLATE_DIR.is_dir():
        return _MEM_TEMPLATE_DIR

    tpl = Path(tempfile.mkdtemp(prefix="eidos_pbt_mem_tpl_"))
    eidos_dir = write_minimal_eidos(tpl, system_id="SYS-MEM-PBT", title="PBT Memory Repo")
    write_text(
        eidos_dir / "domains" / "core" / "domain.md",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\n---\n# Core Domain\n",
    )
    write_text(
        eidos_dir / "policies" / "pol-pbt.md",
        "---\n"
        "type: product/policy\n"
        "id: POL-PBT-001\n"
        'title: "Deterministic Memory Policy"\n'
        "status: active\n"
        "category: governance\n"
        "severity: blocking\n"
        "invariants:\n"
        f"  - id: {_MEM_FIXTURE_INV_ID}\n"
        '    rule: "Memory freshness tests must pass an explicit simulated calendar date."\n'
        "---\n# Policy: Deterministic Memory Policy\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "cnt-core.md",
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core Container\n"
        "status: active\n"
        "domain: DOM-CORE\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: src/core\n"
        "decisions:\n"
        "  - id: DEC-PBT-MEM-001\n"
        '    title: "Simulated Clock Injection"\n'
        '    decision: "Always pass explicit today parameters in lifecycle tests."\n'
        '    rationale: "Avoids flaky wall-clock coupling."\n'
        "---\n# Core Container\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "cmp-alpha.md",
        "---\n"
        "type: tech/component\n"
        "id: CMP-ALPHA\n"
        "title: Alpha Component\n"
        "container: CNT-CORE\n"
        "status: active\n"
        "source_path: src/core/alpha.py\n"
        "---\n# Alpha Component\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "cmp-beta.md",
        "---\n"
        "type: tech/component\n"
        "id: CMP-BETA\n"
        "title: Beta Component\n"
        "container: CNT-CORE\n"
        "status: active\n"
        "source_path: src/core/beta.py\n"
        "---\n# Beta Component\n",
    )
    write_text(tpl / "src" / "core" / "alpha.py", "def alpha() -> int:\n    return 1\n")
    write_text(tpl / "src" / "core" / "beta.py", "def beta() -> int:\n    return 2\n")
    init_git_repo(tpl, commit_msg="initial pbt memory baseline", ts=1780272000)

    _MEM_TEMPLATE_DIR = tpl
    return tpl


@dataclass
class _MemoryModel:
    mem_id: str
    token: str
    title: str
    category: str
    status: str
    summary: str
    guidance: str
    why: str
    entities: list[str]
    paths: list[str]
    verified_at: str
    expires_at: str | None
    promoted_to: str | None
    is_archived: bool
    observed_expired_since_edit: bool = False


class MemoryLifecycleStateMachine(RuleBasedStateMachine):
    """Stateful model-based verification of ``eidos memory`` lifecycle, TTL monotonicity, and file-anchor freshness."""

    mem_ids: Bundle[str] = Bundle("mem_ids")

    def __init__(self) -> None:
        super().__init__()
        self._tmp_root = Path(tempfile.mkdtemp(prefix="eidos_pbt_mem_run_"))
        self.repo_root = self._tmp_root / "repo"
        shutil.copytree(_get_memory_repo_template(), self.repo_root)
        self.eidos_dir = self.repo_root / "eidos"

        # Prime index once while both anchored source files exist so path->component mappings are deterministic.
        idx = _graph_index_mod.get_architectural_index(repo_root=self.repo_root, eidos_dir=self.eidos_dir)
        idx.sync(force=False)

        self.current_day: date = date(2026, 6, 1)
        self.memories: dict[str, _MemoryModel] = {}
        self.existing_source_files: dict[str, bool] = {
            "src/core/alpha.py": True,
            "src/core/beta.py": True,
        }
        self._seq = 0
        self._validator = SpecValidator()
        # Verify empty-memory baseline before seeding the first memory
        assert list_memories(self.eidos_dir, include_archived=True, today=self.current_day) == []
        empty_audit = audit_memories(self.eidos_dir, check_overlaps=False, use_semantic=False, today=self.current_day)
        assert empty_audit["total"] == 0 and empty_audit["active"] == 0

    def teardown(self) -> None:
        _evict_temp_caches(self._tmp_root)
        shutil.rmtree(self._tmp_root, ignore_errors=True)

    def _expected_freshness(self, m: _MemoryModel) -> str:
        if m.is_archived:
            return "archived"
        if m.status != "active":
            return m.status
        if m.expires_at is not None and date.fromisoformat(m.expires_at) < self.current_day:
            return "expired"
        if any(eid not in _MEM_CATALOG_ENTITIES for eid in m.entities):
            return "stale"
        if not m.paths:
            return "fresh"
        if any(not self.existing_source_files.get(p, False) for p in m.paths):
            return "stale"
        return "fresh"

    def _infer_entities_for(self, paths: list[str]) -> list[str]:
        return sorted({_MEM_PATH_TO_INFERRED_ENTITY[p] for p in paths if p in _MEM_PATH_TO_INFERRED_ENTITY})

    def _add_and_register(
        self,
        *,
        title_tpl: str,
        category: str,
        status: str,
        entities: list[str],
        paths: list[str],
        auto_entities: bool,
        expires_offset: int | None,
        include_why: bool,
        explicit_summary: bool,
    ) -> str:
        self._seq += 1
        token = f"memsig{self._seq:03d}"
        title = title_tpl.format(tok=token)
        guidance = f"Follow verified rule for {token}: keep state synced."
        raw_summary = f"Operational note: {token} lifecycle [checked]." if explicit_summary else None
        expected_summary = raw_summary if raw_summary is not None else _derive_memory_summary(title, guidance)
        why = f"Prevents regression on {token}." if include_why else ""
        expires_at = (
            (self.current_day + timedelta(days=expires_offset)).isoformat() if expires_offset is not None else None
        )

        res = add_memory(
            self.eidos_dir,
            title=title,
            category=category,
            summary=raw_summary,
            guidance=guidance,
            why=why,
            entities=entities or None,
            paths=paths or None,
            auto_entities=auto_entities,
            expires_at=expires_at,
            status=status,
            use_semantic=False,
            today=self.current_day,
        )

        mem_id = str(res["id"])
        assert mem_id not in self.memories, f"Collision: add_memory reused existing ID {mem_id}"

        expected_inferred = self._infer_entities_for(paths) if (auto_entities and paths) else []
        expected_entities = list(dict.fromkeys([*entities, *expected_inferred]))
        assert res["inferred_entities"] == expected_inferred
        assert res["verified_at"] == self.current_day.isoformat()
        assert res["expires_at"] == expires_at
        assert res["summary"] == expected_summary

        model = _MemoryModel(
            mem_id=mem_id,
            token=token,
            title=title,
            category=category,
            status=status,
            summary=expected_summary,
            guidance=guidance,
            why=why,
            entities=expected_entities,
            paths=list(paths),
            verified_at=self.current_day.isoformat(),
            expires_at=expires_at,
            promoted_to=None,
            is_archived=False,
            observed_expired_since_edit=(
                status == "active" and expires_at is not None and date.fromisoformat(expires_at) < self.current_day
            ),
        )
        self.memories[mem_id] = model
        self._assert_show_and_frontmatter(mem_id)
        return mem_id

    @initialize(
        target=mem_ids,
        title_tpl=_MEM_TITLE_TEMPLATES_ST,
        category=_MEM_CATEGORIES_ST,
        status=_MEM_INITIAL_STATUS_ST,
        entities=_MEM_ENTITY_CHOICES_ST,
        paths=_MEM_PATH_CHOICES_ST,
        auto_entities=st.booleans(),
        expires_offset=_MEM_EXPIRES_OFFSET_ST,
        include_why=st.booleans(),
        explicit_summary=st.booleans(),
    )
    def init_first_memory(
        self,
        title_tpl: str,
        category: str,
        status: str,
        entities: list[str],
        paths: list[str],
        auto_entities: bool,
        expires_offset: int | None,
        include_why: bool,
        explicit_summary: bool,
    ) -> str:
        return self._add_and_register(
            title_tpl=title_tpl,
            category=category,
            status=status,
            entities=entities,
            paths=paths,
            auto_entities=auto_entities,
            expires_offset=expires_offset,
            include_why=include_why,
            explicit_summary=explicit_summary,
        )

    @rule(
        target=mem_ids,
        title_tpl=_MEM_TITLE_TEMPLATES_ST,
        category=_MEM_CATEGORIES_ST,
        status=_MEM_INITIAL_STATUS_ST,
        entities=_MEM_ENTITY_CHOICES_ST,
        paths=_MEM_PATH_CHOICES_ST,
        auto_entities=st.booleans(),
        expires_offset=_MEM_EXPIRES_OFFSET_ST,
        include_why=st.booleans(),
        explicit_summary=st.booleans(),
    )
    def add_memory_rule(
        self,
        title_tpl: str,
        category: str,
        status: str,
        entities: list[str],
        paths: list[str],
        auto_entities: bool,
        expires_offset: int | None,
        include_why: bool,
        explicit_summary: bool,
    ) -> str:
        return self._add_and_register(
            title_tpl=title_tpl,
            category=category,
            status=status,
            entities=entities,
            paths=paths,
            auto_entities=auto_entities,
            expires_offset=expires_offset,
            include_why=include_why,
            explicit_summary=explicit_summary,
        )

    @rule(
        bad_kind=st.sampled_from(["user_category", "bad_status", "bad_date", "empty_title"]),
    )
    def add_memory_rejects_invalid_inputs(self, bad_kind: str) -> None:
        before_count = len(list_memories(self.eidos_dir, include_archived=True, today=self.current_day))
        with pytest.raises(ValueError):
            if bad_kind == "user_category":
                add_memory(
                    self.eidos_dir, title="Personal pref", category="user", use_semantic=False, today=self.current_day
                )
            elif bad_kind == "bad_status":
                add_memory(
                    self.eidos_dir, title="Bad status", status="archived", use_semantic=False, today=self.current_day
                )
            elif bad_kind == "bad_date":
                add_memory(
                    self.eidos_dir,
                    title="Bad date",
                    expires_at="06/01/2026",
                    use_semantic=False,
                    today=self.current_day,
                )
            else:
                add_memory(self.eidos_dir, title="   ", use_semantic=False, today=self.current_day)
        after_count = len(list_memories(self.eidos_dir, include_archived=True, today=self.current_day))
        assert after_count == before_count

    @rule(
        mem_id=mem_ids,
        new_category=st.one_of(st.none(), _MEM_CATEGORIES_ST),
        new_status=st.one_of(st.none(), _MEM_INITIAL_STATUS_ST),
        new_entities=st.one_of(st.none(), _MEM_ENTITY_CHOICES_ST),
        new_paths=st.one_of(st.none(), _MEM_PATH_CHOICES_ST),
        replace_targets=st.booleans(),
        auto_entities=st.booleans(),
        expires_action=st.sampled_from(["keep", "clear", "set_past", "set_today", "set_future", "conflict"]),
        update_text=st.booleans(),
    )
    def update_memory_rule(
        self,
        mem_id: str,
        new_category: str | None,
        new_status: str | None,
        new_entities: list[str] | None,
        new_paths: list[str] | None,
        replace_targets: bool,
        auto_entities: bool,
        expires_action: str,
        update_text: bool,
    ) -> None:
        m = self.memories[mem_id]
        if expires_action == "conflict":
            before_show = show_memory(self.eidos_dir, mem_id, today=self.current_day)
            with pytest.raises(ValueError, match="Cannot combine"):
                update_memory(
                    self.eidos_dir,
                    mem_id,
                    expires_at=self.current_day.isoformat(),
                    clear_expires=True,
                    use_semantic=False,
                    today=self.current_day,
                )
            assert show_memory(self.eidos_dir, mem_id, today=self.current_day) == before_show
            return

        clear_expires = expires_action == "clear"
        expires_at: str | None = None
        if expires_action == "set_past":
            expires_at = (self.current_day - timedelta(days=3)).isoformat()
        elif expires_action == "set_today":
            expires_at = self.current_day.isoformat()
        elif expires_action == "set_future":
            expires_at = (self.current_day + timedelta(days=20)).isoformat()

        new_title = f"Updated: {m.token} #step-{self._seq}" if update_text else None
        new_summary = f"Refined summary: '{m.token}' step {self._seq}." if update_text else None
        new_guidance = f"Updated guidance for {m.token} step {self._seq}." if update_text else None
        new_why = f"Updated rationale for {m.token}." if update_text else None

        if m.is_archived or m.status in ("archived", "promoted"):
            before_show = show_memory(self.eidos_dir, mem_id, today=self.current_day)
            with pytest.raises(ValueError, match="Cannot update archived or promoted"):
                update_memory(
                    self.eidos_dir,
                    mem_id,
                    title=new_title,
                    category=new_category,
                    summary=new_summary,
                    guidance=new_guidance,
                    why=new_why,
                    entities=new_entities,
                    paths=new_paths,
                    replace_targets=replace_targets,
                    auto_entities=auto_entities,
                    expires_at=expires_at,
                    clear_expires=clear_expires,
                    status=new_status,
                    use_semantic=False,
                    today=self.current_day,
                )
            assert show_memory(self.eidos_dir, mem_id, today=self.current_day) == before_show
            return

        res = update_memory(
            self.eidos_dir,
            mem_id,
            title=new_title,
            category=new_category,
            summary=new_summary,
            guidance=new_guidance,
            why=new_why,
            entities=new_entities,
            paths=new_paths,
            replace_targets=replace_targets,
            auto_entities=auto_entities,
            expires_at=expires_at,
            clear_expires=clear_expires,
            status=new_status,
            use_semantic=False,
            today=self.current_day,
        )

        if new_title is not None:
            m.title = new_title
        if new_category is not None:
            m.category = new_category
        if new_status is not None:
            m.status = new_status
        if new_summary is not None:
            m.summary = new_summary
        if new_guidance is not None:
            m.guidance = new_guidance
        if new_why is not None:
            m.why = new_why

        if clear_expires:
            m.expires_at = None
            m.observed_expired_since_edit = False
        elif expires_at is not None:
            m.expires_at = expires_at
            m.observed_expired_since_edit = m.status == "active" and date.fromisoformat(expires_at) < self.current_day
        elif m.status != "active":
            m.observed_expired_since_edit = False

        if replace_targets:
            eff_entities = list(new_entities) if new_entities is not None else []
            eff_paths = list(new_paths) if new_paths is not None else []
        else:
            eff_entities = list(dict.fromkeys([*m.entities, *(new_entities or [])]))
            eff_paths = list(dict.fromkeys([*m.paths, *(new_paths or [])]))

        if auto_entities and eff_paths and (new_paths is not None or replace_targets):
            inferred = self._infer_entities_for(eff_paths)
            eff_entities = list(dict.fromkeys([*eff_entities, *inferred]))

        m.entities = eff_entities
        m.paths = eff_paths
        m.verified_at = self.current_day.isoformat()

        assert res["verified_at"] == m.verified_at
        assert res["expires_at"] == m.expires_at
        assert res["freshness"] == self._expected_freshness(m)
        self._assert_show_and_frontmatter(mem_id)

    @rule(
        mem_id=mem_ids,
        expires_action=st.sampled_from(["keep", "clear", "set_future", "set_today", "set_past", "conflict"]),
    )
    def verify_memory_rule(self, mem_id: str, expires_action: str) -> None:
        m = self.memories[mem_id]
        if expires_action == "conflict":
            before_show = show_memory(self.eidos_dir, mem_id, today=self.current_day)
            with pytest.raises(ValueError, match="Cannot combine"):
                verify_memory(
                    self.eidos_dir,
                    mem_id,
                    expires_at=self.current_day.isoformat(),
                    clear_expires=True,
                    today=self.current_day,
                )
            assert show_memory(self.eidos_dir, mem_id, today=self.current_day) == before_show
            return

        clear_expires = expires_action == "clear"
        expires_at: str | None = None
        if expires_action == "set_future":
            expires_at = (self.current_day + timedelta(days=30)).isoformat()
        elif expires_action == "set_today":
            expires_at = self.current_day.isoformat()
        elif expires_action == "set_past":
            expires_at = (self.current_day - timedelta(days=2)).isoformat()

        if m.is_archived or m.status in ("archived", "promoted"):
            before_show = show_memory(self.eidos_dir, mem_id, today=self.current_day)
            with pytest.raises(ValueError, match="Cannot verify archived or promoted"):
                verify_memory(
                    self.eidos_dir,
                    mem_id,
                    expires_at=expires_at,
                    clear_expires=clear_expires,
                    today=self.current_day,
                )
            assert show_memory(self.eidos_dir, mem_id, today=self.current_day) == before_show
            return

        res = verify_memory(
            self.eidos_dir,
            mem_id,
            expires_at=expires_at,
            clear_expires=clear_expires,
            today=self.current_day,
        )
        m.verified_at = self.current_day.isoformat()
        if clear_expires:
            m.expires_at = None
            m.observed_expired_since_edit = False
        elif expires_at is not None:
            m.expires_at = expires_at
            m.observed_expired_since_edit = m.status == "active" and date.fromisoformat(expires_at) < self.current_day

        assert res["verified_at"] == m.verified_at
        assert res["expires_at"] == m.expires_at
        assert res["freshness"] == self._expected_freshness(m)
        self._assert_show_and_frontmatter(mem_id)

    @rule(mem_id=mem_ids, target_pair=_MEM_PROMOTE_TARGET_ST, archive=st.booleans())
    def promote_memory_rule(self, mem_id: str, target_pair: tuple[str, str], archive: bool) -> None:
        to_kind, spec_id = target_pair
        m = self.memories[mem_id]
        res = promote_memory(
            self.eidos_dir,
            mem_id,
            to_kind=to_kind,
            spec_id=spec_id,
            archive=archive,
        )
        m.status = "promoted"
        m.promoted_to = spec_id
        m.is_archived = m.is_archived or archive
        m.observed_expired_since_edit = False

        assert res["status"] == "promoted"
        assert res["promoted_to"] == spec_id
        assert res["archived"] is m.is_archived
        self._assert_show_and_frontmatter(mem_id)

    @rule(mem_id=mem_ids)
    def promote_memory_invalid_target_rejected(self, mem_id: str) -> None:
        before_show = show_memory(self.eidos_dir, mem_id, today=self.current_day)
        with pytest.raises(ValueError):
            promote_memory(self.eidos_dir, mem_id, to_kind="policy", spec_id="POL-DOES-NOT-EXIST-999")
        assert show_memory(self.eidos_dir, mem_id, today=self.current_day) == before_show

    @rule(mem_id=mem_ids, with_reason=st.booleans())
    def archive_memory_rule(self, mem_id: str, with_reason: bool) -> None:
        m = self.memories[mem_id]
        reason = "Superseded by automated check." if with_reason else None

        if m.status == "promoted":
            before_show = show_memory(self.eidos_dir, mem_id, today=self.current_day)
            with pytest.raises(ValueError, match="already promoted"):
                archive_memory(self.eidos_dir, mem_id, reason=reason)
            assert show_memory(self.eidos_dir, mem_id, today=self.current_day) == before_show
            return

        was_archived = m.is_archived
        res = archive_memory(self.eidos_dir, mem_id, reason=reason)
        m.status = "archived"
        m.is_archived = True
        m.observed_expired_since_edit = False

        assert res["status"] == "archived"
        assert res["moved"] is (not was_archived)
        self._assert_show_and_frontmatter(mem_id)

    @rule(days=st.integers(min_value=1, max_value=60))
    def advance_day(self, days: int) -> None:
        previously_expired = {
            mid
            for mid, m in self.memories.items()
            if not m.is_archived and m.status == "active" and self._expected_freshness(m) == "expired"
        }
        self.current_day += timedelta(days=days)
        for mid in previously_expired:
            self.memories[mid].observed_expired_since_edit = True

        listed = list_memories(self.eidos_dir, include_archived=True, include_freshness=True, today=self.current_day)
        by_id = {e["id"]: e for e in listed}
        for mid in previously_expired:
            assert by_id[mid]["freshness"] == "expired", (
                f"TTL monotonicity violated: {mid} was expired before advancing {days}d, now {by_id[mid]['freshness']}"
            )

    @rule(rel_path=_MEM_SOURCE_FILES_ST)
    def toggle_anchored_source_file(self, rel_path: str) -> None:
        abs_path = self.repo_root / rel_path
        if self.existing_source_files[rel_path]:
            abs_path.unlink(missing_ok=True)
            self.existing_source_files[rel_path] = False
        else:
            fn_name = "alpha" if rel_path.endswith("alpha.py") else "beta"
            write_text(abs_path, f"def {fn_name}() -> int:\n    return 1\n")
            self.existing_source_files[rel_path] = True

    @rule(mem_id=mem_ids)
    def search_memory_rule(self, mem_id: str) -> None:
        m = self.memories[mem_id]
        hits = search_memories(self.eidos_dir, m.token, limit=20, use_semantic=False, today=self.current_day)
        matched = [h for h in hits if h["id"] == mem_id]
        if m.status == "active" and not m.is_archived:
            assert len(matched) == 1, f"Active memory {mem_id} ({m.token}) missing from search_memories: {hits}"
            assert matched[0]["freshness"] == self._expected_freshness(m)
            assert matched[0]["status"] == "active"
            assert matched[0]["category"] == m.category
        else:
            assert matched == [], f"Inactive/archived memory {mem_id} leaked into search_memories: {matched}"

    @rule()
    def audit_with_bm25_overlaps_matches_counts(self) -> None:
        audit_no_ov = audit_memories(self.eidos_dir, check_overlaps=False, use_semantic=False, today=self.current_day)
        audit_with_ov = audit_memories(self.eidos_dir, check_overlaps=True, use_semantic=False, today=self.current_day)
        for key in ("total", "active", "draft", "promoted", "archived", "fresh", "stale", "expired", "untargeted"):
            assert audit_with_ov[key] == audit_no_ov[key]

    @rule(
        category=_MEM_CATEGORIES_ST,
        entity=st.sampled_from(["CMP-ALPHA", "CMP-BETA", "CNT-CORE", "CMP-GHOST"]),
    )
    def check_list_memories_filters(self, category: str, entity: str) -> None:
        cat_listed = list_memories(
            self.eidos_dir,
            category=category,
            include_archived=True,
            include_freshness=False,
            today=self.current_day,
        )
        assert {e["id"] for e in cat_listed} == {mid for mid, m in self.memories.items() if m.category == category}

        ent_listed = list_memories(
            self.eidos_dir,
            entity=entity,
            include_archived=True,
            include_freshness=False,
            today=self.current_day,
        )
        assert {e["id"] for e in ent_listed} == {mid for mid, m in self.memories.items() if entity in m.entities}

    @rule(mem_id=mem_ids)
    def check_show_memory_and_schema_roundtrip(self, mem_id: str) -> None:
        self._assert_show_and_frontmatter(mem_id)

    def _assert_show_and_frontmatter(self, mid: str) -> None:
        m = self.memories[mid]
        detail = show_memory(self.eidos_dir, mid, today=self.current_day)
        assert detail["id"] == m.mem_id
        assert detail["title"] == m.title
        assert detail["category"] == m.category
        assert detail["status"] == m.status
        assert detail["summary"] == m.summary
        assert detail["targets"] == {"entities": m.entities, "paths": m.paths}
        assert detail["verified_at"] == m.verified_at
        assert detail["expires_at"] == m.expires_at
        assert detail["promoted_to"] == m.promoted_to
        assert detail["is_archived"] is m.is_archived
        assert detail["freshness"] == self._expected_freshness(m)
        assert detail["guidance"] == m.guidance
        assert detail["why"] == m.why

        doc = parse_spec_file(Path(detail["path"]))
        assert not doc.errors, f"Parse errors on {mid}: {doc.errors}"
        val_errors = self._validator.validate_document(doc, root_dir=self.eidos_dir)
        assert not val_errors, f"Schema validation errors on {mid}: {val_errors}"
        assert doc.frontmatter.get("type") == "agent/memory"
        assert doc.frontmatter.get("id") == m.mem_id
        assert doc.frontmatter.get("title") == m.title
        assert doc.frontmatter.get("category") == m.category
        assert doc.frontmatter.get("status") == m.status
        assert doc.frontmatter.get("summary") == m.summary
        assert str(doc.frontmatter.get("verified_at")) == m.verified_at
        assert doc.frontmatter.get("expires_at") == m.expires_at
        assert doc.frontmatter.get("promoted_to") == m.promoted_to

    @invariant()
    def invariant_list_audit_ttl_and_frontmatter_match_model(self) -> None:
        # 1. list_memories(include_archived=True) vs model (single batched freshness pass)
        listed_all = list_memories(
            self.eidos_dir,
            include_archived=True,
            include_freshness=True,
            today=self.current_day,
        )
        assert {e["id"] for e in listed_all} == set(self.memories.keys())
        by_id = {e["id"]: e for e in listed_all}

        for mid, m in self.memories.items():
            entry = by_id[mid]
            expected_fresh = self._expected_freshness(m)
            assert entry["title"] == m.title
            assert entry["category"] == m.category
            assert entry["status"] == m.status
            assert entry["summary"] == m.summary
            assert entry["targets"] == {"entities": m.entities, "paths": m.paths}
            assert entry["verified_at"] == m.verified_at
            assert entry["expires_at"] == m.expires_at
            assert entry["promoted_to"] == m.promoted_to
            assert entry["is_archived"] is m.is_archived
            assert entry["freshness"] == expected_fresh, (
                f"Freshness mismatch for {mid} on {self.current_day}: "
                f"actual={entry['freshness']} ({entry['freshness_reason']}), expected={expected_fresh}"
            )

            # Strict TTL freshness monotonicity: expired iff expires_at < current_day for active non-archived memories
            if not m.is_archived and m.status == "active":
                is_past_ttl = m.expires_at is not None and date.fromisoformat(m.expires_at) < self.current_day
                assert (entry["freshness"] == "expired") is is_past_ttl
                if m.observed_expired_since_edit:
                    assert entry["freshness"] == "expired"
                if entry["freshness"] == "expired":
                    m.observed_expired_since_edit = True

            # Direct on-disk frontmatter roundtrip check on every memory after every step
            doc = parse_spec_file(Path(entry["path"]))
            assert not doc.errors, f"Parse errors on {mid}: {doc.errors}"
            assert doc.frontmatter.get("type") == "agent/memory"
            assert doc.frontmatter.get("id") == m.mem_id
            assert doc.frontmatter.get("title") == m.title
            assert doc.frontmatter.get("category") == m.category
            assert doc.frontmatter.get("status") == m.status
            assert doc.frontmatter.get("summary") == m.summary
            assert str(doc.frontmatter.get("verified_at")) == m.verified_at
            assert doc.frontmatter.get("expires_at") == m.expires_at
            assert doc.frontmatter.get("promoted_to") == m.promoted_to

        # 2. list_memories(include_archived=False) excludes both archived AND promoted memories
        listed_live = list_memories(
            self.eidos_dir,
            include_archived=False,
            include_freshness=False,
            today=self.current_day,
        )
        expected_live_ids = {
            mid for mid, m in self.memories.items() if not m.is_archived and m.status not in ("archived", "promoted")
        }
        assert {e["id"] for e in listed_live} == expected_live_ids

        # 3. audit_memories counts & status/freshness partitions strictly match model
        audit = audit_memories(
            self.eidos_dir,
            check_overlaps=False,
            use_semantic=False,
            today=self.current_day,
            entries=listed_all,
        )
        active_models = [m for m in self.memories.values() if not m.is_archived and m.status == "active"]
        expected_draft = sum(1 for m in self.memories.values() if m.status == "draft")
        expected_promoted = sum(1 for m in self.memories.values() if m.status == "promoted")
        expected_archived = sum(
            1
            for m in self.memories.values()
            if m.status == "archived" or (m.is_archived and m.status not in ("promoted", "draft"))
        )

        assert audit["total"] == len(self.memories)
        assert audit["active"] == len(active_models)
        assert audit["draft"] == expected_draft
        assert audit["promoted"] == expected_promoted
        assert audit["archived"] == expected_archived
        assert audit["total"] == audit["active"] + audit["draft"] + audit["promoted"] + audit["archived"]

        expected_fresh_ids = {m.mem_id for m in active_models if self._expected_freshness(m) == "fresh"}
        expected_stale_ids = {m.mem_id for m in active_models if self._expected_freshness(m) == "stale"}
        expected_expired_ids = {m.mem_id for m in active_models if self._expected_freshness(m) == "expired"}
        expected_untargeted_ids = {m.mem_id for m in active_models if not m.entities and not m.paths}

        assert audit["fresh"] == len(expected_fresh_ids)
        assert audit["stale"] == len(expected_stale_ids)
        assert audit["expired"] == len(expected_expired_ids)
        assert audit["unverifiable"] == 0
        assert audit["untargeted"] == len(expected_untargeted_ids)
        assert audit["active"] == audit["fresh"] + audit["stale"] + audit["expired"] + audit["unverifiable"]
        assert {e["id"] for e in audit["stale_memories"]} == expected_stale_ids
        assert {e["id"] for e in audit["expired_memories"]} == expected_expired_ids
        assert {e["id"] for e in audit["untargeted_memories"]} == expected_untargeted_ids


MemoryLifecycleStateMachine.TestCase.settings = _STATEFUL_SETTINGS
TestMemoryLifecycle = MemoryLifecycleStateMachine.TestCase


# =============================================================================
# 3. Pure Portal Seams PBTs (200 examples each, deterministic)
# =============================================================================

_PORTAL_DOC_TYPES_ST = st.sampled_from(
    [
        "product/system",
        "tech/architecture",
        "product/domain",
        "product/capability",
        "product/persona",
        "product/policy",
        "tech/container",
        "tech/component",
        "tech/contract",
        "delta/mutation",
        "product/exploration",
        "agent/memory",
    ]
)

_ADVERSARIAL_SCALAR_ST: st.SearchStrategy[Any] = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-999, max_value=9999),
    st.floats(allow_nan=False, allow_infinity=False, min_value=-1e4, max_value=1e4),
    st.dates(min_value=date(2020, 1, 1), max_value=date(2035, 12, 31)),
    st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 _-.:/", max_size=24),
    st.sampled_from(["", "   ", "\t\n", "true", "false", "applied", "REJECTED", "  Applied  ", "proposed"]),
    st.lists(st.integers(min_value=0, max_value=5), max_size=3),
    st.dictionaries(st.sampled_from(["a", "b"]), st.integers(min_value=0, max_value=5), max_size=2),
)

_SAFE_FILENAME_ST = st.builds(
    lambda stem: f"{stem}.md",
    st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_-", min_size=1, max_size=18),
)


_VIRTUAL_PORTAL_ROOT = Path(Path.cwd().anchor) / "virtual" / "eidos_portal_repo"
_EXTERNAL_PORTAL_ROOT = Path(Path.cwd().anchor) / "external" / "specs"


@st.composite
def _adversarial_spec_documents_st(
    draw: st.DrawFn,
) -> tuple[list[SpecDocument], Path]:
    """Generate adversarial/malformed ``SpecDocument`` lists for ``assemble_portal_spec_items``."""
    repo_root = _VIRTUAL_PORTAL_ROOT
    count = draw(st.integers(min_value=0, max_value=8))
    docs: list[SpecDocument] = []

    for idx in range(count):
        doc_type = draw(_PORTAL_DOC_TYPES_ST)
        fname = draw(_SAFE_FILENAME_ST)
        path_kind = draw(st.sampled_from(["inside_abs", "rel_plain", "rel_dot", "outside_abs"]))
        if path_kind == "inside_abs":
            file_path = repo_root / "eidos" / f"dir_{idx % 3}" / fname
        elif path_kind == "rel_plain":
            file_path = Path("eidos") / f"dir_{idx % 3}" / fname
        elif path_kind == "rel_dot":
            file_path = Path(".") / "eidos" / f"dir_{idx % 3}" / fname
        else:
            file_path = _EXTERNAL_PORTAL_ROOT / fname

        raw_id: Any = draw(_ADVERSARIAL_SCALAR_ST)
        raw_title: Any = draw(_ADVERSARIAL_SCALAR_ST)

        fm_kind = draw(st.sampled_from(["normal_dict", "delta_dict", "malformed_non_dict"]))
        raw_fm: Any
        if fm_kind == "malformed_non_dict":
            raw_fm = draw(st.sampled_from([None, ["bad"], "corrupt", 42]))
        else:
            status_val: Any = draw(
                st.one_of(
                    st.sampled_from(
                        ["proposed", "in_review", "approved", "applied", "rejected", "APPLIED", " Rejected "]
                    ),
                    _ADVERSARIAL_SCALAR_ST,
                )
            )
            intent_val: Any = draw(
                st.one_of(
                    st.fixed_dictionaries({"kind": _ADVERSARIAL_SCALAR_ST, "motivation": _ADVERSARIAL_SCALAR_ST}),
                    _ADVERSARIAL_SCALAR_ST,
                )
            )
            raw_fm = {
                "type": doc_type,
                "id": raw_id,
                "title": raw_title,
                "status": status_val,
                "intent": intent_val,
                "nested": {"k": draw(st.integers(min_value=0, max_value=10))},
                "extra": draw(_ADVERSARIAL_SCALAR_ST),
            }

        body_text = draw(
            st.one_of(
                st.just(""),
                st.just("# Heading\n\nVERBOSE_BODY_ONLY_PAYLOAD\n"),
                st.text(alphabet="abcXYZ0123# \n_-", min_size=1, max_size=32),
            )
        )
        errors = draw(st.lists(st.text(alphabet="abc ", min_size=1, max_size=10), max_size=2))
        docs.append(
            SpecDocument(
                file_path=file_path,
                frontmatter=cast(dict[str, Any], raw_fm),
                body=body_text,
                doc_type=doc_type,
                doc_id=cast(str, raw_id),
                schema_ref=f"{doc_type}.schema.yaml",
                title=cast(str | None, raw_title),
                errors=errors,
            )
        )

    return docs, repo_root


_ASSEMBLE_EDGE_CASE_BUNDLE: tuple[list[SpecDocument], Path] = (
    [
        SpecDocument(
            file_path=_VIRTUAL_PORTAL_ROOT / "eidos" / "deltas" / "d1.md",
            frontmatter={
                "status": "APPLIED",
                "intent": {"motivation": date(2026, 7, 4)},
            },
            body="# Verbose\n\nVERBOSE_BODY_ONLY_PAYLOAD\n",
            doc_type="delta/mutation",
            doc_id=cast(str, 404),
            title=cast(str | None, True),
        ),
        SpecDocument(
            file_path=_VIRTUAL_PORTAL_ROOT / "eidos" / "deltas" / "d2.md",
            frontmatter={
                "status": "rejected",
                "intent": cast(Any, ["not", "a", "dict"]),
            },
            body="# Verbose\n\nVERBOSE_BODY_ONLY_PAYLOAD\n",
            doc_type="delta/mutation",
            doc_id=cast(str, None),
            title=cast(str | None, "   "),
        ),
        SpecDocument(
            file_path=_VIRTUAL_PORTAL_ROOT / "eidos" / "deltas" / "d3.md",
            frontmatter={
                "status": "proposed",
                "intent": {"motivation": "Keep active body"},
            },
            body="# Active\n\nVERBOSE_BODY_ONLY_PAYLOAD\n",
            doc_type="delta/mutation",
            doc_id=cast(str, 0),
            title=cast(str | None, False),
        ),
        SpecDocument(
            file_path=Path("./eidos/architecture/containers/c1.md"),
            frontmatter=cast(Any, None),
            body="Keep container body intact.",
            doc_type="tech/container",
            doc_id="CNT-1",
            title=cast(str | None, None),
        ),
    ],
    _VIRTUAL_PORTAL_ROOT,
)


@_PURE_PBT_SETTINGS
@given(bundle=_adversarial_spec_documents_st())
@example(bundle=_ASSEMBLE_EDGE_CASE_BUNDLE)
def test_pbt_assemble_portal_spec_items_coercion_and_non_mutation(
    bundle: tuple[list[SpecDocument], Path],
) -> None:
    """Verify strict string coercion, path normalization, and caller frontmatter immutability."""
    documents, repo_root = bundle
    fm_snapshots = [copy.deepcopy(doc.frontmatter) for doc in documents]
    body_snapshots = [doc.body for doc in documents]

    specs, _ = assemble_portal_spec_items(documents, repo_root)

    for doc, orig_fm, orig_body, item in zip(documents, fm_snapshots, body_snapshots, specs, strict=True):
        # Input frontmatter and body are never mutated
        assert doc.frontmatter == orig_fm
        assert doc.body == orig_body

        # Strict string coercion on scalar fields (int/float/bool/date/None/containers)
        expected_id = _coerce_portal_str(doc.doc_id)
        expected_title = _coerce_portal_str(doc.title, expected_id)
        assert isinstance(item["id"], str) and item["id"] == expected_id
        assert isinstance(item["title"], str) and item["title"] == expected_title
        assert isinstance(item["path"], str) and "\\" not in item["path"]
        assert not item["path"].startswith("./")
        if doc.file_path.is_absolute():
            try:
                expected_rel = doc.file_path.relative_to(repo_root).as_posix()
            except ValueError:
                expected_rel = None
            if expected_rel is not None:
                assert item["path"] == expected_rel
        assert item["filename"] == Path(doc.file_path).name
        assert isinstance(item["frontmatter"], dict)

        # Returned frontmatter is a defensive copy (mutating top-level key does not mutate doc.frontmatter)
        if isinstance(doc.frontmatter, dict):
            assert item["frontmatter"] == doc.frontmatter
            assert item["frontmatter"] is not doc.frontmatter
            item["frontmatter"]["__pbt_probe__"] = True
            assert "__pbt_probe__" not in doc.frontmatter
        else:
            assert item["frontmatter"] == {}


@_PURE_PBT_SETTINGS
@given(bundle=_adversarial_spec_documents_st())
@example(bundle=_ASSEMBLE_EDGE_CASE_BUNDLE)
def test_pbt_assemble_portal_spec_items_partition_bijection_and_determinism(
    bundle: tuple[list[SpecDocument], Path],
) -> None:
    """Verify exact ``(specs, specs_by_type)`` partition bijection, order preservation, and determinism."""
    documents, repo_root = bundle

    specs_a, by_type_a = assemble_portal_spec_items(documents, repo_root)
    specs_b, by_type_b = assemble_portal_spec_items(documents, repo_root)

    # Pure determinism
    assert specs_a == specs_b
    assert by_type_a == by_type_b

    # Exact (specs, specs_by_type) bijection & order preservation
    assert len(specs_a) == len(documents)
    assert sum(len(group) for group in by_type_a.values()) == len(specs_a)
    assert set(by_type_a.keys()) == {doc.doc_type for doc in documents}
    for doc, item in zip(documents, specs_a, strict=True):
        assert item["type"] == doc.doc_type
        assert item["schema"] == doc.schema_ref
        assert item["is_valid"] is doc.is_valid
        assert item["errors"] == doc.errors
    for doc_type, group in by_type_a.items():
        expected_group = [item for item in specs_a if item["type"] == doc_type]
        assert group == expected_group
        assert all(left is right for left, right in zip(group, expected_group, strict=True))


@_PURE_PBT_SETTINGS
@given(bundle=_adversarial_spec_documents_st())
@example(bundle=_ASSEMBLE_EDGE_CASE_BUNDLE)
def test_pbt_assemble_portal_spec_items_terminal_delta_compaction(
    bundle: tuple[list[SpecDocument], Path],
) -> None:
    """Verify applied/rejected delta body compaction vs verbatim preservation for active deltas and non-deltas."""
    documents, repo_root = bundle
    specs, _ = assemble_portal_spec_items(documents, repo_root)

    for doc, item in zip(documents, specs, strict=True):
        doc_fm = doc.frontmatter if isinstance(doc.frontmatter, dict) else {}
        if doc.doc_type == "delta/mutation":
            norm_status = _coerce_portal_str(doc_fm.get("status"), "proposed").strip().lower()
            if norm_status in ("applied", "rejected"):
                raw_intent = doc_fm.get("intent")
                intent_dict = raw_intent if isinstance(raw_intent, dict) else {}
                mot = _coerce_portal_str(intent_dict.get("motivation")).strip()
                expected_body = f"# SpecDelta: {item['title']}\n\n{mot}\n" if mot else f"# SpecDelta: {item['title']}\n"
                assert item["body"] == expected_body
                if "VERBOSE_BODY_ONLY_PAYLOAD" not in item["title"] and "VERBOSE_BODY_ONLY_PAYLOAD" not in mot:
                    assert "VERBOSE_BODY_ONLY_PAYLOAD" not in item["body"]
            else:
                assert item["body"] == doc.body
        else:
            assert item["body"] == doc.body


# --- Seam B: compact_portal_payload(data) ---

_ADVERSARIAL_SPEC_ID_ST = st.one_of(
    st.sampled_from(
        [
            "CAP-A",
            "cap-a",
            "Cap-A",
            "CAP-DUP",
            "CON",
            "con",
            "NUL",
            "PRN",
            "AUX",
            "COM1",
            "LPT9",
            "CON.txt",
            "nul.md",
            ".CON",
            "   ",
            "",
            "../escape/id",
            "a/b\\c:d*e?f",
            "X" * 135,
            "X" * 136,
            "Y" * 125 + "1",
            "Y" * 125 + "2",
            "CON" + "_" * 130 + "a",
        ]
    ),
    st.text(alphabet="abcABC0123456789-_./ \\:", min_size=0, max_size=28),
    st.builds(lambda c, n: c * n, st.sampled_from(["A", "z", "0"]), st.integers(min_value=121, max_value=160)),
)

_SAFE_CHUNK_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.json$")


@st.composite
def _portal_payload_st(draw: st.DrawFn) -> dict[str, Any]:
    """Generate rich portal payloads stressing ID collisions, reserved names, long IDs, and historical deltas."""
    n_specs = draw(st.integers(min_value=0, max_value=8))
    specs: list[dict[str, Any]] = []
    capabilities: list[dict[str, Any]] = []
    components: list[dict[str, Any]] = []

    for idx in range(n_specs):
        spec_id = draw(_ADVERSARIAL_SPEC_ID_ST)
        body = draw(
            st.one_of(
                st.just(""),
                st.just(f"# Spec {idx}\n\nBody text for {spec_id}.\n"),
                st.text(alphabet="abcXYZ0123 \n#`-", min_size=1, max_size=32),
            )
        )
        fm: dict[str, Any] = {
            "id": spec_id,
            "status": draw(st.sampled_from(["active", "proposed", "applied", 123, True, None])),
            "title": f"Title {idx}",
            "decisions": [
                {
                    "id": f"DEC-{idx}",
                    "title": draw(st.sampled_from(["Choice", 42, True])),
                    "decision": "Keep pure seam",
                    "rationale": "Deterministic PBT coverage",
                }
            ],
            "invariants": [
                {
                    "id": f"RULE-{idx}",
                    "rule": draw(st.sampled_from(["Must hold", 99])),
                    "test_binding": "tests/test_pbt_stateful_lifecycle.py::test_x",
                }
            ],
            "technical": {
                "containers": ["CNT-1"],
                "invariants": [{"id": f"TECH-{idx}", "rule": "Tech rule"}],
            },
            "vcs": {"branch": draw(st.sampled_from(["main", 7, None])), "base_commit": "abc1234"},
            "steps": [{"client": "CLT-WEB", "screen": "SCR-HOME"}, {"screen": "SCR-NO-CLIENT"}],
        }
        spec_item: dict[str, Any] = {
            "id": spec_id,
            "title": f"Title {idx}",
            "type": draw(st.sampled_from(["product/capability", "tech/container", "delta/mutation", "design/flow"])),
            "path": f"eidos/spec_{idx}.md",
            "frontmatter": fm,
            "body": body,
            "is_valid": True,
            "errors": [],
        }
        specs.append(spec_item)
        if spec_id:
            if idx % 2 == 0:
                capabilities.append({"id": spec_id, "title": f"Title {idx}", "body": body})
            else:
                components.append(
                    {
                        "id": spec_id,
                        "title": f"Title {idx}",
                        "description": body,
                        "internal_components": [{"id": spec_id, "description": body}],
                    }
                )

    deltas: dict[str, list[dict[str, Any]]] = {}
    for status_key in ("proposed", "in_review", "approved", "applied", "rejected"):
        d_count = draw(st.integers(min_value=0, max_value=2))
        d_list: list[dict[str, Any]] = []
        for j in range(d_count):
            is_arch = draw(st.booleans()) if status_key in ("applied", "rejected", "proposed") else False
            muts = [
                {
                    "operation": draw(st.sampled_from(["modify", "add", "remove", 7, None])),
                    "target": draw(st.sampled_from(["CNT-CORE", "CMP-ALPHA", 42])),
                    "title": draw(st.sampled_from(["Update", "", None, 101])),
                    "details": "Verbose mutation details that should be compacted on historical deltas.",
                    "expect": {"frontmatter": {"status": "active"}},
                    "entity_type": "container",
                }
            ]
            d_list.append(
                {
                    "id": f"DLT-2026-{status_key[:3].upper()}-{j}",
                    "status": status_key,
                    "is_archived": is_arch,
                    "mutations": muts,
                    "body": f"# Delta {status_key} {j}\n",
                }
            )
        deltas[status_key] = d_list

    return {
        "overview": {"total_specs": len(specs)},
        "specs": specs,
        "capabilities": capabilities,
        "components": components,
        "deltas": deltas,
    }


_COMPACT_EDGE_CASE_PAYLOAD: dict[str, Any] = {
    "overview": {"total_specs": 8},
    "specs": [
        {
            "id": "CAP-A",
            "title": "Upper",
            "type": "product/capability",
            "frontmatter": {"status": "active"},
            "body": "Body upper",
        },
        {
            "id": "cap-a",
            "title": "Lower",
            "type": "product/capability",
            "frontmatter": {"status": "active"},
            "body": "Body lower",
        },
        {
            "id": "CAP-A",
            "title": "Dup 1",
            "type": "product/capability",
            "frontmatter": {"status": "active"},
            "body": "Body dup 1",
        },
        {
            "id": "CAP-A",
            "title": "Dup 2",
            "type": "product/capability",
            "frontmatter": {"status": "active"},
            "body": "Body dup 2",
        },
        {
            "id": "CON",
            "title": "Win CON",
            "type": "tech/container",
            "frontmatter": {"status": "active"},
            "body": "Win CON body",
        },
        {
            "id": "NUL",
            "title": "Win NUL",
            "type": "tech/container",
            "frontmatter": {"status": "active"},
            "body": "Win NUL body",
        },
        {
            "id": "PRN",
            "title": "Win PRN",
            "type": "tech/container",
            "frontmatter": {"status": "active"},
            "body": "Win PRN body",
        },
        {
            "id": "LONG-" + "X" * 140,
            "title": "Long",
            "type": "tech/component",
            "frontmatter": {"status": "active"},
            "body": "Long body",
        },
    ],
    "capabilities": [{"id": "CAP-A", "body": "Body dup 2"}],
    "components": [],
    "deltas": {
        "proposed": [
            {
                "id": "DLT-1",
                "status": "proposed",
                "is_archived": False,
                "mutations": [
                    {
                        "operation": "modify",
                        "target": "CNT-1",
                        "details": "Keep me",
                        "expect": {"frontmatter": {"status": "active"}},
                    }
                ],
            }
        ],
        "applied": [
            {
                "id": "DLT-2",
                "status": "applied",
                "is_archived": False,
                "mutations": [
                    {
                        "operation": "modify",
                        "target": "CNT-1",
                        "title": "T",
                        "details": "Drop me",
                        "expect": {"frontmatter": {"status": "active"}},
                    }
                ],
            }
        ],
        "rejected": [
            {
                "id": "DLT-3",
                "status": "rejected",
                "is_archived": True,
                "mutations": [{"operation": "remove", "target": "CMP-1", "details": "Drop me"}],
            }
        ],
    },
}


@_PURE_PBT_SETTINGS
@given(data=_portal_payload_st())
@example(data=_COMPACT_EDGE_CASE_PAYLOAD)
def test_pbt_compact_portal_payload_caller_immutability_and_determinism(data: dict[str, Any]) -> None:
    """Verify ``compact_portal_payload`` never mutates caller ``data`` and is deterministic."""
    snapshot = copy.deepcopy(data)

    boot_a, chunks_a = compact_portal_payload(data)
    assert data == snapshot

    boot_b, chunks_b = compact_portal_payload(data)
    assert data == snapshot
    assert boot_a == boot_b
    assert chunks_a == chunks_b


@_PURE_PBT_SETTINGS
@given(data=_portal_payload_st())
@example(data=_COMPACT_EDGE_CASE_PAYLOAD)
def test_pbt_compact_portal_payload_chunk_resolution_and_spec_chunk_schema(data: dict[str, Any]) -> None:
    """Verify 1:1 ``body_chunk`` resolution, zero case-insensitive/Windows/length collisions, and ``SpecChunk`` schema."""
    bootstrap, chunks_by_rel_path = compact_portal_payload(data)
    orig_specs = [s for s in (data.get("specs") or []) if isinstance(s, dict)]
    boot_specs = bootstrap["specs"]
    assert len(boot_specs) == len(orig_specs)

    # Zero case-insensitive filename collisions & strict OS/URL safety
    lower_keys = {k.lower() for k in chunks_by_rel_path}
    assert len(lower_keys) == len(chunks_by_rel_path), f"Case-insensitive chunk collision: {list(chunks_by_rel_path)}"
    for chunk_rel, chunk in chunks_by_rel_path.items():
        assert chunk_rel.startswith("specs/")
        chunk_name = chunk_rel.removeprefix("specs/")
        assert "/" not in chunk_name and "\\" not in chunk_name
        assert _SAFE_CHUNK_FILENAME_RE.match(chunk_name), f"Unsafe chunk filename: {chunk_name!r}"
        assert len(chunk_name) <= _MAX_SPEC_CHUNK_BASE_LEN + 32
        first_stem_part = chunk_name.removesuffix(".json").split(".", 1)[0].upper()
        assert first_stem_part not in _WINDOWS_RESERVED_STEMS, f"Windows reserved chunk name: {chunk_name!r}"

        # Strict SpecChunk structure: {"id", "body", "frontmatter"}
        assert set(chunk.keys()) == {"id", "body", "frontmatter"}
        assert isinstance(chunk["id"], str) and chunk["id"] != ""
        assert isinstance(chunk["body"], str) and chunk["body"] != ""
        assert isinstance(chunk["frontmatter"], dict)

    referenced_chunks: list[str] = []
    for idx, (orig_spec, boot_spec) in enumerate(zip(orig_specs, boot_specs, strict=True)):
        expected_spec_id = str(orig_spec.get("id") or f"spec-{idx + 1}")
        orig_body = str(orig_spec.get("body") or "")
        assert boot_spec["body"] == ""
        if orig_body:
            rel = boot_spec.get("body_chunk")
            assert isinstance(rel, str) and rel in chunks_by_rel_path
            referenced_chunks.append(rel)
            assert chunks_by_rel_path[rel]["id"] == expected_spec_id
        else:
            assert "body_chunk" not in boot_spec

    # Exact 1:1 bijection between chunked specs and chunks_by_rel_path
    assert len(referenced_chunks) == len(set(referenced_chunks)) == len(chunks_by_rel_path)
    assert set(referenced_chunks) == set(chunks_by_rel_path.keys())


@_PURE_PBT_SETTINGS
@given(data=_portal_payload_st())
@example(data=_COMPACT_EDGE_CASE_PAYLOAD)
def test_pbt_compact_portal_payload_lossless_reconstruction_and_hydrate_idempotence(data: dict[str, Any]) -> None:
    """Verify lossless body+frontmatter reconstruction from chunks and hydrate->recompact fixed-point idempotence."""
    bootstrap, chunks_by_rel_path = compact_portal_payload(data)
    orig_specs = [s for s in (data.get("specs") or []) if isinstance(s, dict)]

    for orig_spec, boot_spec in zip(orig_specs, bootstrap["specs"], strict=True):
        orig_body = str(orig_spec.get("body") or "")
        orig_fm = orig_spec.get("frontmatter") if isinstance(orig_spec.get("frontmatter"), dict) else {}
        expected_full_fm = _normalize_chunk_frontmatter(orig_fm)

        if orig_body:
            chunk = chunks_by_rel_path[boot_spec["body_chunk"]]
            assert chunk["body"] == orig_body
            assert chunk["frontmatter"] == expected_full_fm
            assert _SLIM_FRONTMATTER_DROP_KEYS.isdisjoint(boot_spec["frontmatter"].keys())
        else:
            assert boot_spec["frontmatter"] == expected_full_fm

    # Reconstruct full specs by hydrating chunks back onto bootstrap -> re-compacting is an exact fixed point
    hydrated = copy.deepcopy(bootstrap)
    for spec in hydrated["specs"]:
        rel = spec.pop("body_chunk", None)
        if rel is not None:
            chunk = chunks_by_rel_path[rel]
            spec["body"] = chunk["body"]
            spec["frontmatter"] = copy.deepcopy(chunk["frontmatter"])

    boot_re, chunks_re = compact_portal_payload(hydrated)
    assert boot_re == bootstrap
    assert chunks_re == chunks_by_rel_path


@_PURE_PBT_SETTINGS
@given(data=_portal_payload_st())
@example(data=_COMPACT_EDGE_CASE_PAYLOAD)
def test_pbt_compact_portal_payload_historical_delta_compaction(data: dict[str, Any]) -> None:
    """Verify historical applied/rejected/archived deltas compact mutations while active deltas remain intact."""
    bootstrap, _ = compact_portal_payload(data)

    for status_key, orig_d_list in (data.get("deltas") or {}).items():
        boot_d_list = bootstrap["deltas"][status_key]
        assert len(boot_d_list) == len(orig_d_list)
        for orig_d, boot_d in zip(orig_d_list, boot_d_list, strict=True):
            is_historical = bool(orig_d.get("is_archived")) or status_key in ("applied", "rejected")
            if is_historical:
                for m in boot_d["mutations"]:
                    assert set(m.keys()) <= {"operation", "target", "title"}
                    assert isinstance(m["operation"], str) and m["operation"] != ""
                    assert isinstance(m["target"], str)
                    if "title" in m:
                        assert isinstance(m["title"], str) and m["title"] != ""
            else:
                assert boot_d["mutations"] == orig_d["mutations"]


@_PURE_PBT_SETTINGS
@given(data=_portal_payload_st())
@example(
    data={
        "overview": {"total_specs": 1},
        "specs": [
            {
                "id": "CAP-A",
                "title": "Cap A",
                "type": "product/capability",
                "frontmatter": {"status": "active"},
                "body": "# Real body\n",
            }
        ],
        "capabilities": [{"id": "CAP-A", "title": "Cap A", "body": ""}],
        "components": [],
        "deltas": {"proposed": [], "in_review": [], "approved": [], "applied": [], "rejected": []},
    }
)
def test_pbt_compact_portal_payload_direct_bootstrap_idempotence(data: dict[str, Any]) -> None:
    """Verify calling ``compact_portal_payload`` directly on an already-compacted bootstrap is idempotent."""
    bootstrap, _ = compact_portal_payload(data)
    boot_idem, chunks_idem = compact_portal_payload(bootstrap)
    assert boot_idem == bootstrap
    assert chunks_idem == {}
