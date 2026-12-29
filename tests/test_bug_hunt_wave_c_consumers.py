"""Wave C regression tests for untouched consumers (C15, C16) and polyglot ## Public Surface parity (C18)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from eidos.core.spec.models import ValidationReport
from eidos.core.spec.parser import parse_spec_file
from eidos.core.spec.surface_ast import extract_polyglot_base_classes
from eidos.core.spec.surface_validator import PUBLIC_SURFACE_EXTRACTOR_VERSION, PublicSurfaceValidator
from eidos.vcs.consumers import (
    _extract_file_change_summary,
    _extract_py_rs_reexport_aliases,
    _parse_js_ts_file_imports,
)
from eidos.vcs.drift import detect_drift
from eidos.vcs.structural import _SymbolMapCache


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _init_repo(
    tmp_path: Path,
    name: str,
    *,
    runtime: str = "TypeScript 5",
    source_path: str = "src",
) -> tuple[Path, Path]:
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    eidos_dir = repo / "eidos"
    for sub in ("architecture/containers", "architecture/components"):
        (eidos_dir / sub).mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-TEST\ntitle: Test System\nstatus: active\nversion: 1.0.0\n"
        "archetypes:\n  - web-app\n---\n# Test System\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
        f"---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        f"container_type: library\nruntime: {runtime}\nsource_path: {source_path}\n---\n# App\n",
        encoding="utf-8",
    )
    return repo, eidos_dir


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _validate_surface(repo: Path, eidos_dir: Path, spec_path: Path) -> ValidationReport:
    doc = parse_spec_file(spec_path)
    report = ValidationReport()
    PublicSurfaceValidator()._verify_entity_public_surface(doc, repo, eidos_dir, report)
    return report


# =============================================================================
# C15.1: Wildcard / glob re-export removals across TS, Python, and Rust
# =============================================================================


def test_c15_wildcard_reexport_removal_ts_kept_deleted_migrated_and_tsconfig(tmp_path: Path) -> None:
    """C15.1 (TS): removing `export * from` (kept, deleted, transitive, or tsconfig alias) emits symbol_removed for downstream consumers."""
    repo, eidos_dir = _init_repo(tmp_path, "wc_ts_wildcard")
    _write(repo / "tsconfig.json", '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}\n')
    _write(repo / "src/helpers.ts", "export function secretHelper(x: number): number { return x * 2; }\n")
    _write(repo / "src/deleted_helpers.ts", "export function goneHelper(): number { return 7; }\n")
    _write(
        repo / "src/migrated.ts",
        "export function keptSym(): number { return 1; }\nexport function droppedSym(): number { return 2; }\n",
    )
    _write(repo / "src/leaf.ts", "export function deepWildFn(): number { return 9; }\n")
    _write(repo / "src/mid.ts", 'export * from "./leaf";\n')
    _write(repo / "src/aliased.ts", "export function aliasedWildFn(): number { return 11; }\n")
    _write(
        repo / "src/index.ts",
        'export * from "./helpers";\n'
        'export * from "./deleted_helpers";\n'
        'export * from "./migrated";\n'
        'export * from "./mid";\n'
        'export * from "@/aliased";\n'
        "export function stayExported(): number { return 0; }\n",
    )
    _write(
        repo / "src/app.ts",
        'import { secretHelper } from "./index";\nexport function runApp() { return secretHelper(3); }\n',
    )
    _write(
        repo / "src/app_del.ts",
        'import { goneHelper } from "./index";\nexport function runDel() { return goneHelper(); }\n',
    )
    _write(
        repo / "src/app_kept.ts",
        'import { keptSym } from "./index";\nexport function runKept() { return keptSym(); }\n',
    )
    _write(
        repo / "src/app_dropped.ts",
        'import { droppedSym } from "./index";\nexport function runDrop() { return droppedSym(); }\n',
    )
    _write(
        repo / "src/app_deep.ts",
        'import { deepWildFn, aliasedWildFn } from "./index";\n'
        "export function runDeep() { return deepWildFn() + aliasedWildFn(); }\n",
    )
    _write(
        repo / "src/unrelated.ts",
        'import { stayExported } from "./index";\n'
        "function secretHelper() { return 0; }\n"
        "export function runOther() { return stayExported() + secretHelper(); }\n",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    # Remove all wildcards, delete deleted_helpers.ts, keep explicit re-export of keptSym only
    (repo / "src/deleted_helpers.ts").unlink()
    _write(
        repo / "src/index.ts",
        'export { keptSym } from "./migrated";\nexport function stayExported(): number { return 0; }\n',
    )

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}

    assert "src/app.ts" in by_file
    assert by_file["src/app.ts"]["symbols"] == ["secretHelper"]
    assert "symbol_removed" in by_file["src/app.ts"]["change_kinds"]

    assert "src/app_del.ts" in by_file
    assert by_file["src/app_del.ts"]["symbols"] == ["goneHelper"]
    assert "symbol_removed" in by_file["src/app_del.ts"]["change_kinds"]

    assert "src/app_dropped.ts" in by_file
    assert by_file["src/app_dropped.ts"]["symbols"] == ["droppedSym"]
    assert "symbol_removed" in by_file["src/app_dropped.ts"]["change_kinds"]

    assert "src/app_deep.ts" in by_file
    assert set(by_file["src/app_deep.ts"]["symbols"]) == {"deepWildFn", "aliasedWildFn"}
    assert "symbol_removed" in by_file["src/app_deep.ts"]["change_kinds"]

    assert "src/app_kept.ts" not in by_file
    assert "src/unrelated.ts" not in by_file


def test_c15_wildcard_reexport_removal_python(tmp_path: Path) -> None:
    """C15.1 (Python): removing `from .core import *` (and __all__-filtered wildcard) flags downstream importers."""
    repo, eidos_dir = _init_repo(tmp_path, "wc_py_wildcard", runtime="Python 3.12", source_path="pkg")
    _write(
        eidos_dir / "architecture/containers/app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path:\n  - pkg\n  - app.py\n  - app_all.py\n  - other.py\n---\n# App\n",
    )
    _write(
        repo / "pkg/core.py",
        "TAX_RATE = 0.2\ndef compute_total(x: int) -> int:\n    return x * 2\n",
    )
    _write(
        repo / "pkg/explicit_all.py",
        '__all__ = ["exported_api"]\ndef exported_api() -> int:\n    return 1\ndef unlisted_api() -> int:\n    return 2\n',
    )
    _write(
        repo / "pkg/__init__.py",
        "from .core import *\nfrom .explicit_all import *\n\ndef stay_fn() -> int:\n    return 0\n",
    )
    _write(repo / "app.py", "from pkg import compute_total\n\ndef main() -> int:\n    return compute_total(5)\n")
    _write(repo / "app_all.py", "from pkg import exported_api\n\ndef run_all() -> int:\n    return exported_api()\n")
    _write(repo / "other.py", "from pkg import stay_fn\n\ndef run_other() -> int:\n    return stay_fn()\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    _write(repo / "pkg/__init__.py", "def stay_fn() -> int:\n    return 0\n")

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}

    assert "app.py" in by_file
    assert "compute_total" in by_file["app.py"]["symbols"]
    assert "symbol_removed" in by_file["app.py"]["change_kinds"]

    assert "app_all.py" in by_file
    assert by_file["app_all.py"]["symbols"] == ["exported_api"]
    assert "symbol_removed" in by_file["app_all.py"]["change_kinds"]

    assert "other.py" not in by_file


def test_c15_wildcard_reexport_removal_rust(tmp_path: Path) -> None:
    """C15.1 (Rust): removing `pub use sub::*;` from `lib.rs` flags downstream Rust consumers."""
    repo, eidos_dir = _init_repo(tmp_path, "wc_rs_wildcard", runtime="Rust 1.80", source_path="src")
    _write(repo / "Cargo.toml", '[package]\nname = "demo"\nversion = "0.1.0"\nedition = "2021"\n')
    _write(repo / "src/sub.rs", "pub fn compute_total(x: i32) -> i32 { x * 2 }\n")
    _write(
        repo / "src/lib.rs",
        "mod sub;\npub mod consumer;\npub mod other;\npub use sub::*;\npub fn stay_fn() -> i32 { 0 }\n",
    )
    _write(repo / "src/consumer.rs", "use crate::compute_total;\npub fn run() -> i32 { compute_total(3) }\n")
    _write(repo / "src/other.rs", "use crate::stay_fn;\npub fn run_other() -> i32 { stay_fn() }\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    _write(repo / "src/lib.rs", "mod sub;\npub mod consumer;\npub mod other;\npub fn stay_fn() -> i32 { 0 }\n")

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}

    assert "src/consumer.rs" in by_file
    assert by_file["src/consumer.rs"]["symbols"] == ["compute_total"]
    assert "symbol_removed" in by_file["src/consumer.rs"]["change_kinds"]
    assert "src/other.rs" not in by_file


# =============================================================================
# C15.2 & C15.3: `export * as ns`, aliased & 2-statement barrels (TS/Py/Rust)
# =============================================================================


def test_c15_namespace_export_propagates_to_barrel_and_downstream(tmp_path: Path) -> None:
    """C15.2: `export * as utils from './a'` flags both `index.ts` and 2-hop `app.ts` calling `utils.calc(...)`."""
    repo, eidos_dir = _init_repo(tmp_path, "wc_ns_export")
    _write(
        repo / "src/a.ts",
        "export function calc(x: number): number { return x * 2; }\n"
        "export function keep(x: number): number { return x; }\n",
    )
    _write(repo / "src/index.ts", 'export * as utils from "./a";\nexport function other(): number { return 1; }\n')
    _write(repo / "src/two_stmt_ns.ts", 'import * as ns from "./a";\nexport { ns as helpers };\n')
    _write(
        repo / "src/app.ts",
        'import { utils } from "./index";\nexport function run() {\n  return utils.calc(3);\n}\n',
    )
    _write(
        repo / "src/app_alias.ts",
        'import { utils as u } from "./index";\nexport function runAlias() {\n  return u.calc(4);\n}\n',
    )
    _write(
        repo / "src/app_two_stmt.ts",
        'import { helpers } from "./two_stmt_ns";\nexport function runTwoStmt() {\n  return helpers.calc(5);\n}\n',
    )
    _write(
        repo / "src/app_keep.ts",
        'import { utils } from "./index";\nexport function runKeep() { return utils.keep(3); }\n',
    )
    _write(
        repo / "src/app_unrelated.ts",
        'import { other } from "./index";\n'
        "function calc(x: number) { return x; }\n"
        "export function runUnrel() { return other() + calc(3); }\n",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    _write(repo / "src/a.ts", "export function keep(x: number): number { return x; }\n")

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}

    assert "src/index.ts" in by_file
    assert by_file["src/index.ts"]["symbols"] == ["calc"]
    assert "symbol_removed" in by_file["src/index.ts"]["change_kinds"]

    assert "src/app.ts" in by_file
    assert by_file["src/app.ts"]["symbols"] == ["calc"]
    assert by_file["src/app.ts"]["via"] == "src/index.ts"
    assert by_file["src/app.ts"]["line"] == 3

    assert "src/app_alias.ts" in by_file
    assert by_file["src/app_alias.ts"]["symbols"] == ["calc"]
    assert by_file["src/app_alias.ts"]["via"] == "src/index.ts"
    assert by_file["src/app_alias.ts"]["line"] == 3

    assert "src/app_two_stmt.ts" in by_file
    assert by_file["src/app_two_stmt.ts"]["symbols"] == ["calc"]
    assert by_file["src/app_two_stmt.ts"]["via"] == "src/two_stmt_ns.ts"

    assert "src/app_keep.ts" not in by_file
    assert "src/app_unrelated.ts" not in by_file


def test_c15_two_statement_and_aliased_ts_barrels(tmp_path: Path) -> None:
    """C15.3 (TS): 2-statement aliased, default, mixed, and const-alias barrels propagate 2-hop accurately."""
    repo, eidos_dir = _init_repo(tmp_path, "wc_ts_2stmt")
    _write(
        repo / "src/a.ts",
        "export function calc(x: number): number { return x * 2; }\n"
        "export function other(x: number): number { return x + 1; }\n",
    )
    _write(repo / "src/barrel_alias.ts", 'import { calc as c } from "./a";\nexport { c as compute };\n')
    _write(repo / "src/barrel_def.ts", 'import { calc } from "./a";\nexport default calc;\n')
    _write(
        repo / "src/barrel_mixed.ts",
        'import { calc } from "./a";\nexport { calc };\nexport { other } from "./a";\n',
    )
    _write(repo / "src/barrel_const.ts", 'import { calc } from "./a";\nexport const runCalc = calc;\n')

    _write(
        repo / "src/app_alias.ts",
        'import { compute } from "./barrel_alias";\nexport function f1() {\n  return compute(2);\n}\n',
    )
    _write(
        repo / "src/app_def.ts",
        'import myCalc from "./barrel_def";\nexport function f2() {\n  return myCalc(2);\n}\n',
    )
    _write(
        repo / "src/app_mixed.ts",
        'import { calc } from "./barrel_mixed";\nexport function f3() {\n  return calc(2);\n}\n',
    )
    _write(
        repo / "src/app_const.ts",
        'import { runCalc } from "./barrel_const";\nexport function f4() {\n  return runCalc(2);\n}\n',
    )
    _write(
        repo / "src/app_unrelated.ts",
        'import { other } from "./barrel_mixed";\n'
        "function calc(x: number) { return x; }\n"
        "export function f5() { return other(1) + calc(2); }\n",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    _write(repo / "src/a.ts", "export function other(x: number): number { return x + 1; }\n")

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}

    for fname, via in (
        ("src/app_alias.ts", "src/barrel_alias.ts"),
        ("src/app_def.ts", "src/barrel_def.ts"),
        ("src/app_mixed.ts", "src/barrel_mixed.ts"),
        ("src/app_const.ts", "src/barrel_const.ts"),
    ):
        assert fname in by_file, f"Expected {fname} in untouched_consumers: {by_file}"
        assert by_file[fname]["symbols"] == ["calc"]
        assert by_file[fname]["via"] == via
        assert "symbol_removed" in by_file[fname]["change_kinds"]
        assert by_file[fname]["line"] == 3

    assert "src/app_unrelated.ts" not in by_file


def test_c15_aliased_barrels_python_and_rust(tmp_path: Path) -> None:
    """C15.3 (Python & Rust): `from .core import compute as run_calc` and `pub use sub::compute_total as calc_total;` catch 2-hop consumers."""
    # 1. Python aliased barrel
    py_repo, py_eidos = _init_repo(tmp_path, "wc_py_alias", runtime="Python 3.12", source_path="pkg")
    _write(
        py_eidos / "architecture/containers/app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path:\n  - pkg\n  - app.py\n  - unrelated.py\n---\n# App\n",
    )
    _write(
        py_repo / "pkg/core.py",
        "def compute(x: int) -> int:\n    return x * 2\n\ndef stay_fn() -> int:\n    return 1\n",
    )
    _write(
        py_repo / "pkg/__init__.py",
        "from .core import compute as run_calc\nfrom .core import stay_fn\n",
    )
    _write(py_repo / "app.py", "from pkg import run_calc\n\ndef main() -> int:\n    return run_calc(3)\n")
    _write(
        py_repo / "unrelated.py",
        "from pkg import stay_fn\n\ndef compute(x: int) -> int:\n    return x\n\ndef main() -> int:\n    return stay_fn() + compute(1)\n",
    )
    _git(py_repo, "add", "-A")
    _git(py_repo, "commit", "-qm", "baseline")

    _write(py_repo / "pkg/core.py", "def stay_fn() -> int:\n    return 1\n")
    py_dr = detect_drift(repo_root=py_repo, eidos_dir=py_eidos, uncommitted=True)
    py_by_file = {c["file"]: c for c in py_dr.untouched_consumers}
    assert "app.py" in py_by_file
    assert py_by_file["app.py"]["symbols"] == ["compute"]
    assert py_by_file["app.py"]["via"] == "pkg/__init__.py"
    assert "symbol_removed" in py_by_file["app.py"]["change_kinds"]
    assert "unrelated.py" not in py_by_file

    # 2. Rust aliased barrel (direct & scoped use list)
    rs_repo, rs_eidos = _init_repo(tmp_path, "wc_rs_alias", runtime="Rust 1.80", source_path="src")
    _write(rs_repo / "Cargo.toml", '[package]\nname = "calc"\nversion = "0.1.0"\nedition = "2021"\n')
    _write(
        rs_repo / "src/sub.rs",
        "pub fn compute_total(x: i32) -> i32 { x * 2 }\n"
        "pub fn alpha(x: i32) -> i32 { x + 1 }\n"
        "pub fn stay() -> i32 { 0 }\n",
    )
    _write(
        rs_repo / "src/lib.rs",
        "mod sub;\n"
        "pub mod consumer;\n"
        "pub mod beta_consumer;\n"
        "pub mod unrelated;\n"
        "pub use sub::compute_total as calc_total;\n"
        "pub use sub::{alpha as beta, stay};\n",
    )
    _write(rs_repo / "src/consumer.rs", "use crate::calc_total;\npub fn go() -> i32 { calc_total(3) }\n")
    _write(rs_repo / "src/beta_consumer.rs", "use crate::beta;\npub fn go_beta() -> i32 { beta(4) }\n")
    _write(
        rs_repo / "src/unrelated.rs",
        "use crate::stay;\nfn compute_total(x: i32) -> i32 { x }\npub fn go_u() -> i32 { stay() + compute_total(1) }\n",
    )
    _git(rs_repo, "add", "-A")
    _git(rs_repo, "commit", "-qm", "baseline")

    _write(rs_repo / "src/sub.rs", "pub fn stay() -> i32 { 0 }\n")
    rs_dr = detect_drift(repo_root=rs_repo, eidos_dir=rs_eidos, uncommitted=True)
    rs_by_file = {c["file"]: c for c in rs_dr.untouched_consumers}
    assert "src/consumer.rs" in rs_by_file
    assert rs_by_file["src/consumer.rs"]["symbols"] == ["compute_total"]
    assert rs_by_file["src/consumer.rs"]["via"] == "src/lib.rs"
    assert "src/beta_consumer.rs" in rs_by_file
    assert rs_by_file["src/beta_consumer.rs"]["symbols"] == ["alpha"]
    assert rs_by_file["src/beta_consumer.rs"]["via"] == "src/lib.rs"
    assert "src/unrelated.rs" not in rs_by_file

    # Unit checks for _extract_py_rs_reexport_aliases edge cases
    py_aliases, py_unaliased = _extract_py_rs_reexport_aliases(
        "import pkg.mod as mod_alias\nfrom .a import foo as f, bar\nalias_bar = bar\n",
        ".py",
    )
    assert py_aliases == {"mod": {"mod_alias"}, "foo": {"f"}, "bar": {"alias_bar"}}
    assert "bar" in py_unaliased
    rs_aliases, rs_unaliased = _extract_py_rs_reexport_aliases(
        "pub use crate::sub::{self as sub_mod, item as item_alias, plain};\npub(self) use crate::priv::hidden as h;\n",
        ".rs",
    )
    assert rs_aliases == {"sub": {"sub_mod"}, "item": {"item_alias"}}
    assert "plain" in rs_unaliased


# =============================================================================
# C16: Same-package / same-namespace consumers (Go, Java, C#) & TS namespace
# =============================================================================


def test_c16_same_package_same_namespace_consumers_go_java_csharp(tmp_path: Path) -> None:
    """C16.1: Go same-dir package, Java same-package, and C# same-namespace siblings are flagged iff they use the changed symbol."""
    # 1. Go
    go_repo, go_eidos = _init_repo(tmp_path, "wc_go_same_pkg", runtime="Go 1.22", source_path="src")
    _write(go_repo / "go.mod", "module example.com/demo\n\ngo 1.22\n")
    _write(
        go_repo / "src/pkg/helper.go",
        "package pkg\n\nfunc ComputeTotal(x int) int {\n\treturn x * 2\n}\n\nfunc KeepVal() int {\n\treturn 1\n}\n",
    )
    _write(
        go_repo / "src/pkg/caller.go",
        "package pkg\n\nfunc RunCaller() int {\n\treturn ComputeTotal(3)\n}\n",
    )
    _write(
        go_repo / "src/pkg/unrelated.go",
        "package pkg\n\n// ComputeTotal mentioned only in comment\nfunc RunOther() int {\n\treturn KeepVal()\n}\n",
    )
    _git(go_repo, "add", "-A")
    _git(go_repo, "commit", "-qm", "baseline")

    _write(go_repo / "src/pkg/helper.go", "package pkg\n\nfunc KeepVal() int {\n\treturn 1\n}\n")
    go_dr = detect_drift(repo_root=go_repo, eidos_dir=go_eidos, uncommitted=True)
    go_by_file = {c["file"]: c for c in go_dr.untouched_consumers}
    assert "src/pkg/caller.go" in go_by_file
    assert go_by_file["src/pkg/caller.go"]["symbols"] == ["ComputeTotal"]
    assert "symbol_removed" in go_by_file["src/pkg/caller.go"]["change_kinds"]
    assert go_by_file["src/pkg/caller.go"]["line"] == 4
    assert "src/pkg/unrelated.go" not in go_by_file

    # Go file deletion in same package
    (go_repo / "src/pkg/helper.go").unlink()
    go_del_dr = detect_drift(repo_root=go_repo, eidos_dir=go_eidos, uncommitted=True)
    go_del_by_file = {c["file"]: c for c in go_del_dr.untouched_consumers}
    assert "src/pkg/caller.go" in go_del_by_file
    assert "file_deleted" in go_del_by_file["src/pkg/caller.go"]["change_kinds"]
    assert "ComputeTotal" in go_del_by_file["src/pkg/caller.go"]["symbols"]

    # 2. Java
    java_repo, java_eidos = _init_repo(tmp_path, "wc_java_same_pkg", runtime="Java 21", source_path="src")
    _write(
        java_repo / "src/com/app/Calc.java",
        "package com.app;\n\npublic class Calc {\n"
        "  public static int computeTotal(int x) { return x * 2; }\n"
        "  public static int keepVal() { return 1; }\n"
        "}\n",
    )
    _write(
        java_repo / "src/com/app/Main.java",
        "package com.app;\n\npublic class Main {\n  public int run() {\n    return Calc.computeTotal(3);\n  }\n}\n",
    )
    _write(
        java_repo / "src/com/app/Other.java",
        "package com.app;\n\npublic class Other {\n"
        "  // computeTotal in comment only\n"
        "  public int run() { return Calc.keepVal(); }\n"
        "}\n",
    )
    _git(java_repo, "add", "-A")
    _git(java_repo, "commit", "-qm", "baseline")

    _write(
        java_repo / "src/com/app/Calc.java",
        "package com.app;\n\npublic class Calc {\n  public static int keepVal() { return 1; }\n}\n",
    )
    java_dr = detect_drift(repo_root=java_repo, eidos_dir=java_eidos, uncommitted=True)
    java_by_file = {c["file"]: c for c in java_dr.untouched_consumers}
    assert "src/com/app/Main.java" in java_by_file
    assert java_by_file["src/com/app/Main.java"]["symbols"] == ["Calc.computeTotal"]
    assert "symbol_removed" in java_by_file["src/com/app/Main.java"]["change_kinds"]
    assert "src/com/app/Other.java" not in java_by_file

    # 3. C#
    cs_repo, cs_eidos = _init_repo(tmp_path, "wc_cs_same_ns", runtime=".NET 8", source_path="src")
    _write(
        cs_repo / "src/Core/Calc.cs",
        "namespace App.Core;\n\npublic static class Calc {\n"
        "  public static int ComputeTotal(int x) => x * 2;\n"
        "  public static int KeepVal() => 1;\n"
        "}\n",
    )
    _write(
        cs_repo / "src/Core/Main.cs",
        "namespace App.Core;\n\npublic class Main {\n  public int Run() {\n    return Calc.ComputeTotal(3);\n  }\n}\n",
    )
    _write(
        cs_repo / "src/Core/Other.cs",
        "namespace App.Core;\n\npublic class Other {\n"
        "  // ComputeTotal in comment only\n"
        "  public int Run() => Calc.KeepVal();\n"
        "}\n",
    )
    _git(cs_repo, "add", "-A")
    _git(cs_repo, "commit", "-qm", "baseline")

    _write(
        cs_repo / "src/Core/Calc.cs",
        "namespace App.Core;\n\npublic static class Calc {\n  public static int KeepVal() => 1;\n}\n",
    )
    cs_dr = detect_drift(repo_root=cs_repo, eidos_dir=cs_eidos, uncommitted=True)
    cs_by_file = {c["file"]: c for c in cs_dr.untouched_consumers}
    assert "src/Core/Main.cs" in cs_by_file
    assert cs_by_file["src/Core/Main.cs"]["symbols"] == ["Calc.ComputeTotal"]
    assert "symbol_removed" in cs_by_file["src/Core/Main.cs"]["change_kinds"]
    assert "src/Core/Other.cs" not in cs_by_file


