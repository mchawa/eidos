"""Tests for snapshot-isolated drift security_impact advisories and quiet Rich formatting (INV-DRIFT-SECURITY-IMPACT-ADVISORY)."""

from __future__ import annotations

import ast
import sqlite3
from pathlib import Path
from typing import Any, cast

import orjson
from rich.text import Text

from eidos.core.index.graph import graph_index as gi_mod
from eidos.vcs import drift as drift_mod
from eidos.vcs import report as report_mod
from eidos.vcs import security_impact as sec_impact_mod
from eidos.vcs.drift import detect_drift
from eidos.vcs.report import format_security_impact_lines
from eidos.vcs.security_impact import aggregate_monorepo_security_impact, compute_security_impact
from eidos.vcs.structural import SYSTEM_LEVEL_SPEC_PATHS, get_system_level_spec_paths
from tests._helpers import commit_all, init_git_repo, write_text


def _close_repo_indexes(base_dir: Path) -> None:
    """Close and evict cached ArchitecturalIndex handles under ``base_dir``."""
    resolved = base_dir.resolve()
    to_close = []
    with gi_mod._INDEX_LOCK:
        for key in list(gi_mod._INDEX_INSTANCES):
            if key == resolved or key.is_relative_to(resolved):
                inst = gi_mod._INDEX_INSTANCES.pop(key, None)
                if inst is not None:
                    to_close.append(inst)
        cur = gi_mod._INDEX_INSTANCE
        if cur is not None and (cur.root == resolved or cur.root.is_relative_to(resolved)):
            to_close.append(cur)
            gi_mod._INDEX_INSTANCE = None
    for inst in to_close:
        inst.close()


def _security_md_content(*, note: str = "Initial security posture.", include_extra_tb: bool = False) -> str:
    extra_tb = (
        "  - id: TB-ADMIN-SURFACE\n"
        '    title: "Admin Management Surface"\n'
        "    untrusted_inputs:\n"
        '      - "admin-rpc"\n'
        "    targets:\n"
        "      - CNT-INTERNAL\n"
        '    controls: "Require mTLS admin certificate."\n'
        if include_extra_tb
        else ""
    )
    return (
        "---\n"
        "type: tech/security\n"
        "id: SEC-ACME\n"
        'title: "Acme Security Scope"\n'
        "status: active\n"
        'version: "1.0.0"\n'
        "operating_envelope:\n"
        "  deployment_model:\n"
        "    - backend-service\n"
        '  privilege_model: "Single unprivileged service account."\n'
        "  multi_tenant: false\n"
        "  network_exposure: internal-vpc\n"
        "trusted:\n"
        "  - id: TRUST-VPC-NET\n"
        '    subject: "Internal VPC routing"\n'
        '    precondition: "Ingress firewall restricts external traffic to the API gateway."\n'
        "trust_boundaries:\n"
        "  - id: TB-CTR-EDGE\n"
        '    title: "Public REST Contract Ingress"\n'
        "    untrusted_inputs:\n"
        '      - "http-json-body"\n'
        "    targets:\n"
        "      - CTR-API-REST\n"
        '    controls: "Validate JSON schema and signed bearer tokens at API ingress."\n'
        "  - id: TB-CNT-PATH\n"
        '    title: "API Container Boundary"\n'
        "    untrusted_inputs:\n"
        '      - "webhook-headers"\n'
        "    targets:\n"
        "      - eidos/architecture/containers/api.md\n"
        '    controls: "Verify HMAC signature before dispatch."\n'
        f"{extra_tb}"
        "out_of_scope:\n"
        "  - id: OOS-HOST-ROOT\n"
        '    threat: "Compromised host root user"\n'
        '    reason: "Host OS security is outside application scope."\n'
        '    delegated_to: "Infrastructure IAM"\n'
        "---\n"
        "# Security Scope: Acme Platform\n\n"
        f"{note}\n"
    )


