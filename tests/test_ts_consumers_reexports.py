"""Regression tests for TS/JS non-index re-exports, private helper filtering, and consumer import precision."""

from __future__ import annotations

import subprocess
from pathlib import Path

from eidos.core.index.ast_diff import boundary_symbol_map
from eidos.vcs.consumers import _extract_file_change_summary
from eidos.vcs.drift import detect_drift
from eidos.vcs.structural import _has_effective_structural_diff, _structural_addition_for, _SymbolMapCache


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _init_ts_repo(tmp_path: Path, name: str = "ts_repo") -> tuple[Path, Path]:
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    eidos_dir = repo / "eidos"
    for sub in ("architecture/containers", "architecture/components"):
        (eidos_dir / sub).mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-TS\ntitle: TS Test\nstatus: active\nversion: 1.0.0\n"
        "archetypes:\n  - web-app\n---\n# TS Test\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "web.md").write_text(
        "---\ntype: tech/container\nid: CNT-WEB\ntitle: Web\nstatus: active\n"
        "container_type: web-app\nruntime: TypeScript 5\nsource_path: src\n---\n# Web\n",
        encoding="utf-8",
    )
    return repo, eidos_dir


def test_non_index_ts_js_reexports_boundary_symbol_map_and_aliases() -> None:
    """Bug 2A: boundary_symbol_map extracts explicit JS/TS re-exports on non-index.* files and respects `as` aliases."""
    reexp_src = (
        'export type { StoryCard } from "./types";\n'
        'export { type Author, InternalFoo as PublicFoo } from "./impl";\n'
        'export { default as DefaultCard } from "./card";\n'
        'export * as Helpers from "./helpers";\n'
    )
    for rel_path in (
        "src/lib/queries/story.ts",
        "src/lib/queries/story.tsx",
        "src/lib/queries/story.mts",
        "src/lib/queries/story.cts",
    ):
        bmap = boundary_symbol_map(reexp_src, Path(rel_path))
        assert ("export", "", "StoryCard") in bmap
        assert ("export", "", "Author") in bmap
        assert ("export", "", "PublicFoo") in bmap
        assert ("export", "", "DefaultCard") in bmap
        assert ("export", "", "Helpers") in bmap
        assert all(k[2] != "InternalFoo" for k in bmap), f"InternalFoo leaked into {rel_path}: {bmap}"

    js_reexp_src = (
        'export { InternalFoo as PublicFoo, default as Card } from "./impl.js";\nexport * from "./shared.js";\n'
    )
    for rel_path in ("src/lib/story.js", "src/lib/story.jsx", "src/lib/story.mjs", "src/lib/story.cjs"):
        bmap = boundary_symbol_map(js_reexp_src, Path(rel_path))
        assert ("export", "", "PublicFoo") in bmap
        assert ("export", "", "Card") in bmap
        assert ("export", "", "*:./shared.js") in bmap
        assert all(k[2] != "InternalFoo" for k in bmap)

    # Refactoring local exported interface/type/function/class into re-exports preserves public surface
    old_story = (
        "export interface StoryCard {\n  id: string;\n  title: string;\n}\n"
        "export type Author = { name: string };\n"
        "export function PublicFoo(x: number): number { return x; }\n"
        "export class StoryService {\n  fetchStory(id: string): string { return id; }\n}\n"
    )
    new_story = (
        'export type { StoryCard } from "./types";\n'
        'export { type Author } from "./types";\n'
        'export { InternalFoo as PublicFoo } from "./impl";\n'
        'export { StoryService } from "./service";\n'
    )
    smap = _SymbolMapCache({"src/lib/queries/story.ts": (old_story, new_story)})
    sdiff = smap.diff("src/lib/queries/story.ts")
    assert _has_effective_structural_diff("src/lib/queries/story.ts", smap, sdiff) is False
    assert _structural_addition_for("src/lib/queries/story.ts", smap, symbol_diff=sdiff) is None
    summary = _extract_file_change_summary(
        "src/lib/queries/story.ts", old_story, new_story, smap=smap, symbol_diff=sdiff
    )
    assert summary.symbol_kinds == {}


def test_moving_types_to_reexports_in_non_index_ts_emits_zero_symbol_removed(tmp_path: Path) -> None:
    """Bug 2A E2E: moving StoryCard/Author into ./types.ts with `export type { ... } from` emits zero consumer warnings."""
    repo, eidos_dir = _init_ts_repo(tmp_path, "reexport_e2e")
    (repo / "src" / "lib" / "queries").mkdir(parents=True)
    (repo / "src" / "app").mkdir(parents=True)

    (repo / "src" / "lib" / "queries" / "story.ts").write_text(
        "export interface StoryCard {\n"
        "  id: string;\n"
        "  title: string;\n"
        "}\n"
        "export type Author = { name: string };\n"
        "export function fetchStory(id: string): StoryCard {\n"
        '  return { id, title: "Hello" };\n'
        "}\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "page.tsx").write_text(
        'import { fetchStory, type StoryCard, type Author } from "../lib/queries/story";\n'
        "export function StoryPage(author: Author): StoryCard {\n"
        "  return fetchStory(author.name);\n"
        "}\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    (repo / "src" / "lib" / "queries" / "types.ts").write_text(
        "export interface StoryCard {\n  id: string;\n  title: string;\n}\nexport type Author = { name: string };\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "queries" / "story.ts").write_text(
        'import type { StoryCard } from "./types";\n'
        'export type { StoryCard } from "./types";\n'
        'export { type Author } from "./types";\n'
        "export function fetchStory(id: string): StoryCard {\n"
        '  return { id, title: "Hello" };\n'
        "}\n",
        encoding="utf-8",
    )

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert "src/lib/queries/story.ts" not in dr.structural_code_files
    assert dr.untouched_consumers == []