def test_c16_ts_namespace_and_default_consumers_helpers() -> None:
    """C16.2: Verify consumers-side TS namespace alias/removal/body matching and 2-stmt default/namespace parsing."""
    parsed = _parse_js_ts_file_imports(
        'import { calc as c } from "./a";\n'
        "export { c as compute };\n"
        'import * as rawNs from "./b";\n'
        "export { rawNs as utils };\n"
        'export * as directNs from "./c";\n'
        'import defFn from "./d";\n'
        "export default (defFn);\n",
        ".ts",
    )
    assert parsed is not None
    assert parsed["./a"].reexported == {"calc": {"compute"}}
    assert parsed["./b"].namespace_exports == {"utils"}
    assert parsed["./c"].namespace_exports == {"directNs"}
    assert parsed["./d"].reexported == {"default": {"default"}}

    # Aliased namespace parent member removal maps AuthKit.verifyToken -> Auth.verifyToken
    from eidos.core.index.ast_diff import PublicSymbolDiff

    old_ns = (
        "namespace AuthKit {\n"
        "  export function verifyToken(t: string): boolean { return t.length > 0; }\n"
        "  export function keepMe(): number { return 1; }\n"
        "}\n"
        "export { AuthKit as Auth };\n"
    )
    new_ns = "namespace AuthKit {\n  export function keepMe(): number { return 1; }\n}\nexport { AuthKit as Auth };\n"
    smap = _SymbolMapCache({"src/mod.ts": (old_ns, new_ns)})
    fake_diff = PublicSymbolDiff(removed=[("function", "AuthKit", "verifyToken")])
    summary = _extract_file_change_summary("src/mod.ts", old_ns, new_ns, smap=smap, symbol_diff=fake_diff)
    assert "Auth.verifyToken" in summary.symbol_kinds
    assert "symbol_removed" in summary.symbol_kinds["Auth.verifyToken"]

    # Anonymous default signature change & removal summary
    old_def = "export default function(x: number): number { return x; }\n"
    new_def = "export default function(x: number, y: string): string { return y; }\n"
    smap_def = _SymbolMapCache({"src/anon.ts": (old_def, new_def)})
    fake_def_diff = PublicSymbolDiff(changed=[("default", "", "default")])
    def_sum = _extract_file_change_summary("src/anon.ts", old_def, new_def, smap=smap_def, symbol_diff=fake_def_diff)
    assert def_sum.symbol_kinds.get("default") == {"signature_changed"}


