"""Phase 2 Portal Schema Contract tests enforcing INV-PORTAL-SCHEMA-CONTRACT across Python payloads and static builds."""

from __future__ import annotations

import copy
import json
import re
import tempfile
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from jsonschema.protocols import Validator

from eidos.core.index.graph import graph_index as _graph_index_mod
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.spec.parser import safe_load_yaml
from eidos.portal.builder import build_static_portal
from eidos.portal.generator import get_portal_data
from eidos.portal.mermaid import _generate_c4_containers_mermaid, _sanitize_mermaid_node_id

REPO_ROOT = Path(__file__).resolve().parent.parent
PORTAL_SCHEMA_PATH = REPO_ROOT / "assets" / "schemas" / "portal" / "portal-data.v1.schema.yaml"
SLUG_VECTORS_PATH = REPO_ROOT / "tests" / "fixtures" / "mermaid_node_slug_vectors.json"


def _load_shared_slug_vectors() -> tuple[tuple[str, str], ...]:
    raw = json.loads(SLUG_VECTORS_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw, dict) and isinstance(raw.get("vectors"), list) and len(raw["vectors"]) >= 16
    return tuple((str(entry["raw_id"]), str(entry["expected_slug"])) for entry in raw["vectors"])


# Shared C4 node slug parity vectors loaded from tests/fixtures/mermaid_node_slug_vectors.json
# (read identically by src/eidos/portal/frontend/tests/phase2-portal-contract.test.ts).
C4_NODE_SLUG_PARITY_VECTORS: tuple[tuple[str, str], ...] = _load_shared_slug_vectors()

_SCRIPT_DATA_RE = re.compile(r"<script>window\.__EIDOS_DATA__\s*=\s*(\{.*?\});</script>", re.DOTALL)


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
# instead of recompiling inside every Hypothesis example.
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