def _seed_security_drift_repo(repo: Path, *, include_security: bool = True) -> str:
    """Create a valid Git repository with CMP->CNT->CTR upward chain, internal container, and optional security.md."""
    init_git_repo(repo)
    eidos_dir = repo / "eidos"

    write_text(
        eidos_dir / ".gitignore",
        ".cache/\n",
    )
    write_text(
        eidos_dir / "system.md",
        "---\n"
        "type: product/system\n"
        "id: SYS-ACME\n"
        'title: "Acme Platform"\n'
        "status: active\n"
        "archetypes:\n"
        "  - backend-service\n"
        "---\n"
        "# System: Acme Platform\n",
    )
    write_text(
        eidos_dir / "architecture" / "system-architecture.md",
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-ACME\n"
        'title: "Acme Architecture"\n'
        "status: active\n"
        "c4_context:\n"
        "  actors: []\n"
        "  external_systems: []\n"
        "---\n"
        "# Architecture: Acme Architecture\n",
    )
    write_text(
        eidos_dir / "domains" / "api" / "domain.md",
        "---\n"
        "type: product/domain\n"
        "id: DOM-API\n"
        'title: "API Domain"\n'
        "status: active\n"
        "classification: core\n"
        "---\n"
        "# Domain: API\n",
    )
    write_text(
        eidos_dir / "domains" / "internal" / "domain.md",
        "---\n"
        "type: product/domain\n"
        "id: DOM-INTERNAL\n"
        'title: "Internal Domain"\n'
        "status: active\n"
        "classification: supporting\n"
        "---\n"
        "# Domain: Internal\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "api.md",
        "---\n"
        "type: tech/container\n"
        "id: CNT-API\n"
        'title: "Public API Service"\n'
        "status: active\n"
        "container_type: service\n"
        'runtime: "Python 3.12"\n'
        'source_path: "src/api"\n'
        "domain: DOM-API\n"
        "contracts:\n"
        "  provides:\n"
        "    - CTR-API-REST\n"
        "  consumes: []\n"
        "---\n"
        "# Container: Public API Service\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "api-handler.md",
        "---\n"
        "type: tech/component\n"
        "id: CMP-API-HANDLER\n"
        'title: "API Request Handler"\n'
        "container: CNT-API\n"
        "status: active\n"
        'source_path: "src/api/handler.py"\n'
        "domain: DOM-API\n"
        "---\n"
        "# Component: API Request Handler\n\n"
        "## Public Surface\n"
        "- `handle_request`\n",
    )
    write_text(
        eidos_dir / "architecture" / "contracts" / "api-rest.md",
        "---\n"
        "type: tech/contract\n"
        "id: CTR-API-REST\n"
        'title: "Public API REST Contract"\n'
        "status: active\n"
        'version: "1.0.0"\n'
        "container: CNT-API\n"
        "protocol: other\n"
        'custom_protocol: "http-json"\n'
        "---\n"
        "# Contract: Public API REST Contract\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "internal.md",
        "---\n"
        "type: tech/container\n"
        "id: CNT-INTERNAL\n"
        'title: "Internal Worker Service"\n'
        "status: active\n"
        "container_type: library\n"
        'runtime: "Python 3.12"\n'
        'source_path: "src/internal"\n'
        "domain: DOM-INTERNAL\n"
        "---\n"
        "# Container: Internal Worker Service\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "internal-util.md",
        "---\n"
        "type: tech/component\n"
        "id: CMP-INTERNAL-UTIL\n"
        'title: "Internal Math Utility"\n'
        "container: CNT-INTERNAL\n"
        "status: active\n"
        'source_path: "src/internal/util.py"\n'
        "domain: DOM-INTERNAL\n"
        "---\n"
        "# Component: Internal Math Utility\n\n"
        "## Public Surface\n"
        "- `compute_sum`\n",
    )
    if include_security:
        write_text(eidos_dir / "security.md", _security_md_content())

    write_text(
        repo / "src" / "api" / "handler.py",
        "def handle_request(payload: str) -> str:\n    return payload.strip()\n",
    )
    write_text(
        repo / "src" / "internal" / "util.py",
        "def compute_sum(a: int, b: int) -> int:\n    return a + b\n",
    )
    write_text(
        repo / "tests" / "test_api_smoke.py",
        'def test_api_smoke() -> None:\n    """Smoke check."""\n    assert True\n',
    )
    return commit_all(repo, "initial commit")


