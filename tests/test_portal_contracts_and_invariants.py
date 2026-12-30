"""Portal schema contract, draft frontmatter fuzzing, resilience, and unified stage/drawer invariant tests.

Consolidates executable guardrails for:
- INV-PORTAL-SCHEMA-CONTRACT
- INV-PORTAL-DRAFT-FRONTMATTER-FUZZ-SCHEMA
- INV-PORTAL-AND-CLI-RESILIENCE-HARDENING
- INV-PORTAL-UNIFIED-STAGE-DRAWER-AND-SELECTION
"""

from __future__ import annotations

import copy
import http.client
import json
import re
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import jsonschema
import orjson
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from jsonschema.protocols import Validator

from eidos.cli._shared import echo_json
from eidos.cli.main import app
from eidos.core.index.graph import graph_index as _graph_index_mod
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.scaffolder import create_spec
from eidos.core.spec.mermaid_syntax import split_mermaid_statements
from eidos.core.spec.mermaid_validator import validate_mermaid_diagram
from eidos.core.spec.parser import safe_dump_yaml, safe_load_yaml
from eidos.core.spec.validator import SpecValidator
from eidos.portal.assets import get_portal_html_template
from eidos.portal.builder import _spec_chunk_filename, build_static_portal
from eidos.portal.frontend.scripts.build_assets import validate_bundle
from eidos.portal.generator import (
    _add_unique,
    _extract_exploration_fields,
    _resolve_portal_roots,
    build_validation_summary,
    get_portal_data,
)
from eidos.portal.mermaid import (
    _clean_mermaid_summary,
    _extract_or_generate_flow_mermaid,
    _generate_c4_containers_mermaid,
    _humanize_token,
    _sanitize_mermaid_node_id,
)
from eidos.portal.server import EidosPortalHandler, PortalThreadingHTTPServer, run_portal_server
from tests._helpers import commit_all, init_git_repo, inv_id, write_text

REPO_ROOT = Path(__file__).resolve().parent.parent
PORTAL_SCHEMA_PATH = REPO_ROOT / "assets" / "schemas" / "portal" / "portal-data.v1.schema.yaml"
SLUG_VECTORS_PATH = REPO_ROOT / "tests" / "fixtures" / "mermaid_node_slug_vectors.json"

_SCRIPT_DATA_RE = re.compile(r"<script>window\.__EIDOS_DATA__\s*=\s*(\{.*?\});</script>", re.DOTALL)
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _load_shared_slug_vectors() -> tuple[tuple[str, str], ...]:
    raw = json.loads(SLUG_VECTORS_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw, dict) and isinstance(raw.get("vectors"), list) and len(raw["vectors"]) >= 16
    return tuple((str(entry["raw_id"]), str(entry["expected_slug"])) for entry in raw["vectors"])


# Shared C4 node slug parity vectors loaded from tests/fixtures/mermaid_node_slug_vectors.json
# (read identically by src/eidos/portal/frontend/tests/phase2-portal-contract.test.ts).
C4_NODE_SLUG_PARITY_VECTORS: tuple[tuple[str, str], ...] = _load_shared_slug_vectors()


def _load_portal_validators() -> tuple[Validator, Validator]:
    schema = safe_load_yaml(PORTAL_SCHEMA_PATH.read_text(encoding="utf-8"))
    assert isinstance(schema, dict)
    jsonschema.Draft202012Validator.check_schema(schema)
    root_validator = jsonschema.Draft202012Validator(schema)
    chunk_schema = {
        "$schema": schema["$schema"],
        "$defs": schema["$defs"],
        "$ref": "#/$defs/SpecChunk",
    }
    jsonschema.Draft202012Validator.check_schema(chunk_schema)
    chunk_validator = jsonschema.Draft202012Validator(chunk_schema)
    return root_validator, chunk_validator


# Parse portal-data.v1.schema.yaml and compile Draft 2020-12 validators once per worker
# instead of recompiling inside every test or Hypothesis example.
_ROOT_VALIDATOR, _CHUNK_VALIDATOR = _load_portal_validators()


def _assert_schema_valid(
    validator: Validator,
    instance: dict[str, Any],
    *,
    label: str,
) -> None:
    errors = sorted(validator.iter_errors(instance), key=lambda err: list(err.absolute_path))
    if errors:
        formatted = "\n".join(
            f"  - {'.'.join(str(p) for p in err.absolute_path) or '<root>'}: {err.message}" for err in errors[:10]
        )
        pytest.fail(f"{label} failed portal-data.v1.schema.yaml validation ({len(errors)} error(s)):\n{formatted}")


def _close_cached_index(eidos_dir: Path) -> None:
    key = eidos_dir.resolve()
    with _graph_index_mod._INDEX_LOCK:
        inst = _graph_index_mod._INDEX_INSTANCES.pop(key, None)
        if _graph_index_mod._INDEX_INSTANCE is inst:
            _graph_index_mod._INDEX_INSTANCE = None
    if inst is not None:
        inst.close()


def _extract_chunked_bootstrap_payload(site_dir: Path) -> dict[str, Any]:
    data_js_files = sorted((site_dir / "assets").glob("portal-data-*.js"))
    assert len(data_js_files) == 1, f"Expected exactly 1 portal-data-*.js file, found {data_js_files}"
    raw_js = data_js_files[0].read_text(encoding="utf-8").strip()
    prefix = "window.__EIDOS_DATA__ = "
    assert raw_js.startswith(prefix), "portal-data-*.js missing expected window.__EIDOS_DATA__ assignment"
    json_blob = raw_js.removeprefix(prefix).rstrip(";").replace("<\\/", "</")
    parsed = json.loads(json_blob)
    assert isinstance(parsed, dict)
    return parsed


def _extract_single_file_embedded_payload(site_dir: Path) -> dict[str, Any]:
    html_text = (site_dir / "index.html").read_text(encoding="utf-8")
    match = _SCRIPT_DATA_RE.search(html_text)
    assert match is not None, "Single-file index.html missing embedded window.__EIDOS_DATA__ script"
    json_blob = match.group(1).replace("<\\/", "</")
    parsed = json.loads(json_blob)
    assert isinstance(parsed, dict)
    return parsed


def _yaml_scalar_token(value: int | float | bool | str) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value)


def _write_md(path: Path, fm: dict[str, Any], body: str) -> None:
    dumped = safe_dump_yaml(fm)
    write_text(path, f"---\n{dumped}---\n\n{body}\n")


def _assert_pure_json(raw_stdout: str) -> dict[str, Any]:
    assert not _ANSI_ESCAPE_RE.search(raw_stdout), f"ANSI escape leaked into JSON output: {raw_stdout!r}"
    parsed = orjson.loads(raw_stdout)
    assert isinstance(parsed, dict)
    return parsed


def _init_sample_workspace(repo_dir: Path) -> Path:
    init_git_repo(repo_dir)
    init_repository(repo_dir, title="Sample Commerce Platform")
    eidos_dir = repo_dir / "eidos"
    write_text(
        repo_dir / "src" / "api" / "service.py",
        "def process_order(order_id: str) -> bool:\n    return bool(order_id)\n",
    )
    cnt_path = create_spec(eidos_dir, "container", "CNT-API", "Commerce API")
    cnt_txt = cnt_path.read_text(encoding="utf-8").replace("source_path: src/", "source_path: src/api")
    cnt_path.write_text(cnt_txt, encoding="utf-8")

    cmp_path = create_spec(eidos_dir, "component", "CMP-AUTH", "Order Service")
    cmp_txt = (
        cmp_path.read_text(encoding="utf-8")
        .replace("container: CNT-CORE", "container: CNT-API")
        .replace("source_path: src/module.py", "source_path: src/api/service.py")
    )
    cmp_path.write_text(cmp_txt, encoding="utf-8")

    commit_all(repo_dir, "init workspace")
    return eidos_dir


# ---------------------------------------------------------------------------
# Portal Schema Contract & C4 Node Slug Parity (INV-PORTAL-SCHEMA-CONTRACT)
# ---------------------------------------------------------------------------

_ADVERSARIAL_SCALAR_ST = st.one_of(
    st.integers(min_value=0, max_value=99999),
    st.floats(min_value=0.25, max_value=999.75, allow_nan=False, allow_infinity=False).map(lambda x: round(x, 2)),
    st.booleans(),
    st.sampled_from(["Alpha Service", "100% Coverage", "v2.4-beta", "core", "true-ish"]),
)

_EXPLORATION_STATUS_ST = st.one_of(
    st.sampled_from(["proposed", "in_progress", "adopted", "discarded"]),
    st.booleans(),
    st.integers(min_value=1, max_value=500),
)

_DELTA_STATUS_ST = st.sampled_from(["proposed", "in_review", "approved", "applied", "rejected"])

_COMMIT_SCALAR_ST = st.one_of(
    st.integers(min_value=1000000, max_value=99999999),
    st.booleans(),
    st.sampled_from(["abcdef1", "1234567"]),
)

_OPTIONAL_MEMORY_SCALAR_ST = st.one_of(
    st.none(),
    st.integers(min_value=1000000, max_value=99999999),
    st.booleans(),
    st.sampled_from(["2027-12-31", "DEC-DEMO-001"]),
)