def test_c16_ts_export_namespace_and_anon_default_e2e(tmp_path: Path) -> None:
    """C16.2 E2E: TS `export namespace AuthKit` rename/member removal and anonymous `export default` edits/removals flag consumers accurately."""
    repo, eidos_dir = _init_repo(tmp_path, "wc_ts_ns_e2e")
    _write(
        repo / "src/mod.ts",
        "export namespace AuthKit {\n"
        "  export function verifyToken(t: string): boolean { return t.length > 0; }\n"
        "  export function keepMe(): number { return 1; }\n"
        "}\n"
        "export function otherFn(): number { return 0; }\n",
    )
    _write(
        repo / "src/anon.ts",
        "export default function(x: number): number { return x; }\nexport function keep(): number { return 1; }\n",
    )
    _write(
        repo / "src/app.ts",
        'import { AuthKit } from "./mod";\nexport function check(t: string) {\n  return AuthKit.verifyToken(t);\n}\n',
    )
    _write(
        repo / "src/keep_ns.ts",
        'import { AuthKit } from "./mod";\nexport function runKeep() {\n  return AuthKit.keepMe();\n}\n',
    )
    _write(
        repo / "src/unrelated.ts",
        'import { otherFn } from "./mod";\n'
        "function verifyToken(t: string) { return t.length > 0; }\n"
        'export function runOther() { return otherFn() + (verifyToken("x") ? 1 : 0); }\n',
    )
    _write(
        repo / "src/anon_app.ts",
        'import myAnon from "./anon";\nexport function runAnon() {\n  return myAnon(1);\n}\n',
    )
    _write(
        repo / "src/anon_unrel.ts",
        'import { keep } from "./anon";\nexport function runAnonKeep(x: number) {\n'
        "  switch (x) { default: return keep(); }\n}\n",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    # 1. Remove verifyToken member from AuthKit + change anonymous default signature
    _write(
        repo / "src/mod.ts",
        "export namespace AuthKit {\n"
        "  export function keepMe(): number { return 1; }\n"
        "}\n"
        "export function otherFn(): number { return 0; }\n",
    )
    _write(
        repo / "src/anon.ts",
        "export default function(x: number, y: string): string { return y; }\n"
        "export function keep(): number { return 1; }\n",
    )
    dr1 = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by1 = {c["file"]: c for c in dr1.untouched_consumers}
    assert "src/app.ts" in by1
    assert by1["src/app.ts"]["symbols"] == ["AuthKit.verifyToken"]
    assert "symbol_removed" in by1["src/app.ts"]["change_kinds"]
    assert by1["src/app.ts"]["line"] == 3
    assert "src/keep_ns.ts" not in by1
    assert "src/unrelated.ts" not in by1
    assert "src/anon_app.ts" in by1
    assert by1["src/anon_app.ts"]["symbols"] == ["default"]
    assert "signature_changed" in by1["src/anon_app.ts"]["change_kinds"]
    assert by1["src/anon_app.ts"]["line"] == 3
    assert "src/anon_unrel.ts" not in by1

    # 2. Rename AuthKit -> AuthV2 + remove anonymous default
    _write(
        repo / "src/mod.ts",
        "export namespace AuthV2 {\n"
        "  export function verifyToken(t: string): boolean { return t.length > 0; }\n"
        "  export function keepMe(): number { return 1; }\n"
        "}\n"
        "export function otherFn(): number { return 0; }\n",
    )
    _write(repo / "src/anon.ts", "export function keep(): number { return 1; }\n")
    dr2 = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by2 = {c["file"]: c for c in dr2.untouched_consumers}
    assert "src/app.ts" in by2
    assert "AuthKit" in by2["src/app.ts"]["symbols"]
    assert "symbol_removed" in by2["src/app.ts"]["change_kinds"]
    assert "src/keep_ns.ts" in by2
    assert "AuthKit" in by2["src/keep_ns.ts"]["symbols"]
    assert "src/unrelated.ts" not in by2
    assert "src/anon_app.ts" in by2
    assert by2["src/anon_app.ts"]["symbols"] == ["default"]
    assert "symbol_removed" in by2["src/anon_app.ts"]["change_kinds"]
    assert "src/anon_unrel.ts" not in by2


# =============================================================================
# C18: Polyglot ## Public Surface extractor parity (TS, Java, Python, Go)
# =============================================================================


def test_c18_public_surface_typescript_declare_const_enum_and_readonly(tmp_path: Path) -> None:
    """C18.1 (TS): catch phantom `export declare function`, accept `export const enum` members and `readonly` class/ctor/interface fields."""
    assert int(PUBLIC_SURFACE_EXTRACTOR_VERSION) >= 13
    repo, eidos_dir = _init_repo(tmp_path, "c18_ts")
    _write(
        repo / "src/store.ts",
        "export declare function realDeclareFn(x: number): void;\n"
        "export const enum Color { Red = 1, Blue }\n"
        "const enum InternalColor { Hidden = 1 }\n"
        "export interface StoreConfig {\n"
        "  readonly host: string;\n"
        "  port?: number;\n"
        "}\n"
        "export class Store {\n"
        "  readonly count: number = 0;\n"
        "  private secretField = 1;\n"
        "  protected protField = 2;\n"
        "  #hashField = 3;\n"
        "  constructor(public readonly id: string, private hiddenParam: number) {}\n"
        "}\n",
    )

    valid_spec = _write(
        eidos_dir / "architecture/containers/cnt-valid.md",
        "---\ntype: tech/container\nid: CNT-TS-VALID\ntitle: TS Valid\nstatus: active\n"
        "container_type: library\nruntime: TypeScript 5\nsource_path: src/store.ts\n---\n"
        "# TS Valid\n\n## Public Surface\n\n"
        "- `export declare function realDeclareFn(x: number): void` — ambient decl\n"
        "- `Color.Red` — const enum assignment\n"
        "- `Color.Blue` — const enum member\n"
        "- `Store.count` — readonly class field\n"
        "- `Store.id` — public readonly constructor property\n"
        "- `StoreConfig.host` — readonly interface property\n",
    )
    assert _validate_surface(repo, eidos_dir, valid_spec).broken_references == []

    drift_spec = _write(
        eidos_dir / "architecture/containers/cnt-drift.md",
        "---\ntype: tech/container\nid: CNT-TS-DRIFT\ntitle: TS Drift\nstatus: active\n"
        "container_type: library\nruntime: TypeScript 5\nsource_path: src/store.ts\n---\n"
        "# TS Drift\n\n## Public Surface\n\n"
        "- `export declare function phantomFn(x: number): void` — nonexistent ambient fn\n"
        "- `Color.Ghost` — missing enum member\n"
        "- `InternalColor.Hidden` — non-exported enum on container\n"
        "- `Store.secretField` — private field\n"
        "- `Store.protField` — protected field\n"
        "- `Store.hiddenParam` — private ctor param\n"
        "Prose calls `export declare function prosePhantom(a: string): void`.\n",
    )
    broken = "\n".join(_validate_surface(repo, eidos_dir, drift_spec).broken_references)
    for missing in (
        "phantomFn",
        "prosePhantom",
        "Color.Ghost",
        "InternalColor.Hidden",
        "Store.secretField",
        "Store.protField",
        "Store.hiddenParam",
    ):
        assert missing in broken, f"Expected '{missing}' in broken_references, got:\n{broken}"

    # Non-exported enum is allowed on CMP-* component specs
    cmp_spec = _write(
        eidos_dir / "architecture/components/cmp-internal.md",
        "---\ntype: tech/component\nid: CMP-TS-INT\ntitle: TS Internal\nstatus: active\n"
        "container: CNT-APP\nsource_path: src/store.ts\n---\n"
        "# TS Internal\n\n## Public Surface\n\n- `InternalColor.Hidden` — internal enum\n",
    )
    assert _validate_surface(repo, eidos_dir, cmp_spec).broken_references == []


def test_c18_public_surface_java_generics_enums_and_static_final(tmp_path: Path) -> None:
    """C18.2 (Java): catch phantom generic methods (`public <T> T ...` and `<T> T ...`), accept enum constants, static final fields, and records."""
    repo, eidos_dir = _init_repo(tmp_path, "c18_java", runtime="Java 21", source_path="src")
    _write(
        repo / "src/OrderService.java",
        "public class OrderService {\n"
        "  public static final int MAX_ITEMS = 10;\n"
        "  private static final int SECRET_LIMIT = 99;\n"
        "  public <T> T parse(Object raw) { return null; }\n"
        "}\n"
        "public enum OrderStatus {\n"
        "  OPEN, CLOSED;\n"
        "  public static final int DEFAULT_CODE = 1;\n"
        "}\n"
        "public interface Limits {\n"
        "  int MAX_RETRIES = 3;\n"
        "}\n"
        "public record Money(long amount, String currency) {}\n",
    )

    valid_spec = _write(
        eidos_dir / "architecture/containers/cnt-java-ok.md",
        "---\ntype: tech/container\nid: CNT-JAVA-OK\ntitle: Java Valid\nstatus: active\n"
        "container_type: library\nruntime: Java 21\nsource_path: src/OrderService.java\n---\n"
        "# Java Valid\n\n## Public Surface\n\n"
        "- `public <T> T parse(Object raw)` — real generic method\n"
        "- `OrderStatus.OPEN` — enum constant\n"
        "- `OrderStatus.DEFAULT_CODE` — enum static final field\n"
        "- `OrderService.MAX_ITEMS` — public static final constant\n"
        "- `Limits.MAX_RETRIES` — interface constant\n"
        "- `Money.amount` — record component\n"
        'Ignored placeholders: `<div>`, `<path>`, `<a href="x">foo()</a>`.\n',
    )
    assert _validate_surface(repo, eidos_dir, valid_spec).broken_references == []

    drift_spec = _write(
        eidos_dir / "architecture/containers/cnt-java-drift.md",
        "---\ntype: tech/container\nid: CNT-JAVA-DRIFT\ntitle: Java Drift\nstatus: active\n"
        "container_type: library\nruntime: Java 21\nsource_path: src/OrderService.java\n---\n"
        "# Java Drift\n\n## Public Surface\n\n"
        "- `public <T> T nonexistentGeneric(Object raw)` — phantom generic\n"
        "- `<K, V extends Comparable<V>> Map<K, V> nonexistentBareGeneric(K k)` — bare phantom generic\n"
        "- `OrderStatus.GHOST` — missing enum constant\n"
        "- `OrderService.SECRET_LIMIT` — private constant\n",
    )
    broken = "\n".join(_validate_surface(repo, eidos_dir, drift_spec).broken_references)
    for missing in ("nonexistentGeneric", "nonexistentBareGeneric", "OrderStatus.GHOST", "OrderService.SECRET_LIMIT"):
        assert missing in broken, f"Expected '{missing}' in broken_references, got:\n{broken}"


def test_c18_public_surface_python_nested_classes_and_tuple_unpacking(tmp_path: Path) -> None:
    """C18.3 (Python): recognize nested `Outer.Inner` classes/members and tuple/list/starred module constants."""
    repo, eidos_dir = _init_repo(tmp_path, "c18_py", runtime="Python 3.12", source_path="src")
    _write(
        repo / "src/mod.py",
        "A, B = 1, 2\n"
        "(C, (D, E)) = (3, (4, 5))\n"
        "[F, G] = [6, 7]\n"
        "H, *REST = [8, 9, 10]\n"
        "_PRIV, PUB = 0, 1\n\n"
        "class BaseMixin:\n"
        "    def inherited_ok(self) -> bool:\n"
        "        return True\n\n"
        "class Outer:\n"
        "    X, Y = 10, 20\n"
        "    class Inner(BaseMixin):\n"
        "        VALUE = 42\n"
        "        class Deep:\n"
        "            FLAG = True\n"
        "        def __init__(self) -> None:\n"
        "            self.left, self.right = 1, 2\n"
        "        def run(self) -> int:\n"
        "            return self.VALUE\n"
        "    class _PrivateInner:\n"
        "        pass\n\n"
        "class OuterB:\n"
        "    class Inner:\n"
        "        def only_in_b(self) -> int:\n"
        "            return 9\n",
    )

    valid_spec = _write(
        eidos_dir / "architecture/containers/cnt-py-ok.md",
        "---\ntype: tech/container\nid: CNT-PY-OK\ntitle: Py Valid\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src/mod.py\n---\n"
        "# Py Valid\n\n## Public Surface\n\n"
        "- `A`, `B`, `C`, `D`, `E`, `F`, `G`, `H`, `REST`, `PUB` — unpacked constants\n"
        "- `Outer.X`, `Outer.Y` — class unpacked constants\n"
        "- `Outer.Inner` — nested class\n"
        "- `Outer.Inner.VALUE` — nested class attribute\n"
        "- `Outer.Inner.run()` — nested class method\n"
        "- `Outer.Inner.left`, `Outer.Inner.right` — unpacked self attributes\n"
        "- `Outer.Inner.inherited_ok()` — inherited method on nested class\n"
        "- `Outer.Inner.Deep` — 3-level nested class\n"
        "- `Outer.Inner.Deep.FLAG` — 3-level nested attribute\n",
    )
    assert _validate_surface(repo, eidos_dir, valid_spec).broken_references == []

    drift_spec = _write(
        eidos_dir / "architecture/containers/cnt-py-drift.md",
        "---\ntype: tech/container\nid: CNT-PY-DRIFT\ntitle: Py Drift\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src/mod.py\n---\n"
        "# Py Drift\n\n## Public Surface\n\n"
        "- `_PRIV` — private unpacked const\n"
        "- `Outer._PrivateInner` — private nested class\n"
        "- `Outer.Ghost` — missing nested class\n"
        "- `Outer.Inner.only_in_b()` — member from different OuterB.Inner\n",
    )
    broken = "\n".join(_validate_surface(repo, eidos_dir, drift_spec).broken_references)
    for missing in ("_PRIV", "Outer._PrivateInner", "Outer.Ghost", "Outer.Inner.only_in_b"):
        assert missing in broken, f"Expected '{missing}' in broken_references, got:\n{broken}"


def test_c18_public_surface_go_struct_fields_and_embedded_promoted_methods(tmp_path: Path) -> None:
    """C18.4 (Go): recognize exported struct fields and embedded promoted methods/fields without comment/string spoofing."""
    # Pure AST base extraction + spoofing check
    assert (
        extract_polyglot_base_classes('// type Fake struct { Ghost }\nconst s = "type Str struct { Base }"\n', ".go")
        == {}
    )
    go_bases = extract_polyglot_base_classes(
        "package srv\n"
        "type Reader interface { Read(p []byte) (int, error) }\n"
        "type ReadCloser interface { Reader; Close() error }\n"
        "type Gen[T any] struct { Val T }\n"
        "type Server struct { *Base; Closer; *pkg.Embedded; Gen[int]; Addr string; port int }\n",
        ".go",
    )
    assert go_bases["ReadCloser"] == {"Reader"}
    assert go_bases["Server"] == {"Base", "Closer", "Embedded", "Gen"}

    repo, eidos_dir = _init_repo(tmp_path, "c18_go", runtime="Go 1.22", source_path="src")
    _write(
        repo / "src/server.go",
        "package srv\n\n"
        "type Reader interface {\n\tRead(p []byte) (int, error)\n}\n"
        "type ReadCloser interface {\n\tReader\n\tClose() error\n}\n"
        "type Base struct {\n\tID string\n}\n"
        "func (b *Base) Close() error { return nil }\n"
        "type Server struct {\n"
        "\t*Base\n"
        "\tAddr string\n"
        "\tHost, Path string\n"
        "\tport int\n"
        "}\n"
        "type EdgeServer struct {\n"
        "\t*Server\n"
        "}\n",
    )

    valid_spec = _write(
        eidos_dir / "architecture/containers/cnt-go-ok.md",
        "---\ntype: tech/container\nid: CNT-GO-OK\ntitle: Go Valid\nstatus: active\n"
        "container_type: library\nruntime: Go 1.22\nsource_path: src/server.go\n---\n"
        "# Go Valid\n\n## Public Surface\n\n"
        "- `Server.Addr` — exported struct field\n"
        "- `Server.Host` — multi-name exported field\n"
        "- `Server.Path` — multi-name exported field\n"
        "- `Server.Base` — exported embedded field\n"
        "- `Server.Close()` — promoted method from embedded `*Base`\n"
        "- `Server.ID` — promoted field from embedded `*Base`\n"
        "- `EdgeServer.Close()` — 2-level promoted method\n"
        "- `ReadCloser.Read()` — embedded interface promoted method\n",
    )
    assert _validate_surface(repo, eidos_dir, valid_spec).broken_references == []

    drift_spec = _write(
        eidos_dir / "architecture/containers/cnt-go-drift.md",
        "---\ntype: tech/container\nid: CNT-GO-DRIFT\ntitle: Go Drift\nstatus: active\n"
        "container_type: library\nruntime: Go 1.22\nsource_path: src/server.go\n---\n"
        "# Go Drift\n\n## Public Surface\n\n"
        "- `Server.port` — unexported lowercase field\n"
        "- `Server.Ghost` — nonexistent field\n",
    )
    broken = "\n".join(_validate_surface(repo, eidos_dir, drift_spec).broken_references)
    assert "Server.port" in broken
    assert "Server.Ghost" in broken


def test_c15_c16_c18_additional_edge_cases(tmp_path: Path) -> None:
    """Cover Rust crate/self/super wildcards, Python conditional/absolute/wildcard+alias barrels, Go pkg isolation, and TS/Java/Python surface edge cases."""
    from eidos.core.spec.surface_extract import _strip_leading_angle_type_params

    # 1. _strip_leading_angle_type_params boundary cases
    assert _strip_leading_angle_type_params("plain") == ""
    assert _strip_leading_angle_type_params("<T unclosed") == ""
    assert _strip_leading_angle_type_params('<div class="x">f()</div>') == ""
    assert _strip_leading_angle_type_params("<T> T run(Object raw)") == "T run(Object raw)"

    # 2. TS/Java/Python surface edge cases (ambient const enum with string key, function-local class, Java private nested class, Python __all__ filtering)
    repo, eidos_dir = _init_repo(tmp_path, "edge_surface")
    _write(
        repo / "src/extra.ts",
        'export declare const enum Flags { "Read" = 1, Write = 2 }\n'
        "export class Box {\n"
        "  constructor(plainParam: string, public readonly tag: string) {}\n"
        "}\n"
        "export function helper(): void {\n"
        "  enum LocalEnum { Skip = 1 }\n"
        "  class LocalCls { readonly x = 1; }\n"
        "  interface LocalIface { y: number; }\n"
        "}\n",
    )
    ts_spec = _write(
        eidos_dir / "architecture/containers/cnt-extra-ts.md",
        "---\ntype: tech/container\nid: CNT-EXTRA-TS\ntitle: Extra TS\nstatus: active\n"
        "container_type: library\nruntime: TypeScript 5\nsource_path: src/extra.ts\n---\n"
        "# Extra TS\n\n## Public Surface\n\n"
        "- `Flags.Read` — string enum member\n"
        "- `Flags.Write` — enum member\n"
        "- `Box.tag` — public readonly ctor property\n"
        "- `Box.plainParam` — non-property ctor param (must fail)\n"
        "- `LocalCls.x` — function-local class (must fail)\n",
    )
    ts_broken = "\n".join(_validate_surface(repo, eidos_dir, ts_spec).broken_references)
    assert "Flags.Read" not in ts_broken
    assert "Box.tag" not in ts_broken
    assert "Box.plainParam" in ts_broken
    assert "LocalCls.x" in ts_broken

    _write(
        repo / "src/Nested.java",
        "public class OuterJava {\n"
        "  private static class HiddenNested {\n"
        "    public static final int SECRET = 1;\n"
        "  }\n"
        "  public void run() {\n"
        "    class LocalJava { public int v = 1; }\n"
        "  }\n"
        "}\n",
    )
    java_spec = _write(
        eidos_dir / "architecture/containers/cnt-extra-java.md",
        "---\ntype: tech/container\nid: CNT-EXTRA-JAVA\ntitle: Extra Java\nstatus: active\n"
        "container_type: library\nruntime: Java 21\nsource_path: src/Nested.java\n---\n"
        "# Extra Java\n\n## Public Surface\n\n"
        "- `HiddenNested.SECRET` — inside private enclosing class\n"
        "- `LocalJava.v` — method-local class\n",
    )
    j_broken = "\n".join(_validate_surface(repo, eidos_dir, java_spec).broken_references)
    assert "HiddenNested.SECRET" in j_broken
    assert "LocalJava.v" in j_broken

    _write(
        repo / "src/all_nested.py",
        '__all__ = ["Allowed"]\n'
        "class Allowed:\n"
        "    def __init__(self) -> None:\n"
        "        self.head, *self.tail = [1, 2, 3]\n"
        "class Excluded:\n"
        "    class Inner:\n"
        "        VAL = 1\n",
    )
    py_spec = _write(
        eidos_dir / "architecture/containers/cnt-extra-py.md",
        "---\ntype: tech/container\nid: CNT-EXTRA-PY\ntitle: Extra Py\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src/all_nested.py\n---\n"
        "# Extra Py\n\n## Public Surface\n\n"
        "- `Allowed.head`, `Allowed.tail` — starred self unpack\n"
        "- `Excluded.Inner` — hidden by __all__\n",
    )
    py_broken = "\n".join(_validate_surface(repo, eidos_dir, py_spec).broken_references)
    assert "Allowed.head" not in py_broken
    assert "Allowed.tail" not in py_broken
    assert "Excluded.Inner" in py_broken

    # 3. Direct JS/TS 2-stmt namespace default & const alias parsing + Python conditional/Rust self+unaliased aliases
    parsed = _parse_js_ts_file_imports(
        'import * as nsA from "./a";\nexport default nsA;\nimport * as nsB from "./b";\nexport const aliasB = nsB;\n',
        ".ts",
    )
    assert parsed is not None
    assert parsed["./a"].namespace_exports == {"default"}
    assert parsed["./b"].namespace_exports == {"aliasB"}

    py_al, py_un = _extract_py_rs_reexport_aliases(
        "if True:\n    from .core import alpha as a_alias\n"
        "try:\n    from .extra import beta as b_alias, gamma\nexcept ImportError:\n    pass\n",
        ".py",
    )
    assert py_al == {"alpha": {"a_alias"}, "beta": {"b_alias"}}
    assert "gamma" in py_un

    rs_al, rs_un = _extract_py_rs_reexport_aliases(
        "pub use crate::sub::{self, item as item, other as other_alias};\npub use crate::sub::direct;\n",
        ".rs",
    )
    assert rs_al == {"other": {"other_alias"}}
    assert {"sub", "item", "direct"} <= rs_un

    # 4. Python absolute wildcard + deleted target + Rust crate::/self::/super:: wildcard expansion & Go diff-pkg isolation
    wc_repo, _wc_eidos = _init_repo(tmp_path, "wc_extra_expand", runtime="Python 3.12", source_path="pkg")
    _write(wc_repo / "pkg/abs_core.py", "def abs_fn() -> int:\n    return 1\n")
    _write(wc_repo / "pkg/sub_mod.py", "def sub_fn() -> int:\n    return 2\n")
    _write(wc_repo / "pkg/mid/__init__.py", "from ..sub_mod import *\n")
    old_init = "from pkg.abs_core import *\nfrom .mid import *\n"
    new_init = "def only_stay() -> int:\n    return 0\n"
    smap_py = _SymbolMapCache(
        {"pkg/__init__.py": (old_init, new_init), "pkg/abs_core.py": ("def abs_fn() -> int:\n    return 1\n", None)}
    )
    sum_py = _extract_file_change_summary(
        "pkg/__init__.py",
        old_init,
        new_init,
        smap=smap_py,
        symbol_diff=smap_py.diff("pkg/__init__.py"),
        repo_root=wc_repo,
    )
    assert "abs_fn" in sum_py.symbol_kinds and "sub_fn" in sum_py.symbol_kinds

    # Rust crate::, self::, super:: wildcard removal expansion on disk
    rs_dir = tmp_path / "wc_rs_paths"
    _write(rs_dir / "src/lib.rs", "pub mod sub;\npub mod nested;\n")
    _write(rs_dir / "src/sub.rs", "pub fn from_crate_fn() -> i32 { 1 }\n")
    _write(rs_dir / "src/nested/child.rs", "pub fn from_self_fn() -> i32 { 2 }\n")
    old_nested = "pub mod child;\npub use crate::sub::*;\npub use self::child::*;\npub use super::sub::*;\n"
    new_nested = "pub mod child;\n"
    smap_rs = _SymbolMapCache({"src/nested/mod.rs": (old_nested, new_nested)})
    sum_rs = _extract_file_change_summary(
        "src/nested/mod.rs",
        old_nested,
        new_nested,
        smap=smap_rs,
        symbol_diff=smap_rs.diff("src/nested/mod.rs"),
        repo_root=rs_dir,
    )
    assert "from_crate_fn" in sum_rs.symbol_kinds
    assert "from_self_fn" in sum_rs.symbol_kinds

    # Python wildcard + aliased barrel combo & unaliased+aliased combo E2E
    combo_repo, combo_eidos = _init_repo(tmp_path, "wc_py_combo", runtime="Python 3.12", source_path="pkg")
    _write(
        combo_eidos / "architecture/containers/app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path:\n  - pkg\n  - app_combo.py\n---\n# App\n",
    )
    _write(combo_repo / "pkg/other.py", "def other_fn() -> int:\n    return 1\n")
    _write(combo_repo / "pkg/core.py", "def compute(x: int) -> int:\n    return x * 2\n")
    _write(combo_repo / "pkg/__init__.py", "from .other import *\nfrom .core import compute as run_calc\n")
    _write(combo_repo / "app_combo.py", "from pkg import run_calc\ndef go() -> int:\n    return run_calc(2)\n")
    _git(combo_repo, "add", "-A")
    _git(combo_repo, "commit", "-qm", "baseline")
    _write(combo_repo / "pkg/core.py", "def keep_only() -> int:\n    return 0\n")
    dr_combo = detect_drift(repo_root=combo_repo, eidos_dir=combo_eidos, uncommitted=True)
    assert any(c["file"] == "app_combo.py" and c["symbols"] == ["compute"] for c in dr_combo.untouched_consumers)

    # Go different package name in same dir is NOT falsely flagged
    go_repo, go_eidos = _init_repo(tmp_path, "wc_go_diff_pkg", runtime="Go 1.22", source_path="src")
    _write(go_repo / "go.mod", "module example.com/diffpkg\n\ngo 1.22\n")
    _write(go_repo / "src/pkg/a.go", "package pkg\n\nfunc ComputeTotal(x int) int { return x }\n")
    _write(go_repo / "src/pkg/tool.go", "package main\n\nfunc main() { _ = ComputeTotal(1) }\n")
    _git(go_repo, "add", "-A")
    _git(go_repo, "commit", "-qm", "baseline")
    _write(go_repo / "src/pkg/a.go", "package pkg\n\nfunc Keep() int { return 1 }\n")
    dr_go = detect_drift(repo_root=go_repo, eidos_dir=go_eidos, uncommitted=True)
    assert not any(c["file"] == "src/pkg/tool.go" for c in dr_go.untouched_consumers)