def test_drift_security_impact_advisory_and_snapshot_isolation(tmp_path: Path) -> None:
    """Verify INV-DRIFT-SECURITY-IMPACT-ADVISORY: CMP->CNT->CTR upward boundary crossing, untouched internal
    components, edits/deletion of eidos/security.md, absent security.md returning None, live-vs-snapshot equivalence
    on --base/--head, non-blocking semantics, quiet Rich formatting, and SYSTEM_LEVEL_SPEC_PATHS exclusion."""
    # 1. SYSTEM_LEVEL_SPEC_PATHS strictly excludes eidos/security.md
    assert "eidos/security.md" not in SYSTEM_LEVEL_SPEC_PATHS
    assert "eidos/security.md" not in get_system_level_spec_paths("eidos")
    assert "specs/security.md" not in get_system_level_spec_paths("specs")

    repo = tmp_path / "sec_drift_repo"
    base_sha = _seed_security_drift_repo(repo, include_security=True)

    try:
        # 2. Clean / empty working tree with security.md present -> empty crossed_boundaries, quiet Rich output
        clean_res = detect_drift(repo, uncommitted=True)
        assert clean_res.is_clean is True
        assert clean_res.drift_detected is False
        assert clean_res.security_impact == {
            "security_spec": "SEC-ACME",
            "security_spec_path": "eidos/security.md",
            "security_spec_modified": False,
            "crossed_boundaries": [],
        }
        assert format_security_impact_lines(clean_res.security_impact) == []

        # 3. Untouched internal component edit (body-only) -> crossed_boundaries: [], strictly non-blocking, quiet Rich
        write_text(
            repo / "src" / "internal" / "util.py",
            "def compute_sum(a: int, b: int) -> int:\n    total = a + b\n    return total\n",
        )
        internal_res = detect_drift(repo, uncommitted=True)
        assert internal_res.is_clean is True
        assert internal_res.drift_detected is False
        assert internal_res.validation_warnings == []
        assert internal_res.ready_to_apply_deltas == []
        assert internal_res.touched_components == ["CMP-INTERNAL-UTIL"]
        assert internal_res.security_impact == {
            "security_spec": "SEC-ACME",
            "security_spec_path": "eidos/security.md",
            "security_spec_modified": False,
            "crossed_boundaries": [],
        }
        assert format_security_impact_lines(internal_res.security_impact) == []

        # Reset internal util and modify API handler (body-only -> is_clean=True) to trigger CMP->CNT->CTR expansion
        write_text(
            repo / "src" / "internal" / "util.py",
            "def compute_sum(a: int, b: int) -> int:\n    return a + b\n",
        )
        write_text(
            repo / "src" / "api" / "handler.py",
            "def handle_request(payload: str) -> str:\n    cleaned = payload.strip()\n    return cleaned\n",
        )
        live_crossed = detect_drift(repo, uncommitted=True)
        assert live_crossed.is_clean is True
        assert live_crossed.drift_detected is False
        assert live_crossed.validation_warnings == []
        assert live_crossed.ready_to_apply_deltas == []
        assert live_crossed.touched_components == ["CMP-API-HANDLER"]
        assert live_crossed.security_impact == {
            "security_spec": "SEC-ACME",
            "security_spec_path": "eidos/security.md",
            "security_spec_modified": False,
            "crossed_boundaries": [
                {
                    "id": "TB-CTR-EDGE",
                    "title": "Public REST Contract Ingress",
                    "matched_targets": ["CTR-API-REST"],
                    "controls": "Validate JSON schema and signed bearer tokens at API ingress.",
                },
                {
                    "id": "TB-CNT-PATH",
                    "title": "API Container Boundary",
                    "matched_targets": ["CNT-API"],
                    "controls": "Verify HMAC signature before dispatch.",
                },
            ],
        }
        rich_lines = format_security_impact_lines(live_crossed.security_impact)
        assert len(rich_lines) == 4  # header + 2 boundaries + envelope tip
        rendered_plain = "\n".join(Text.from_markup(line).plain for line in rich_lines)
        assert "SEC-ACME" in rendered_plain
        assert "TB-CTR-EDGE" in rendered_plain and "CTR-API-REST" in rendered_plain
        assert "TB-CNT-PATH" in rendered_plain and "CNT-API" in rendered_plain
        assert "eidos context --envelope" in rendered_plain

        # 4. Live-vs-snapshot equivalence & --head isolation: commit the API handler edit, then delete security.md
        # and edit internal code in the dirty working tree; --base/--head must match live_crossed identically!
        head_crossed_sha = commit_all(repo, "body edit on api handler")
        (repo / "eidos" / "security.md").unlink()
        write_text(
            repo / "src" / "internal" / "util.py",
            "def compute_sum(a: int, b: int) -> int:\n    return (a + b) + 0\n",
        )
        snap_crossed = detect_drift(repo, base_ref=base_sha, head_ref=head_crossed_sha, uncommitted=False)
        assert snap_crossed.is_clean is True
        assert snap_crossed.drift_detected is False
        assert snap_crossed.security_impact == live_crossed.security_impact

        # 5. Uncommitted deletion of eidos/security.md -> security_spec=None, security_spec_modified=True, non-blocking
        write_text(
            repo / "src" / "internal" / "util.py",
            "def compute_sum(a: int, b: int) -> int:\n    return a + b\n",
        )
        uncommitted_del = detect_drift(repo, uncommitted=True)
        assert uncommitted_del.is_clean is True
        assert uncommitted_del.drift_detected is False
        assert uncommitted_del.security_impact == {
            "security_spec": None,
            "security_spec_path": "eidos/security.md",
            "security_spec_modified": True,
            "crossed_boundaries": [],
        }
        del_lines = format_security_impact_lines(uncommitted_del.security_impact)
        assert len(del_lines) == 2
        del_plain = "\n".join(Text.from_markup(line).plain for line in del_lines)
        assert "deleted" in del_plain.lower()
        assert "eidos/security.md" in del_plain

        # Commit deletion of eidos/security.md, restore it in dirty working tree -> snapshot still reports deletion!
        head_del_sha = commit_all(repo, "delete security.md")
        write_text(repo / "eidos" / "security.md", _security_md_content(note="Dirty restored copy."))
        snap_del = detect_drift(repo, base_ref=head_crossed_sha, head_ref=head_del_sha, uncommitted=False)
        assert snap_del.is_clean is True
        assert snap_del.security_impact == uncommitted_del.security_impact

        # 6. Edit eidos/security.md alone -> security_spec_modified=True, crossed_boundaries=[], non-blocking
        base_restored_sha = commit_all(repo, "restore security.md")
        write_text(repo / "eidos" / "security.md", _security_md_content(note="Updated threat calibration."))
        edited_sec_res = detect_drift(repo, uncommitted=True)
        assert edited_sec_res.is_clean is True
        assert edited_sec_res.drift_detected is False
        assert edited_sec_res.security_impact == {
            "security_spec": "SEC-ACME",
            "security_spec_path": "eidos/security.md",
            "security_spec_modified": True,
            "crossed_boundaries": [],
        }
        mod_lines = format_security_impact_lines(edited_sec_res.security_impact)
        assert len(mod_lines) == 2
        mod_plain = "\n".join(Text.from_markup(line).plain for line in mod_lines)
        assert "modified" in mod_plain.lower()
        assert "SEC-ACME" in mod_plain and "eidos/security.md" in mod_plain

        # 7. Editing eidos/security.md MUST NOT satisfy unmapped code drift (excluded from SYSTEM_LEVEL_SPEC_PATHS)
        write_text(repo / "src" / "orphan_unmapped.py", "def unmapped_fn() -> int:\n    return 42\n")
        unmapped_res = detect_drift(repo, uncommitted=True)
        assert unmapped_res.is_clean is False
        assert unmapped_res.drift_detected is True
        assert "src/orphan_unmapped.py" in unmapped_res.unmapped_code_files
        assert unmapped_res.security_impact is not None
        assert unmapped_res.security_impact["security_spec_modified"] is True
        (repo / "src" / "orphan_unmapped.py").unlink()
        head_sec_edit_sha = commit_all(repo, "update security spec")
        snap_sec_edit = detect_drift(repo, base_ref=base_restored_sha, head_ref=head_sec_edit_sha, uncommitted=False)
        assert snap_sec_edit.security_impact == edited_sec_res.security_impact
    finally:
        _close_repo_indexes(repo)

    # 8. Absent eidos/security.md (not deleted in diff) -> security_impact is None
    no_sec_repo = tmp_path / "no_security_repo"
    _seed_security_drift_repo(no_sec_repo, include_security=False)
    try:
        write_text(
            no_sec_repo / "src" / "api" / "handler.py",
            "def handle_request(payload: str) -> str:\n    return payload.lower()\n",
        )
        no_sec_res = detect_drift(no_sec_repo, uncommitted=True)
        assert no_sec_res.is_clean is True
        assert no_sec_res.security_impact is None
        assert format_security_impact_lines(no_sec_res.security_impact) == []
    finally:
        _close_repo_indexes(no_sec_repo)