def test_inv_portal_schema_contract(
    live_portal_data: dict[str, Any],
    live_portal_build_chunked: Path,
    live_portal_build_single: Path,
) -> None:
    """Verify INV-PORTAL-SCHEMA-CONTRACT against live eidos/, chunked and single-file builds, and C4 slug parity."""
    # 1. Schema file exists outside assets/schemas/v1/ (preserving 17 living spec schemas) and is valid Draft 2020-12
    assert PORTAL_SCHEMA_PATH.is_file()
    assert "v1" not in PORTAL_SCHEMA_PATH.parts
    root_validator, chunk_validator = _ROOT_VALIDATOR, _CHUNK_VALIDATOR

    # 2. Live get_portal_data(Path("eidos")) conforms strictly to portal-data.v1.schema.yaml
    live_payload = live_portal_data
    _assert_schema_valid(root_validator, live_payload, label="live get_portal_data(eidos/)")

    # Zero legacy AsciiDoc '= SpecDelta:' headings in live specs
    for spec in live_payload["specs"]:
        assert not spec["body"].lstrip().startswith("= SpecDelta:"), f"Legacy AsciiDoc heading in {spec['id']}"

    # 3. Live chunked static build: data.json, portal-data-*.js, and every specs/*.json chunk conform
    chunked_site = live_portal_build_chunked
    chunked_data_json = json.loads((chunked_site / "data.json").read_text(encoding="utf-8"))
    _assert_schema_valid(root_validator, chunked_data_json, label="live chunked data.json")

    chunked_bootstrap = _extract_chunked_bootstrap_payload(chunked_site)
    _assert_schema_valid(root_validator, chunked_bootstrap, label="live chunked portal-data-*.js")

    chunk_files = sorted((chunked_site / "specs").glob("*.json"))
    assert len(chunk_files) > 0, "Chunked build must emit per-spec JSON chunks under specs/"

    retained_details_count = 0
    for chunk_file in chunk_files:
        chunk_obj = json.loads(chunk_file.read_text(encoding="utf-8"))
        _assert_schema_valid(chunk_validator, chunk_obj, label=f"live chunk specs/{chunk_file.name}")
        fm = chunk_obj.get("frontmatter", {})
        if fm.get("type") == "delta/mutation":
            for mut in fm.get("mutations", []):
                if isinstance(mut, dict) and isinstance(mut.get("details"), str) and mut["details"].strip():
                    retained_details_count += 1
    assert retained_details_count > 0, "Expected chunked live deltas to retain full frontmatter.mutations[].details"

    # 4. Live single-file static build: data.json and embedded window.__EIDOS_DATA__ conform, no specs/ dir
    single_site = live_portal_build_single
    assert not (single_site / "specs").exists()
    single_data_json = json.loads((single_site / "data.json").read_text(encoding="utf-8"))
    _assert_schema_valid(root_validator, single_data_json, label="live single-file data.json")
    single_embedded = _extract_single_file_embedded_payload(single_site)
    _assert_schema_valid(root_validator, single_embedded, label="live single-file window.__EIDOS_DATA__")

    # 5. C4 node slug parity vectors match canonical Python sanitizer
    for raw_id, expected_slug in C4_NODE_SLUG_PARITY_VECTORS:
        assert _sanitize_mermaid_node_id(raw_id) == expected_slug


@settings(max_examples=12, deadline=None, derandomize=True)
@given(
    sys_title=_ADVERSARIAL_SCALAR_ST,
    dom_title=_ADVERSARIAL_SCALAR_ST,
    dom_classification=_ADVERSARIAL_SCALAR_ST,
    dec_title=_ADVERSARIAL_SCALAR_ST,
    dec_statement=_ADVERSARIAL_SCALAR_ST,
    dec_rationale=_ADVERSARIAL_SCALAR_ST,
    per_title=_ADVERSARIAL_SCALAR_ST,
    per_status=_ADVERSARIAL_SCALAR_ST,
    per_goal_a=_ADVERSARIAL_SCALAR_ST,
    per_goal_b=_ADVERSARIAL_SCALAR_ST,
    exp_title=_ADVERSARIAL_SCALAR_ST,
    exp_status=_EXPLORATION_STATUS_ST,
    active_delta_status=_DELTA_STATUS_ST,
    archived_delta_status=_DELTA_STATUS_ST,
    delta_title=_ADVERSARIAL_SCALAR_ST,
    delta_motivation=_ADVERSARIAL_SCALAR_ST,
    base_commit=_COMMIT_SCALAR_ST,
    mut_scalar=_ADVERSARIAL_SCALAR_ST,
    mem_commit=_OPTIONAL_MEMORY_SCALAR_ST,
    mem_expires=_OPTIONAL_MEMORY_SCALAR_ST,
    mem_promoted=_OPTIONAL_MEMORY_SCALAR_ST,
    single_file=st.booleans(),
)
def test_portal_schema_contract_hypothesis_adversarial_drafts(
    sys_title: int | float | bool | str,
    dom_title: int | float | bool | str,
    dom_classification: int | float | bool | str,
    dec_title: int | float | bool | str,
    dec_statement: int | float | bool | str,
    dec_rationale: int | float | bool | str,
    per_title: int | float | bool | str,
    per_status: int | float | bool | str,
    per_goal_a: int | float | bool | str,
    per_goal_b: int | float | bool | str,
    exp_title: int | float | bool | str,
    exp_status: int | bool | str,
    active_delta_status: str,
    archived_delta_status: str,
    delta_title: int | float | bool | str,
    delta_motivation: int | float | bool | str,
    base_commit: int | bool | str,
    mut_scalar: int | float | bool | str,
    mem_commit: int | bool | str | None,
    mem_expires: int | bool | str | None,
    mem_promoted: int | bool | str | None,
    single_file: bool,
) -> None:
    """Property test: adversarial unquoted YAML scalars, archived/active deltas, and chunked/single-file builds conform to portal-data.v1.schema.yaml."""
    root_validator, chunk_validator = _ROOT_VALIDATOR, _CHUNK_VALIDATOR

    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td) / "demo_repo"
        init_repository(repo_dir, title="Demo System", force=True)
        eidos_dir = repo_dir / "eidos"

        try:
            # System spec with unquoted scalar title
            (eidos_dir / "system.md").write_text(
                "---\n"
                "type: product/system\n"
                "id: SYS-DEMO\n"
                f"title: {_yaml_scalar_token(sys_title)}\n"
                "status: draft\n"
                "---\n"
                "# System: Demo\n",
                encoding="utf-8",
            )

            # Container with unquoted scalar runtime & embedded decision/invariant
            (eidos_dir / "architecture" / "containers" / "core.md").write_text(
                "---\n"
                "type: tech/container\n"
                "id: CNT-CORE\n"
                f"title: {_yaml_scalar_token(sys_title)}\n"
                "status: draft\n"
                "container_type: service\n"
                "runtime: 3.12\n"
                "source_path: src/core/\n"
                "invariants:\n"
                "  - id: INV-DEMO-CONTAINER-RULE\n"  # eidos:fixture
                f"    rule: {_yaml_scalar_token(dec_statement)}\n"
                "    test_binding: tests/test_demo.py::test_core\n"
                "decisions:\n"
                "  - id: DEC-DEMO-001\n"
                f"    title: {_yaml_scalar_token(dec_title)}\n"
                f"    decision: {_yaml_scalar_token(dec_statement)}\n"
                f"    rationale: {_yaml_scalar_token(dec_rationale)}\n"
                "    rejected_alternatives:\n"
                "      - option: 42\n"
                "        reason_rejected: false\n"
                "---\n"
                "# Container: Core\n",
                encoding="utf-8",
            )

            # Domain with unquoted scalar title, classification, boundaries, and decision
            (eidos_dir / "domains" / "billing.md").write_text(
                "---\n"
                "type: product/domain\n"
                "id: DOM-BILLING\n"
                f"title: {_yaml_scalar_token(dom_title)}\n"
                "status: draft\n"
                f"classification: {_yaml_scalar_token(dom_classification)}\n"
                "boundaries:\n"
                "  responsibilities:\n"
                f"    - {_yaml_scalar_token(per_goal_a)}\n"
                "  out_of_scope:\n"
                f"    - {_yaml_scalar_token(per_goal_b)}\n"
                "decisions:\n"
                "  - id: DEC-DEMO-002\n"
                f"    title: {_yaml_scalar_token(dec_title)}\n"
                f"    decision: {_yaml_scalar_token(dec_statement)}\n"
                f"    rationale: {_yaml_scalar_token(dec_rationale)}\n"
                "---\n"
                "# Domain: Billing\n",
                encoding="utf-8",
            )

            # Persona with unquoted scalar title, status (#148 gap 1), and goals
            (eidos_dir / "personas" / "operator.md").write_text(
                "---\n"
                "type: product/persona\n"
                "id: PER-OPERATOR\n"
                f"title: {_yaml_scalar_token(per_title)}\n"
                f"status: {_yaml_scalar_token(per_status)}\n"
                "role_type: human_operator\n"
                "goals:\n"
                f"  - {_yaml_scalar_token(per_goal_a)}\n"
                f"  - {_yaml_scalar_token(per_goal_b)}\n"
                "---\n"
                "# Persona: Operator\n",
                encoding="utf-8",
            )

            # Exploration with unquoted scalar title & status
            (eidos_dir / "explorations" / "exp-2026-001.md").write_text(
                "---\n"
                "type: product/exploration\n"
                "id: EXP-2026-001\n"
                f"title: {_yaml_scalar_token(exp_title)}\n"
                f"status: {_yaml_scalar_token(exp_status)}\n"
                "decision:\n"
                f"  outcome: {_yaml_scalar_token(exp_status)}\n"
                f"  learnings: {_yaml_scalar_token(dec_rationale)}\n"
                f"  recommendation: {_yaml_scalar_token(dec_statement)}\n"
                "---\n"
                "# Exploration: Spike\n\n## Hypothesis\nTest draft scalar coercion.\n",
                encoding="utf-8",
            )

            # Team memory with unquoted optional scalar fields (#148 gap 3)
            (eidos_dir / "memory").mkdir(parents=True, exist_ok=True)
            mem_commit_tok = "null" if mem_commit is None else _yaml_scalar_token(mem_commit)
            mem_expires_tok = "null" if mem_expires is None else _yaml_scalar_token(mem_expires)
            mem_promoted_tok = "null" if mem_promoted is None else _yaml_scalar_token(mem_promoted)
            (eidos_dir / "memory" / "mem-draft-001.md").write_text(
                "---\n"
                "type: agent/memory\n"
                "id: MEM-DEMO-DRAFT\n"
                f"title: {_yaml_scalar_token(sys_title)}\n"
                "category: project\n"
                "status: active\n"
                f"summary: {_yaml_scalar_token(dec_rationale)}\n"
                "verified_at: 2026-01-15\n"
                f"verified_commit: {mem_commit_tok}\n"
                f"expires_at: {mem_expires_tok}\n"
                f"promoted_to: {mem_promoted_tok}\n"
                "targets:\n"
                "  entities: [CNT-CORE]\n"
                "---\n"
                "# Memory: Draft Scalar Coercion\n",
                encoding="utf-8",
            )

            # Active delta (under deltas/) with numeric vcs.base_commit (#148 gap 2) & unquoted mutation scalars (#148 gap 4)
            active_details = "Active mutation detail preserved end-to-end."
            (eidos_dir / "deltas" / "dlt-2026-001.md").write_text(
                "---\n"
                "type: delta/mutation\n"
                "id: DLT-2026-001\n"
                f"title: {_yaml_scalar_token(delta_title)}\n"
                f"status: {active_delta_status}\n"
                "intent:\n"
                "  kind: feature\n"
                f"  motivation: {_yaml_scalar_token(delta_motivation)}\n"
                "vcs:\n"
                "  branch: 2026\n"
                f"  base_commit: {_yaml_scalar_token(base_commit)}\n"
                "mutations:\n"
                "  - operation: modify\n"
                "    target: CNT-CORE\n"
                "    title: Core Update\n"
                f"    details: {json.dumps(active_details)}\n"
                "  - operation: modify\n"
                f"    target: {_yaml_scalar_token(mut_scalar)}\n"
                f"    title: {_yaml_scalar_token(mut_scalar)}\n"
                f"    details: {_yaml_scalar_token(mut_scalar)}\n"
                "---\n"
                "# SpecDelta: Active Change\n\nActive delta body.\n",
                encoding="utf-8",
            )

            # Archived delta (under deltas/archive/) with full mutation details & unquoted draft scalars
            archived_details = "Historical archived mutation detail retained in chunk."
            archive_dir = eidos_dir / "deltas" / "archive"
            archive_dir.mkdir(parents=True, exist_ok=True)
            (archive_dir / "dlt-2026-002.md").write_text(
                "---\n"
                "type: delta/mutation\n"
                "id: DLT-2026-002\n"
                f"title: {_yaml_scalar_token(delta_title)}\n"
                f"status: {archived_delta_status}\n"
                "intent:\n"
                "  kind: enabler\n"
                f"  motivation: {_yaml_scalar_token(delta_motivation)}\n"
                "vcs:\n"
                "  branch: archive/2026\n"
                f"  base_commit: {_yaml_scalar_token(base_commit)}\n"
                "mutations:\n"
                "  - operation: modify\n"
                "    target: CNT-CORE\n"
                "    title: Archived Core Update\n"
                f"    details: {json.dumps(archived_details)}\n"
                "  - operation: modify\n"
                f"    target: {_yaml_scalar_token(mut_scalar)}\n"
                f"    details: {_yaml_scalar_token(mut_scalar)}\n"
                "---\n"
                "# SpecDelta: Archived Change\n\nArchived delta body.\n",
                encoding="utf-8",
            )

            # 1. Validate raw get_portal_data() output
            raw_payload = get_portal_data(eidos_dir)
            _assert_schema_valid(root_validator, raw_payload, label="hypothesis get_portal_data()")

            # Check archived vs active flag accuracy and #148 coerced string types
            all_deltas = [d for bucket in raw_payload["deltas"].values() for d in bucket]
            by_delta_id = {d["id"]: d for d in all_deltas}
            assert by_delta_id["DLT-2026-001"]["is_archived"] is False
            assert by_delta_id["DLT-2026-002"]["is_archived"] is True
            assert isinstance(by_delta_id["DLT-2026-001"]["vcs"]["base_commit"], str)
            assert isinstance(raw_payload["personas"][0]["status"], str)
            assert raw_payload["memories"]
            mem0 = raw_payload["memories"][0]
            for opt_field in ("verified_commit", "expires_at", "promoted_to"):
                assert mem0[opt_field] is None or isinstance(mem0[opt_field], str)

            # 2. Build static portal (chunked or single-file) and validate every artifact
            site_dir = build_static_portal(eidos_dir, Path(td) / "site", single_file=single_file)
            data_json = json.loads((site_dir / "data.json").read_text(encoding="utf-8"))
            _assert_schema_valid(root_validator, data_json, label=f"hypothesis data.json (single_file={single_file})")

            if single_file:
                assert not (site_dir / "specs").exists()
                embedded = _extract_single_file_embedded_payload(site_dir)
                _assert_schema_valid(root_validator, embedded, label="hypothesis single-file embedded payload")
            else:
                bootstrap = _extract_chunked_bootstrap_payload(site_dir)
                _assert_schema_valid(root_validator, bootstrap, label="hypothesis chunked portal-data-*.js")

                # Historical/archived delta details are compacted in inline bootstrap,
                # but preserved in full inside specs/DLT-2026-002.json!
                boot_deltas = {d["id"]: d for bucket in bootstrap["deltas"].values() for d in bucket}
                assert "details" not in boot_deltas["DLT-2026-002"]["mutations"][0]

                chunk_files = sorted((site_dir / "specs").glob("*.json"))
                assert chunk_files, "Chunked build must write specs/*.json chunks"
                chunk_by_id: dict[str, dict[str, Any]] = {}
                for cf in chunk_files:
                    chunk_obj = json.loads(cf.read_text(encoding="utf-8"))
                    _assert_schema_valid(chunk_validator, chunk_obj, label=f"hypothesis chunk specs/{cf.name}")
                    chunk_by_id[chunk_obj["id"]] = chunk_obj

                assert chunk_by_id["DLT-2026-002"]["frontmatter"]["mutations"][0]["details"] == archived_details
                assert chunk_by_id["DLT-2026-001"]["frontmatter"]["mutations"][0]["details"] == active_details
                assert isinstance(chunk_by_id["DLT-2026-001"]["frontmatter"]["mutations"][1]["details"], str)
                assert isinstance(chunk_by_id["DLT-2026-002"]["frontmatter"]["mutations"][1]["details"], str)
                if archived_delta_status in ("applied", "rejected"):
                    assert chunk_by_id["DLT-2026-002"]["body"].startswith("# SpecDelta:")
                if active_delta_status in ("applied", "rejected"):
                    assert chunk_by_id["DLT-2026-001"]["body"].startswith("# SpecDelta:")
        finally:
            _close_cached_index(eidos_dir)


