"""Tests for cross-signal architectural hotspots and bidirectional shadow boundary violations (DLT-2026-195)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.index.graph.hotspots import (
    compute_architectural_hotspots,
    detect_shadow_boundary_violations,
)
from eidos.core.spec.validator import SpecValidator
from eidos.vcs.drift import detect_drift

runner = CliRunner()


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Eidos Test")
    _git(repo, "config", "user.email", "test@eidos.local")


def _commit_all(repo: Path, msg: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", msg, "--quiet")


def _build_hotspot_fixture_repo(tmp_path: Path, *, with_git: bool = True) -> Path:
    """Build a multi-container repository exercising hotspots and bidirectional shadow boundaries."""
    eidos_dir = tmp_path / "eidos"
    for sub in (
        "architecture/containers",
        "architecture/components",
        "domains/core/capabilities",
        "personas",
    ):
        (eidos_dir / sub).mkdir(parents=True, exist_ok=True)
    for src_sub in ("src/billing", "src/identity", "src/ui", "src/core", "src/ratchet", "docs", "tests"):
        (tmp_path / src_sub).mkdir(parents=True, exist_ok=True)

    inv_direct = "INV" + "-HOTSPOT-DIRECT"
    inv_cap_impl = "INV" + "-HOTSPOT-CAP-IMPL"
    inv_cap_test = "INV" + "-HOTSPOT-CAP-TEST"

    (eidos_dir / "personas" / "eng.adoc").write_text(
        "---\ntype: product/persona\nid: PER-ENG\ntitle: Engineer\nstatus: active\nrole_type: human\n---\n= Engineer\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "domain.adoc").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\nclassification: core\n---\n= Core Domain\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "system.adoc").write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-TEST\n"
        "title: Test Architecture\n"
        "status: active\n"
        "c4_context:\n"
        "  actors: [PER-ENG]\n"
        "  external_systems: []\n"
        "import_boundaries:\n"
        "  tier_rules:\n"
        "    presentation:\n"
        "      allow: [presentation, core]\n"
        "    core:\n"
        "      deny: [presentation]\n"
        "    billing:\n"
        "      deny: [identity]\n"
        "    identity:\n"
        "      deny: [billing]\n"
        "    docs:\n"
        "      deny: [billing]\n"
        "  ratchet_baseline:\n"
        "    - source: CNT-RATCHET\n"
        "      target: CNT-BILLING\n"
        "      max_imports: 2\n"
        "      reason: Legacy migration debt\n"
        "---\n"
        "= Test Architecture\n",
        encoding="utf-8",
    )

    # Containers:
    # 1. CNT-BILLING (tier: billing) <-> CNT-IDENTITY (tier: identity): MUTUALLY forbidden via tier_rules -> SHADOW candidate
    # 2. CNT-UI (tier: presentation) -> CNT-CORE (tier: core): ONE-WAY only (presentation->core allowed!) -> NEVER shadow
    # 3. CNT-RATCHET (import_boundary.deny: [CNT-BILLING]) & CNT-BILLING (deny: [CNT-RATCHET]): covered by ratchet_baseline -> EXCLUDED
    # 4. CNT-DOCS (tier: docs, .md files): non-code _CODE_EXTS -> EXCLUDED
    (eidos_dir / "architecture" / "containers" / "billing.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILLING\n"
        "title: Billing Service\n"
        "status: active\n"
        "tier: billing\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/billing\n"
        "import_boundary:\n"
        "  deny: [CNT-RATCHET, CNT-DOCS]\n"
        "---\n"
        "= Billing Service\n\n== Public Surface\n* `compute_invoice`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "identity.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-IDENTITY\n"
        "title: Identity Service\n"
        "status: active\n"
        "tier: identity\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/identity\n"
        "---\n"
        "= Identity Service\n\n== Public Surface\n* `issue_token`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "ui.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-UI\n"
        "title: UI Shell\n"
        "status: active\n"
        "tier: presentation\n"
        "container_type: web_app\n"
        "runtime: Python\n"
        "source_path: src/ui\n"
        "---\n"
        "= UI Shell\n\n== Public Surface\n* `render_view`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "core.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core Engine\n"
        "status: active\n"
        "tier: core\n"
        "container_type: library\n"
        "runtime: Python\n"
        "source_path: src/core\n"
        "---\n"
        "= Core Engine\n\n== Public Surface\n* `core_helper`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "ratchet.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-RATCHET\n"
        "title: Legacy Adapter\n"
        "status: active\n"
        "tier: core\n"
        "container_type: library\n"
        "runtime: Python\n"
        "source_path: src/ratchet\n"
        "import_boundary:\n"
        "  deny: [CNT-BILLING]\n"
        "---\n"
        "= Legacy Adapter\n\n== Public Surface\n* `legacy_sync`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "docs.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-DOCS\n"
        "title: Documentation Site\n"
        "status: active\n"
        "tier: docs\n"
        "container_type: library\n"
        "runtime: Markdown\n"
        "source_path: docs\n"
        "---\n"
        "= Documentation Site\n\n== Public Surface\n* `docs/billing.md`\n",
        encoding="utf-8",
    )

    # Components
    (eidos_dir / "architecture" / "components" / "invoice.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-INVOICE\n"
        "title: Invoice Engine\n"
        "container: CNT-BILLING\n"
        "status: active\n"
        "source_path: src/billing/invoice.py\n"
        "---\n"
        "= Invoice Engine\n\n== Public Surface\n* `compute_invoice`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "token.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-TOKEN\n"
        "title: Token Signer\n"
        "container: CNT-IDENTITY\n"
        "status: active\n"
        "source_path: src/identity/token.py\n"
        "invariants:\n"
        f"  - id: {inv_direct}\n"
        '    rule: "Token signer must always emit non-empty tokens."\n'
        '    test_binding: "tests/test_sample.py::test_token_direct"\n'
        "---\n"
        "= Token Signer\n\n== Public Surface\n* `issue_token`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "ui-view.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-UI-VIEW\n"
        "title: UI View\n"
        "container: CNT-UI\n"
        "status: active\n"
        "source_path: src/ui/view.py\n"
        "---\n"
        "= UI View\n\n== Public Surface\n* `render_view`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "core-helper.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-CORE-HELPER\n"
        "title: Core Helper\n"
        "container: CNT-CORE\n"
        "status: active\n"
        "source_path: src/core/helper.py\n"
        "---\n"
        "= Core Helper\n\n== Public Surface\n* `core_helper`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "ratchet-sync.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-RATCHET-SYNC\n"
        "title: Ratchet Sync\n"
        "container: CNT-RATCHET\n"
        "status: active\n"
        "source_path: src/ratchet/legacy.py\n"
        "---\n"
        "= Ratchet Sync\n\n== Public Surface\n* `legacy_sync`\n",
        encoding="utf-8",
    )

    # Capability binding CMP-CORE-HELPER via implements AND exercising CMP-UI-VIEW via test_binding import
    (eidos_dir / "domains" / "core" / "capabilities" / "cap-core.adoc").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CORE\n"
        "title: Core Capability\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        'version: "1.0.0"\n'
        "business:\n"
        "  personas:\n"
        "    - eidos/personas/eng.adoc\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-CORE\n"
        "  components:\n"
        "    - CMP-CORE-HELPER\n"
        "  invariants:\n"
        f"    - id: {inv_cap_impl}\n"
        '      rule: "Core helper must return deterministic values."\n'
        '      test_binding: "tests/test_sample.py::test_core_cap"\n'
        f"    - id: {inv_cap_test}\n"
        '      rule: "UI view test binding imports src/ui/view.py."\n'
        '      test_binding: "tests/test_ui_view.py::test_ui_render"\n'
        "---\n"
        "= Core Capability\n",
        encoding="utf-8",
    )

    # Source files (note: NO static import between billing and identity!)
    (tmp_path / "src/billing/invoice.py").write_text(
        "def compute_invoice(amount: int) -> int:\n    return amount * 1\n",
        encoding="utf-8",
    )
    (tmp_path / "src/identity/token.py").write_text(
        "def issue_token(user: str) -> str:\n    return f'tok-{user}-0'\n",
        encoding="utf-8",
    )
    (tmp_path / "src/core/helper.py").write_text(
        "def core_helper(val: int) -> int:\n    return val + 1\n",
        encoding="utf-8",
    )
    # UI legally imports core (vertical co-evolution) and calls core_helper on two distinct lines
    (tmp_path / "src/ui/view.py").write_text(
        "from src.core.helper import core_helper\n\n"
        "def render_view(x: int) -> int:\n"
        "    a = core_helper(x)\n"
        "    b = core_helper(x + 1)\n"
        "    return a + b\n",
        encoding="utf-8",
    )
    # Ratchet adapter calls compute_invoice (no import of billing here so we test ratchet_baseline exclusion on co-change)
    (tmp_path / "src/ratchet/legacy.py").write_text(
        "def legacy_sync(n: int) -> int:\n    return n + 0\n",
        encoding="utf-8",
    )
    (tmp_path / "docs/billing.md").write_text("# Billing Docs v0\n", encoding="utf-8")

    (tmp_path / "tests/test_sample.py").write_text(
        f"def test_token_direct():\n    # {inv_direct}\n    assert True\n\n"
        f"def test_core_cap():\n    # {inv_cap_impl}\n    assert True\n",
        encoding="utf-8",
    )
    (tmp_path / "tests/test_ui_view.py").write_text(
        "from src.ui.view import render_view\n\n"
        f"def test_ui_render():\n    # {inv_cap_test}\n    assert render_view(1) >= 1\n",
        encoding="utf-8",
    )

    if with_git:
        _init_git_repo(tmp_path)
        _commit_all(tmp_path, "initial commit")

        # 5 co-change commits pairing:
        # - billing/invoice.py + identity/token.py (MUTUALLY FORBIDDEN -> must flag shadow boundary!)
        # - billing/invoice.py + docs/billing.md (non-code .md -> must NOT flag!)
        # - billing/invoice.py + ratchet/legacy.py (ratchet_baseline -> must NOT flag!)
        for i in range(1, 6):
            (tmp_path / "src/billing/invoice.py").write_text(
                f"def compute_invoice(amount: int) -> int:\n    return amount * {i + 1}\n",
                encoding="utf-8",
            )
            (tmp_path / "src/identity/token.py").write_text(
                f"def issue_token(user: str) -> str:\n    return f'tok-{{user}}-{i}'\n",
                encoding="utf-8",
            )
            (tmp_path / "src/ratchet/legacy.py").write_text(
                f"def legacy_sync(n: int) -> int:\n    return n + {i}\n",
                encoding="utf-8",
            )
            (tmp_path / "docs/billing.md").write_text(f"# Billing Docs v{i}\n", encoding="utf-8")
            _commit_all(tmp_path, f"cochange billing and identity #{i}")

        # 5 co-change commits pairing UI + Core (ONE-WAY legal presentation->core -> must NOT flag!)
        for i in range(1, 6):
            (tmp_path / "src/ui/view.py").write_text(
                "from src.core.helper import core_helper\n\n"
                "def render_view(x: int) -> int:\n"
                "    a = core_helper(x)\n"
                f"    b = core_helper(x + {i})\n"
                "    return a + b\n",
                encoding="utf-8",
            )
            (tmp_path / "src/core/helper.py").write_text(
                f"def core_helper(val: int) -> int:\n    return val + {i + 1}\n",
                encoding="utf-8",
            )
            _commit_all(tmp_path, f"vertical ui and core #{i}")

        # Extra independent commits so lift > 1.5 for co-changed pairs (total_w > 15)
        for i in range(1, 10):
            (tmp_path / "README.txt").write_text(f"note {i}\n", encoding="utf-8")
            _commit_all(tmp_path, f"unrelated note #{i}")

    return eidos_dir


def test_architectural_hotspots_shadow_boundaries_and_advisory_isolation(tmp_path: Path) -> None:
    """INV-INDEX-HOTSPOTS-AND-SHADOW-BOUNDARIES: deterministic hotspot scoring, bidirectional shadow boundaries, and advisory isolation."""
    # 1. Full Git fixture verifying hotspots + bidirectional shadow boundary precision
    git_repo = tmp_path / "git_repo"
    git_repo.mkdir()
    eidos_dir = _build_hotspot_fixture_repo(git_repo, with_git=True)
    idx = get_architectural_index(eidos_dir=eidos_dir, repo_root=git_repo, force_new=True)
    idx.sync(force=True)
    conn = idx._get_connection()

    hotspots = compute_architectural_hotspots(conn, git_repo, eidos_dir)
    assert hotspots, "Expected deterministic hotspots for active components"
    by_id = {h["entity_id"]: h for h in hotspots}

    # Direct CMP-* invariant counted on CMP-TOKEN
    assert by_id["CMP-TOKEN"]["invariant_count"] >= 1
    # Capability-bound invariant via CAP-CORE --implements--> CMP-CORE-HELPER counted
    assert by_id["CMP-CORE-HELPER"]["invariant_count"] >= 1
    # Test-exercised capability invariant via tests/test_ui_view.py importing src/ui/view.py counted
    assert by_id["CMP-UI-VIEW"]["invariant_count"] >= 1
    # CMP-INVOICE has 0 invariants + high churn -> higher risk than well-covered lower-fan-in siblings
    assert by_id["CMP-INVOICE"]["invariant_count"] == 0
    assert by_id["CMP-INVOICE"]["commit_count"] >= 5
    # CMP-CORE-HELPER has real static incoming fan-in and import-scoped symbol references from src/ui/view.py
    assert by_id["CMP-CORE-HELPER"]["incoming_fan_in"] >= 1
    assert by_id["CMP-CORE-HELPER"]["incoming_ref_count"] >= 2
    # CMP-RATCHET-SYNC inherits CNT-RATCHET -> CNT-BILLING ratchet_baseline debt
    assert by_id["CMP-RATCHET-SYNC"]["ratchet_debt_count"] >= 2
    # Deterministic sorted descending order
    scores = [h["risk_score"] for h in hotspots]
    assert scores == sorted(scores, reverse=True)
    assert all(0.0 <= s <= 100.0 for s in scores)

    # Shadow boundary violations: ONLY CNT-BILLING <-> CNT-IDENTITY must be flagged
    shadows = detect_shadow_boundary_violations(conn, repo_root=git_repo)
    assert len(shadows) == 1
    sv = shadows[0]
    assert (sv["container_a"], sv["container_b"]) == ("CNT-BILLING", "CNT-IDENTITY")
    assert sv["container_a_title"] == "Billing Service"
    assert sv["container_b_title"] == "Identity Service"
    assert sv["support"] >= 5
    assert sv["confidence"] >= 0.50
    assert sv["lift"] >= 1.5
    assert "tier_rules.billing.deny(identity)" in sv["rule_a_to_b"]
    assert "tier_rules.identity.deny(billing)" in sv["rule_b_to_a"]
    assert sv["sample_file_pairs"]

    # Legal vertical co-evolution (CNT-UI <-> CNT-CORE), docs (.md), and ratchet_baseline pairs emitted ZERO shadow findings
    flagged_pairs = {(s["container_a"], s["container_b"]) for s in shadows}
    assert ("CNT-CORE", "CNT-UI") not in flagged_pairs
    assert ("CNT-BILLING", "CNT-DOCS") not in flagged_pairs
    assert ("CNT-BILLING", "CNT-RATCHET") not in flagged_pairs

    # Advisory isolation: eidos index health (--json and Rich) exits 0 and includes hotspots + shadow_boundary_violations
    res_json = runner.invoke(app, ["index", "health", "--path", str(eidos_dir), "--json"])
    assert res_json.exit_code == 0, res_json.output
    payload = json.loads(res_json.output)
    assert len(payload["hotspots"]) == len(hotspots)
    assert len(payload["shadow_boundary_violations"]) == 1

    res_rich = runner.invoke(app, ["index", "health", "--path", str(eidos_dir)])
    assert res_rich.exit_code == 0, res_rich.output
    assert "Top Architectural Hotspots" in res_rich.output
    assert "Shadow Boundary Violations" in res_rich.output
    assert "CNT-BILLING" in res_rich.output

    # Strict non-blocking isolation: neither eidos validate nor eidos drift fails on hotspots/shadow boundaries
    val_report = SpecValidator().validate_directory(eidos_dir)
    assert val_report.is_clean is True, f"Expected clean validation, got {val_report.schema_errors}"
    drift_res = detect_drift(repo_root=git_repo, eidos_dir=eidos_dir, uncommitted=True)
    assert drift_res.is_clean is True
    assert drift_res.drift_detected is False

    # 2. Static coupling exclusion: adding an ast_import between CNT-BILLING and CNT-IDENTITY removes it from shadow violations
    conn.execute(
        """
        INSERT INTO code_couplings (source_entity_id, target_entity_id, source_cnt_id, target_cnt_id, provenance, src_file, line_start, target_ref)
        VALUES ('CMP-INVOICE', 'CMP-TOKEN', 'CNT-BILLING', 'CNT-IDENTITY', 'ast_import', 'src/billing/invoice.py', 1, 'src.identity.token');
        """
    )
    assert detect_shadow_boundary_violations(conn, repo_root=git_repo) == []

    # 3. Non-Git graceful fallback: empty shadow_boundary_violations and deterministic zero-churn hotspots
    nongit_repo = tmp_path / "nongit_repo"
    nongit_repo.mkdir()
    nongit_eidos = _build_hotspot_fixture_repo(nongit_repo, with_git=False)
    ng_idx = get_architectural_index(eidos_dir=nongit_eidos, repo_root=nongit_repo, force_new=True)
    ng_idx.sync(force=True)
    ng_conn = ng_idx._get_connection()
    ng_hotspots = compute_architectural_hotspots(ng_conn, nongit_repo, nongit_eidos)
    assert ng_hotspots
    assert all(h["commit_count"] == 0 for h in ng_hotspots)
    assert detect_shadow_boundary_violations(ng_conn, repo_root=nongit_repo) == []


def test_hotspots_and_shadow_boundaries_edge_cases(tmp_path: Path) -> None:
    """Verify allow-list isolation, direct CMP ratchet debt, max_imports=0, deprecated entities, ast_http exclusion, and deleted-file filtering."""
    import sqlite3

    from eidos.core.index.graph.hotspots import (
        _normalize_bound_test_file,
        _parse_json_dict,
        _risk_level_for_score,
    )
    from eidos.core.index.graph.storage import open_cache_connection

    assert _parse_json_dict(None) == {}
    assert _parse_json_dict("{bad-json") == {}
    assert _parse_json_dict("[1, 2]") == {}
    assert _risk_level_for_score(70.0) == "high"
    assert _risk_level_for_score(40.0) == "medium"
    assert _risk_level_for_score(10.0) == "low"
    assert _normalize_bound_test_file("N/A") == ""
    assert _normalize_bound_test_file("./tests/test_x.py::test_a") == "tests/test_x.py"

    # Exercise synthetic SQLite DB edge cases cleanly without Git subprocess overhead
    db_path = tmp_path / "edge.db"
    conn = open_cache_connection(db_path)
    try:
        # Empty DB returns [] cleanly
        assert compute_architectural_hotspots(conn, tmp_path, tmp_path / "eidos") == []
        assert detect_shadow_boundary_violations(conn) == []

        # Populate git_cochange_state with non-ok and bad float values
        conn.execute("INSERT INTO git_cochange_state (key, value) VALUES ('status', 'non_git');")
        assert detect_shadow_boundary_violations(conn) == []
        conn.execute("UPDATE git_cochange_state SET value = 'ok' WHERE key = 'status';")
        conn.execute("INSERT INTO git_cochange_state (key, value) VALUES ('total_weighted_commits', 'bad');")
        assert detect_shadow_boundary_violations(conn) == []
        conn.execute("UPDATE git_cochange_state SET value = '0.0' WHERE key = 'total_weighted_commits';")
        assert detect_shadow_boundary_violations(conn) == []
        conn.execute("UPDATE git_cochange_state SET value = '40.0' WHERE key = 'total_weighted_commits';")

        # Insert ARCH-* with allow-list tier_rules, direct CMP ratchet_baseline, active CNT ratchet, and max_imports=0
        arch_json = json.dumps(
            {
                "id": "ARCH-EDGE",
                "import_boundaries": {
                    "tier_rules": {
                        "alpha": {"allow": ["alpha"]},
                        "beta": {"allow": ["beta"]},
                    },
                    "ratchet_baseline": [
                        {"source": "CMP-A", "target": "CMP-B", "max_imports": 3},
                        {"source": "CNT-C", "target": "CNT-D", "max_imports": 2},
                        {"source": "CNT-ALLOW-1", "target": "CNT-ALLOW-2", "max_imports": 0},
                    ],
                },
            }
        )
        conn.executemany(
            "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?, ?);",
            [
                ("ARCH-EDGE", "tech/architecture", "Edge Arch", "active", "", "eidos/arch.adoc", arch_json),
                # Pair 1: mutually isolated via tier_rules.*.allow (alpha vs beta), with container-direct file ownership
                (
                    "CNT-ALPHA",
                    "tech/container",
                    "Alpha Tier",
                    "active",
                    "",
                    "eidos/c_a.adoc",
                    json.dumps({"id": "CNT-ALPHA", "tier": "alpha", "source_path": "src/alpha"}),
                ),
                (
                    "CNT-BETA",
                    "tech/container",
                    "Beta Tier",
                    "active",
                    "",
                    "eidos/c_b.adoc",
                    json.dumps({"id": "CNT-BETA", "tier": "beta", "source_path": "src/beta"}),
                ),
                # Pair 2: mutually isolated via CNT-*.import_boundary.allow (not including each other) + max_imports=0 (must NOT exclude!)
                (
                    "CNT-ALLOW-1",
                    "tech/container",
                    "Allow One",
                    "active",
                    "",
                    "eidos/c_a1.adoc",
                    json.dumps(
                        {
                            "id": "CNT-ALLOW-1",
                            "tier": "shared",
                            "source_path": "src/a1",
                            "import_boundary": {"allow": ["CNT-C"]},
                        }
                    ),
                ),
                (
                    "CNT-ALLOW-2",
                    "tech/container",
                    "Allow Two",
                    "active",
                    "",
                    "eidos/c_a2.adoc",
                    json.dumps(
                        {
                            "id": "CNT-ALLOW-2",
                            "tier": "shared",
                            "source_path": "src/a2",
                            "import_boundary": {"allow": ["CNT-D"]},
                        }
                    ),
                ),
                # Pair 3: active CNT ratchet with live coupling
                (
                    "CNT-C",
                    "tech/container",
                    "Container C",
                    "active",
                    "",
                    "eidos/c_c.adoc",
                    json.dumps({"id": "CNT-C", "tier": "shared", "source_path": "src/c"}),
                ),
                (
                    "CNT-D",
                    "tech/container",
                    "Container D",
                    "active",
                    "",
                    "eidos/c_d.adoc",
                    json.dumps({"id": "CNT-D", "tier": "shared", "source_path": "src/d"}),
                ),
                # Deprecated container & component & capability (must all be ignored!)
                (
                    "CNT-OLD",
                    "tech/container",
                    "Old Container",
                    "deprecated",
                    "",
                    "eidos/c_old.adoc",
                    json.dumps({"id": "CNT-OLD", "tier": "alpha"}),
                ),
                (
                    "CMP-OLD",
                    "tech/component",
                    "Old Comp",
                    "retired",
                    "",
                    "eidos/m_old.adoc",
                    json.dumps({"id": "CMP-OLD", "container": "CNT-OLD"}),
                ),
                (
                    "CAP-OLD",
                    "product/capability",
                    "Deprecated Cap",
                    "deprecated",
                    "",
                    "eidos/cap_old.adoc",
                    json.dumps({"id": "CAP-OLD"}),
                ),
                # Active components
                (
                    "CMP-A",
                    "tech/component",
                    "Comp A",
                    "active",
                    "",
                    "eidos/m_a.adoc",
                    json.dumps({"id": "CMP-A", "container": "CNT-C", "source_path": "src/c/a.py"}),
                ),
                (
                    "CMP-B",
                    "tech/component",
                    "Comp B",
                    "active",
                    "",
                    "eidos/m_b.adoc",
                    json.dumps({"id": "CMP-B", "container": "CNT-D", "source_path": "src/d/b.py"}),
                ),
                (
                    "CMP-NO-CNT",
                    "tech/component",
                    "Orphan Comp",
                    "active",
                    "",
                    "eidos/m_o.adoc",
                    json.dumps({"id": "CMP-NO-CNT", "container": "CNT-OLD", "source_path": "src/o/x.py"}),
                ),
                # Invariant belonging to deprecated CAP-OLD (must NOT credit CMP-A)
                (
                    "INV" + "-DEPRECATED-CAP",
                    "invariant",
                    "Deprecated inv",
                    "active",
                    "",
                    "eidos/cap_old.adoc",
                    json.dumps(
                        {
                            "id": "INV" + "-DEPRECATED-CAP",
                            "source_id": "CAP-OLD",
                            "capability_id": "CAP-OLD",
                            "test_binding": "tests/test_a.py::test_a",
                        }
                    ),
                ),
            ],
        )
        conn.executemany(
            "INSERT INTO edges (source_id, target_id, rel_type, provenance, evidence) VALUES (?, ?, ?, ?, ?);",
            [
                ("CMP-A", "CNT-C", "part_of", "declared_spec", ""),
                ("CMP-B", "CNT-D", "part_of", "declared_spec", ""),
                ("CAP-OLD", "CMP-A", "implements", "declared_spec", ""),
            ],
        )
        conn.executemany(
            "INSERT INTO symbol_mappings (symbol, entity_id, kind) VALUES (?, ?, ?);",
            [
                ("src/alpha", "CNT-ALPHA", "package_path"),
                ("src/beta", "CNT-BETA", "package_path"),
                ("src/a1", "CNT-ALLOW-1", "package_path"),
                ("src/a2", "CNT-ALLOW-2", "package_path"),
                ("src/c/a.py", "CMP-A", "source_path"),
                ("src/d/b.py", "CMP-B", "source_path"),
                ("src/o/x.py", "CMP-NO-CNT", "source_path"),
            ],
        )
        conn.executemany(
            "INSERT INTO indexed_files (rel_path, doc_type, doc_id, mtime, sha256) VALUES (?, ?, ?, ?, ?);",
            [
                ("src/alpha/a.py", "code/source", "CNT-ALPHA", 1, "h1"),
                ("src/beta/b.py", "code/source", "CNT-BETA", 1, "h2"),
                ("src/a1/f1.py", "code/source", "CNT-ALLOW-1", 1, "h3"),
                ("src/a2/f2.py", "code/source", "CNT-ALLOW-2", 1, "h4"),
                ("src/c/a.py", "code/source", "CMP-A", 1, "h5"),
                ("src/d/b.py", "code/source", "CMP-B", 1, "h6"),
                ("src/o/x.py", "code/source", "CMP-NO-CNT", 1, "h7"),
            ],
        )
        conn.executemany(
            "INSERT INTO git_file_commits (file_path, commit_count, weighted_commits, last_commit_ts) VALUES (?, ?, ?, ?);",
            [
                ("src/alpha/a.py", 6, 6.0, 1000),
                ("src/beta/b.py", 6, 6.0, 1000),
                ("src/a1/f1.py", 5, 5.0, 1000),
                ("src/a2/f2.py", 5, 5.0, 1000),
                ("src/c/a.py", 8, 8.0, 1000),
                ("src/d/b.py", 4, 4.0, 1000),
                ("src/alpha/deleted_ghost.py", 9, 9.0, 1000),  # Not in indexed_files -> must be filtered!
            ],
        )
        conn.executemany(
            "INSERT INTO git_cochange_pairs (file_a, file_b, cochange_count, weighted_score, last_commit_ts) VALUES (?, ?, ?, ?, ?);",
            [
                ("src/alpha/a.py", "src/beta/b.py", 5, 4.5, 1000),
                ("src/a1/f1.py", "src/a2/f2.py", 4, 3.6, 1000),
                ("src/alpha/deleted_ghost.py", "src/beta/b.py", 9, 8.5, 1000),
            ],
        )
        # Coupling: CNT-C -> CNT-D (participating component CMP-A & CMP-B) + ast_http caller that must NOT match symbol_references
        conn.executemany(
            "INSERT INTO code_couplings (source_entity_id, target_entity_id, source_cnt_id, target_cnt_id, provenance, src_file, line_start, target_ref) VALUES (?, ?, ?, ?, ?, ?, ?, ?);",
            [
                ("CMP-A", "CMP-B", "CNT-C", "CNT-D", "ast_import", "src/c/a.py", 1, "src/d/b.py"),
                ("CMP-NO-CNT", "CMP-B", "", "CNT-D", "ast_http", "src/o/x.py", 2, "/api/b"),
            ],
        )
        conn.executemany(
            "INSERT INTO code_symbols (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_primary, is_test) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
            [
                ("src/d/b.py", "target_fn", "function", "", 1, 2, "def target_fn()", "CMP-B", 1, 0),
                ("src/d/other.py", "other_fn", "function", "", 1, 2, "def other_fn()", "CMP-B", 1, 0),
            ],
        )
        conn.executemany(
            "INSERT INTO symbol_references (source_file, entity_id, caller_symbol, referenced_symbol, ref_kind, line_num, is_test) VALUES (?, ?, ?, ?, ?, ?, ?);",
            [
                ("src/c/a.py", "CMP-A", "", "target_fn", "call", 5, 0),  # Imported file -> counts!
                ("src/c/a.py", "CMP-A", "", "other_fn", "call", 6, 0),  # Un-imported sibling file -> must NOT count!
                ("src/o/x.py", "CMP-NO-CNT", "", "target_fn", "call", 7, 0),  # ast_http caller -> must NOT count!
            ],
        )
        conn.commit()

        # Hotspots: limit=0 returns all 3 active components (CMP-OLD excluded), limit=2 truncates
        all_hs = compute_architectural_hotspots(conn, tmp_path, tmp_path / "eidos", limit=0)
        assert len(all_hs) == 3
        assert len(compute_architectural_hotspots(conn, tmp_path, tmp_path / "eidos", limit=2)) == 2
        by_id = {h["entity_id"]: h for h in all_hs}
        assert "CMP-OLD" not in by_id
        # Deprecated CAP-OLD invariant did NOT credit CMP-A
        assert by_id["CMP-A"]["invariant_count"] == 0
        # Direct CMP-A/CMP-B ratchet_baseline (3) + participating CNT-C->CNT-D (2) -> CMP-A has >= 3 debt
        assert by_id["CMP-A"]["ratchet_debt_count"] >= 3
        assert by_id["CMP-B"]["ratchet_debt_count"] >= 3
        # File-level ast_import scoping: ONLY target_fn from src/c/a.py counts (NOT other_fn or ast_http caller)
        assert by_id["CMP-B"]["incoming_ref_count"] == 1
        assert by_id["CMP-B"]["incoming_fan_in"] == 2
        # Dangling deprecated parent container cleared on CMP-NO-CNT
        assert by_id["CMP-NO-CNT"]["container_id"] == ""

        # Shadow boundaries: BOTH allow-list pairs (tier_rules.allow AND CNT-*.import_boundary.allow with max_imports=0) flagged!
        # Ghost deleted file excluded cleanly even when repo_root=None!
        shadows = detect_shadow_boundary_violations(conn)
        pairs = {(s["container_a"], s["container_b"]): s for s in shadows}
        assert ("CNT-ALPHA", "CNT-BETA") in pairs
        assert "tier_rules.alpha.allow(beta)" in pairs[("CNT-ALPHA", "CNT-BETA")]["rule_a_to_b"]
        assert pairs[("CNT-ALPHA", "CNT-BETA")]["support"] == 5  # Ghost file with 9 commits was excluded!
        assert ("CNT-ALLOW-1", "CNT-ALLOW-2") in pairs
        assert "import_boundary.allow" in pairs[("CNT-ALLOW-1", "CNT-ALLOW-2")]["rule_a_to_b"]

        # ast_http coupling excludes CNT-ALLOW-1 <-> CNT-ALLOW-2 from shadow violations
        conn.execute(
            "INSERT INTO code_couplings (source_entity_id, target_entity_id, source_cnt_id, target_cnt_id, provenance, src_file, line_start, target_ref) "
            "VALUES ('CNT-ALLOW-1', 'CNT-ALLOW-2', 'CNT-ALLOW-1', 'CNT-ALLOW-2', 'ast_http', 'src/a1/f1.py', 1, '/api/a2');"
        )
        shadows_after_http = detect_shadow_boundary_violations(conn)
        assert {(s["container_a"], s["container_b"]) for s in shadows_after_http} == {("CNT-ALPHA", "CNT-BETA")}

        # Missing cochange tables degrade gracefully
        bare_conn = sqlite3.connect(":memory:")
        bare_conn.row_factory = sqlite3.Row
        assert detect_shadow_boundary_violations(bare_conn) == []
        bare_conn.close()
    finally:
        conn.close()