def test_security_impact_spec_only_and_unanalyzed_owned_file_crossings(tmp_path: Path) -> None:
    """Verify modifying a contract spec alone or an unanalyzed owned .sql file inside CNT-API crosses TB-* boundaries."""
    repo = tmp_path / "spec_and_sql_repo"
    _seed_security_drift_repo(repo, include_security=True)
    try:
        # 1. Spec-only edit on CTR-API-REST (no code files changed) crosses TB-CTR-EDGE and TB-CNT-PATH
        ctr_path = repo / "eidos" / "architecture" / "contracts" / "api-rest.md"
        ctr_path.write_text(
            ctr_path.read_text(encoding="utf-8") + "\nDocumented new response header.\n", encoding="utf-8"
        )
        spec_only = detect_drift(repo, uncommitted=True)
        assert spec_only.is_clean is True
        assert spec_only.security_impact is not None
        assert spec_only.security_impact["security_spec_modified"] is False
        assert [b["id"] for b in spec_only.security_impact["crossed_boundaries"]] == ["TB-CTR-EDGE", "TB-CNT-PATH"]
        commit_all(repo, "update contract spec")

        # 2. Unanalyzed non-AST file (.sql) inside CNT-API's source_path crosses CNT-API & CTR-API-REST boundaries
        write_text(repo / "src" / "api" / "migrations" / "001_init.sql", "CREATE TABLE tokens (id TEXT PRIMARY KEY);\n")
        sql_res = detect_drift(repo, uncommitted=True)
        assert sql_res.is_clean is True
        assert any(u["path"] == "src/api/migrations/001_init.sql" for u in sql_res.unanalyzed_owned_files)
        assert sql_res.security_impact is not None
        assert [b["id"] for b in sql_res.security_impact["crossed_boundaries"]] == ["TB-CTR-EDGE", "TB-CNT-PATH"]
    finally:
        _close_repo_indexes(repo)