def test_c4_node_slug_parity_vectors() -> None:
    """Assert canonical C4 node slug sanitization on the shared Python/TypeScript parity vectors."""
    for raw_id, expected_slug in C4_NODE_SLUG_PARITY_VECTORS:
        assert _sanitize_mermaid_node_id(raw_id) == expected_slug

    # Verify C4 Level 2 diagram generation uses the exact same sanitized node IDs
    components = [
        {
            "id": raw_id,
            "title": f"Service {idx}",
            "container_type": "service",
            "runtime": "Python",
            "dependencies": {"internal_containers": [], "external_services": []},
            "contracts": {"provides": [], "consumes": []},
        }
        for idx, (raw_id, _) in enumerate(C4_NODE_SLUG_PARITY_VECTORS[:6])
    ]
    mermaid = _generate_c4_containers_mermaid(components, system_id="SYS-DEMO", system_title="Demo System")
    for _, expected_slug in C4_NODE_SLUG_PARITY_VECTORS[:6]:
        assert f"      {expected_slug}[" in mermaid


def test_portal_schema_rejects_scalar_leaks_and_asciidoc_regressions(tmp_path: Path) -> None:
    """Negative contract tests proving portal-data.v1.schema.yaml catches D1 scalar leaks and D5 AsciiDoc headings."""
    root_validator, chunk_validator = _ROOT_VALIDATOR, _CHUNK_VALIDATOR

    repo_dir = tmp_path / "neg_repo"
    init_repository(repo_dir, title="Demo Negative Check", force=True)
    eidos_dir = repo_dir / "eidos"
    try:
        (eidos_dir / "personas" / "op.md").write_text(
            "---\ntype: product/persona\nid: PER-OP\ntitle: Operator\nstatus: active\nrole_type: human\ngoals:\n  - Monitor SLA\n---\n# Operator\n",
            encoding="utf-8",
        )
        (eidos_dir / "explorations" / "exp-1.md").write_text(
            "---\ntype: product/exploration\nid: EXP-2026-001\ntitle: Cache Spike\nstatus: proposed\n---\n# Exploration\n",
            encoding="utf-8",
        )
        (eidos_dir / "deltas" / "dlt-1.md").write_text(
            "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: Ship Fix\nstatus: applied\n"
            "intent:\n  kind: bug\n  motivation: Fix edge case\n"
            "vcs:\n  branch: fix/edge\n  base_commit: abcdef1\n"
            "mutations:\n  - operation: modify\n    target: SYS-DEMO-NEGATIVE-CHECK\n    details: Applied fix.\n"
            "---\n# SpecDelta: Ship Fix\n",
            encoding="utf-8",
        )
        (eidos_dir / "policies" / "pol-1.md").write_text(
            "---\ntype: product/policy\nid: POL-DEMO\ntitle: Audit Policy\nstatus: active\n"
            "category: governance\nseverity: blocking\n"
            "invariants:\n  - id: INV-DEMO-AUDIT\n    rule: Must log mutations.\n    test_binding: tests/test_demo.py::test_audit\n"  # eidos:fixture
            "decisions:\n  - id: DEC-DEMO-AUDIT\n    title: Log JSON\n    decision: Emit structured JSON\n    rationale: Machine parseable\n"
            "---\n# Policy\n",
            encoding="utf-8",
        )
        (eidos_dir / "memory" / "mem-1.md").write_text(
            "---\ntype: agent/memory\nid: MEM-DEMO-A1B2\ntitle: Remember Flag\ncategory: project\n"
            "status: active\nsummary: Keep flag enabled.\nverified_at: '2026-01-01'\nverified_commit: abcdef1\n"
            "targets:\n  entities: [POL-DEMO]\n---\n# Memory\n",
            encoding="utf-8",
        )
        base = get_portal_data(eidos_dir)
        _assert_schema_valid(root_validator, base, label="negative baseline payload")
    finally:
        _close_cached_index(eidos_dir)

    # 1. Wave D D1 non-string scalar leaks must all fail schema validation
    bad_mutations: list[tuple[str, Any]] = [
        ("overview.system_title as int", lambda p: p["overview"].__setitem__("system_title", 12345)),
        ("decisions[0].title as int", lambda p: p["decisions"][0].__setitem__("title", 400)),
        ("decisions[0].decision as bool", lambda p: p["decisions"][0].__setitem__("decision", True)),
        ("invariants[0].rule as int", lambda p: p["invariants"][0].__setitem__("rule", 555)),
        ("personas[0].goals[0] as int", lambda p: p["personas"][0].__setitem__("goals", [123])),
        ("personas[0].status as bool", lambda p: p["personas"][0].__setitem__("status", True)),
        ("explorations[0].status as bool", lambda p: p["explorations"][0].__setitem__("status", False)),
        (
            "deltas.applied[0].mutations[0].target as int",
            lambda p: p["deltas"]["applied"][0]["mutations"][0].__setitem__("target", 404),
        ),
        (
            "deltas.applied[0].mutations[0].details as float",
            lambda p: p["deltas"]["applied"][0]["mutations"][0].__setitem__("details", 3.14),
        ),
        (
            "deltas.applied[0].vcs.base_commit as int",
            lambda p: p["deltas"]["applied"][0]["vcs"].__setitem__("base_commit", 1234567),
        ),
        ("memories[0].verified_commit as int", lambda p: p["memories"][0].__setitem__("verified_commit", 1234567)),
        ("unknown root key", lambda p: p.__setitem__("unexpected_top_level_key", True)),
        # 2. Wave D D5 legacy AsciiDoc '= SpecDelta:' regression must fail schema validation
        (
            "deltas.applied[0].body AsciiDoc heading",
            lambda p: p["deltas"]["applied"][0].__setitem__("body", "= SpecDelta: Ship Fix\n"),
        ),
        (
            "specs[] delta body AsciiDoc heading",
            lambda p: next(s for s in p["specs"] if s["id"] == "DLT-2026-001").__setitem__(
                "body", "= SpecDelta: Ship Fix\n"
            ),
        ),
    ]

    for case_name, mutator in bad_mutations:
        candidate = copy.deepcopy(base)
        mutator(candidate)
        errs = list(root_validator.iter_errors(candidate))
        assert errs, f"Expected portal-data.v1.schema.yaml to reject {case_name}, but validation passed!"

    # 3. SpecChunk negative checks (AsciiDoc heading, missing # SpecDelta: on applied delta, empty body, non-string details)
    invalid_chunks = [
        {
            "id": "DLT-2026-001",
            "body": "= SpecDelta: Legacy AsciiDoc\n",
            "frontmatter": {"type": "delta/mutation", "status": "applied"},
        },
        {
            "id": "DLT-2026-001",
            "body": "## Missing H1 SpecDelta Title\n",
            "frontmatter": {"type": "delta/mutation", "status": "applied"},
        },
        {
            "id": "DLT-2026-001",
            "body": "",
            "frontmatter": {"type": "delta/mutation", "status": "proposed"},
        },
        {
            "id": "DLT-2026-001",
            "body": "# SpecDelta: Ship Fix\n",
            "frontmatter": {
                "type": "delta/mutation",
                "status": "applied",
                "mutations": [{"operation": "modify", "target": "CNT-CORE", "details": 918}],
            },
        },
    ]
    for idx, bad_chunk in enumerate(invalid_chunks):
        chunk_errs = list(chunk_validator.iter_errors(bad_chunk))
        assert chunk_errs, f"Expected $defs.SpecChunk to reject invalid_chunks[{idx}], but validation passed!"


