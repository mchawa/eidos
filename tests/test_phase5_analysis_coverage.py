"""Phase 5 unified analysis_coverage telemetry & INV-ANALYSIS-COVERAGE-HONESTY tests."""

from __future__ import annotations

import os
import sqlite3
import subprocess
from pathlib import Path

import orjson
import pytest
from typer.testing import CliRunner

from eidos.cli.drift_commands import _merge_monorepo_analysis_coverage
from eidos.cli.main import app
from eidos.core.index.graph.graph_index import _INDEX_INSTANCES, get_architectural_index
from eidos.core.index.languages.base import ImportKind
from eidos.core.index.sync.analysis_coverage import (
    _check_ns,
    _check_php,
    _check_python,
    _check_rust,
    _contained,
    _exists_dir_ext,
    _extract_owned_patterns,
    _gitignored_paths,
    collect_analysis_coverage,
    empty_analysis_coverage,
)
from eidos.core.index.sync.polyglot_imports import (
    PolyglotImportContext,
    collect_unresolved_js_ts_imports,
)
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.workspace.config import CONFIG_ENV_VARS, CONFIG_FILENAME
from eidos.vcs.drift import detect_drift

runner = CliRunner()


def _close_indexes_under(root: Path) -> None:
    """Close and evict cached ArchitecturalIndex singletons under ``root`` for Windows file-handle hygiene."""
    root_res = root.resolve()
    for key in list(_INDEX_INSTANCES.keys()):
        if key == root_res or key.is_relative_to(root_res):
            idx = _INDEX_INSTANCES.pop(key, None)
            if idx is not None:
                idx.close()


def _clear_config_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for item in CONFIG_ENV_VARS:
        monkeypatch.delenv(item["env_var"], raising=False)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Eidos Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Eidos Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, env=env)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _container_md(cid: str, title: str, source_paths: list[str], *, status: str = "active", tier: str = "core") -> str:
    sp_lines = "\n".join(f'  - "{p}"' for p in source_paths)
    return (
        "---\n"
        "type: tech/container\n"
        f"id: {cid}\n"
        f"title: {title}\n"
        f"status: {status}\n"
        "container_type: service\n"
        "runtime: Polyglot\n"
        f"tier: {tier}\n"
        "domain: DOM-CORE\n"
        "source_path:\n"
        f"{sp_lines}\n"
        "---\n"
        f"# {title}\n"
    )