def test_format_security_impact_lines_edge_cases_and_rich_escaping() -> None:
    """Verify quiet/active branches, Rich markup escaping, controls truncation, overflow notices, and monorepo summaries."""
    # Quiet cases
    assert format_security_impact_lines(None) == []
    assert format_security_impact_lines(cast(Any, "not-a-mapping")) == []
    assert (
        format_security_impact_lines(
            {
                "security_spec": "SEC-ACME",
                "security_spec_path": "eidos/security.md",
                "security_spec_modified": False,
                "crossed_boundaries": [],
            }
        )
        == []
    )

    # Active case with Rich-unsafe brackets, long controls (> 140 chars), non-dict items ignored, and max_boundaries cap
    long_controls = "Enforce [strict] validation on payload[0] " + ("x" * 160)
    lines = format_security_impact_lines(
        {
            "security_spec": "SEC-ACME",
            "security_spec_path": "eidos/security.md",
            "security_spec_modified": True,
            "crossed_boundaries": [
                "not-a-dict",
                {
                    "id": "TB-EDGE-1",
                    "title": "Ingress [public]",
                    "matched_targets": ["CNT-API", "CTR-REST[v1]"],
                    "controls": long_controls,
                },
                {
                    "id": "TB-EDGE-2",
                    "title": "Secondary",
                    "matched_targets": [],
                    "controls": "",
                },
            ],
        },
        max_boundaries=1,
    )
    plain_lines = [Text.from_markup(line).plain for line in lines]
    joined = "\n".join(plain_lines)
    assert "SEC-ACME" in joined
    assert "Security scope specification modified" in joined
    assert "TB-EDGE-1" in joined
    assert "Ingress [public]" in joined
    assert "CTR-REST[v1]" in joined
    assert "..." in joined
    assert "1 more crossed boundary(ies)" in joined
    assert "eidos context --envelope" in joined

    # Deleted spec without security_spec_path falls back to eidos/security.md; spec_path-only header also covered
    del_lines = format_security_impact_lines(
        {
            "security_spec": None,
            "security_spec_path": "custom/security.md",
            "security_spec_modified": True,
            "crossed_boundaries": [],
        }
    )
    del_plain = "\n".join(Text.from_markup(line).plain for line in del_lines)
    assert "custom/security.md" in del_plain
    assert "deleted" in del_plain.lower()

    # Aggregated monorepo summary (no single security_spec key) with modified=True
    agg_lines = format_security_impact_lines(
        {
            "security_spec_modified": True,
            "crossed_boundaries": [],
        }
    )
    agg_plain = "\n".join(Text.from_markup(line).plain for line in agg_lines)
    assert "Security Scope Impact (Advisory)" in agg_plain
    assert "modified in diff" in agg_plain