# ---------------------------------------------------------------------------
# Draft Frontmatter Fuzzing, Mermaid Statement Splitting & SSE/Chunk Hardening
# (INV-PORTAL-DRAFT-FRONTMATTER-FUZZ-SCHEMA)
# ---------------------------------------------------------------------------


def test_portal7_preserves_benign_apostrophes_and_quoted_semicolons() -> None:
    assert split_mermaid_statements('A["quoted;semi"] --> B; C --> D') == ['A["quoted;semi"] --> B', " C --> D"]
    assert split_mermaid_statements('A -->|foo: "bar;baz"| B; C --> D') == ['A -->|foo: "bar;baz"| B', " C --> D"]
    assert split_mermaid_statements("A[User's Profile]; B[Admin's Profile]") == [
        "A[User's Profile]",
        " B[Admin's Profile]",
    ]
    assert split_mermaid_statements("A[Café's Menu]; B[Next]") == ["A[Café's Menu]", " B[Next]"]


def test_portal5_and_portal6_exact_repros_conform_to_portal_schema(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    init_repository(repo, title="Wave 2 Repro", force=True)
    eidos_dir = repo / "eidos"

    _write_md(
        eidos_dir / "policies" / "pol-001.md",
        {
            "id": "POL-001",
            "title": "Security Policy",
            "type": "product/policy",
            "category": "security",
            "invariants": [{"id": inv_id("SYNTH-POL-1"), "rule": "All inputs validated."}],
        },
        "# Security Policy\n",
    )
    _write_md(
        eidos_dir / "domains" / "dom-bad" / "domain.md",
        {
            "id": "DOM-BAD",
            "title": "Draft Domain",
            "type": "product/domain",
            "boundaries": None,
        },
        "# Draft Domain\n",
    )
    _write_md(
        eidos_dir / "domains" / "dom-bad" / "capabilities" / "cap-001.md",
        {
            "id": "CAP-001",
            "title": "Draft Capability",
            "type": "product/capability",
            "domain": "DOM-BAD",
            "business": {"policies": "POL-001", "personas": "PER-001", "jtbd": None},
            "technical": None,
        },
        "# Draft Capability\n",
    )
    _write_md(
        eidos_dir / "explorations" / "exp-bad.md",
        {
            "id": "EXP-BAD",
            "title": "Draft Exploration",
            "type": "product/exploration",
            "status": "proposed",
            "decision": {"resulting_deltas": None, "outcome": None},
        },
        "# Draft Exploration\n",
    )
    _write_md(
        eidos_dir / "design" / "flows" / "flow-bad.md",
        {
            "id": "FLOW-BAD",
            "title": "Draft Flow",
            "type": "design/flow",
            "steps": [
                {"step": {"nested": 1}, "title": "Pay", "action": "click"},
                {"step": True, "screen": None, "client": [], "target_screen": 456},
            ],
        },
        "# Draft Flow\n",
    )

    try:
        payload = get_portal_data(eidos_dir)
    finally:
        _close_cached_index(eidos_dir)

    _assert_schema_valid(_ROOT_VALIDATOR, payload, label="PORTAL-5 & PORTAL-6 exact repro payload")

    dom_bad = next(d for d in payload["domains"] if d["id"] == "DOM-BAD")
    assert dom_bad["boundaries"] == {}

    cap_001 = next(c for c in payload["capabilities"] if c["id"] == "CAP-001")
    assert cap_001["business"]["policies"] == ["POL-001"]
    assert cap_001["business"]["personas"] == ["PER-001"]
    assert cap_001["business"]["jtbd"] == ""
    assert cap_001["technical"] == {}

    exp_bad = next(e for e in payload["explorations"] if e["id"] == "EXP-BAD")
    assert exp_bad["decision"]["resulting_deltas"] == []

    flow_bad = next(f for f in payload["flows"] if f["id"] == "FLOW-BAD")
    assert flow_bad["steps"][0]["step"] == "1"
    assert flow_bad["steps"][1]["step"] == "true"
    assert flow_bad["steps"][1]["screen"] == ""
    assert flow_bad["steps"][1]["client"] == ""
    assert flow_bad["steps"][1]["target_screen"] == "456"


_MALFORMED_VALUE_ST = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-5, max_value=999),
    st.floats(min_value=0.5, max_value=99.5, allow_nan=False, allow_infinity=False).map(lambda x: round(x, 2)),
    st.sampled_from(["", "   ", "POL-001", "PER-001", "DLT-2026-001", "SCR-HOME"]),
    st.lists(st.one_of(st.none(), st.booleans(), st.integers(1, 9), st.just({"k": 1}), st.just("POL-001")), max_size=3),
    st.fixed_dictionaries({"nested": st.one_of(st.none(), st.integers(1, 5), st.just("v"))}),
)


@settings(max_examples=20, deadline=None, derandomize=True)
@given(
    dom_boundaries=_MALFORMED_VALUE_ST,
    cap_business=_MALFORMED_VALUE_ST,
    cap_policies=_MALFORMED_VALUE_ST,
    cap_personas=_MALFORMED_VALUE_ST,
    cap_technical=_MALFORMED_VALUE_ST,
    exp_res_deltas=_MALFORMED_VALUE_ST,
    exp_decision=_MALFORMED_VALUE_ST,
    step_num=_MALFORMED_VALUE_ST,
    step_screen=_MALFORMED_VALUE_ST,
    step_client=_MALFORMED_VALUE_ST,
    step_target_screen=_MALFORMED_VALUE_ST,
    persona_goals=_MALFORMED_VALUE_ST,
    policy_invs=_MALFORMED_VALUE_ST,
)
def test_hypothesis_malformed_draft_frontmatter_always_validates_against_portal_schema(
    dom_boundaries: Any,
    cap_business: Any,
    cap_policies: Any,
    cap_personas: Any,
    cap_technical: Any,
    exp_res_deltas: Any,
    exp_decision: Any,
    step_num: Any,
    step_screen: Any,
    step_client: Any,
    step_target_screen: Any,
    persona_goals: Any,
    policy_invs: Any,
) -> None:
    """INV-PORTAL-DRAFT-FRONTMATTER-FUZZ-SCHEMA: arbitrary malformed draft frontmatter ALWAYS produces a schema-valid portal payload."""
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td)
        init_repository(repo, title="Fuzz Portal System", force=True)
        eidos_dir = repo / "eidos"

        _write_md(
            eidos_dir / "domains" / "dom-fuzz" / "domain.md",
            {
                "id": "DOM-FUZZ",
                "title": "Fuzz Domain",
                "type": "product/domain",
                "boundaries": dom_boundaries,
            },
            "# Fuzz Domain\n",
        )
        _write_md(
            eidos_dir / "domains" / "dom-fuzz" / "capabilities" / "cap-fuzz-a.md",
            {
                "id": "CAP-FUZZ-A",
                "title": "Fuzz Cap A",
                "type": "product/capability",
                "domain": "DOM-FUZZ",
                "business": cap_business,
                "technical": cap_technical,
            },
            "# Fuzz Cap A\n",
        )
        _write_md(
            eidos_dir / "domains" / "dom-fuzz" / "capabilities" / "cap-fuzz-b.md",
            {
                "id": "CAP-FUZZ-B",
                "title": "Fuzz Cap B",
                "type": "product/capability",
                "domain": "DOM-FUZZ",
                "business": {
                    "jtbd": cap_business,
                    "policies": cap_policies,
                    "personas": cap_personas,
                },
                "technical": {
                    "containers": cap_technical,
                    "components": cap_policies,
                    "contracts": cap_personas,
                    "invariants": policy_invs,
                },
            },
            "# Fuzz Cap B\n",
        )
        _write_md(
            eidos_dir / "personas" / "per-fuzz.md",
            {
                "id": "PER-FUZZ",
                "title": "Fuzz Persona",
                "type": "product/persona",
                "role_type": step_num,
                "goals": persona_goals,
                "pain_points": cap_policies,
                "interaction_modes": cap_personas,
            },
            "# Fuzz Persona\n",
        )
        _write_md(
            eidos_dir / "policies" / "pol-fuzz.md",
            {
                "id": "POL-FUZZ",
                "title": "Fuzz Policy",
                "type": "product/policy",
                "category": step_screen,
                "severity": step_client,
                "invariants": policy_invs,
            },
            "# Fuzz Policy\n",
        )
        _write_md(
            eidos_dir / "explorations" / "exp-fuzz-a.md",
            {
                "id": "EXP-FUZZ-A",
                "title": "Fuzz Exp A",
                "type": "product/exploration",
                "status": "proposed",
                "decision": exp_decision,
            },
            "# Fuzz Exp A\n",
        )
        _write_md(
            eidos_dir / "explorations" / "exp-fuzz-b.md",
            {
                "id": "EXP-FUZZ-B",
                "title": "Fuzz Exp B",
                "type": "product/exploration",
                "status": "proposed",
                "decision": {
                    "outcome": step_screen,
                    "findings": step_client,
                    "recommendation": step_target_screen,
                    "resulting_deltas": exp_res_deltas,
                },
            },
            "# Fuzz Exp B\n",
        )
        _write_md(
            eidos_dir / "design" / "flows" / "flow-fuzz.md",
            {
                "id": "FLOW-FUZZ",
                "title": "Fuzz Flow",
                "type": "design/flow",
                "steps": [
                    {
                        "step": step_num,
                        "title": step_screen,
                        "action": step_client,
                        "outcome": step_target_screen,
                        "screen": step_screen,
                        "client": step_client,
                        "target_screen": step_target_screen,
                    },
                    "non-dict-ignored",
                ],
            },
            "# Fuzz Flow\n",
        )

        try:
            payload = get_portal_data(eidos_dir)
        finally:
            _close_cached_index(eidos_dir)

        _assert_schema_valid(_ROOT_VALIDATOR, payload, label="Hypothesis malformed draft payload")