def _seed_polyglot_repo(repo: Path) -> Path:
    """Create a committed polyglot Git repo spanning JS/TS, Python, Go, Rust, PHP, C#, Java, Ruby, and non-AST files."""
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Eidos Test")
    init_repository(repo, title="Polyglot Coverage Repo")
    ed = repo / "eidos"

    _write(
        ed / "domains" / "core" / "domain.md",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nstatus: active\nclassification: core\n---\n# Core\n",
    )

    # 1. JS/TS (Tier 1): resolved ./utils + @/web/utils, stdlib node:path + external react, unresolved ./missing_ts + @/web/missing_alias
    _write(repo / "package.json", '{"name": "demo", "dependencies": {"react": "^19.0.0"}}\n')
    _write(repo / "tsconfig.json", '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}\n')
    _write(repo / "src" / "web" / "utils.ts", "export function fmt(x: string): string { return x.trim(); }\n")
    _write(
        repo / "src" / "web" / "app.tsx",
        "import path from 'node:path';\n"
        "import React from 'react';\n"
        "import { fmt } from './utils';\n"
        "import { fmt as fmtAlias } from '@/web/utils';\n"
        "import { ghost } from './missing_ts';\n"
        "import { nope } from '@/web/missing_alias';\n"
        "export function render(): string { return fmt(fmtAlias(path.basename('a'))) + String(React) + String(ghost) + String(nope); }\n",
    )

    # 2. Python (Tier 1): stdlib os/pathlib, external requests, resolved .helper & pyapp.helper, unresolved .missing_sib & pyapp.missing_mod
    _write(repo / "src" / "pyapp" / "__init__.py", 'APP_NAME = "demo"\n')
    _write(repo / "src" / "pyapp" / "helper.py", "def run_helper() -> int:\n    return 1\n")
    _write(
        repo / "src" / "pyapp" / "service.py",
        "import os\n"
        "from pathlib import Path\n"
        "import requests\n"
        "from . import APP_NAME\n"
        "from .helper import run_helper\n"
        "from pyapp.helper import run_helper as rh\n"
        "from .missing_sib import ghost_fn\n"
        "from pyapp.missing_mod import bad_fn\n"
        "def run() -> int:\n"
        "    return len(os.name) + len(str(Path('.'))) + run_helper() + rh() + len(APP_NAME) + len(str(requests)) + ghost_fn() + bad_fn()\n",
    )

    # 3. Go (Tier 1): stdlib fmt, external gin, resolved intra-module, unresolved intra-module
    _write(repo / "go.mod", "module example.com/demo\n\ngo 1.22\n")
    _write(repo / "go_svc" / "store" / "store.go", "package store\n\nfunc Load() int { return 1 }\n")
    _write(
        repo / "go_svc" / "cmd" / "main.go",
        'package main\n\nimport (\n\t"fmt"\n\t"github.com/gin-gonic/gin"\n\t"example.com/demo/go_svc/store"\n\t"example.com/demo/go_svc/missing"\n)\n\n'
        "func Main() { fmt.Println(store.Load(), gin.Version, missing.X) }\n",
    )

    # 4. Rust (Tier 1): stdlib std::collections, external serde, resolved crate::util & crate::CoreErr, unresolved crate::missing_mod & self::missing_sub
    _write(repo / "crates" / "core" / "Cargo.toml", '[package]\nname = "core_lib"\nversion = "0.1.0"\n')
    _write(repo / "crates" / "core" / "src" / "lib.rs", "pub mod util;\npub mod handler;\npub struct CoreErr;\n")
    _write(repo / "crates" / "core" / "src" / "util.rs", "pub fn work() -> usize { 1 }\n")
    _write(
        repo / "crates" / "core" / "src" / "handler.rs",
        "use std::collections::HashMap;\n"
        "use serde::Serialize;\n"
        "use crate::util::work;\n"
        "use crate::CoreErr;\n"
        "use crate::missing_mod::boom;\n"
        "use self::missing_sub::item;\n"
        "pub fn handle() -> usize { work() }\n",
    )

    # 5. PHP (Tier 1): builtin DateTimeImmutable, external Symfony, resolved App\Models\User, unresolved App\Services\MissingService & __DIR__ include
    _write(repo / "composer.json", '{"autoload": {"psr-4": {"App\\\\": "php_src/"}}}\n')
    _write(
        repo / "php_src" / "Models" / "User.php",
        "<?php\nnamespace App\\Models;\nclass User {}\n",
    )
    _write(
        repo / "php_src" / "Controllers" / "OrderController.php",
        "<?php\nnamespace App\\Controllers;\n"
        "use DateTimeImmutable;\n"
        "use Symfony\\Component\\HttpFoundation\\Request;\n"
        "use App\\Models\\User;\n"
        "use App\\Services\\MissingService;\n"
        "require_once __DIR__ . '/missing_inc.php';\n"
        "class OrderController {\n"
        "    public function show(User $u, DateTimeImmutable $d, Request $r): void {}\n"
        "}\n",
    )

    # 6. C# / .NET (Tier 1): stdlib System.Linq, external Newtonsoft.Json, resolved DemoApp.Core, unresolved DemoApp.Missing
    _write(repo / "dotnet_src" / "Core" / "Types.cs", "namespace DemoApp.Core;\npublic class Item {}\n")
    _write(
        repo / "dotnet_src" / "Api" / "Controller.cs",
        "using System;\n"
        "using System.Linq;\n"
        "using Newtonsoft.Json;\n"
        "using DemoApp.Core;\n"
        "using DemoApp.Missing;\n"
        "namespace DemoApp.Api;\n"
        "public class Controller {}\n",
    )

    # 7. Java (Tier 1): stdlib java.util.List, external com.google.gson.Gson, resolved com.acme.orders.Order, unresolved com.acme.missing.Ghost
    _write(
        repo / "jvm_src" / "com" / "acme" / "orders" / "Order.java", "package com.acme.orders;\npublic class Order {}\n"
    )
    _write(
        repo / "jvm_src" / "com" / "acme" / "api" / "Handler.java",
        "package com.acme.api;\n"
        "import java.util.List;\n"
        "import com.google.gson.Gson;\n"
        "import com.acme.orders.Order;\n"
        "import com.acme.missing.Ghost;\n"
        "public class Handler {}\n",
    )

    # 8. Ruby (Tier 2 syntactic): stdlib json, external rails, resolved require_relative helper, unresolved require_relative missing_rb
    _write(repo / "ruby_src" / "helper.rb", "def rb_help\n  1\nend\n")
    _write(
        repo / "ruby_src" / "worker.rb",
        "require 'json'\n"
        "require 'rails'\n"
        "require_relative 'helper'\n"
        "require_relative 'missing_rb'\n"
        "def run_worker\n  rb_help\nend\n",
    )

    # 9. Structural IaC (.tf) + Non-AST owned files (.sql, .proto, .graphql, .prisma) + ignored static/lock/deprecated files
    _write(repo / "infra" / "main.tf", 'resource "aws_s3_bucket" "orders" {}\n')
    _write(repo / "db" / "migrations" / "001_init.sql", "CREATE TABLE orders (id INT);\n")
    _write(repo / "db" / "migrations" / "002_idx.sql", "CREATE INDEX idx_orders ON orders(id);\n")
    _write(repo / "db" / "schema.prisma", "model Order { id Int @id }\n")
    _write(repo / "proto" / "orders.proto", 'syntax = "proto3";\nmessage Order { int32 id = 1; }\n')
    _write(repo / "schemas" / "api.graphql", "type Query { ok: Boolean }\n")
    (repo / "db" / "migrations" / "logo.png").write_bytes(b"\x89PNG\r\n")
    _write(repo / "db" / "migrations" / ".gitkeep", "")
    _write(repo / "db" / "migrations" / "README.md", "# Migrations\n")
    _write(repo / "legacy" / "000_old.sql", "SELECT 1;\n")

    # Container specs covering all active ecosystems + one deprecated container
    _write(
        ed / "architecture" / "containers" / "polyglot.md",
        _container_md(
            "CNT-POLYGLOT",
            "Polyglot App",
            ["src/web", "src/pyapp", "go_svc", "crates/core/src", "php_src", "dotnet_src", "jvm_src", "ruby_src"],
        ),
    )
    _write(
        ed / "architecture" / "containers" / "schemas.md",
        _container_md("CNT-SCHEMAS", "Schemas and Migrations", ["infra", "db", "proto", "schemas"], tier="persistence"),
    )
    _write(
        ed / "architecture" / "containers" / "legacy.md",
        _container_md("CNT-LEGACY", "Legacy SQL", ["legacy"], status="deprecated", tier="persistence"),
    )

    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "initial polyglot baseline")
    return ed