def test_removing_unexported_ts_helpers_emits_zero_symbol_removed(tmp_path: Path) -> None:
    """Bug 2B: removing or editing unexported JS/TS helpers never flags external consumers, even with matching local names."""
    repo, eidos_dir = _init_ts_repo(tmp_path, "private_helpers_e2e")
    (repo / "src" / "lib").mkdir(parents=True)
    (repo / "src" / "app").mkdir(parents=True)

    (repo / "src" / "lib" / "story.tsx").write_text(
        "type PrivateType = { raw: string };\n"
        "interface PrivateIface { count: number }\n"
        "enum PrivateEnum { Draft, Live }\n"
        "const helperConst = 42;\n"
        "let helperLet = 1;\n"
        "var helperVar = 2;\n"
        "const helperArrow = (s: string) => s.trim();\n"
        "function formatRow(row: PrivateType): string { return helperArrow(row.raw); }\n"
        "class InternalCache {\n"
        "  get(key: string): string { return key; }\n"
        "}\n"
        "export class StoryApi {\n"
        "  private secretHelper(): number { return helperConst; }\n"
        "  public fetchStory(id: string): string { return formatRow({ raw: id }); }\n"
        "}\n"
        "export function keepAlive(): number { return helperConst + helperLet + helperVar; }\n",
        encoding="utf-8",
    )
    # Consumer imports keepAlive via named import AND via namespace import in a second consumer,
    # while both define/call matching local identifiers for every private helper.
    (repo / "src" / "app" / "named_consumer.tsx").write_text(
        'import { keepAlive, StoryApi } from "../lib/story";\n'
        "type PrivateType = { raw: string };\n"
        "interface PrivateIface { count: number }\n"
        "const helperConst = 99;\n"
        "const helperLet = 2;\n"
        "const helperVar = 3;\n"
        "const helperArrow = (x: string) => x;\n"
        "function formatRow(r: PrivateType) { return helperArrow(r.raw); }\n"
        "class InternalCache { get(k: string) { return k; } }\n"
        "export function runNamed() {\n"
        "  const c = new InternalCache();\n"
        "  const api = new StoryApi();\n"
        '  return formatRow({ raw: c.get("a") }) + keepAlive() + helperConst + helperLet + helperVar + api.fetchStory("1");\n'
        "}\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "ns_consumer.tsx").write_text(
        'import * as storyMod from "../lib/story";\n'
        "function formatRow() { return 1; }\n"
        "const helperConst = 10;\n"
        "function secretHelper() { return 2; }\n"
        "export function runNs() {\n"
        "  return storyMod.keepAlive() + formatRow() + helperConst + secretHelper();\n"
        "}\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    # Delete every single private/unexported declaration and private class method while leaving public API intact
    (repo / "src" / "lib" / "story.tsx").write_text(
        "export class StoryApi {\n"
        "  public fetchStory(id: string): string { return id; }\n"
        "}\n"
        "export function keepAlive(): number { return 45; }\n",
        encoding="utf-8",
    )

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    for consumer in dr.untouched_consumers:
        assert "symbol_removed" not in consumer["change_kinds"], f"Unexpected symbol_removed: {consumer}"
        for priv in (
            "formatRow",
            "helperConst",
            "helperLet",
            "helperVar",
            "helperArrow",
            "PrivateType",
            "PrivateIface",
            "PrivateEnum",
            "InternalCache",
            "InternalCache.get",
            "StoryApi.secretHelper",
        ):
            assert priv not in consumer["symbols"], f"Private symbol {priv} leaked into {consumer}"


def test_named_import_precision_alias_namespace_and_case_sensitivity(tmp_path: Path) -> None:
    """Verify INV-DRIFT-TS-CONSUMER-PRECISION (Bug 2B): exported symbol removal flags real importers (named, aliased, namespace, barrel) but not unrelated named importers or case mismatches."""
    repo, eidos_dir = _init_ts_repo(tmp_path, "consumer_precision")
    (repo / "src" / "lib").mkdir(parents=True)
    (repo / "src" / "app").mkdir(parents=True)

    (repo / "src" / "lib" / "story.ts").write_text(
        "export function fetchStory(id: string): string { return id; }\n"
        "export function otherFn(): number { return 1; }\n"
        "export class StoryClient {\n"
        "  loadItem(id: string): string { return id; }\n"
        "  ping(): boolean { return true; }\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "index.ts").write_text(
        'export * from "./story";\n',
        encoding="utf-8",
    )
    # 1. Direct named importer of fetchStory -> MUST be flagged
    (repo / "src" / "app" / "direct.ts").write_text(
        'import { fetchStory } from "../lib/story";\nexport function runDirect() { return fetchStory("1"); }\n',
        encoding="utf-8",
    )
    # 2. Aliased named importer of fetchStory -> MUST be flagged with call line of alias
    (repo / "src" / "app" / "aliased.ts").write_text(
        'import { fetchStory as loadStory } from "../lib/story";\n'
        "export function runAliased() {\n"
        '  return loadStory("2");\n'
        "}\n",
        encoding="utf-8",
    )
    # 3. Named importer of ONLY otherFn with unrelated local fetchStory() & method -> MUST NOT be flagged
    (repo / "src" / "app" / "unrelated_named.ts").write_text(
        'import { otherFn } from "../lib/story";\n'
        "function fetchStory(id: string) { return id; }\n"
        "const obj = { loadItem: (x: string) => x };\n"
        'export function runUnrelated() { return fetchStory("local") + obj.loadItem("x") + otherFn(); }\n',
        encoding="utf-8",
    )
    # 4. Named importer through wildcard barrel of ONLY otherFn with local fetchStory() -> MUST NOT be flagged
    (repo / "src" / "app" / "unrelated_barrel.ts").write_text(
        'import { otherFn } from "../lib/index";\n'
        "function fetchStory() { return 0; }\n"
        "export function runBarrelUnrelated() { return fetchStory() + otherFn(); }\n",
        encoding="utf-8",
    )
    # 5. Namespace importer calling story.fetchStory() -> MUST be flagged
    (repo / "src" / "app" / "namespace_used.ts").write_text(
        'import * as story from "../lib/story";\nexport function runNs() { return story.fetchStory("3"); }\n',
        encoding="utf-8",
    )
    # 6. Namespace importer with only case-mismatched identifier `fetchstory` -> MUST NOT be flagged
    (repo / "src" / "app" / "namespace_case_mismatch.ts").write_text(
        'import * as story from "../lib/story";\n'
        'const fetchstory = "different-case";\n'
        "export function runNsCase() { return story.otherFn() + fetchstory.length; }\n",
        encoding="utf-8",
    )
    # 7. Class importer calling StoryClient.loadItem() -> MUST be flagged; class importer only calling ping() -> MUST NOT
    (repo / "src" / "app" / "client_used.ts").write_text(
        'import { StoryClient } from "../lib/story";\n'
        'export function runClient() { return new StoryClient().loadItem("4"); }\n',
        encoding="utf-8",
    )
    (repo / "src" / "app" / "client_unused_method.ts").write_text(
        'import { StoryClient } from "../lib/story";\nexport function runPing() { return new StoryClient().ping(); }\n',
        encoding="utf-8",
    )
    # 8. Side-effect-only import with local fetchStory() -> MUST NOT be flagged
    (repo / "src" / "app" / "side_effect.ts").write_text(
        'import "../lib/story";\n'
        'function fetchStory() { return "local"; }\n'
        "export function runSideEffect() { return fetchStory(); }\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    # Remove exported fetchStory and StoryClient.loadItem
    (repo / "src" / "lib" / "story.ts").write_text(
        "export function otherFn(): number { return 1; }\n"
        "export class StoryClient {\n"
        "  ping(): boolean { return true; }\n"
        "}\n",
        encoding="utf-8",
    )

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}

    assert "src/app/direct.ts" in by_file
    assert by_file["src/app/direct.ts"]["symbols"] == ["fetchStory"]
    assert "symbol_removed" in by_file["src/app/direct.ts"]["change_kinds"]

    assert "src/app/aliased.ts" in by_file
    assert by_file["src/app/aliased.ts"]["symbols"] == ["fetchStory"]
    assert "symbol_removed" in by_file["src/app/aliased.ts"]["change_kinds"]
    assert by_file["src/app/aliased.ts"]["line"] == 3

    assert "src/app/namespace_used.ts" in by_file
    assert by_file["src/app/namespace_used.ts"]["symbols"] == ["fetchStory"]
    assert "symbol_removed" in by_file["src/app/namespace_used.ts"]["change_kinds"]

    assert "src/app/client_used.ts" in by_file
    assert by_file["src/app/client_used.ts"]["symbols"] == ["StoryClient.loadItem"]
    assert "symbol_removed" in by_file["src/app/client_used.ts"]["change_kinds"]

    assert "src/app/unrelated_named.ts" not in by_file
    assert "src/app/unrelated_barrel.ts" not in by_file
    assert "src/app/namespace_case_mismatch.ts" not in by_file
    assert "src/app/client_unused_method.ts" not in by_file
    assert "src/app/side_effect.ts" not in by_file


def test_default_export_removal_and_reexport_preservation(tmp_path: Path) -> None:
    """Bug 2B: default export removal flags default importers (including aliases and anonymous defaults), while re-exporting default avoids false alarms."""
    repo, eidos_dir = _init_ts_repo(tmp_path, "default_exports")
    (repo / "src" / "lib").mkdir(parents=True)
    (repo / "src" / "app").mkdir(parents=True)

    (repo / "src" / "lib" / "page.tsx").write_text(
        "export default function StoryPage() { return 1; }\nexport function helperMeta() { return 2; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "anon.ts").write_text(
        "export default () => 42;\nexport function keepMe() { return 1; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "moved.tsx").write_text(
        "export default function MovedPage() { return 9; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "same_name.tsx").write_text(
        'import StoryPage from "../lib/page";\nexport function renderSame() { return StoryPage(); }\n',
        encoding="utf-8",
    )
    (repo / "src" / "app" / "aliased_default.tsx").write_text(
        'import CustomAlias from "../lib/page";\nexport function renderAlias() {\n  return CustomAlias();\n}\n',
        encoding="utf-8",
    )
    (repo / "src" / "app" / "named_only_unrelated.tsx").write_text(
        'import { helperMeta } from "../lib/page";\n'
        "const StoryPage = () => 0;\n"
        "export function renderUnrelated() { return helperMeta() + StoryPage(); }\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "anon_consumer.ts").write_text(
        'import loadAnon from "../lib/anon";\nexport function useAnon() { return loadAnon(); }\n',
        encoding="utf-8",
    )
    (repo / "src" / "app" / "anon_named_unrelated.ts").write_text(
        'import { keepMe } from "../lib/anon";\nexport function useKeep() { return keepMe(); }\n',
        encoding="utf-8",
    )
    (repo / "src" / "app" / "moved_consumer.tsx").write_text(
        'import MovedPage from "../lib/moved";\n'
        "export function useMoved(k: number) {\n"
        "  switch (k) {\n"
        "    default:\n"
        "      return MovedPage();\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    # Remove default export from page.tsx and anon.ts; refactor moved.tsx default into re-export
    (repo / "src" / "lib" / "page.tsx").write_text(
        "export function helperMeta() { return 2; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "anon.ts").write_text(
        "export function keepMe() { return 1; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "moved_impl.tsx").write_text(
        "export default function MovedPage() { return 9; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "moved.tsx").write_text(
        'export { default } from "./moved_impl";\n',
        encoding="utf-8",
    )

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}

    assert "src/app/same_name.tsx" in by_file
    assert "StoryPage" in by_file["src/app/same_name.tsx"]["symbols"]
    assert "symbol_removed" in by_file["src/app/same_name.tsx"]["change_kinds"]

    assert "src/app/aliased_default.tsx" in by_file
    assert "StoryPage" in by_file["src/app/aliased_default.tsx"]["symbols"]
    assert "symbol_removed" in by_file["src/app/aliased_default.tsx"]["change_kinds"]
    assert by_file["src/app/aliased_default.tsx"]["line"] == 3

    assert "src/app/named_only_unrelated.tsx" not in by_file

    assert "src/app/anon_consumer.ts" in by_file
    assert "default" in by_file["src/app/anon_consumer.ts"]["symbols"]
    assert "symbol_removed" in by_file["src/app/anon_consumer.ts"]["change_kinds"]
    assert "src/app/anon_named_unrelated.ts" not in by_file

    # Re-exporting default from moved_impl preserves default export -> zero warnings even with switch default:
    assert "src/app/moved_consumer.tsx" not in by_file


def test_commonjs_private_helpers_and_reexport_alias_removal(tmp_path: Path) -> None:
    """Bug 2B + 2A: CommonJS unexported helpers do not trigger symbol_removed, while removing an aliased re-export flags only the public alias."""
    repo, eidos_dir = _init_ts_repo(tmp_path, "cjs_and_alias_rem")
    (repo / "src" / "lib").mkdir(parents=True)
    (repo / "src" / "app").mkdir(parents=True)

    (repo / "src" / "lib" / "impl.ts").write_text(
        "export function InternalFoo() { return 1; }\nexport function KeepExport() { return 2; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "facade.ts").write_text(
        'export { InternalFoo as PublicFoo, KeepExport } from "./impl";\n',
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "util.cjs").write_text(
        "const privateCjsConst = 7;\n"
        "function privateCjsHelper() { return privateCjsConst; }\n"
        "exports.publicCjs = () => privateCjsHelper();\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "uses_public_alias.ts").write_text(
        'import { PublicFoo } from "../lib/facade";\nexport function goPublic() { return PublicFoo(); }\n',
        encoding="utf-8",
    )
    (repo / "src" / "app" / "uses_keep_with_local_internal.ts").write_text(
        'import { KeepExport } from "../lib/facade";\n'
        "function InternalFoo() { return 99; }\n"
        "export function goKeep() { return KeepExport() + InternalFoo(); }\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "cjs_consumer.js").write_text(
        'const util = require("../lib/util.cjs");\n'
        "const privateCjsConst = 100;\n"
        "function privateCjsHelper() { return privateCjsConst; }\n"
        "module.exports = () => util.publicCjs() + privateCjsHelper();\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    # Remove aliased re-export `InternalFoo as PublicFoo` from facade.ts and delete private helpers in util.cjs
    (repo / "src" / "lib" / "facade.ts").write_text(
        'export { KeepExport } from "./impl";\n',
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "util.cjs").write_text(
        "exports.publicCjs = () => 7;\n",
        encoding="utf-8",
    )

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}

    assert "src/app/uses_public_alias.ts" in by_file
    assert by_file["src/app/uses_public_alias.ts"]["symbols"] == ["PublicFoo"]
    assert "symbol_removed" in by_file["src/app/uses_public_alias.ts"]["change_kinds"]
    assert "src/app/uses_keep_with_local_internal.ts" not in by_file
    # Private CJS helpers must not trigger symbol_removed on cjs_consumer.js
    if "src/app/cjs_consumer.js" in by_file:
        assert "symbol_removed" not in by_file["src/app/cjs_consumer.js"]["change_kinds"]
        assert "privateCjsConst" not in by_file["src/app/cjs_consumer.js"]["symbols"]
        assert "privateCjsHelper" not in by_file["src/app/cjs_consumer.js"]["symbols"]


def test_two_hop_export_type_removal_and_tsconfig_alias_precision(tmp_path: Path) -> None:
    """Bug 2A + 2B: removing a type re-exported via `export type { X } from` propagates 2-hop through non-index modules and respects tsconfig `@/*` aliases."""
    repo, eidos_dir = _init_ts_repo(tmp_path, "two_hop_reexport")
    (repo / "src" / "lib" / "queries").mkdir(parents=True)
    (repo / "src" / "app").mkdir(parents=True)
    (repo / "tsconfig.json").write_text(
        '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}\n',
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "queries" / "types.ts").write_text(
        "export interface StoryCard { id: string; }\nexport interface Author { name: string; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "queries" / "story.ts").write_text(
        'export type { StoryCard, Author } from "./types";\n',
        encoding="utf-8",
    )
    (repo / "src" / "app" / "card_view.tsx").write_text(
        'import type { StoryCard } from "@/lib/queries/story";\n'
        "export function CardView(c: StoryCard) { return c.id; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "author_view.tsx").write_text(
        'import type { Author } from "@/lib/queries/story";\n'
        "type StoryCard = { local: true };\n"
        "export function AuthorView(a: Author, _s: StoryCard) { return a.name; }\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    # Remove StoryCard from types.ts -> story.ts (1-hop) and card_view.tsx (2-hop) flagged; author_view.tsx NOT flagged
    (repo / "src" / "lib" / "queries" / "types.ts").write_text(
        "export interface Author { name: string; }\n",
        encoding="utf-8",
    )

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}
    assert "src/lib/queries/story.ts" in by_file
    assert by_file["src/lib/queries/story.ts"]["symbols"] == ["StoryCard"]
    assert "symbol_removed" in by_file["src/lib/queries/story.ts"]["change_kinds"]
    assert "src/app/card_view.tsx" in by_file
    assert by_file["src/app/card_view.tsx"]["symbols"] == ["StoryCard"]
    assert by_file["src/app/card_view.tsx"]["via"] == "src/lib/queries/story.ts"
    assert "symbol_removed" in by_file["src/app/card_view.tsx"]["change_kinds"]
    assert "src/app/author_view.tsx" not in by_file


def test_local_aliases_constructors_two_hop_default_and_sfc_helpers(tmp_path: Path) -> None:
    """Cover local aliased exports, aliased constructors, 2-hop default removal, TS/SFC helpers, and multi-barrel merges."""
    from eidos.vcs.consumers import (
        _extract_js_ts_exported_names,
        _inspect_js_ts_default_and_aliases,
        _parse_js_ts_file_imports,
    )

    # 1. Direct helper checks: SFC <script> exports, default-ident, module.exports, import_require, default-as, dynamic import
    vue_src = (
        "<template><div /></template>\n"
        '<script lang="ts">\n'
        "const privateVueConst = 1;\n"
        "export const PUBLIC_VUE_CONST = 2;\n"
        "</script>\n"
    )
    assert _extract_js_ts_exported_names(vue_src, ".vue") == {"PUBLIC_VUE_CONST"}
    assert _extract_js_ts_exported_names("const onlyLocal = 1;\n", ".ts") == set()

    has_def, def_nm, def_named, aliases, has_def_reexp = _inspect_js_ts_default_and_aliases(
        "const Main = () => 1;\nexport default Main;\nfunction internalFn() { return 1; }\nexport { internalFn as publicFn };\n",
        ".ts",
    )
    assert (has_def, def_nm, def_named, aliases, has_def_reexp) == (
        True,
        "Main",
        False,
        {"internalFn": {"publicFn"}},
        False,
    )
    assert _inspect_js_ts_default_and_aliases('export { default } from "./other";\n', ".ts")[4] is True

    cjs_def = _inspect_js_ts_default_and_aliases("function App() {}\nmodule.exports = App;\n", ".js")
    assert cjs_def[:3] == (True, "App", True)
    cjs_obj = _inspect_js_ts_default_and_aliases("module.exports = { run: () => 1 };\n", ".js")
    assert cjs_obj[:2] == (True, "default")

    parsed_imps = _parse_js_ts_file_imports(
        'import reqMod = require("./cjs");\n'
        'import { default as DefAlias, fetchStory } from "./story";\n'
        'export * as StoryNs from "./story";\n'
        'export { default } from "./page";\n'
        'const lazy = import("./lazy");\n',
        ".ts",
    )
    assert parsed_imps is not None
    assert parsed_imps["./cjs"].has_dynamic_or_cjs is True
    assert parsed_imps["./story"].has_default is True
    assert "DefAlias" in parsed_imps["./story"].default_locals
    assert parsed_imps["./story"].has_namespace is True
    assert parsed_imps["./page"].has_default is True
    assert parsed_imps["./lazy"].has_dynamic_or_cjs is True

    # 2. Local aliased export refactor (`export { internalImpl as publicApi }` -> `export function publicApi`)
    #    and Vue SFC constant removal filtering via _extract_file_change_summary
    old_alias = "function internalImpl(x: number): number { return x + 1; }\nexport { internalImpl as publicApi };\n"
    new_alias_body = (
        "function internalImpl(x: number): number { return x + 2; }\nexport { internalImpl as publicApi };\n"
    )
    new_alias_refactored = "export function publicApi(x: number): number { return x + 1; }\n"
    smap_body = _SymbolMapCache({"src/mod.ts": (old_alias, new_alias_body)})
    sum_body = _extract_file_change_summary(
        "src/mod.ts", old_alias, new_alias_body, smap=smap_body, symbol_diff=smap_body.diff("src/mod.ts")
    )
    assert sum_body.symbol_kinds == {"publicApi": {"body_changed"}}

    smap_ref = _SymbolMapCache({"src/mod.ts": (old_alias, new_alias_refactored)})
    sum_ref = _extract_file_change_summary(
        "src/mod.ts", old_alias, new_alias_refactored, smap=smap_ref, symbol_diff=smap_ref.diff("src/mod.ts")
    )
    assert "symbol_removed" not in sum_ref.symbol_kinds.get("publicApi", set())
    assert "internalImpl" not in sum_ref.symbol_kinds

    vue_old = '<script lang="ts">\nconst privVal = 1;\nexport const PUB_VAL = 10;\n</script>\n'
    vue_new = '<script lang="ts">\nconst privVal = 2;\nexport const PUB_VAL = 20;\n</script>\n'
    smap_vue = _SymbolMapCache({"src/Comp.vue": (vue_old, vue_new)})
    sum_vue = _extract_file_change_summary("src/Comp.vue", vue_old, vue_new, smap=smap_vue, symbol_diff=None)
    assert "PUB_VAL" in sum_vue.symbol_kinds
    assert "privVal" not in sum_vue.symbol_kinds

    # 3. E2E: aliased constructor signature change, 2-hop default export removal, and 2-barrel merge
    repo, eidos_dir = _init_ts_repo(tmp_path, "advanced_ts_consumers")
    (repo / "src" / "lib").mkdir(parents=True)
    (repo / "src" / "app").mkdir(parents=True)

    (repo / "src" / "lib" / "client.ts").write_text(
        "export class StoryClient {\n"
        "  constructor(token: string) {}\n"
        "  fetchOne(): string { return 'ok'; }\n"
        "}\n"
        "export function alphaApi(): number { return 1; }\n"
        "export function betaApi(): number { return 2; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "barrel_a.ts").write_text('export { alphaApi } from "./client";\n', encoding="utf-8")
    (repo / "src" / "lib" / "barrel_b.ts").write_text('export { betaApi } from "./client";\n', encoding="utf-8")
    (repo / "src" / "lib" / "page.tsx").write_text(
        "export default function StoryPage() { return 1; }\nexport function pageMeta() { return 2; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "page_barrel.ts").write_text('export { default } from "./page";\n', encoding="utf-8")

    (repo / "src" / "app" / "ctor_consumer.ts").write_text(
        'import { StoryClient as Client } from "../lib/client";\n'
        "export function makeClient() {\n"
        '  return new Client("secret");\n'
        "}\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "two_barrel_consumer.ts").write_text(
        'import { alphaApi } from "../lib/barrel_a";\n'
        'import { betaApi } from "../lib/barrel_b";\n'
        "export function runBoth() {\n"
        "  return alphaApi() + betaApi();\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "hop2_default_consumer.tsx").write_text(
        'import CustomPage from "../lib/page_barrel";\nexport function renderHop2() {\n  return CustomPage();\n}\n',
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    # Change StoryClient.constructor signature, edit alphaApi + betaApi, remove StoryPage default export
    (repo / "src" / "lib" / "client.ts").write_text(
        "export class StoryClient {\n"
        "  constructor(token: string, timeoutMs: number) {}\n"
        "  fetchOne(): string { return 'ok'; }\n"
        "}\n"
        "export function alphaApi(): number { return 10; }\n"
        "export function betaApi(): number { return 20; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "page.tsx").write_text(
        "export function pageMeta() { return 2; }\n",
        encoding="utf-8",
    )

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}

    assert "src/app/ctor_consumer.ts" in by_file
    assert "StoryClient.constructor" in by_file["src/app/ctor_consumer.ts"]["symbols"]
    assert by_file["src/app/ctor_consumer.ts"]["line"] == 3

    assert "src/app/two_barrel_consumer.ts" in by_file
    assert set(by_file["src/app/two_barrel_consumer.ts"]["symbols"]) == {"alphaApi", "betaApi"}
    assert by_file["src/app/two_barrel_consumer.ts"]["line"] == 4

    assert "src/app/hop2_default_consumer.tsx" in by_file
    assert "StoryPage" in by_file["src/app/hop2_default_consumer.tsx"]["symbols"]
    assert by_file["src/app/hop2_default_consumer.tsx"]["via"] == "src/lib/page_barrel.ts"
    assert by_file["src/app/hop2_default_consumer.tsx"]["line"] == 3
    assert "symbol_removed" in by_file["src/app/hop2_default_consumer.tsx"]["change_kinds"]


def test_default_class_method_removal_and_mixed_default_named_imports(tmp_path: Path) -> None:
    """Verifier #1 & #7A: local `export default class` method removal is caught; mixed `import Def, { used } from` avoids false positives on unrelated local names while catching `Def.prop` interop."""
    repo, eidos_dir = _init_ts_repo(tmp_path, "default_cls_and_mixed")
    (repo / "src" / "lib").mkdir(parents=True)
    (repo / "src" / "app").mkdir(parents=True)

    (repo / "src" / "lib" / "cls.ts").write_text(
        "export default class Foo {\n  bar(): number { return 1; }\n  keep(): number { return 2; }\n}\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "mixed.ts").write_text(
        "export default function DefThing() { return 1; }\n"
        "export function usedFn() { return 2; }\n"
        "export function otherFn() { return 3; }\n"
        "export function propFn() { return 4; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "uses_bar.ts").write_text(
        'import MyFoo from "../lib/cls";\nexport function runBar() {\n  return new MyFoo().bar();\n}\n',
        encoding="utf-8",
    )
    (repo / "src" / "app" / "uses_keep_only.ts").write_text(
        'import MyFoo from "../lib/cls";\nexport function runKeep() { return new MyFoo().keep(); }\n',
        encoding="utf-8",
    )
    (repo / "src" / "app" / "mixed_unrelated.ts").write_text(
        'import DefThing, { usedFn } from "../lib/mixed";\n'
        "function otherFn() { return 99; }\n"
        "export function runMixed() { return DefThing() + usedFn() + otherFn(); }\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "mixed_prop_interop.ts").write_text(
        'import DefThing, { usedFn } from "../lib/mixed";\n'
        "export function runProp() {\n"
        "  return usedFn() + (DefThing as any).propFn() + DefThing.propFn();\n"
        "}\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    # Remove `bar()` from local `export default class Foo`, and remove `otherFn` & `propFn` from `mixed.ts`
    (repo / "src" / "lib" / "cls.ts").write_text(
        "export default class Foo {\n  keep(): number { return 2; }\n}\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "mixed.ts").write_text(
        "export default function DefThing() { return 1; }\nexport function usedFn() { return 2; }\n",
        encoding="utf-8",
    )

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}

    assert "src/app/uses_bar.ts" in by_file
    assert by_file["src/app/uses_bar.ts"]["symbols"] == ["Foo.bar"]
    assert "symbol_removed" in by_file["src/app/uses_bar.ts"]["change_kinds"]
    assert by_file["src/app/uses_bar.ts"]["line"] == 3
    assert "src/app/uses_keep_only.ts" not in by_file

    assert "src/app/mixed_unrelated.ts" not in by_file
    assert "src/app/mixed_prop_interop.ts" in by_file
    assert by_file["src/app/mixed_prop_interop.ts"]["symbols"] == ["propFn"]
    assert "symbol_removed" in by_file["src/app/mixed_prop_interop.ts"]["change_kinds"]
    assert by_file["src/app/mixed_prop_interop.ts"]["line"] == 3


def test_two_hop_aliased_reexports_and_wildcard_extraction(tmp_path: Path) -> None:
    """Verifier #2 & #7B: 2-hop aliased/default re-exports catch consumers accurately, and `export * from` extractions emit zero false symbol_removed."""
    repo, eidos_dir = _init_ts_repo(tmp_path, "hop2_alias_and_wildcard")
    (repo / "src" / "lib").mkdir(parents=True)
    (repo / "src" / "app").mkdir(parents=True)

    # Setup for #2: Named->NamedAlias, default->NamedAlias, anon default->NamedAlias, Named->default
    (repo / "src" / "lib" / "types.ts").write_text(
        "export interface StoryCard { id: string; }\nexport interface KeepType { ok: boolean; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "facade.ts").write_text(
        'export { StoryCard as PublicCard, KeepType } from "./types";\n',
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "defcard.ts").write_text(
        "export default function DefCard() { return 1; }\nexport function keepDef() { return 2; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "def_facade.ts").write_text(
        'export { default as NamedCard, keepDef } from "./defcard";\n',
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "anoncard.ts").write_text(
        "export default () => 42;\nexport function keepAnon() { return 1; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "anon_facade.ts").write_text(
        'export { default as AnonNamed, keepAnon } from "./anoncard";\n',
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "namedmod.ts").write_text(
        "export function Foo() { return 7; }\nexport function keepNamed() { return 8; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "named_as_def_facade.ts").write_text(
        'export { Foo as default, keepNamed } from "./namedmod";\n',
        encoding="utf-8",
    )

    # Consumers for #2
    (repo / "src" / "app" / "uses_aliased_hop2.ts").write_text(
        'import { PublicCard } from "../lib/facade";\nexport function renderCard(c: PublicCard) { return c.id; }\n',
        encoding="utf-8",
    )
    (repo / "src" / "app" / "uses_keep_unrelated.ts").write_text(
        'import { KeepType } from "../lib/facade";\n'
        "type PublicCard = { local: true };\n"
        "export function renderKeep(k: KeepType, _p: PublicCard) { return k.ok; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "uses_named_def_hop2.ts").write_text(
        'import { NamedCard } from "../lib/def_facade";\n'
        "export function renderNamedDef() {\n"
        "  return NamedCard();\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "uses_anon_named_hop2.ts").write_text(
        'import { AnonNamed } from "../lib/anon_facade";\n'
        "export function renderAnonNamed() {\n"
        "  return AnonNamed();\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "uses_promoted_def_hop2.ts").write_text(
        'import MyFoo from "../lib/named_as_def_facade";\nexport function renderPromoted() {\n  return MyFoo();\n}\n',
        encoding="utf-8",
    )

    # Setup for #7B: inline export -> `export * from "./wild_types"` (new file in same diff) AND existing sibling
    (repo / "src" / "lib" / "existing_types.ts").write_text(
        "export interface ExistingCard { id: string; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "wild_story.ts").write_text(
        "export interface WildCard { id: string; }\n"
        "export interface ExistingCard { id: string; }\n"
        "export function fetchWild(): WildCard { return { id: '1' }; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "wild_consumer.tsx").write_text(
        'import { type WildCard, type ExistingCard, fetchWild } from "../lib/wild_story";\n'
        "export function WildView(c: WildCard, e: ExistingCard) { return fetchWild().id + c.id + e.id; }\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    # Apply #2 removals
    (repo / "src" / "lib" / "types.ts").write_text("export interface KeepType { ok: boolean; }\n", encoding="utf-8")
    (repo / "src" / "lib" / "defcard.ts").write_text("export function keepDef() { return 2; }\n", encoding="utf-8")
    (repo / "src" / "lib" / "anoncard.ts").write_text("export function keepAnon() { return 1; }\n", encoding="utf-8")
    (repo / "src" / "lib" / "namedmod.ts").write_text("export function keepNamed() { return 8; }\n", encoding="utf-8")

    # Apply #7B wildcard extraction (new wild_types.ts + existing_types.ts on disk)
    (repo / "src" / "lib" / "wild_types.ts").write_text(
        "export interface WildCard { id: string; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "lib" / "wild_story.ts").write_text(
        'import type { WildCard } from "./wild_types";\n'
        'export * from "./wild_types";\n'
        'export * from "./existing_types";\n'
        "export function fetchWild(): WildCard { return { id: '1' }; }\n",
        encoding="utf-8",
    )

    # Verify structural_addition_for has no false removed_symbol_names for WildCard
    smap_w = _SymbolMapCache(
        {
            "src/lib/wild_story.ts": (
                "export interface WildCard { id: string; }\nexport function fetchWild(): WildCard { return { id: '1' }; }\n",
                'import type { WildCard } from "./wild_types";\nexport * from "./wild_types";\nexport function fetchWild(): WildCard { return { id: \'1\' }; }\n',
            ),
            "src/lib/wild_types.ts": (None, "export interface WildCard { id: string; }\n"),
        }
    )
    add_w = _structural_addition_for("src/lib/wild_story.ts", smap_w)
    assert add_w is None or "WildCard" not in add_w.removed_symbol_names

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}

    # #2 assertions
    assert "src/app/uses_aliased_hop2.ts" in by_file
    assert by_file["src/app/uses_aliased_hop2.ts"]["symbols"] == ["StoryCard"]
    assert by_file["src/app/uses_aliased_hop2.ts"]["via"] == "src/lib/facade.ts"
    assert "symbol_removed" in by_file["src/app/uses_aliased_hop2.ts"]["change_kinds"]
    assert "src/app/uses_keep_unrelated.ts" not in by_file

    assert "src/app/uses_named_def_hop2.ts" in by_file
    assert by_file["src/app/uses_named_def_hop2.ts"]["symbols"] == ["DefCard"]
    assert by_file["src/app/uses_named_def_hop2.ts"]["via"] == "src/lib/def_facade.ts"
    assert by_file["src/app/uses_named_def_hop2.ts"]["line"] == 3
    assert "symbol_removed" in by_file["src/app/uses_named_def_hop2.ts"]["change_kinds"]

    assert "src/app/uses_anon_named_hop2.ts" in by_file
    assert by_file["src/app/uses_anon_named_hop2.ts"]["symbols"] == ["default"]
    assert by_file["src/app/uses_anon_named_hop2.ts"]["via"] == "src/lib/anon_facade.ts"
    assert by_file["src/app/uses_anon_named_hop2.ts"]["line"] == 3
    assert "symbol_removed" in by_file["src/app/uses_anon_named_hop2.ts"]["change_kinds"]

    assert "src/app/uses_promoted_def_hop2.ts" in by_file
    assert by_file["src/app/uses_promoted_def_hop2.ts"]["symbols"] == ["Foo"]
    assert by_file["src/app/uses_promoted_def_hop2.ts"]["via"] == "src/lib/named_as_def_facade.ts"
    assert by_file["src/app/uses_promoted_def_hop2.ts"]["line"] == 3
    assert "symbol_removed" in by_file["src/app/uses_promoted_def_hop2.ts"]["change_kinds"]

    # #7B assertion: ZERO false symbol_removed or symbol_added for wild_consumer.tsx
    assert "src/app/wild_consumer.tsx" not in by_file