def test_portal9_sse_once_preserves_max_events_1_even_with_max_events_0(tmp_path: Path) -> None:
    repo = tmp_path / "sse_repo"
    repo.mkdir()
    init_repository(repo, title="SSE Once Test", force=True)
    eidos_dir = repo / "eidos"

    class _BoundHandler(EidosPortalHandler):
        pass

    _BoundHandler.eidos_dir = eidos_dir
    _BoundHandler._sse_poll_interval = 0.05

    server = PortalThreadingHTTPServer(("127.0.0.1", 0), _BoundHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        is_inst = sys.gettrace() is not None or (
            hasattr(sys, "monitoring") and sys.monitoring.get_tool(sys.monitoring.COVERAGE_ID) is not None
        )
        req_timeout = 10.0 if is_inst else 5.0
        max_elapsed = 8.0 if is_inst else 4.0
        for qs in ("once=1&max_events=0", "once=1&max_events=5"):
            t0 = time.monotonic()
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/events?{qs}", timeout=req_timeout) as resp:
                body = resp.read().decode("utf-8")
                elapsed = time.monotonic() - t0
                assert resp.status == 200
                assert elapsed < max_elapsed, f"SSE ?{qs} hung for {elapsed:.2f}s"
                assert body.count("event: status") == 1
                data_line = next(line for line in body.splitlines() if line.startswith("data: "))
                parsed = json.loads(data_line.removeprefix("data: "))
                assert "version" in parsed and "drift" in parsed
    finally:
        server._portal_shutting_down = True
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        _close_cached_index(eidos_dir)


@pytest.mark.parametrize(
    ("spec_id", "expected"),
    [
        ("CON", "spec_CON.json"),
        ("CON.v1", "spec_CON.v1.json"),
        ("PRN.md", "spec_PRN.md.json"),
        ("aux.tar.gz", "spec_aux.tar.gz.json"),
        ("LPT1.spec", "spec_LPT1.spec.json"),
        ("COM9.1", "spec_COM9.1.json"),
        ("NUL.0", "spec_NUL.0.json"),
        ("CONTAINERS", "CONTAINERS.json"),
        ("CNT-CORE", "CNT-CORE.json"),
    ],
)
def test_portal9_spec_chunk_filename_prefixes_windows_reserved_stems_with_dot_suffix(
    spec_id: str,
    expected: str,
) -> None:
    assert _spec_chunk_filename(spec_id, set()) == expected


# ---------------------------------------------------------------------------
# Portal & CLI Resilience Hardening (INV-PORTAL-AND-CLI-RESILIENCE-HARDENING)
# ---------------------------------------------------------------------------


def test_inv_portal_and_cli_resilience_hardening(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cli_runner: Any,
) -> None:
    """Verify INV-PORTAL-AND-CLI-RESILIENCE-HARDENING across CLI JSON purity, doctor/delta/portal guards,
    PortalServer SSE socket draining + IPv6 + NUL-byte HTTP 400 handling, PortalGenerator null-safe frontmatter
    + spec-root resolution, Mermaid sanitization/tier escaping, and the compiled Portal SPA bundle."""
    runner = cli_runner
    color_env = {"FORCE_COLOR": "1", "TERM": "xterm-256color"}

    # 1. Direct echo_json check under FORCE_COLOR=1 (including Path & non-str keys)
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("TERM", "xterm-256color")
    echo_json({"ok": True, "path": Path("a/b"), 1: "one"})
    captured = capsys.readouterr().out
    parsed_direct = _assert_pure_json(captured)
    assert parsed_direct["ok"] is True
    assert parsed_direct["path"] == "a/b"
    assert parsed_direct["1"] == "one"

    repo_dir = tmp_path / "ws"
    repo_dir.mkdir()
    eidos_dir = _init_sample_workspace(repo_dir)

    # 2. ANSI-free JSON across drift_commands and index_commands under FORCE_COLOR=1
    for cli_args in (
        ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"],
        ["drift", "--base", "nonexistent-git-ref-xyz", "--path", str(eidos_dir), "--json"],
        ["index", "status", "--path", str(eidos_dir), "--json"],
        ["index", "sync", "--no-semantic", "--path", str(eidos_dir), "--json"],
        ["index", "blast-radius", "CNT-API", "--path", str(eidos_dir), "--json"],
        ["index", "blast-radius", "CNT-API", "--min-confidence", "bogus", "--path", str(eidos_dir), "--json"],
        ["index", "repo-map", "--path", str(eidos_dir), "--json"],
        ["index", "find-symbol", "process_order", "--path", str(eidos_dir), "--json"],
        ["index", "find-references", "process_order", "--path", str(eidos_dir), "--json"],
        ["index", "semantic", "status", "--path", str(eidos_dir), "--json"],
        ["index", "semantic", "unknown-act", "--path", str(eidos_dir), "--json"],
        ["index", "eval", "--tier", "invalid-tier", "--path", str(eidos_dir), "--json"],
    ):
        res = runner.invoke(app, cli_args, env=color_env)
        _assert_pure_json(res.stdout)

    # Also exercise index semantic setup/sync JSON branches (success + error) cleanly
    import eidos.cli.index_commands as idx_cmds

    real_get_idx = idx_cmds.get_architectural_index

    class _FakeSemIdx:
        def setup_semantic(self, **_kw: Any) -> dict[str, Any]:
            return {"variant": "quantized", "model_dir": "/tmp/m", "downloaded": [], "skipped": ["model.onnx"]}

        def sync_semantic(self, **_kw: Any) -> dict[str, Any]:
            return {"duration_ms": 1.2, "encoded_entities": 2, "reused_entities": 0, "pruned_orphans": 0}

    monkeypatch.setattr(idx_cmds, "get_architectural_index", lambda **_kw: _FakeSemIdx())
    for act in ("setup", "sync"):
        res_ok = runner.invoke(app, ["index", "semantic", act, "--path", str(eidos_dir), "--json"], env=color_env)
        assert res_ok.exit_code == 0
        _assert_pure_json(res_ok.stdout)

    class _FailingSemIdx:
        def setup_semantic(self, **_kw: Any) -> dict[str, Any]:
            raise RuntimeError("offline setup failure")

        def sync_semantic(self, **_kw: Any) -> dict[str, Any]:
            raise RuntimeError("offline sync failure")

    monkeypatch.setattr(idx_cmds, "get_architectural_index", lambda **_kw: _FailingSemIdx())
    for act in ("setup", "sync"):
        res_err = runner.invoke(app, ["index", "semantic", act, "--path", str(eidos_dir), "--json"], env=color_env)
        assert res_err.exit_code == 1
        assert "offline" in _assert_pure_json(res_err.stdout)["error"]
    monkeypatch.setattr(idx_cmds, "get_architectural_index", real_get_idx)

    # 3. doctor_commands handles sqlite3.Error gracefully without traceback
    import eidos.cli.doctor_commands as doc_cmds

    def _corrupt_index(**_kw: Any) -> Any:
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(doc_cmds, "get_architectural_index", _corrupt_index)
    doc_res = runner.invoke(app, ["doctor", "--path", str(eidos_dir), "--json"], env=color_env)
    doc_json = _assert_pure_json(doc_res.stdout)
    assert doc_json["checks"]["knowledge_graph_index"]["ok"] is False

    # 4. delta status rejects non-delta living specs with exit_code == 1 (JSON and Rich modes)
    d_json_res = runner.invoke(app, ["delta", "status", "CMP-AUTH", "--path", str(eidos_dir), "--json"], env=color_env)
    assert d_json_res.exit_code == 1
    d_err_payload = _assert_pure_json(d_json_res.stdout)
    assert "not a SpecDelta" in d_err_payload["error"]

    d_rich_res = runner.invoke(app, ["delta", "status", "CMP-AUTH", "--path", str(eidos_dir)])
    assert d_rich_res.exit_code == 1
    assert "not a SpecDelta" in d_rich_res.output

    # 5. portal_commands & get_portal_data resolve subdirectory (-p eidos/architecture) and custom (-p docs/specs)
    sub_arch = eidos_dir / "architecture"
    out_site = tmp_path / "built_site"
    build_res = runner.invoke(app, ["portal", "build", "-p", str(sub_arch), "-o", str(out_site)])
    assert build_res.exit_code == 0, build_res.output
    assert not (sub_arch / ".cache").exists(), "Must not create stray .cache inside eidos/architecture/"
    assert (out_site / "index.html").is_file()

    import eidos.cli.portal_commands as portal_cmds

    captured_serve: dict[str, Any] = {}
    monkeypatch.setattr(
        portal_cmds,
        "run_portal_server",
        lambda **kw: captured_serve.update(kw),
    )
    serve_res = runner.invoke(app, ["portal", "serve", "-p", str(sub_arch), "--port", "4321"])
    assert serve_res.exit_code == 0
    assert captured_serve["eidos_dir"] == eidos_dir.resolve()

    # Custom nested spec root: <custom_repo>/docs/specs with <custom_repo>/src and design tokens
    custom_repo = tmp_path / "custom_repo"
    custom_specs = custom_repo / "docs" / "specs"
    (custom_specs / "architecture" / "containers").mkdir(parents=True)
    (custom_specs / "design" / "systems" / "brand").mkdir(parents=True)
    (custom_repo / "src").mkdir(parents=True)
    (custom_repo / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8")
    (custom_specs / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-CUSTOM\ntitle: Custom Root System\n---\n# Custom Root System\n",
        encoding="utf-8",
    )
    (custom_specs / "design" / "systems" / "brand" / "tokens.json").write_text(
        '{"color": {"primary": {"$value": "#112233", "$type": "color"}}}',
        encoding="utf-8",
    )
    (custom_specs / "design" / "systems" / "brand" / "system.md").write_text(
        "---\ntype: design/system\nid: DS-BRAND\ntitle: Brand Design\ntokens:\n  manifest: docs/specs/design/systems/brand/tokens.json\n---\n# Brand Design\n",
        encoding="utf-8",
    )
    res_spec_root, res_repo_root = _resolve_portal_roots(custom_specs)
    assert res_spec_root == custom_specs.resolve()
    assert res_repo_root == custom_repo.resolve()
    custom_pdata = get_portal_data(custom_specs)
    assert custom_pdata["overview"]["system_id"] == "SYS-CUSTOM"
    assert all(s["path"].startswith("docs/specs/") for s in custom_pdata["specs"])
    assert custom_pdata["design_systems"][0]["tokens"]["color"]["primary"]["$value"] == "#112233"

    # 6. PortalGenerator null/malformed frontmatter dicts (technical: null, intent: null, c4_context: null, missing policy category)
    null_ws = tmp_path / "null_ws"
    null_eidos = null_ws / "eidos"
    (null_eidos / "architecture").mkdir(parents=True)
    (null_eidos / "domains" / "billing" / "capabilities").mkdir(parents=True)
    (null_eidos / "policies").mkdir(parents=True)
    (null_eidos / "deltas").mkdir(parents=True)
    (null_eidos / "architecture" / "system-architecture.md").write_text(
        "---\ntype: tech/architecture\nid: ARCH-DEMO\ntitle: Demo Arch\nc4_context: null\n---\n# Demo Arch\n",
        encoding="utf-8",
    )
    (null_eidos / "domains" / "billing" / "capabilities" / "pay.md").write_text(
        "---\ntype: product/capability\nid: CAP-PAY\ntitle: Payments\ndomain: DOM-BILLING\nstatus: active\ntechnical: null\n---\n# Payments\n",
        encoding="utf-8",
    )
    (null_eidos / "policies" / "sec.md").write_text(
        "---\ntype: product/policy\nid: POL-DRAFT\ninvariants:\n  - id: INV-SYNTH-DRAFT-01\n---\n# Draft Policy\n",  # eidos:fixture
        encoding="utf-8",
    )
    (null_eidos / "deltas" / "dlt-2026-001.md").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: Null Intent Delta\nstatus: applied\nintent: null\nmutations: []\n---\n# Delta\n",
        encoding="utf-8",
    )
    null_pdata = get_portal_data(null_eidos)
    assert null_pdata["capabilities"][0]["invariants"] == []
    assert null_pdata["policies"][0]["category"] == "governance"
    assert null_pdata["policies"][0]["invariants"][0]["rule"] == ""
    assert null_pdata["deltas"]["applied"][0]["kind"] == "feature"
    assert null_pdata["deltas"]["applied"][0]["motivation"] == ""

    # 7. Custom C4 tier escaping
    tier_mermaid = _generate_c4_containers_mermaid(
        [
            {"id": "CNT-OPS", "title": "Ops Service", "container_type": "service", "tier": 'ops "v2"'},
            {"id": "CNT-OPS-ALT", "title": "Ops Alt", "container_type": "service", "tier": "ops__v2"},
            {"id": "CNT-DATA", "title": "Data Lake", "container_type": "storage", "tier": "data[1]"},
            {"id": "CNT-ANALYTICS", "title": "Analytics", "container_type": "worker", "tier": "data analytics"},
        ],
        system_id="SYS-DEMO",
        system_title="Demo Platform",
    )
    assert "SUB_OPS__V2" in tier_mermaid
    assert "SUB_OPS__V2_2" in tier_mermaid
    assert "SUB_DATA_1" in tier_mermaid
    assert "SUB_DATA_ANALYTICS" in tier_mermaid
    assert 'ops "v2"' not in tier_mermaid
    assert validate_mermaid_diagram(tier_mermaid) == (True, "")

    # 8. Live PortalThreadingHTTPServer: SSE trailing client bytes drain without CPU spin, %00 HTTP 400, and IPv6 ::1
    static_dir = tmp_path / "static_assets"
    static_dir.mkdir()
    (static_dir / "hello.txt").write_text("ok", encoding="utf-8")

    orig_eidos_dir = EidosPortalHandler.eidos_dir
    orig_static_dir = EidosPortalHandler.static_dir
    orig_interval = EidosPortalHandler._sse_poll_interval
    EidosPortalHandler.eidos_dir = eidos_dir
    EidosPortalHandler.static_dir = static_dir
    EidosPortalHandler._sse_poll_interval = 0.18

    import eidos.portal.server as srv_mod

    scan_calls = 0
    orig_snap_fn = srv_mod._compute_eidos_mtime_snapshot_timed

    def _counted_snap(d: Path) -> tuple[tuple[int, int, int], float]:
        nonlocal scan_calls
        scan_calls += 1
        return orig_snap_fn(d)

    monkeypatch.setattr(srv_mod, "_compute_eidos_mtime_snapshot_timed", _counted_snap)

    httpd = PortalThreadingHTTPServer(("127.0.0.1", 0), EidosPortalHandler)
    port = int(httpd.server_address[1])
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()
    try:
        # (i) SSE client sends trailing unexpected bytes ("XYZ") right after headers and stays open ~0.22s
        scan_calls = 0
        with socket.create_connection(("127.0.0.1", port), timeout=3.0) as sock:
            req_bytes = (
                f"GET /api/events HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAccept: text/event-stream\r\n\r\n"
            ).encode("ascii")
            sock.sendall(req_bytes)
            sse_buf = b""
            read_deadline = time.monotonic() + 3.0
            while b"event: status" not in sse_buf and time.monotonic() < read_deadline:
                part = sock.recv(4096)
                if not part:
                    break
                sse_buf += part
            assert b"event: status" in sse_buf
            # Send unexpected trailing bytes after SSE stream is already active
            sock.sendall(b"XYZ")
            time.sleep(0.24)
            # Shutdown write side (EOF) so handler exits cleanly
            sock.shutdown(socket.SHUT_WR)
        # In 0.24s with poll_interval=0.18s, _counted_snap must only run ~2-4 times (never hundreds in a 0ms spin loop!)
        assert scan_calls <= 6, f"SSE spin loop detected: {scan_calls} repo scans in 0.24s!"

        # (ii) %00 NUL bytes return HTTP 400 Bad Request across GET and POST /api/validate
        for bad_path in ("/%00", "/hello.txt%00", "/api/validate%00"):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
            conn.request("GET", bad_path, headers={"Host": f"127.0.0.1:{port}"})
            resp = conn.getresponse()
            resp.read()
            conn.close()
            assert resp.status == 400, f"Expected HTTP 400 for {bad_path}, got {resp.status}"

        conn_post_nul = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
        conn_post_nul.request("POST", "/api/validate%00", headers={"Host": f"127.0.0.1:{port}"})
        resp_post_nul = conn_post_nul.getresponse()
        resp_post_nul.read()
        conn_post_nul.close()
        assert resp_post_nul.status == 400

        conn_post = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
        bad_json = orjson.dumps({"dir": "eidos\x00evil"})
        conn_post.request(
            "POST",
            "/api/validate",
            body=bad_json,
            headers={
                "Host": f"127.0.0.1:{port}",
                "Content-Type": "application/json",
                "Content-Length": str(len(bad_json)),
            },
        )
        resp_post = conn_post.getresponse()
        resp_post.read()
        conn_post.close()
        assert resp_post.status == 400
    finally:
        httpd.shutdown()
        httpd.server_close()
        EidosPortalHandler.eidos_dir = orig_eidos_dir
        EidosPortalHandler.static_dir = orig_static_dir
        EidosPortalHandler._sse_poll_interval = orig_interval

    # (iii) IPv6 ::1 / [::1] binding and [::1]:<port> Host header acceptance
    ipv6_probe_ok = False
    if socket.has_ipv6:
        try:
            with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
                probe.bind(("::1", 0))
            ipv6_probe_ok = True
        except OSError:
            ipv6_probe_ok = False

    if ipv6_probe_ok:
        httpd6 = PortalThreadingHTTPServer(("[::1]", 0), EidosPortalHandler)
        assert httpd6.address_family == socket.AF_INET6
        port6 = int(httpd6.server_address[1])
        t6 = threading.Thread(target=httpd6.serve_forever, daemon=True)
        t6.start()
        try:
            with urllib.request.urlopen(f"http://[::1]:{port6}/api/health", timeout=3.0) as r6:
                health6 = orjson.loads(r6.read())
            assert health6["status"] == "ok"
        finally:
            httpd6.shutdown()
            httpd6.server_close()

        # Also verify run_portal_server formats bracketed URL with resolved ephemeral port
        monkeypatch.setattr(PortalThreadingHTTPServer, "serve_forever", lambda self: None)
        run_portal_server(eidos_dir=eidos_dir, host="::1", port=0, open_browser=False)
        srv_out = capsys.readouterr().out
        assert "http://[::1]:" in srv_out
        assert "http://[::1]:0" not in srv_out

    # Unit check _is_allowed_host on wildcard :: and custom IPv6 explicit hosts
    fake_h: Any = EidosPortalHandler.__new__(EidosPortalHandler)
    fake_h.server = type(" _Srv", (), {"server_address": ("::", 8080), "portal_bound_host": "[fd00::1]"})()
    assert fake_h._is_allowed_host("[fd00::1]:8080") is True
    assert fake_h._is_allowed_host("[::1]:8080") is True
    fake_h.server = type(" _Srv2", (), {"server_address": ("fd00::2", 8080), "portal_bound_host": "[fd00::3]"})()
    assert fake_h._is_allowed_host("[fd00::2]:8080") is True
    assert fake_h._is_allowed_host("[fd00::3]:8080") is True
    assert fake_h._is_allowed_host("evil.example.com:8080") is False

    # 9. Compiled Portal SPA bundle carries updated quickstart syntax and safeDecodeURIComponent guard
    bundle_html = get_portal_html_template()
    assert 'eidos memory add --title "Use real temporary databases in integration tests"' in bundle_html


# ---------------------------------------------------------------------------
# Unified Portal Stage, Drawer & Selection Parity
# (INV-PORTAL-UNIFIED-STAGE-DRAWER-AND-SELECTION)
# ---------------------------------------------------------------------------


def test_inv_portal_unified_stage_drawer_and_selection(tmp_path: Path) -> None:
    """Verify INV-PORTAL-UNIFIED-STAGE-DRAWER-AND-SELECTION across PortalGenerator, PortalServer,
    Mermaid flow/prefix extraction, fence-aware AsciiDoc H2 summaries, and bundle.html.gz."""
    # 1. ARCH-* and MEM-* prefix recognition + _add_unique helper
    items: list[str] = []
    _add_unique(items, "CNT-BILLING")
    _add_unique(items, "CNT-BILLING")
    _add_unique(items, "")
    assert items == ["CNT-BILLING"]

    assert _humanize_token("ARCH-ACME") == "Acme"
    assert _humanize_token("MEM-CACHE-1234") == "Cache 1234"
    summary_prose = _clean_mermaid_summary("Coordinates ARCH-ACME topology and MEM-CACHE-1234 notes.")
    assert "ARCH-ACME" not in summary_prose
    assert "MEM-CACHE-1234" not in summary_prose
    assert "Acme" in summary_prose and "Cache 1234" in summary_prose

    # 2. _extract_or_generate_flow_mermaid delegates to extract_mermaid_blocks
    #    (ignores HTML comments and nested markdown examples; supports ```mermaid and ~~~mermaid fences)
    commented_and_titled_flow = "\n".join(
        [
            "<!--",
            "```mermaid",
            "flowchart LR",
            "  CommentedOut -.- NeverUsed",
            "```",
            "-->",
            "",
            "````markdown",
            "```mermaid",
            "flowchart LR",
            "  ExampleOnly --> Ignored",
            "```",
            "````",
            "",
            "### Checkout Sequence",
            "",
            "~~~mermaid",
            "sequenceDiagram",
            "  participant Web as CLT-SHOP",
            '  Web->>Web: Inspect "ARCH-ACME" and "MEM-CACHE-1234"',
            "~~~",
        ]
    )
    extracted_mermaid = _extract_or_generate_flow_mermaid(
        "FLOW-CHECKOUT",
        "cross_client",
        [],
        commented_and_titled_flow,
        clients_by_id={"CLT-SHOP": "Shopfront Web"},
    )
    assert "CommentedOut" not in extracted_mermaid
    assert "ExampleOnly" not in extracted_mermaid
    assert "participant Web as Shopfront Web" in extracted_mermaid
    assert "ARCH-ACME" not in extracted_mermaid and "Acme" in extracted_mermaid
    assert "MEM-CACHE-1234" not in extracted_mermaid and "Cache 1234" in extracted_mermaid

    five_dash_flow = "```mermaid\nflowchart TD\n  StartNode --> FinishNode\n```\n"
    assert "StartNode --> FinishNode" in _extract_or_generate_flow_mermaid(
        "FLOW-FIVE-DASH",
        "client_internal",
        [],
        five_dash_flow,
    )

    # 3. _append_actor_edge and collapsed chosen_ctrs contract-edge formatting in _generate_c4_containers_mermaid
    containers_fixture = [
        {
            "id": "CNT-CLI",
            "title": "Merchant CLI",
            "container_type": "cli_app",
            "tier": "tier_presentation",
            "dependencies": {"internal_containers": ["CNT-BILLING"]},
            "contracts": {"provides": [], "consumes": ["CTR-BILLING-HTTP"]},
        },
        {
            "id": "CNT-PORTAL",
            "title": "Merchant Portal",
            "container_type": "web_app",
            "tier": "tier_presentation",
            "dependencies": {"internal_containers": ["CNT-BILLING"]},
            "contracts": {"provides": [], "consumes": []},
        },
        {
            "id": "CNT-BILLING",
            "title": "Billing Core",
            "container_type": "service",
            "tier": "tier_service",
            "dependencies": {"internal_containers": []},
            "contracts": {"provides": ["CTR-BILLING-HTTP"], "consumes": []},
        },
    ]
    contracts_fixture = [
        {
            "id": "CTR-BILLING-HTTP",
            "title": "Billing HTTP API",
            "protocol": "rest_http",
            "container": "CNT-BILLING",
        }
    ]
    c4_with_personas = _generate_c4_containers_mermaid(
        containers_fixture,
        system_id="SYS-ACME",
        system_title="Acme Commerce",
        contracts=contracts_fixture,
        personas=[
            {"id": "PER-DEV", "title": "Platform Engineer", "role": "Developer"},
            {"id": "PER-AUDITOR", "title": "External Auditor", "role": "Compliance"},
        ],
    )
    assert 'PER_DEV ==>|"Runs CLI Commands"| CNT_CLI' in c4_with_personas
    assert 'PER_DEV ==>|"Browses Application"| CNT_PORTAL' in c4_with_personas
    assert 'PER_AUDITOR ==>|"Runs Commands"| CNT_CLI' in c4_with_personas
    assert 'CNT_CLI -->|"REST HTTP • Billing HTTP API"| CNT_BILLING' in c4_with_personas
    assert 'CNT_PORTAL -->|"REST HTTP • Billing HTTP API"| CNT_BILLING' in c4_with_personas

    c4_without_personas = _generate_c4_containers_mermaid(
        containers_fixture,
        system_id="SYS-ACME",
        system_title="Acme Commerce",
        contracts=contracts_fixture,
        personas=[],
    )
    assert 'ACTOR_USERS ==>|"Runs Commands"| CNT_CLI' in c4_without_personas
    assert 'ACTOR_USERS ==>|"Accesses Interface"| CNT_PORTAL' in c4_without_personas

    # 4. Fence-aware AsciiDoc H2 summaries, invariant lookup table, and shared build_validation_summary
    ws = tmp_path / "acme_repo"
    init_git_repo(ws)
    init_repository(ws, title="Acme Commerce System")
    eidos_dir = ws / "eidos"

    for rel_dir in (
        "architecture/containers",
        "architecture/components",
        "domains/commerce/capabilities",
        "policies",
        "design/systems/acme/components",
        "explorations",
    ):
        (eidos_dir / rel_dir).mkdir(parents=True, exist_ok=True)
    write_text(ws / "src" / "billing" / "ledger.py", "LEDGER_VERSION = 1\n")

    inv_pol = inv_id("SYNTH-POL-01")
    inv_cap = inv_id("SYNTH-CAP-01")
    inv_uic = inv_id("SYNTH-UIC-01")
    inv_cmp = inv_id("SYNTH-CMP-01")
    inv_cnt = inv_id("SYNTH-CNT-01")

    write_text(
        ws / "tests" / "test_acme.py",
        f"def test_rules():\n    # {inv_pol} {inv_cap} {inv_uic} {inv_cmp} {inv_cnt}\n    assert True\n",
    )

    (eidos_dir / "architecture" / "containers" / "billing.md").write_text(
        f"---\ntype: tech/container\nid: CNT-BILLING\ntitle: Billing Service\nstatus: active\n"
        f"container_type: service\nruntime: Python 3.12\nsource_path: src/billing\ndomain: DOM-COMMERCE\n"
        f"invariants:\n  - id: {inv_cnt}\n    rule: ''\n    test_binding: tests/test_acme.py::test_rules\n---\n"
        "# Container: Billing Service\n\n"
        "<!--\n## Architectural Boundary\nCommented out fake boundary.\n-->\n\n"
        "```markdown\n## Architectural Boundary\nFenced fake boundary.\n```\n\n"
        "## Architectural Boundary\nProcesses multi-currency invoices\nand reconciles settlements.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "ledger.md").write_text(
        f"---\ntype: tech/component\nid: CMP-LEDGER\ntitle: Ledger Engine\ncontainer: CNT-BILLING\n"
        f"status: active\nsource_path: src/billing/ledger.py\n"
        f"invariants:\n  - id: {inv_cmp}\n    rule: ''\n    test_binding: tests/test_acme.py::test_rules\n---\n"
        "# Component: Ledger Engine\n\n"
        "```markdown\n## Responsibility\nFenced fake responsibility.\n```\n\n"
        "## Responsibility\nAppends double-entry journal rows\nacross shards.\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "commerce" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-COMMERCE\ntitle: Commerce Domain\nstatus: active\nclassification: core\n---\n"
        "# Domain: Commerce Domain\n\n"
        "<!--\n## Domain Vision\nCommented fake vision.\n-->\n\n"
        "## Domain Vision\nUnifies order capture\nand merchant settlement.\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "commerce" / "capabilities" / "invoicing.md").write_text(
        f"---\ntype: product/capability\nid: CAP-INVOICING\ntitle: Automated Invoicing\n"
        f"domain: DOM-COMMERCE\nstatus: active\nversion: '1.0.0'\n"
        f"technical:\n  containers:\n    - CNT-BILLING\n  invariants:\n"
        f"    - id: {inv_cap}\n      rule: Balance debits and credits.\n"
        f"      test_binding: tests/test_acme.py::test_rules\n---\n"
        "# Capability: Automated Invoicing\n\n"
        "```markdown\n## Job To Be Done\nFenced fake JTBD.\n```\n\n"
        "## Job To Be Done (JTBD)\nIssue accurate tax invoices\non every billing cycle.\n",
        encoding="utf-8",
    )
    (eidos_dir / "policies" / "compliance.md").write_text(
        f"---\ntype: product/policy\nid: POL-COMPLIANCE\ntitle: Compliance Policy\nstatus: active\n"
        f"category: security\nseverity: warning\n"
        f"invariants:\n  - id: {inv_pol}\n    rule: ''\n    test_binding: tests/test_acme.py::test_rules\n---\n"
        "# Policy: Compliance Policy\n\n## Policy Statement\nEnforce audit trails.\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "acme" / "system.md").write_text(
        "---\ntype: design/system\nid: DS-ACME\ntitle: Acme Design\nstatus: active\n---\n# Acme Design\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "acme" / "components" / "card.md").write_text(
        f"---\ntype: design/ui-component\nid: UIC-INVOICE-CARD\ntitle: Invoice Card\n"
        f"design_system: DS-ACME\ncategory: data-display\nstatus: active\n"
        f"invariants:\n  - id: {inv_uic}\n    rule: ''\n    test_binding: tests/test_acme.py::test_rules\n---\n"
        "# UI Component: Invoice Card\n",
        encoding="utf-8",
    )
    (eidos_dir / "explorations" / "exp-2026-042.md").write_text(
        "---\ntype: product/exploration\nid: EXP-2026-042\ntitle: Batch Settlement Spike\nstatus: adopted\n"
        "decision:\n  outcome: adopted\n  resulting_deltas:\n    - DLT-2026-099\n---\n"
        "# Exploration: Batch Settlement Spike\n\n"
        "<!--\n* **Hypothesis**: Fake commented hypothesis.\n* **Exit Criteria**: Fake commented criterion.\n-->\n\n"
        "```markdown\n## Core Hypothesis\nFake fenced hypothesis.\n## Exit Criteria\n* Fake fenced criterion.\n"
        "## Outcome & Learnings\n* **Recommendation**: Fake fenced rec.\n```\n\n"
        "## 1. Scope\n* **Hypothesis**: Streaming settlement batches\ncuts lock contention.\n"
        "* **Exit Criteria**: p99 latency under 25ms.\n\n"
        "## Findings & Learnings\nBatching reduced write amplification\nby 68%.\n\n"
        "## Outcome & Learnings\n* **Recommendation**: Roll out streaming settlement.\n",
        encoding="utf-8",
    )
    # Add one intentionally invalid spec so schema_errors normalization is exercised end-to-end
    (eidos_dir / "policies" / "broken.md").write_text(
        "---\ntype: product/policy\nid: bad_id\n---\n# Broken\n",
        encoding="utf-8",
    )

    pdata = get_portal_data(eidos_dir)

    cnt_entry = next(c for c in pdata["components"] if c["id"] == "CNT-BILLING")
    assert cnt_entry["responsibility"] == "Processes multi-currency invoices and reconciles settlements."
    cmp_entry = cnt_entry["internal_components"][0]
    assert cmp_entry["responsibility"] == "Appends double-entry journal rows across shards."

    dom_entry = next(d for d in pdata["domains"] if d["id"] == "DOM-COMMERCE")
    assert dom_entry["mission"] == "Unifies order capture and merchant settlement."

    cap_entry = next(c for c in pdata["capabilities"] if c["id"] == "CAP-INVOICING")
    assert cap_entry["summary"] == "Issue accurate tax invoices on every billing cycle."

    exp_entry = next(e for e in pdata["explorations"] if e["id"] == "EXP-2026-042")
    assert exp_entry["hypothesis"] == "Streaming settlement batches cuts lock contention."
    assert exp_entry["exit_criteria"] == ["p99 latency under 25ms."]
    assert exp_entry["findings"] == "Batching reduced write amplification by 68%."
    assert exp_entry["recommendation"] == "Roll out streaming settlement."

    # Exercise section-based Exit Criteria (with fenced block ignored) directly on _extract_exploration_fields
    sec_ec, sec_find, sec_rec = _extract_exploration_fields(
        fm={},
        body=(
            "```markdown\n## Exit Criteria\n* Fake fenced item\n```\n\n"
            "## Exit Criteria\nZero dropped settlement events.\n\n"
            "## Recommendation\n* Adopt partitioned queues.\n"
        ),
        decision_dict={},
        outcome="adopted",
        resulting_deltas=[],
        findings="",
    )
    assert sec_ec == ["Zero dropped settlement events."]
    assert sec_find == "Adopt partitioned queues."
    assert "Adopt partitioned queues." in sec_rec

    # Column-0 inline triple-backtick spans (```` ```inline``` ````) and unclosed fences must NOT swallow sections,
    # while closed Markdown fences (```` ```yaml ... ``` ````) still strip fenced decoys cleanly.
    inline_ec, inline_find, inline_rec = _extract_exploration_fields(
        fm={},
        body=(
            "```inline_token``` stays prose at column 0.\n"
            "```yaml\n"
            "### Exit Criteria\n"
            "* Decoy inside closed markdown fence\n"
            "```\n"
            "```unclosed_fence_without_closing_marker\n\n"
            "### Exit Criteria\n"
            "* Keep column-0 inline backtick spans intact.\n\n"
            "### Outcome & Learnings\n"
            "* **Findings**: Preserved prose after unclosed fence.\n"
            "* **Recommendation**: Ship fence-safe parser.\n"
        ),
        decision_dict={},
        outcome="adopted",
        resulting_deltas=[],
        findings="",
    )
    assert inline_ec == ["Keep column-0 inline backtick spans intact."]
    assert inline_find == "Preserved prose after unclosed fence."
    assert inline_rec == "Ship fence-safe parser."

    # Verify 5-way invariant lookup defaults & policy severity preservation
    inv_by_id = {i["id"]: i for i in pdata["invariants"]}
    assert inv_by_id[inv_pol]["category"] == "security"
    assert inv_by_id[inv_pol]["severity"] == "warning"
    assert inv_by_id[inv_pol]["rule"] == "Policy invariant rule."
    assert inv_by_id[inv_pol]["source_type"] == "policy (POL-COMPLIANCE)"

    assert inv_by_id[inv_cap]["category"] == "capability"
    assert inv_by_id[inv_cap]["rule"] == "Balance debits and credits."
    assert "severity" not in inv_by_id[inv_cap]

    assert inv_by_id[inv_uic]["category"] == "design"
    assert inv_by_id[inv_uic]["rule"] == "UI component invariant."
    assert inv_by_id[inv_uic]["source_type"] == "ui_component (UIC-INVOICE-CARD)"

    assert inv_by_id[inv_cmp]["category"] == "architecture"
    assert inv_by_id[inv_cmp]["rule"] == "Component technical invariant."
    assert inv_by_id[inv_cmp]["source_type"] == "component (CMP-LEDGER)"

    assert inv_by_id[inv_cnt]["category"] == "architecture"
    assert inv_by_id[inv_cnt]["rule"] == "Container operational invariant."
    assert inv_by_id[inv_cnt]["source_type"] == "container (CNT-BILLING)"

    # Verify build_validation_summary parity across SpecValidator, get_portal_data, and live /api/validate
    direct_report = SpecValidator().validate_directory(eidos_dir)
    direct_summary = build_validation_summary(direct_report, ws.resolve())
    assert pdata["validation"] == direct_summary
    assert "eidos/policies/broken.md" in direct_summary["schema_errors"]

    orig_eidos_dir = EidosPortalHandler.eidos_dir
    EidosPortalHandler.eidos_dir = eidos_dir
    EidosPortalHandler._cache_key = None
    EidosPortalHandler._cached_portal_data = None
    EidosPortalHandler._cached_validation_key = None
    EidosPortalHandler._cached_validation_res = None
    httpd = PortalThreadingHTTPServer(("127.0.0.1", 0), EidosPortalHandler)
    port = int(httpd.server_address[1])
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()
    try:
        # Cold /api/validate (before /api/data cache is warm) uses build_validation_summary directly
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/validate", timeout=5.0) as resp:
            live_val_cold = orjson.loads(resp.read())
        assert live_val_cold == direct_summary

        # Warm /api/data then reset _cached_validation_key to test cached_data["validation"] reuse path
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/data", timeout=5.0) as resp_data:
            live_data = orjson.loads(resp_data.read())
        assert live_data["validation"] == direct_summary
        EidosPortalHandler._cached_validation_key = None
        EidosPortalHandler._cached_validation_res = None
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/validate", timeout=5.0) as resp_warm:
            live_val_warm = orjson.loads(resp_warm.read())
        assert live_val_warm == direct_summary
    finally:
        httpd.shutdown()
        httpd.server_close()
        EidosPortalHandler.eidos_dir = orig_eidos_dir

    # 5. Air-gapped bundle parity and consolidated primitive presence
    bundle_html = get_portal_html_template()
    assert validate_bundle(bundle_html) == []
    assert not re.search(r'<(?:script|link)\b[^>]+(?:src|href)=["\']https?://', bundle_html, re.IGNORECASE)
    assert "flowFullscreenDialog" in bundle_html
    assert "Open in Full Reader" in bundle_html


def test_exploration_h3_subsection_fallback_ignores_fenced_and_commented_decoys(tmp_path: Path) -> None:
    """Verify generic EXP-2026-099 extracts H3+ (===) Exit Criteria, Hypothesis, Findings, and Outcome & Learnings while ignoring fenced and //// commented decoys."""
    ws = tmp_path / "acme_spike_repo"
    ws.mkdir()
    init_repository(ws, title="Acme Telemetry System")
    eidos_dir = ws / "eidos"
    exp_dir = eidos_dir / "explorations"
    exp_dir.mkdir(parents=True, exist_ok=True)

    (exp_dir / "exp-2026-099.md").write_text(
        "---\n"
        "type: product/exploration\n"
        "id: EXP-2026-099\n"
        "title: Adaptive Ring-Buffer Telemetry Spike\n"
        "status: adopted\n"
        "decision:\n"
        "  outcome: adopted\n"
        "  resulting_deltas:\n"
        "    - DLT-2026-088\n"
        "---\n"
        "# Exploration: Adaptive Ring-Buffer Telemetry Spike\n\n"
        "<!--\n"
        "### Hypothesis\n"
        "Commented decoy hypothesis must be ignored.\n\n"
        "### Exit Criteria\n"
        "- Commented decoy criterion.\n\n"
        "### Findings\n"
        "Commented decoy finding.\n\n"
        "### Outcome & Learnings\n"
        "- **Recommendation**: Commented decoy recommendation.\n"
        "-->\n\n"
        "```markdown\n"
        "### Hypothesis\n"
        "Fenced decoy hypothesis must be ignored.\n\n"
        "### Exit Criteria\n"
        "- Fenced decoy criterion.\n\n"
        "### Findings\n"
        "Fenced decoy finding.\n\n"
        "### Outcome & Learnings\n"
        "- **Recommendation**: Fenced decoy recommendation.\n"
        "```\n\n"
        "## 1. Framing\n\n"
        "### Hypothesis\n"
        "Lock-free per-core ring buffers cut p99 telemetry drop rates below 0.01%.\n\n"
        "## 2. Questions & Spikes\n\n"
        "### Executed Spikes\n"
        "- Benchmarked 8-thread producer contention.\n\n"
        "### Benchmark Table vs. Exit Criteria\n"
        "| Metric | Target |\n"
        "| --- | --- |\n"
        "| Throughput | 1M/s |\n\n"
        "### Exit Criteria Status\n"
        "- **Max duration (`3_days`)**: Met across all load profiles.\n"
        "- **Zero producer mutexes**: Met via atomic head/tail cursors.\n"
        "- **p99 enqueue latency `< 200ns`**: Met (`118ns` observed).\n\n"
        "### Findings\n"
        "- **Findings**: Per-core ring buffers eliminated lock convoys under bursty workloads.\n\n"
        "### Outcome & Learnings\n"
        "- **Recommendation**: Adopt per-core ring buffers in the collector agent.\n",
        encoding="utf-8",
    )

    pdata = get_portal_data(eidos_dir)
    exp99 = next(e for e in pdata["explorations"] if e["id"] == "EXP-2026-099")
    assert exp99["hypothesis"] == "Lock-free per-core ring buffers cut p99 telemetry drop rates below 0.01%."
    assert exp99["exit_criteria"] == [
        "**Max duration (`3_days`)**: Met across all load profiles.",
        "**Zero producer mutexes**: Met via atomic head/tail cursors.",
        "**p99 enqueue latency `< 200ns`**: Met (`118ns` observed).",
    ]
    assert exp99["findings"] == "Per-core ring buffers eliminated lock convoys under bursty workloads."
    assert exp99["recommendation"] == "Adopt per-core ring buffers in the collector agent."