def test_inv_analysis_coverage_honesty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-ANALYSIS-COVERAGE-HONESTY across eidos index health --json and eidos drift --json (single-project & monorepo)."""
    _clear_config_env(monkeypatch)
    repo = tmp_path / "polyglot_repo"
    ed = _seed_polyglot_repo(repo)

    # 1. `eidos index health --json` reports unified analysis_coverage while preserving all existing keys
    res_health = runner.invoke(app, ["index", "health", "--path", str(ed), "--json"])
    assert res_health.exit_code == 0, res_health.output
    health = orjson.loads(res_health.stdout)
    for key in (
        "source_ownership",
        "public_surface",
        "contracts",
        "capabilities",
        "validation",
        "ratchet_debt",
        "memory_audit",
        "hotspots",
        "shadow_boundary_violations",
        "analysis_coverage",
    ):
        assert key in health, f"Missing key {key!r} on index health JSON"

    # 2. `eidos drift --uncommitted --json` reports identical analysis_coverage + preserves existing keys & warnings
    res_drift = runner.invoke(app, ["drift", "--uncommitted", "--path", str(ed), "--json"])
    assert res_drift.exit_code == 0, res_drift.output
    drift = orjson.loads(res_drift.stdout)
    assert drift["is_clean"] is True
    assert "unanalyzed_owned_files" in drift and isinstance(drift["unanalyzed_owned_files"], list)
    assert drift["analysis_coverage"] == health["analysis_coverage"]

    # 3. Commit-range snapshot mode (`--base HEAD~1 --head HEAD`) matches live uncommitted telemetry identically
    _write(repo / "src" / "pyapp" / "helper.py", "def run_helper() -> int:\n    return 2\n")
    _git(repo, "add", "src/pyapp/helper.py")
    _git(repo, "commit", "-q", "-m", "body tweak")
    res_range = runner.invoke(app, ["drift", "--base", "HEAD~1", "--head", "HEAD", "--path", str(ed), "--json"])
    assert res_range.exit_code == 0, res_range.output
    drift_range = orjson.loads(res_range.stdout)
    assert drift_range["analysis_coverage"] == health["analysis_coverage"]

    cov = health["analysis_coverage"]

    # 4. language_capability_tiers: Tier 1 semantic vs Tier 2 syntactic (Ruby & IaC .tf) + unmapped (.sql/.proto/.prisma/.graphql)
    lct = cov["language_capability_tiers"]
    tiers = lct["detected_tiers"]
    for t1_lang in ("dotnet", "go", "js_ts", "jvm", "php", "python", "rust"):
        assert tiers[t1_lang] == "tier1_semantic", f"{t1_lang} should be tier1_semantic"
    assert tiers["ruby"] == "tier2_syntactic"
    assert tiers["iac"] == "tier2_syntactic"
    langs_by_name = {item["name"]: item for item in lct["languages"]}
    assert langs_by_name["ruby"]["file_count"] == 2
    assert langs_by_name["ruby"]["capabilities"]["ast_symbols"] is True
    assert langs_by_name["ruby"]["capabilities"]["structural_members"] is False
    assert langs_by_name["ruby"]["capabilities"]["unresolved_import_diagnostics"] is True
    assert langs_by_name["iac"]["file_count"] == 1
    assert langs_by_name["iac"]["extensions"] == [".tf"]
    assert langs_by_name["iac"]["capabilities"]["structural_members"] is False
    assert langs_by_name["jvm"]["capabilities"]["unresolved_import_diagnostics"] is True
    assert langs_by_name["python"]["file_count"] == 3
    assert langs_by_name["js_ts"]["file_count"] == 2
    assert lct["unmapped_extensions"] == {".graphql": 1, ".prisma": 1, ".proto": 1, ".sql": 2}

    # 5. unanalyzed_owned_files: exact extension counts & sorted samples (excludes .png/.gitkeep/README.md/deprecated)
    uof = cov["unanalyzed_owned_files"]
    assert uof["count"] == 5
    assert uof["by_extension"] == {".graphql": 1, ".prisma": 1, ".proto": 1, ".sql": 2}
    assert uof["sample_files"] == [
        "db/migrations/001_init.sql",
        "db/migrations/002_idx.sql",
        "db/schema.prisma",
        "proto/orders.proto",
        "schemas/api.graphql",
    ]

    # 6. unresolved_local_imports_by_lang: exact counts with ZERO false positives on stdlib/external/resolved imports
    ulib = cov["unresolved_local_imports_by_lang"]
    assert sorted(ulib.keys()) == ["dotnet", "go", "js_ts", "jvm", "php", "python", "ruby", "rust"]

    # JS/TS count matches collect_unresolved_js_ts_imports 100% identically
    idx = get_architectural_index(repo_root=repo, eidos_dir=ed)
    try:
        js_direct = collect_unresolved_js_ts_imports(repo, conn=idx._get_connection(), eidos_dir=ed)
    finally:
        _close_indexes_under(tmp_path)
    assert ulib["js_ts"]["total_imports"] == js_direct.total_js_ts_imports
    assert ulib["js_ts"]["unresolved_count"] == js_direct.unresolved_count == 2
    assert set(ulib["js_ts"]["sample_prefixes"]) == {"./", "@/"}
    assert any("missing_ts" in loc for loc in ulib["js_ts"]["sample_locations"])
    assert any("missing_alias" in loc for loc in ulib["js_ts"]["sample_locations"])

    # Python: only .missing_sib / .missing_sib.ghost_fn and pyapp.missing_mod / pyapp.missing_mod.bad_fn
    assert ulib["python"]["unresolved_count"] == 4
    assert set(ulib["python"]["sample_prefixes"]) == {".", "pyapp."}
    py_unres_specs = {loc.split(" -> ", 1)[1] for loc in ulib["python"]["sample_locations"]}
    assert py_unres_specs == {".missing_sib", ".missing_sib.ghost_fn", "pyapp.missing_mod", "pyapp.missing_mod.bad_fn"}

    # Go: only example.com/demo/go_svc/missing (not fmt, gin, or go_svc/store)
    assert ulib["go"]["total_imports"] == 4
    assert ulib["go"]["unresolved_count"] == 1
    assert ulib["go"]["sample_prefixes"] == ["example.com/demo/"]
    assert len(ulib["go"]["sample_locations"]) == 1 and "go_svc/missing" in ulib["go"]["sample_locations"][0]

    # Rust: only crate::missing_mod::boom and self::missing_sub::item (not std, serde, crate::util::work, crate::CoreErr)
    assert ulib["rust"]["unresolved_count"] == 2
    assert set(ulib["rust"]["sample_prefixes"]) == {"crate::", "self::"}
    assert all(
        "CoreErr" not in loc and "serde" not in loc and "std::" not in loc for loc in ulib["rust"]["sample_locations"]
    )

    # PHP: only App\Services\MissingService and ./missing_inc.php (not DateTimeImmutable, Symfony, App\Models\User)
    assert ulib["php"]["unresolved_count"] == 2
    assert set(ulib["php"]["sample_prefixes"]) == {"App\\", "./"}
    assert all("Symfony" not in loc and "User" not in loc for loc in ulib["php"]["sample_locations"])

    # C# (.NET): only DemoApp.Missing (not System, System.Linq, Newtonsoft.Json, DemoApp.Core)
    assert ulib["dotnet"]["total_imports"] == 5
    assert ulib["dotnet"]["unresolved_count"] == 1
    assert ulib["dotnet"]["sample_prefixes"] == ["DemoApp."]
    assert "DemoApp.Missing" in ulib["dotnet"]["sample_locations"][0]

    # Java (JVM): only com.acme.missing.Ghost (not java.util.List, com.google.gson.Gson, com.acme.orders.Order)
    assert ulib["jvm"]["total_imports"] == 4
    assert ulib["jvm"]["unresolved_count"] == 1
    assert ulib["jvm"]["sample_prefixes"] == ["com.acme."]
    assert "com.acme.missing.Ghost" in ulib["jvm"]["sample_locations"][0]

    # Ruby (Tier 2): only ./missing_rb (not json, rails, ./helper)
    assert ulib["ruby"]["total_imports"] == 4
    assert ulib["ruby"]["unresolved_count"] == 1
    assert ulib["ruby"]["sample_prefixes"] == ["./"]
    assert "missing_rb" in ulib["ruby"]["sample_locations"][0]

    # 7. Monorepo aggregated `eidos drift --uncommitted --json` merges analysis_coverage across sub-projects
    mono = tmp_path / "mono_cov"
    mono.mkdir(parents=True)
    _git(mono, "init", "-b", "main")
    _git(mono, "config", "user.email", "test@example.com")
    _git(mono, "config", "user.name", "Eidos Test")

    pkg_be = mono / "packages" / "backend"
    init_repository(pkg_be, title="Backend")
    _write(
        pkg_be / "eidos" / "domains" / "core" / "domain.md",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nstatus: active\nclassification: core\n---\n# Core\n",
    )
    _write(
        pkg_be / "eidos" / "architecture" / "containers" / "be.md",
        _container_md("CNT-BE", "Backend", ["src/be", "db", "proto"]),
    )
    _write(pkg_be / "src" / "be" / "__init__.py", "")
    _write(pkg_be / "src" / "be" / "api.py", "from .ghost import x\ndef run() -> int:\n    return int(x)\n")
    _write(pkg_be / "db" / "001.sql", "CREATE TABLE t (id INT);\n")
    _write(pkg_be / "proto" / "be.proto", 'syntax = "proto3";\n')

    pkg_fe = mono / "packages" / "frontend"
    init_repository(pkg_fe, title="Frontend")
    _write(
        pkg_fe / "eidos" / "domains" / "core" / "domain.md",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nstatus: active\nclassification: core\n---\n# Core\n",
    )
    _write(
        pkg_fe / "eidos" / "architecture" / "containers" / "fe.md",
        _container_md("CNT-FE", "Frontend", ["src/fe", "scripts_rb"]),
    )
    _write(pkg_fe / "tsconfig.json", '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}\n')
    _write(pkg_fe / "src" / "fe" / "view.ts", "import { x } from '@/fe/missing';\nexport const v = x;\n")
    _write(pkg_fe / "scripts_rb" / "job.rb", "require_relative 'gone'\n")

    _git(mono, "add", ".")
    _git(mono, "commit", "-q", "-m", "init mono")

    # Dirty both subprojects with body-only edits so monorepo drift aggregates both cleanly
    _write(pkg_be / "src" / "be" / "api.py", "from .ghost import x\ndef run() -> int:\n    return int(x) + 1\n")
    _write(pkg_fe / "src" / "fe" / "view.ts", "import { x } from '@/fe/missing';\nexport const v = x || 1;\n")

    monkeypatch.chdir(mono)
    res_mono = runner.invoke(app, ["drift", "--boundaries-only", "--uncommitted", "--json"])
    assert res_mono.exit_code == 0, res_mono.output
    agg = orjson.loads(res_mono.stdout)
    assert "analysis_coverage" in agg
    agg_cov = agg["analysis_coverage"]
    assert agg_cov["language_capability_tiers"]["detected_tiers"]["python"] == "tier1_semantic"
    assert agg_cov["language_capability_tiers"]["detected_tiers"]["js_ts"] == "tier1_semantic"
    assert agg_cov["language_capability_tiers"]["detected_tiers"]["ruby"] == "tier2_syntactic"
    assert agg_cov["unanalyzed_owned_files"]["count"] == 2
    assert agg_cov["unanalyzed_owned_files"]["by_extension"] == {".proto": 1, ".sql": 1}
    assert agg_cov["unanalyzed_owned_files"]["sample_files"] == [
        "packages/backend/db/001.sql",
        "packages/backend/proto/be.proto",
    ]
    assert agg_cov["unresolved_local_imports_by_lang"]["js_ts"]["unresolved_count"] == 1
    assert agg_cov["unresolved_local_imports_by_lang"]["js_ts"]["sample_locations"][0].startswith("packages/frontend/")
    assert agg_cov["unresolved_local_imports_by_lang"]["python"]["unresolved_count"] == 2
    assert agg_cov["unresolved_local_imports_by_lang"]["python"]["sample_locations"][0].startswith("packages/backend/")
    assert agg_cov["unresolved_local_imports_by_lang"]["ruby"]["unresolved_count"] == 1
    assert agg_cov["unresolved_local_imports_by_lang"]["ruby"]["sample_locations"][0].startswith("packages/frontend/")


def test_empty_repo_and_explicit_override_and_exclusions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify crisp empty output, explicit owned_files/unanalyzed_files overrides, max_samples cap, and exclusions."""
    _clear_config_env(monkeypatch)

    # 1. Empty directory with no eidos/ or index.db
    empty = tmp_path / "empty_repo"
    empty.mkdir()
    cov_empty = collect_analysis_coverage(empty)
    assert cov_empty == empty_analysis_coverage()
    assert cov_empty["language_capability_tiers"]["languages"] == []
    assert cov_empty["unanalyzed_owned_files"] == {"count": 0, "by_extension": {}, "sample_files": []}
    assert cov_empty["unresolved_local_imports_by_lang"] == {}

    # 2. Explicit owned_files without unanalyzed_files derives unanalyzed non-AST files & handles extensionless <none>
    cov_explicit = collect_analysis_coverage(
        empty,
        owned_files=["src/a.py", "src/b.rb", "db/001.sql", "db/002.sql", "infra/Makefile", "docs/guide.md"],
        max_samples=2,
    )
    assert cov_explicit["language_capability_tiers"]["detected_tiers"] == {
        "python": "tier1_semantic",
        "ruby": "tier2_syntactic",
    }
    assert cov_explicit["language_capability_tiers"]["unmapped_extensions"] == {
        ".md": 1,
        ".sql": 2,
        "<none>": 1,
    }
    assert cov_explicit["unanalyzed_owned_files"]["count"] == 3
    assert cov_explicit["unanalyzed_owned_files"]["by_extension"] == {".sql": 2, "<none>": 1}
    assert cov_explicit["unanalyzed_owned_files"]["sample_files"] == ["db/001.sql", "db/002.sql"]

    # 3. Explicit unanalyzed_files override respects normalization and max_samples
    cov_override = collect_analysis_coverage(
        empty,
        owned_files=["src/a.py"],
        unanalyzed_files=["./z.proto", "a.sql", "a.sql", "m.graphql"],
        max_samples=2,
    )
    assert cov_override["unanalyzed_owned_files"] == {
        "count": 3,
        "by_extension": {".graphql": 1, ".proto": 1, ".sql": 1},
        "sample_files": ["a.sql", "m.graphql"],
    }

    # 4. Exclusions: gitignore, linguist-generated, workspace.exclude, explicit file pattern, wildcard pattern, nested subproject, symlink, dotnet bin
    repo = tmp_path / "excl_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Eidos Test")
    init_repository(repo, title="Exclusions Repo")
    ed = repo / "eidos"
    _write(
        ed / "domains" / "core" / "domain.md",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nstatus: active\nclassification: core\n---\n# Core\n",
    )
    _write(ed / CONFIG_FILENAME, "version: 1\nworkspace:\n  exclude:\n    - 'assets/excluded_*.sql'\n")
    _write(repo / ".gitignore", "assets/ignored.sql\n")
    _write(repo / ".gitattributes", "assets/gen.sql linguist-generated=true\n")
    _write(repo / "assets" / "kept.sql", "SELECT 1;\n")
    _write(repo / "assets" / "ignored.sql", "SELECT 2;\n")
    _write(repo / "assets" / "gen.sql", "SELECT 3;\n")
    _write(repo / "assets" / "excluded_x.sql", "SELECT 4;\n")
    _write(repo / "single" / "exact.proto", 'syntax = "proto3";\n')
    _write(repo / "wild" / "deep" / "item.graphql", "type Q { a: Int }\n")
    _write(
        repo / "nested" / "eidos" / "system.md",
        "---\ntype: product/system\nid: SYS-NEST\ntitle: Nest\nstatus: active\n---\n# Nest\n",
    )
    _write(repo / "nested" / "sub.sql", "SELECT 5;\n")
    _write(repo / "dotnet_proj" / "App.csproj", "<Project />\n")
    _write(repo / "dotnet_proj" / "bin" / "skip.sql", "SELECT 6;\n")
    outside = tmp_path / "outside.sql"
    _write(outside, "SELECT 99;\n")
    if os.name != "nt":
        (repo / "assets" / "sym_escape.sql").symlink_to(outside)

    _write(
        ed / "architecture" / "containers" / "assets.md",
        _container_md(
            "CNT-ASSETS",
            "Assets",
            ["assets", "single/exact.proto", "**/*.graphql", "dotnet_proj", "nested"],
        ),
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init excl")

    idx = get_architectural_index(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync()
        cov_excl = collect_analysis_coverage(repo, eidos_dir=ed)
    finally:
        _close_indexes_under(tmp_path)
    assert cov_excl["unanalyzed_owned_files"]["sample_files"] == [
        "assets/kept.sql",
        "dotnet_proj/App.csproj",
        "single/exact.proto",
        "wild/deep/item.graphql",
    ]


def test_polyglot_edge_cases_and_on_disk_fallbacks(tmp_path: Path) -> None:
    """Cover on-disk fallbacks, Rust super/workspace crates, PHP vendor/PSR-4, C# global::/static, Java wildcard, Ruby, and containment."""
    repo = tmp_path / "edge_repo"
    repo.mkdir()
    _write(repo / "src" / "pkg" / "on_disk.py", "X = 1\n")
    _write(repo / "src" / "pkg" / "sub" / "mod.py", "Y = 2\n")
    _write(repo / "go_dir" / "a.go", "package go_dir\n")
    _write(repo / "crates" / "ws" / "src" / "lib.rs", "pub struct WsSym;\n")
    _write(repo / "crates" / "ws" / "src" / "sub" / "child.rs", "pub fn f() {}\n")
    _write(repo / "php" / "local_inc.php", "<?php\n")
    _write(repo / "php" / "Mapped" / "OnDisk.php", "<?php\n")
    _write(repo / "rb" / "sib.rb", "def s; end\n")

    # _contained & _exists_dir_ext safety checks
    assert _contained(None, "src/a.py") is None
    assert _contained(repo, "") is None
    assert _contained(repo, "../escape") is None
    assert _contained(repo, "node_modules/x.js") is None
    assert _exists_dir_ext(repo, "go_dir", ".go") is True
    assert _exists_dir_ext(repo, "nonexistent_dir", ".go") is False
    assert _gitignored_paths(repo, []) == set()
    assert _extract_owned_patterns(None) == []

    # Minimal in-memory SQLite connection (via storage or safe test fixture)
    ctx = PolyglotImportContext(
        repo_root=repo,
        known_files={
            "src/pkg/app.py",
            "crates/ws/src/lib.rs",
            "crates/ws/src/sub/mod.rs",
            "crates/ws/src/sub/child.rs",
            "dotnet/App.cs",
            "jvm/Main.java",
        },
        module_to_file={"pkg.app": "src/pkg/app.py", "src.pkg.app": "src/pkg/app.py"},
        go_modules=[("go_mod", "example.com/m")],
        go_files_by_dir={},
        rust_crates={"ws_crate": "crates/ws/src"},
        php_context={
            "declarations": {"app\\declared\\foo": {"php/Foo.php"}},
            "mappings": [("Mapped\\", "php/Mapped", "psr-4", repo)],
        },
        ns_to_files={
            "Demo.Core": {"dotnet/App.cs"},
            "Demo.Core.Sub": {"dotnet/App.cs"},
            "com.acme.orders": {"jvm/Main.java"},
        },
        file_declared_ns={},
    )
    defined = {
        "crates/ws/src/lib.rs": {"WsSym"},
        "dotnet/App.cs": {"MathHelper"},
        "jvm/Main.java": {"Order"},
    }

    # Python on-disk relative & local package fallbacks
    assert (
        _check_python("src/pkg/app.py", ".on_disk", ImportKind.RELATIVE, ctx, repo, frozenset({"pkg"}), set()) is None
    )
    assert _check_python("src/pkg/app.py", "pkg.sub", ImportKind.PACKAGE, ctx, repo, frozenset({"pkg"}), set()) is None
    assert (
        _check_python("src/pkg/app.py", "..missing", ImportKind.RELATIVE, ctx, repo, frozenset({"pkg"}), set()) == ".."
    )
    assert (
        _check_python("src/pkg/app.py", "external_pkg", ImportKind.PACKAGE, ctx, repo, frozenset({"pkg"}), set())
        is None
    )

    # Rust super:: escape, super:: resolution, workspace crate resolution/failure, empty segs
    assert _check_rust("crates/ws/src/sub/mod.rs", "super::WsSym", ImportKind.RELATIVE, ctx, repo, defined) is None
    assert (
        _check_rust("crates/ws/src/sub/mod.rs", "super::super::escape", ImportKind.RELATIVE, ctx, repo, defined)
        == "super::"
    )
    assert _check_rust("crates/ws/src/sub/mod.rs", "ws_crate::WsSym", ImportKind.PACKAGE, ctx, repo, defined) is None
    assert (
        _check_rust("crates/ws/src/sub/mod.rs", "ws_crate::missing::X", ImportKind.PACKAGE, ctx, repo, defined)
        == "ws_crate::"
    )
    assert _check_rust("crates/ws/src/sub/mod.rs", "external::Thing", ImportKind.PACKAGE, ctx, repo, defined) is None
    assert _check_rust("crates/ws/src/sub/mod.rs", "::", ImportKind.UNKNOWN, ctx, repo, defined) is None

    # PHP relative vendor skip, on-disk hit, ../ / __DIR__ / .php prefixes, namespace prefix & PSR-4 on-disk hit, local root fallback
    assert _check_php("php/a.php", "../vendor/autoload.php", ImportKind.RELATIVE, ctx, repo, frozenset({"app"})) is None
    assert _check_php("php/a.php", "./local_inc.php", ImportKind.RELATIVE, ctx, repo, frozenset({"app"})) is None
    assert _check_php("php/a.php", "../gone.php", ImportKind.RELATIVE, ctx, repo, frozenset({"app"})) == "../"
    assert _check_php("php/a.php", "__DIR__/gone.php", ImportKind.RELATIVE, ctx, repo, frozenset({"app"})) == "__DIR__"
    assert _check_php("php/a.php", "gone.php", ImportKind.RELATIVE, ctx, repo, frozenset({"app"})) == ".php"
    assert _check_php("php/a.php", "App\\Declared", ImportKind.PACKAGE, ctx, repo, frozenset({"app"})) is None
    assert _check_php("php/a.php", "Mapped\\OnDisk", ImportKind.PACKAGE, ctx, repo, frozenset({"app"})) is None
    assert _check_php("php/a.php", "Mapped\\Missing", ImportKind.PACKAGE, ctx, repo, frozenset({"app"})) == "Mapped\\"
    assert _check_php("php/a.php", "App\\Missing\\Bar", ImportKind.PACKAGE, ctx, repo, frozenset({"app"})) == "App\\"
    assert _check_php("php/a.php", "OtherVendor\\Pkg", ImportKind.PACKAGE, ctx, repo, frozenset({"app"})) is None

    # C# & Java namespace prefixes: global::, static, wildcard .*, sub-namespace, symbol-in-ns, missing
    assert _check_ns("dotnet/App.cs", "global::Demo.Core", ctx, frozenset({"Demo"}), defined) is None
    assert _check_ns("dotnet/App.cs", "static Demo.Core.MathHelper", ctx, frozenset({"Demo"}), defined) is None
    assert _check_ns("dotnet/App.cs", "Demo", ctx, frozenset({"Demo"}), defined) is None
    assert _check_ns("dotnet/App.cs", "Demo.Unknown", ctx, frozenset({"Demo"}), defined) == "Demo."
    assert _check_ns("jvm/Main.java", "com.acme.orders.*", ctx, frozenset({"com.acme"}), defined) is None
    assert _check_ns("jvm/Main.java", "com.acme.orders.Order", ctx, frozenset({"com.acme"}), defined) is None
    assert _check_ns("jvm/Main.java", "com.acme.orders.NoSuch", ctx, frozenset({"com.acme"}), defined) == "com.acme."
    assert _check_ns("jvm/Main.java", "com.acme.orders.Order", ctx, frozenset(), defined) is None


def test_drift_symlink_escape_and_monorepo_merge_resilience(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify symlinked eidos_dir falls back to empty analysis_coverage and monorepo merger handles edge inputs."""
    _clear_config_env(monkeypatch)
    assert _merge_monorepo_analysis_coverage([]) == empty_analysis_coverage()

    merged = _merge_monorepo_analysis_coverage(
        [
            {"project_root": "packages/a", "analysis_coverage": "malformed"},
            {
                "project_root": ".",
                "analysis_coverage": {
                    "language_capability_tiers": {
                        "languages": [
                            {
                                "name": "python",
                                "display_name": "Python",
                                "tier": "tier1_semantic",
                                "file_count": 2,
                                "extensions": [".py"],
                                "capabilities": {"ast_symbols": True},
                            }
                        ],
                        "tier_counts": {"tier1_semantic": 2, "tier2_syntactic": 0},
                        "total_files": 2,
                        "covered_files": 2,
                        "unmapped_file_count": 0,
                        "unmapped_extensions": {},
                    },
                    "unanalyzed_owned_files": {"count": 1, "by_extension": {".sql": 1}, "sample_files": ["db/a.sql"]},
                    "unresolved_local_imports_by_lang": {
                        "python": {
                            "total_imports": 3,
                            "unresolved_count": 1,
                            "sample_prefixes": ["."],
                            "sample_locations": ["src/a.py:1 -> .x"],
                        },
                        "empty_lang": {
                            "total_imports": 0,
                            "unresolved_count": 0,
                            "sample_prefixes": [],
                            "sample_locations": [],
                        },
                    },
                },
            },
        ]
    )
    assert merged["unanalyzed_owned_files"]["sample_files"] == ["db/a.sql"]
    assert "empty_lang" not in merged["unresolved_local_imports_by_lang"]

    # Symlinked eidos_dir returns empty analysis_coverage safely without escaping repo root
    if os.name != "nt":
        repo = tmp_path / "sym_repo"
        ext_eidos = tmp_path / "outside_eidos"
        repo.mkdir()
        ext_eidos.mkdir()
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.email", "test@example.com")
        _git(repo, "config", "user.name", "Eidos Test")
        (repo / "eidos").symlink_to(ext_eidos, target_is_directory=True)
        dr = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
        assert dr.is_clean is False
        assert dr.analysis_coverage == empty_analysis_coverage()


def test_corrupt_conn_and_go_ruby_relative_on_disk(tmp_path: Path) -> None:
    """Verify operational SQLite errors degrade gracefully and Go/Ruby relative imports resolve on disk cleanly."""
    repo = tmp_path / "rel_repo"
    repo.mkdir()
    _write(repo / "go_pkg" / "sub" / "helper.go", "package sub\n")
    _write(repo / "rb" / "helper.rb", "def h; end\n")

    # Empty SQLite DB with no tables -> operational errors suppressed cleanly
    conn = sqlite3.connect(":memory:")
    try:
        conn.row_factory = sqlite3.Row
        cov = collect_analysis_coverage(repo, conn=conn)
        assert cov == empty_analysis_coverage()
    finally:
        conn.close()

    # Full repo with Go relative import (resolved on disk + unresolved) and Ruby require_relative (resolved on disk + unresolved)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Eidos Test")
    init_repository(repo, title="Rel Repo")
    ed = repo / "eidos"
    _write(
        ed / "domains" / "core" / "domain.md",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nstatus: active\nclassification: core\n---\n# Core\n",
    )
    _write(
        ed / "architecture" / "containers" / "app.md",
        _container_md("CNT-APP", "App", ["go_pkg/main.go", "rb/app.rb"]),
    )
    _write(
        repo / "go_pkg" / "main.go",
        'package main\nimport (\n\t"./sub"\n\t"../missing_go"\n)\n',
    )
    _write(
        repo / "rb" / "app.rb",
        "require_relative 'helper'\nrequire_relative '../missing_rb'\n",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init rel")
    idx = get_architectural_index(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync()
        cov = collect_analysis_coverage(repo, conn=idx._get_connection(), eidos_dir=ed)
    finally:
        _close_indexes_under(tmp_path)
    assert cov["unresolved_local_imports_by_lang"]["go"]["unresolved_count"] == 1
    assert cov["unresolved_local_imports_by_lang"]["go"]["sample_prefixes"] == ["../"]
    assert cov["unresolved_local_imports_by_lang"]["ruby"]["unresolved_count"] == 1
    assert cov["unresolved_local_imports_by_lang"]["ruby"]["sample_prefixes"] == ["../"]