def test_aggregate_monorepo_security_impact_and_compute_edge_cases(tmp_path: Path) -> None:
    """Verify monorepo aggregation, viewless SQLite fallback, error resilience, symlink guard, and module acyclicity."""
    # 1. Monorepo aggregation: all None -> None
    assert (
        aggregate_monorepo_security_impact(
            cast(
                Any,
                [
                    "not-a-dict",
                    {"project_root": "packages/a", "security_impact": None},
                    {"project_root": "packages/b"},
                ],
            )
        )
        is None
    )

    # 2. Monorepo aggregation: mixed projects, deterministic (project_root, id) sorting, and path prefixing
    agg = aggregate_monorepo_security_impact(
        [
            {
                "project_root": "packages/b",
                "security_impact": {
                    "security_spec": "SEC-B",
                    "security_spec_path": "eidos/security.md",
                    "security_spec_modified": False,
                    "crossed_boundaries": [
                        "bad-item",
                        {"id": "TB-Z", "title": "Z", "matched_targets": ["CNT-B"], "controls": "c"},
                    ],
                },
            },
            {
                "project_root": ".",
                "security_impact": {
                    "security_spec": "SEC-ROOT",
                    "security_spec_path": "eidos/security.md",
                    "security_spec_modified": True,
                    "crossed_boundaries": [
                        {"id": "TB-A", "title": "A", "matched_targets": ["CNT-R"], "controls": "c"},
                    ],
                },
            },
        ]
    )
    assert agg == {
        "security_spec_modified": True,
        "crossed_boundaries": [
            {
                "id": "TB-A",
                "title": "A",
                "matched_targets": ["CNT-R"],
                "controls": "c",
                "project_root": ".",
                "security_spec": "SEC-ROOT",
                "security_spec_path": "eidos/security.md",
            },
            {
                "id": "TB-Z",
                "title": "Z",
                "matched_targets": ["CNT-B"],
                "controls": "c",
                "project_root": "packages/b",
                "security_spec": "SEC-B",
                "security_spec_path": "packages/b/eidos/security.md",
            },
        ],
    }

    # 3. Viewless SQLite DB fallback + remap_path scrubbing + non-md changed_spec_files + custom prefix
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE entities (
            id TEXT PRIMARY KEY,
            type TEXT,
            title TEXT,
            status TEXT,
            domain TEXT,
            file_path TEXT,
            data_json TEXT
        );
        CREATE TABLE edges (
            source_id TEXT,
            target_id TEXT,
            rel_type TEXT,
            provenance TEXT,
            evidence TEXT
        );
        """
    )
    sec_payload = {
        "id": "SEC-MEM",
        "status": "active",
        "trust_boundaries": [
            {
                "id": "TB-MEM",
                "title": "Memory Boundary",
                "untrusted_inputs": ["input"],
                "targets": ["./architecture/containers/mem.md"],
                "controls": "Check input.",
            }
        ],
    }
    conn.execute(
        "INSERT INTO entities VALUES (?, ?, ?, ?, ?, ?, ?);",
        (
            "SEC-MEM",
            "tech/security",
            "Mem Sec",
            "active",
            "",
            "/snap/specs/security.md",
            orjson.dumps(sec_payload).decode(),
        ),
    )
    conn.execute(
        "INSERT INTO entities VALUES (?, ?, ?, ?, ?, ?, ?);",
        ("CNT-MEM", "tech/container", "Mem Cnt", "active", "", "specs/architecture/containers/mem.md", "{}"),
    )

    class _StubIdx:
        def _get_connection(self) -> sqlite3.Connection:
            return conn

    res_mem = compute_security_impact(
        idx=_StubIdx(),
        eval_eidos=tmp_path / "specs",
        eidos_rel_prefix="specs",
        touched_components=["SEC-MEM", ""],
        changed_spec_files=["specs/tokens.json", "specs/architecture/containers/mem.md", ""],
        all_changed_files=["/snap/specs/security.md"],
        unanalyzed_owned_files=cast(Any, [{"owner_id": "SEC-MEM"}, "not-a-dict"]),
        remap_path=lambda p: p.replace("/snap/", ""),
    )
    # Also verify non-.md-only changed_spec_files and remap_path collapsing file_path to "" fall back cleanly
    res_non_md = compute_security_impact(
        idx=_StubIdx(),
        eval_eidos=tmp_path / "specs",
        eidos_rel_prefix="specs",
        changed_spec_files=["specs/tokens.json"],
        remap_path=lambda _p: "",
    )
    conn.close()
    assert res_non_md == {
        "security_spec": "SEC-MEM",
        "security_spec_path": "specs/security.md",
        "security_spec_modified": False,
        "crossed_boundaries": [],
    }
    assert res_mem == {
        "security_spec": "SEC-MEM",
        "security_spec_path": "specs/security.md",
        "security_spec_modified": True,
        "crossed_boundaries": [
            {
                "id": "TB-MEM",
                "title": "Memory Boundary",
                "matched_targets": ["CNT-MEM"],
                "controls": "Check input.",
            }
        ],
    }

    # 4. Graceful error handling on failing SQLite connection + broken symlink guard (not falsely treated as deleted)
    class _BrokenIdx:
        def _get_connection(self) -> sqlite3.Connection:
            raise sqlite3.OperationalError("simulated db failure")

    sym_eidos = tmp_path / "sym_eidos"
    sym_eidos.mkdir()
    (sym_eidos / "security.md").symlink_to(tmp_path / "nonexistent_target.md")
    assert (
        compute_security_impact(
            idx=_BrokenIdx(),
            eval_eidos=sym_eidos,
            eidos_rel_prefix="eidos",
            all_changed_files=["eidos/security.md"],
        )
        is None
    )

    # 5. Deleted eidos/ dir entirely (idx=None) with eidos/security.md in diff still reports deletion cleanly
    missing_eidos = tmp_path / "deleted_eidos"
    assert compute_security_impact(
        idx=None,
        eval_eidos=missing_eidos,
        eidos_rel_prefix="eidos",
        all_changed_files=["eidos/security.md"],
    ) == {
        "security_spec": None,
        "security_spec_path": "eidos/security.md",
        "security_spec_modified": True,
        "crossed_boundaries": [],
    }

    # 6. Strictly acyclic leaf check & facade re-export identity
    repo_root = Path(__file__).resolve().parent.parent
    sec_impact_path = repo_root / "src" / "eidos" / "vcs" / "security_impact.py"
    src_text = sec_impact_path.read_text(encoding="utf-8")
    assert len(src_text.splitlines()) < 1200
    tree = ast.parse(src_text)
    forbidden_imports = {"eidos.vcs.drift", "eidos.vcs.drift_stages", "eidos.vcs.snapshot", "eidos.vcs.structural"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name not in forbidden_imports
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module not in forbidden_imports
    assert sec_impact_mod.format_security_impact_lines is report_mod.format_security_impact_lines
    assert drift_mod.compute_security_impact is sec_impact_mod.compute_security_impact


def test_canonical_security_spec_path_empty_and_dot_prefix_deletion(tmp_path: Path) -> None:
    """Verify _canonical_security_spec_path and compute_security_impact handle eidos_dir == repo_root ('' / '.' / './') cleanly."""
    assert sec_impact_mod._canonical_security_spec_path("") == "security.md"
    assert sec_impact_mod._canonical_security_spec_path(".") == "security.md"
    assert sec_impact_mod._canonical_security_spec_path("./") == "security.md"
    assert sec_impact_mod._canonical_security_spec_path(None) == "eidos/security.md"
    assert sec_impact_mod._canonical_security_spec_path("eidos") == "eidos/security.md"
    assert sec_impact_mod._canonical_security_spec_path("specs/") == "specs/security.md"

    root_specs = tmp_path / "root_specs"
    root_specs.mkdir()
    for root_prefix in ("", ".", "./"):
        res = compute_security_impact(
            idx=None,
            eval_eidos=root_specs,
            eidos_rel_prefix=root_prefix,
            all_changed_files=["security.md"],
        )
        assert res == {
            "security_spec": None,
            "security_spec_path": "security.md",
            "security_spec_modified": True,
            "crossed_boundaries": [],
        }, f"Failed for eidos_rel_prefix={root_prefix!r}: {res}"
