"""Comprehensive tests for TS/JS tsconfig/jsconfig path alias resolution, dirty-checking, and unresolved import diagnostics."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.sync.code_graph import (
    PolyglotImportContext,
    TsConfigContext,
    UnresolvedJsTsImportsSummary,
    _check_polyglot_manifests_dirty,
    build_module_to_file_map,
    build_polyglot_import_context,
    build_reverse_test_import_map,
    collect_unresolved_js_ts_imports,
    discover_package_json_dependencies,
    discover_ts_config_context,
    parse_jsonc,
    resolve_import_target_file,
    resolve_import_target_files,
)
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.spec.boundary_validator import evaluate_import_boundaries


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _write_container_spec(
    eidos_dir: Path,
    *,
    filename: str,
    cnt_id: str,
    title: str,
    source_path: str | list[str],
    deny: list[str] | None = None,
) -> Path:
    sp_block = (
        "source_path:\n" + "\n".join(f"  - {p}" for p in source_path)
        if isinstance(source_path, list)
        else f"source_path: {source_path}"
    )
    boundary_block = ""
    if deny:
        boundary_block = "import_boundary:\n  deny:\n" + "\n".join(f"    - {d}" for d in deny) + "\n"
    content = (
        "---\n"
        "type: tech/container\n"
        f"id: {cnt_id}\n"
        f"title: {title}\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: TypeScript\n"
        "domain: DOM-CORE\n"
        f"{sp_block}\n"
        f"{boundary_block}"
        "---\n"
        f"# {title}\n"
    )
    return _write(eidos_dir / "architecture" / "containers" / filename, content)


def test_parse_jsonc_comments_trailing_commas_and_strings(tmp_path: Path) -> None:
    """JSONC parser strips //, /* */, BOM, and trailing commas without corrupting URLs or /* inside strings."""
    raw = (
        "\ufeff"
        "{\n"
        "  // leading line comment\n"
        '  "$schema": "https://json.schemastore.org/tsconfig", // inline URL in string\n'
        "  /* multi-line\n"
        "     block comment */\n"
        '  "compilerOptions": {\n'
        '    "baseUrl": ".", /* comment after value */\n'
        '    "paths": {\n'
        '      "@/*": ["./src/*",], /* wildcard containing /* inside string! */\n'
        '      "literal/*not-comment*/": ["./a//b", "escaped\\\\", "quote\\"//still-string",],\n'
        '      "comma_in_str": ",},]",\n'
        "    }, // trailing comma before }\n"
        "  }, /* trailing comma after block comment */\n"
        "}\n"
        "// trailing EOF comment without newline"
    )
    parsed = parse_jsonc(raw)
    assert parsed["$schema"] == "https://json.schemastore.org/tsconfig"
    assert parsed["compilerOptions"]["baseUrl"] == "."
    assert parsed["compilerOptions"]["paths"]["@/*"] == ["./src/*"]
    assert parsed["compilerOptions"]["paths"]["literal/*not-comment*/"] == [
        "./a//b",
        "escaped\\",
        'quote"//still-string',
    ]
    assert parsed["compilerOptions"]["paths"]["comma_in_str"] == ",},]"

    # Malformed JSONC raises ValueError
    with pytest.raises(ValueError):
        parse_jsonc('{ "a": 1 /* unterminated')
    with pytest.raises(ValueError):
        parse_jsonc('{ "a": "unterminated }')
    with pytest.raises(ValueError):
        parse_jsonc("[1, , ]")

    # Malformed, non-dict, and oversized configs are skipped gracefully during discovery
    repo = tmp_path / "malformed_repo"
    _write(repo / "tsconfig.json", "{ broken jsonc /*")
    _write(repo / "sub_array" / "tsconfig.json", '["not", "an", "object"]')
    _write(repo / "sub_big" / "tsconfig.json", '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}' + " " * 2048)
    _write(repo / "sub_ok" / "tsconfig.json", '{"compilerOptions": {"paths": {"@ok/*": ["./src/*"]}}}')

    ctx = discover_ts_config_context(repo, max_file_bytes=512)
    assert "" not in ctx.configs_by_dir
    assert "sub_array" not in ctx.configs_by_dir
    assert "sub_big" not in ctx.configs_by_dir
    assert "sub_ok" in ctx.configs_by_dir
    assert ctx.configs_by_dir["sub_ok"].wildcard_paths[0].targets == ("sub_ok/src/*",)


def test_saraab_nextjs_path_alias_coupling_and_boundaries(tmp_path: Path) -> None:
    """Verify INV-INDEX-TS-PATH-ALIASES: Next.js/Saraab @/* imports resolve through tsconfig.json into code_couplings, boundaries, and reverse test imports."""
    repo = tmp_path / "saraab_repo"
    init_repository(repo, title="Saraab App")
    eidos_dir = repo / "eidos"

    _write_container_spec(
        eidos_dir,
        filename="ui.md",
        cnt_id="CNT-UI",
        title="UI Components",
        source_path="src/components/**",
        deny=["CNT-DB"],
    )
    _write_container_spec(
        eidos_dir,
        filename="queries.md",
        cnt_id="CNT-QUERIES",
        title="Query Layer",
        source_path="src/lib/queries/**",
    )
    _write_container_spec(
        eidos_dir,
        filename="db.md",
        cnt_id="CNT-DB",
        title="Supabase DB Layer",
        source_path="src/lib/supabase/**",
    )
    _write_container_spec(
        eidos_dir,
        filename="types.md",
        cnt_id="CNT-TYPES",
        title="Shared Types",
        source_path="src/lib/types/**",
    )

    _write(
        repo / "tsconfig.json",
        """{
  // Next.js App Router config (TS 4.1+ paths without baseUrl)
  "compilerOptions": {
    "target": "ES2022",
    "paths": {
      "@/*": ["./src/*"],
    },
  },
}
""",
    )
    _write(
        repo / "src" / "lib" / "supabase" / "admin.ts",
        "export function createAdminClient() { return {}; }\n",
    )
    _write(
        repo / "src" / "lib" / "queries" / "index.ts",
        'export { fetchStory } from "./story";\n',
    )
    _write(
        repo / "src" / "lib" / "queries" / "story.ts",
        "export function fetchStory(id: string) { return id; }\n",
    )
    _write(
        repo / "src" / "lib" / "types" / "story.d.ts",
        "export interface StoryCardModel { id: string; }\n",
    )
    _write(
        repo / "src" / "components" / "Badge.tsx",
        "export function Badge() { return null; }\n",
    )
    _write(
        repo / "src" / "components" / "StoryCard.tsx",
        """import { createAdminClient } from "@/lib/supabase/admin";
import { fetchStory } from "@/lib/queries";
import { Badge } from "@/components/Badge";
import type { StoryCardModel } from "@/lib/types/story";

export function StoryCard(model: StoryCardModel) {
  createAdminClient();
  fetchStory(model.id);
  return Badge();
}
""",
    )
    _write(
        repo / "tests" / "StoryCard.test.tsx",
        """import { StoryCard } from "@/components/StoryCard";
export function testStoryCard() { return StoryCard({ id: "1" }); }
""",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        couplings = {
            (r["source_cnt_id"], r["target_cnt_id"], r["target_ref"])
            for r in conn.execute("SELECT source_cnt_id, target_cnt_id, target_ref FROM code_couplings;").fetchall()
        }
        assert ("CNT-UI", "CNT-DB", "src/lib/supabase/admin.ts") in couplings
        assert ("CNT-UI", "CNT-QUERIES", "src/lib/queries/index.ts") in couplings
        assert ("CNT-UI", "CNT-TYPES", "src/lib/types/story.d.ts") in couplings

        violations, _ = evaluate_import_boundaries(eidos_dir, repo_root=repo)
        assert any(v["source"] == "CNT-UI" and v["target"] == "CNT-DB" for v in violations)

        rev_tests = build_reverse_test_import_map(conn, repo_root=repo)
        assert "tests/StoryCard.test.tsx" in rev_tests.get("src/components/StoryCard.tsx", set())

        poly_ctx = build_polyglot_import_context(conn, repo_root=repo)
        assert isinstance(poly_ctx, PolyglotImportContext)
        assert isinstance(poly_ctx.ts_context, TsConfigContext)
        assert (
            resolve_import_target_file(
                "src/components/StoryCard.tsx",
                "@/components/Badge",
                poly_ctx.known_files,
                poly_ctx.module_to_file,
                ts_context=poly_ctx.ts_context,
            )
            == "src/components/Badge.tsx"
        )
    finally:
        idx.close()


def test_tsconfig_extends_chains_cycles_and_containment(tmp_path: Path) -> None:
    """Verify single & array extends, node_modules extends, missing external extends, diamonds, cycles, and escape blocking."""
    repo = tmp_path / "repo"
    outside = tmp_path / "outside"
    _write(
        outside / "secret.json",
        json.dumps({"compilerOptions": {"paths": {"@outside/*": ["./secret/*"]}}}),
    )

    # 1. Single string (without .json), directory extends, and TS 5+ array extends precedence
    _write(
        repo / "configs" / "shared" / "tsconfig.json",
        json.dumps(
            {
                "compilerOptions": {
                    "paths": {
                        "@from-dir/*": ["../../packages/dir/*"],
                        "@override/*": ["../../packages/from-dir/*"],
                    }
                }
            }
        ),
    )
    _write(
        repo / "configs" / "a.json",
        json.dumps(
            {
                "extends": "./shared",
                "compilerOptions": {
                    "paths": {
                        "@a/*": ["../packages/a/*"],
                        "@override/*": ["../packages/from-a/*"],
                    }
                },
            }
        ),
    )
    _write(
        repo / "configs" / "b.json",
        json.dumps(
            {
                "extends": "./shared",  # Diamond inheritance: both a.json and b.json extend shared/tsconfig.json
                "compilerOptions": {
                    "paths": {
                        "@b/*": ["../packages/b/*"],
                        "@override/*": ["../packages/from-b/*"],
                    }
                },
            }
        ),
    )
    # Repo-local node_modules package extends (direct file + package.json exports)
    _write(
        repo / "node_modules" / "@acme" / "tsconfig" / "base.json",
        json.dumps({"compilerOptions": {"paths": {"@nm/*": ["../../../packages/nm/*"]}}}),
    )
    _write(
        repo / "node_modules" / "@acme" / "exported-cfg" / "package.json",
        json.dumps({"name": "@acme/exported-cfg", "exports": {"./react": "./presets/react.json"}}),
    )
    _write(
        repo / "node_modules" / "@acme" / "exported-cfg" / "presets" / "react.json",
        json.dumps({"compilerOptions": {"paths": {"@exp/*": ["../../../../packages/exp/*"]}}}),
    )
    _write(
        repo / "apps" / "web" / "tsconfig.json",
        json.dumps(
            {
                "extends": [
                    "../../configs/a",
                    "../../configs/b.json",
                    "@acme/tsconfig/base.json",
                    "@acme/exported-cfg/react",
                    "@tsconfig/next/tsconfig.json",  # Missing external extends: must be ignored gracefully
                ],
                "compilerOptions": {
                    "paths": {
                        "@/*": ["./src/*"],
                    }
                },
            }
        ),
    )

    known = {
        "apps/web/src/page.tsx",
        "apps/web/src/util.ts",
        "packages/dir/d.ts",
        "packages/a/a.ts",
        "packages/b/b.ts",
        "packages/from-dir/o.ts",
        "packages/from-a/o.ts",
        "packages/from-b/o.ts",
        "packages/nm/n.ts",
        "packages/exp/e.ts",
    }
    mod_map = build_module_to_file_map(known)
    ts_ctx = discover_ts_config_context(repo, known)
    web_cfg = ts_ctx.for_file("apps/web/src/page.tsx")
    assert web_cfg is not None
    assert "@tsconfig/next/tsconfig.json" in web_cfg.missing_extends
    assert "configs/a.json" in web_cfg.extends_files
    assert "configs/b.json" in web_cfg.extends_files
    assert "configs/shared/tsconfig.json" in web_cfg.extends_files
    assert "node_modules/@acme/tsconfig/base.json" in web_cfg.extends_files
    assert "node_modules/@acme/exported-cfg/presets/react.json" in web_cfg.extends_files

    assert (
        resolve_import_target_file("apps/web/src/page.tsx", "@/util", known, mod_map, ts_context=ts_ctx)
        == "apps/web/src/util.ts"
    )
    assert (
        resolve_import_target_file("apps/web/src/page.tsx", "@from-dir/d", known, mod_map, ts_context=ts_ctx)
        == "packages/dir/d.ts"
    )
    assert (
        resolve_import_target_file("apps/web/src/page.tsx", "@a/a", known, mod_map, ts_context=ts_ctx)
        == "packages/a/a.ts"
    )
    assert (
        resolve_import_target_file("apps/web/src/page.tsx", "@b/b", known, mod_map, ts_context=ts_ctx)
        == "packages/b/b.ts"
    )
    # Array extends: b overrides a overrides shared/dir
    assert (
        resolve_import_target_file("apps/web/src/page.tsx", "@override/o", known, mod_map, ts_context=ts_ctx)
        == "packages/from-b/o.ts"
    )
    assert (
        resolve_import_target_file("apps/web/src/page.tsx", "@nm/n", known, mod_map, ts_context=ts_ctx)
        == "packages/nm/n.ts"
    )
    assert (
        resolve_import_target_file("apps/web/src/page.tsx", "@exp/e", known, mod_map, ts_context=ts_ctx)
        == "packages/exp/e.ts"
    )

    # 2. Cycle protection (A -> B -> A)
    cyc_repo = tmp_path / "cyc_repo"
    _write(
        cyc_repo / "tsconfig.json",
        json.dumps({"extends": "./tsconfig.b.json", "compilerOptions": {"paths": {"@child/*": ["./src/*"]}}}),
    )
    _write(
        cyc_repo / "tsconfig.b.json",
        json.dumps({"extends": "./tsconfig.json", "compilerOptions": {"paths": {"@parent/*": ["./lib/*"]}}}),
    )
    cyc_ctx = discover_ts_config_context(cyc_repo)
    assert "" in cyc_ctx.configs_by_dir
    cyc_known = {"src/x.ts", "lib/y.ts"}
    assert resolve_import_target_file("src/x.ts", "@parent/y", cyc_known, {}, ts_context=cyc_ctx) == "lib/y.ts"

    # 3. Depth cap protection (> 16 chained extends terminates safely)
    deep_repo = tmp_path / "deep_repo"
    for depth_i in range(22):
        nxt = f"./base_{depth_i + 1}.json" if depth_i < 21 else None
        payload: dict[str, object] = {"compilerOptions": {"paths": {f"@d{depth_i}/*": [f"./d{depth_i}/*"]}}}
        if nxt:
            payload["extends"] = nxt
        fname = "tsconfig.json" if depth_i == 0 else f"base_{depth_i}.json"
        _write(deep_repo / fname, json.dumps(payload))
    deep_ctx = discover_ts_config_context(deep_repo)
    assert "" in deep_ctx.configs_by_dir
    deep_patterns = {r.pattern for r in deep_ctx.configs_by_dir[""].wildcard_paths}
    assert "@d0/*" in deep_patterns
    assert "@d21/*" not in deep_patterns  # Stopped at max depth 16

    # 4. Path escape & symlink escape containment
    esc_repo = tmp_path / "esc_repo"
    _write(
        esc_repo / "tsconfig.json",
        json.dumps(
            {
                "extends": ["../outside/secret.json", str(outside / "secret.json")],
                "compilerOptions": {
                    "paths": {
                        "@escape/*": ["../../outside/*"],
                        "@ok/*": ["./src/*"],
                    }
                },
            }
        ),
    )
    if os.name != "nt":
        (esc_repo / "symlink_ext.json").symlink_to(outside / "secret.json")
        _write(
            esc_repo / "sub" / "tsconfig.json",
            json.dumps({"extends": "../symlink_ext.json", "compilerOptions": {"paths": {"@sub/*": ["./s/*"]}}}),
        )
    esc_ctx = discover_ts_config_context(esc_repo)
    root_esc_cfg = esc_ctx.configs_by_dir[""]
    assert root_esc_cfg.extends_files == ()
    assert all(r.pattern != "@outside/*" for r in root_esc_cfg.wildcard_paths)
    assert all(r.pattern != "@escape/*" for r in root_esc_cfg.wildcard_paths)
    assert (
        resolve_import_target_file("src/a.ts", "@/../../outside/secret", {"src/a.ts"}, {}, ts_context=esc_ctx) is None
    )
    if os.name != "nt":
        assert esc_ctx.configs_by_dir["sub"].extends_files == ()
        assert all(r.pattern != "@outside/*" for r in esc_ctx.configs_by_dir["sub"].wildcard_paths)


def test_tsconfig_paths_specificity_baseurl_multitarget_and_configdir(tmp_path: Path) -> None:
    """Verify exact vs longest-prefix specificity, suffix patterns, multi-target fallback, baseUrl fallback, and ${configDir}."""
    repo = tmp_path / "spec_repo"
    _write(
        repo / "tsconfig.json",
        json.dumps(
            {
                "compilerOptions": {
                    "baseUrl": "src",
                    "paths": {
                        "@config": ["config/exact.ts"],
                        "@*": ["generic/*"],
                        "@/*": ["primary/*", "fallback/*"],
                        "@/ui/*": ["design-system/*"],
                        "@/*.model": ["models/*.ts"],
                    },
                }
            }
        ),
    )
    known = {
        "src/app.ts",
        "src/config/exact.ts",
        "src/generic/config.ts",
        "src/primary/alpha.ts",
        "src/fallback/beta.ts",
        "src/primary/ui/Button.tsx",
        "src/design-system/Button.tsx",
        "src/models/user.ts",
        "src/utils/format.ts",
    }
    mod_map = build_module_to_file_map(known)
    ts_ctx = discover_ts_config_context(repo, known)

    # Exact match beats wildcard "@*"
    assert (
        resolve_import_target_file("src/app.ts", "@config", known, mod_map, ts_context=ts_ctx) == "src/config/exact.ts"
    )
    # Longest wildcard prefix "@/ui/*" beats "@/*" even when both target files exist
    assert (
        resolve_import_target_file("src/app.ts", "@/ui/Button", known, mod_map, ts_context=ts_ctx)
        == "src/design-system/Button.tsx"
    )
    # Suffix wildcard "@/*.model" (prefix "@/" len 2 + suffix ".model" len 6 beats "@/*" len 2 + 0)
    assert (
        resolve_import_target_file("src/app.ts", "@/user.model", known, mod_map, ts_context=ts_ctx)
        == "src/models/user.ts"
    )
    # Multi-target fallback array: first exists -> primary; first missing -> fallback
    assert (
        resolve_import_target_file("src/app.ts", "@/alpha", known, mod_map, ts_context=ts_ctx) == "src/primary/alpha.ts"
    )
    assert (
        resolve_import_target_file("src/app.ts", "@/beta", known, mod_map, ts_context=ts_ctx) == "src/fallback/beta.ts"
    )
    # baseUrl fallback when no paths rule matches
    assert (
        resolve_import_target_file("src/app.ts", "utils/format", known, mod_map, ts_context=ts_ctx)
        == "src/utils/format.ts"
    )

    # TypeScript 5.5 ${configDir} substitution in extended base config
    cd_repo = tmp_path / "configdir_repo"
    _write(
        cd_repo / "tsconfig.base.json",
        json.dumps(
            {
                "compilerOptions": {
                    "baseUrl": "${configDir}/src",
                    "paths": {
                        "@/*": ["${configDir}/src/*"],
                        "@shared/*": ["./packages/shared/*"],
                    },
                }
            }
        ),
    )
    _write(cd_repo / "apps" / "web" / "tsconfig.json", json.dumps({"extends": "../../tsconfig.base.json"}))
    _write(cd_repo / "apps" / "admin" / "tsconfig.json", json.dumps({"extends": "../../tsconfig.base.json"}))
    cd_known = {
        "apps/web/src/page.tsx",
        "apps/web/src/lib/a.ts",
        "apps/web/src/helpers/h.ts",
        "apps/admin/src/page.tsx",
        "apps/admin/src/lib/a.ts",
        "packages/shared/auth.ts",
    }
    cd_ctx = discover_ts_config_context(cd_repo, cd_known)
    assert (
        resolve_import_target_file("apps/web/src/page.tsx", "@/lib/a", cd_known, {}, ts_context=cd_ctx)
        == "apps/web/src/lib/a.ts"
    )
    assert (
        resolve_import_target_file("apps/web/src/page.tsx", "helpers/h", cd_known, {}, ts_context=cd_ctx)
        == "apps/web/src/helpers/h.ts"
    )
    assert (
        resolve_import_target_file("apps/admin/src/page.tsx", "@/lib/a", cd_known, {}, ts_context=cd_ctx)
        == "apps/admin/src/lib/a.ts"
    )
    # Non-${configDir} path in base config resolves relative to base config's directory (repo root)
    assert (
        resolve_import_target_file("apps/web/src/page.tsx", "@shared/auth", cd_known, {}, ts_context=cd_ctx)
        == "packages/shared/auth.ts"
    )

    # Also test canonical TS 5.5 ${configDir} WITHOUT baseUrl
    cd_nobase_repo = tmp_path / "configdir_nobase_repo"
    _write(
        cd_nobase_repo / "tsconfig.base.json",
        json.dumps(
            {
                "compilerOptions": {
                    "paths": {
                        "@/*": ["${configDir}/src/*"],
                        "@shared/*": ["./packages/shared/*"],
                    }
                }
            }
        ),
    )
    _write(cd_nobase_repo / "apps" / "web" / "tsconfig.json", json.dumps({"extends": "../../tsconfig.base.json"}))
    cd_nobase_ctx = discover_ts_config_context(cd_nobase_repo, cd_known)
    assert (
        resolve_import_target_file("apps/web/src/page.tsx", "@/lib/a", cd_known, {}, ts_context=cd_nobase_ctx)
        == "apps/web/src/lib/a.ts"
    )
    assert (
        resolve_import_target_file("apps/web/src/page.tsx", "@shared/auth", cd_known, {}, ts_context=cd_nobase_ctx)
        == "packages/shared/auth.ts"
    )

    # 3-level extends chain: grandparent sets baseUrl "..", parent defines @shared/* without own baseUrl, child overrides baseUrl "."
    chain3_repo = tmp_path / "chain3_repo"
    _write(chain3_repo / "configs" / "tsconfig.base.json", json.dumps({"compilerOptions": {"baseUrl": ".."}}))
    _write(
        chain3_repo / "configs" / "tsconfig.paths.json",
        json.dumps(
            {
                "extends": "./tsconfig.base.json",
                "compilerOptions": {"paths": {"@shared/*": ["packages/shared/*"]}},
            }
        ),
    )
    _write(
        chain3_repo / "apps" / "web" / "tsconfig.json",
        json.dumps(
            {
                "extends": "../../configs/tsconfig.paths.json",
                "compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}},
            }
        ),
    )
    chain3_ctx = discover_ts_config_context(chain3_repo, cd_known)
    assert (
        resolve_import_target_file("apps/web/src/page.tsx", "@shared/auth", cd_known, {}, ts_context=chain3_ctx)
        == "packages/shared/auth.ts"
    )
    assert (
        resolve_import_target_file("apps/web/src/page.tsx", "@/lib/a", cd_known, {}, ts_context=chain3_ctx)
        == "apps/web/src/lib/a.ts"
    )


def test_jsconfig_and_monorepo_nearest_ancestor_selection(tmp_path: Path) -> None:
    """Verify jsconfig.json support, tsconfig precedence over jsconfig, malformed fallback, nested monorepo selection, and ignore_dirs."""
    repo = tmp_path / "mono_repo"
    _write(
        repo / "tsconfig.json",
        json.dumps({"compilerOptions": {"paths": {"@/*": ["./root_src/*"]}}}),
    )
    _write(
        repo / "apps" / "web" / "tsconfig.json",
        json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}),
    )
    _write(
        repo / "apps" / "web" / "jsconfig.json",
        json.dumps({"compilerOptions": {"paths": {"@/*": ["./wrong_js/*"]}}}),
    )
    _write(
        repo / "apps" / "legacy" / "jsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": "src", "paths": {"~/*": ["modules/*"]}}}),
    )
    # Malformed tsconfig.json in same dir as valid jsconfig.json -> falls back to jsconfig.json
    _write(repo / "apps" / "broken_ts" / "tsconfig.json", "{ malformed json")
    _write(
        repo / "apps" / "broken_ts" / "jsconfig.json",
        json.dumps({"compilerOptions": {"paths": {"@/*": ["./js_src/*"]}}}),
    )
    # Ignored directory must not be walked
    _write(
        repo / "custom_ignored" / "tsconfig.json",
        json.dumps({"compilerOptions": {"paths": {"@/*": ["./ignored/*"]}}}),
    )

    known = {
        "root_src/shared.ts",
        "packages/core/index.ts",
        "apps/web/src/page.tsx",
        "apps/web/src/util.ts",
        "apps/web/wrong_js/util.ts",
        "apps/legacy/src/main.js",
        "apps/legacy/src/modules/math.js",
        "apps/legacy/src/common/env.jsx",
        "apps/broken_ts/js_src/app.js",
        "apps/broken_ts/js_src/helper.js",
    }
    ts_ctx = discover_ts_config_context(repo, ignore_dirs={"custom_ignored"})
    assert "custom_ignored" not in ts_ctx.configs_by_dir
    assert ts_ctx.configs_by_dir["apps/web"].kind == "tsconfig"
    assert ts_ctx.configs_by_dir["apps/legacy"].kind == "jsconfig"
    assert ts_ctx.configs_by_dir["apps/broken_ts"].kind == "jsconfig"

    # Nearest ancestor wins: apps/web uses apps/web/tsconfig.json (NOT jsconfig, NOT root)
    assert (
        resolve_import_target_file("apps/web/src/page.tsx", "@/util", known, {}, ts_context=ts_ctx)
        == "apps/web/src/util.ts"
    )
    # packages/core has no own tsconfig -> inherits root tsconfig.json
    assert (
        resolve_import_target_file("packages/core/index.ts", "@/shared", known, {}, ts_context=ts_ctx)
        == "root_src/shared.ts"
    )
    # apps/legacy uses jsconfig.json paths + baseUrl
    assert (
        resolve_import_target_file("apps/legacy/src/main.js", "~/math", known, {}, ts_context=ts_ctx)
        == "apps/legacy/src/modules/math.js"
    )
    assert (
        resolve_import_target_file("apps/legacy/src/main.js", "common/env", known, {}, ts_context=ts_ctx)
        == "apps/legacy/src/common/env.jsx"
    )
    # apps/broken_ts falls back to jsconfig.json cleanly
    assert (
        resolve_import_target_file("apps/broken_ts/js_src/app.js", "@/helper", known, {}, ts_context=ts_ctx)
        == "apps/broken_ts/js_src/helper.js"
    )


def test_js_ts_esm_extension_remapping_and_barrels(tmp_path: Path) -> None:
    """Verify ESM .js/.jsx/.mjs/.cjs -> .ts/.tsx/.d.ts/.mts/.cts remapping and barrel probing for both aliased and relative imports."""
    repo = tmp_path / "esm_repo"
    _write(
        repo / "tsconfig.json",
        json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}),
    )
    known = {
        "src/app.ts",
        "src/lib/a.ts",
        "src/lib/a.js",
        "src/lib/only_tsx.tsx",
        "src/lib/only_dts.d.ts",
        "src/lib/only_js.js",
        "src/lib/only_jsx.jsx",
        "src/lib/widget.tsx",
        "src/lib/esm_mod.mts",
        "src/lib/cjs_mod.cts",
        "src/barrel/index.ts",
        "src/barrel_tsx/index.tsx",
        "src/index.ts",
    }
    mod_map = build_module_to_file_map(known)

    # Works via resolve_import_target_files with repo_root (lazy resolution without prebuilt ts_context)
    # .js remapping prefers .ts > .tsx > .d.ts > .js > .jsx
    assert resolve_import_target_files("src/app.ts", "@/lib/a.js", known, mod_map, repo_root=repo) == ["src/lib/a.ts"]
    assert resolve_import_target_files("src/app.ts", "./lib/a.js", known, mod_map, repo_root=repo) == ["src/lib/a.ts"]
    assert (
        resolve_import_target_file("src/app.ts", "@/lib/only_tsx.js", known, mod_map, repo_root=repo)
        == "src/lib/only_tsx.tsx"
    )
    assert (
        resolve_import_target_file("src/app.ts", "@/lib/only_dts.js", known, mod_map, repo_root=repo)
        == "src/lib/only_dts.d.ts"
    )
    assert (
        resolve_import_target_file("src/app.ts", "@/lib/only_js.js", known, mod_map, repo_root=repo)
        == "src/lib/only_js.js"
    )
    assert (
        resolve_import_target_file("src/app.ts", "@/lib/only_jsx.js", known, mod_map, repo_root=repo)
        == "src/lib/only_jsx.jsx"
    )

    # .jsx -> .tsx/.jsx, .mjs -> .mts/.mjs, .cjs -> .cts/.cjs (aliased + relative)
    assert (
        resolve_import_target_file("src/app.ts", "@/lib/widget.jsx", known, mod_map, repo_root=repo)
        == "src/lib/widget.tsx"
    )
    assert (
        resolve_import_target_file("src/app.ts", "./lib/widget.jsx", known, mod_map, repo_root=repo)
        == "src/lib/widget.tsx"
    )
    assert (
        resolve_import_target_file("src/app.ts", "@/lib/esm_mod.mjs", known, mod_map, repo_root=repo)
        == "src/lib/esm_mod.mts"
    )
    assert (
        resolve_import_target_file("src/app.ts", "./lib/esm_mod.mjs", known, mod_map, repo_root=repo)
        == "src/lib/esm_mod.mts"
    )
    assert (
        resolve_import_target_file("src/app.ts", "@/lib/cjs_mod.cjs", known, mod_map, repo_root=repo)
        == "src/lib/cjs_mod.cts"
    )
    assert (
        resolve_import_target_file("src/app.ts", "./lib/cjs_mod.cjs", known, mod_map, repo_root=repo)
        == "src/lib/cjs_mod.cts"
    )

    # Barrels: aliased, relative dir, ".", ".."
    assert resolve_import_target_file("src/app.ts", "@/barrel", known, mod_map, repo_root=repo) == "src/barrel/index.ts"
    assert (
        resolve_import_target_file("src/app.ts", "@/barrel_tsx", known, mod_map, repo_root=repo)
        == "src/barrel_tsx/index.tsx"
    )
    assert resolve_import_target_file("src/barrel/sub.ts", ".", known, mod_map, repo_root=repo) == "src/barrel/index.ts"
    assert resolve_import_target_file("src/barrel/sub.ts", "..", known, mod_map, repo_root=repo) == "src/index.ts"

    # Lazy stat-validated cache updates immediately when tsconfig.json changes on disk
    _write(
        repo / "tsconfig.json",
        json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/lib/*"]}}}),
    )
    os.utime(repo / "tsconfig.json", (repo.stat().st_atime + 5.0, repo.stat().st_mtime + 5.0))
    assert (
        resolve_import_target_file("src/app.ts", "@/esm_mod.mjs", known, mod_map, repo_root=repo)
        == "src/lib/esm_mod.mts"
    )


def test_tsconfig_and_extends_manifest_dirty_checking(tmp_path: Path) -> None:
    """Modifying tsconfig.json, jsconfig.json, or an extended base config invalidates the index and triggers re-sync."""
    repo = tmp_path / "dirty_ts_repo"
    init_repository(repo, title="Dirty TS Repo")
    eidos_dir = repo / "eidos"

    _write_container_spec(eidos_dir, filename="app.md", cnt_id="CNT-APP", title="App", source_path="apps/web/src/**")
    _write_container_spec(eidos_dir, filename="v1.md", cnt_id="CNT-V1", title="Lib V1", source_path="libs/v1/**")
    _write_container_spec(eidos_dir, filename="v2.md", cnt_id="CNT-V2", title="Lib V2", source_path="libs/v2/**")
    _write(eidos_dir / "eidos.yaml", "version: 1\nworkspace:\n  exclude:\n    - ignored_app/\n")

    base_cfg = _write(
        repo / "configs" / "tsconfig.base.json",
        json.dumps({"compilerOptions": {"paths": {"@lib/*": ["../libs/v1/*"]}}}),
    )
    app_cfg = _write(
        repo / "apps" / "web" / "tsconfig.json",
        json.dumps({"extends": "../../configs/tsconfig.base.json", "compilerOptions": {"paths": {"@/*": ["./src/*"]}}}),
    )
    _write(
        repo / "apps" / "web" / "tests" / "tsconfig.json",
        json.dumps({"extends": "../tsconfig.json"}),
    )
    _write(
        repo / "ignored_app" / "tsconfig.json",
        json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}),
    )
    _write(repo / "libs" / "v1" / "client.ts", "export const v = 1;\n")
    _write(repo / "libs" / "v2" / "client.ts", "export const v = 2;\n")
    _write(repo / "apps" / "web" / "src" / "main.ts", 'import { v } from "@lib/client";\nexport const out = v;\n')
    _write(
        repo / "apps" / "web" / "tests" / "main.test.ts",
        'import { out } from "@/main";\nexport function testOut() { return out; }\n',
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        # Must converge cleanly on first pass (Phase 6 test manifest digest refresh parity!)
        assert idx.is_dirty() == (False, [], [])

        conn = idx._get_connection()
        targets = {
            r[0]
            for r in conn.execute(
                "SELECT target_cnt_id FROM code_couplings WHERE source_cnt_id = 'CNT-APP';"
            ).fetchall()
        }
        assert targets == {"CNT-V1"}

        # Editing an excluded tsconfig.json must NOT mark index dirty
        _write(repo / "ignored_app" / "tsconfig.json", json.dumps({"compilerOptions": {"baseUrl": "."}}))
        assert idx.is_dirty()[0] is False

        # Editing extended configs/tsconfig.base.json marks dirty and re-syncs code_couplings to CNT-V2!
        _write(base_cfg, json.dumps({"compilerOptions": {"paths": {"@lib/*": ["../libs/v2/*"]}}}))
        assert idx.is_dirty()[0] is True
        idx.sync()
        assert idx.is_dirty() == (False, [], [])
        targets_v2 = {
            r[0]
            for r in conn.execute(
                "SELECT target_cnt_id FROM code_couplings WHERE source_cnt_id = 'CNT-APP';"
            ).fetchall()
        }
        assert targets_v2 == {"CNT-V2"}

        # Editing child apps/web/tsconfig.json directly marks dirty and clears after sync
        _write(
            app_cfg,
            json.dumps(
                {
                    "extends": "../../configs/tsconfig.base.json",
                    "compilerOptions": {"paths": {"@/*": ["./src/*"], "@lib/*": ["../../libs/v1/*"]}},
                }
            ),
        )
        assert idx.is_dirty()[0] is True
        idx.sync()
        assert idx.is_dirty() == (False, [], [])
        targets_back = {
            r[0]
            for r in conn.execute(
                "SELECT target_cnt_id FROM code_couplings WHERE source_cnt_id = 'CNT-APP';"
            ).fetchall()
        }
        assert targets_back == {"CNT-V1"}

        # Adding/editing root jsconfig.json marks dirty and settles clean after sync
        js_cfg = _write(repo / "jsconfig.json", json.dumps({"compilerOptions": {"baseUrl": "."}}))
        assert idx.is_dirty()[0] is True
        idx.sync()
        assert idx.is_dirty() == (False, [], [])
        _write(js_cfg, json.dumps({"compilerOptions": {"baseUrl": "apps"}}))
        assert idx.is_dirty()[0] is True
        idx.sync()
        assert idx.is_dirty() == (False, [], [])

        # Direct helper sanity check
        dirty_flag, sha_val = _check_polyglot_manifests_dirty(conn, repo.resolve(), ws_exclude=("ignored_app/",))
        assert dirty_flag is False
        assert sha_val != ""
    finally:
        idx.close()


def test_collect_unresolved_js_ts_imports_diagnostics(tmp_path: Path) -> None:
    """Diagnostic helper flags unresolved alias/local imports while ignoring builtins, declared deps, third-party packages, and static assets."""
    # Without index.db, calling collect_unresolved_js_ts_imports returns empty summary and does NOT create index.db
    no_idx_repo = tmp_path / "no_idx_repo"
    (no_idx_repo / "eidos").mkdir(parents=True)
    empty_summary = collect_unresolved_js_ts_imports(no_idx_repo, eidos_dir=no_idx_repo / "eidos")
    assert isinstance(empty_summary, UnresolvedJsTsImportsSummary)
    assert empty_summary.total_js_ts_imports == 0
    assert empty_summary.unresolved_count == 0
    assert empty_summary.format_warning() is None
    assert not (no_idx_repo / "eidos" / ".cache" / "index.db").exists()

    repo = tmp_path / "diag_repo"
    init_repository(repo, title="Diag App")
    eidos_dir = repo / "eidos"

    _write_container_spec(eidos_dir, filename="app.md", cnt_id="CNT-APP", title="App", source_path="src/**")
    _write(
        repo / "package.json",
        json.dumps(
            {
                "dependencies": {
                    "react": "^19.0.0",
                    "next": "^15.0.0",
                    "@supabase/supabase-js": "^2.0.0",
                },
                "devDependencies": {"vitest": "^2.0.0"},
            }
        ),
    )
    assert discover_package_json_dependencies(repo) == frozenset({"react", "next", "@supabase/supabase-js", "vitest"})

    _write(repo / "src" / "lib" / "supabase" / "admin.ts", "export const admin = 1;\n")
    _write(repo / "src" / "lib" / "queries" / "story.ts", "export const story = 1;\n")
    _write(
        repo / "src" / "components" / "Card.tsx",
        """import React from "react";
import { useRouter } from "next/navigation";
import { createClient } from "@supabase/supabase-js";
import { Slot } from "@radix-ui/react-slot";
import fs from "node:fs";
import path from "path";
import crypto from "crypto";
import { readFile } from "fs/promises";
import "./globals.css";
import logo from "@/assets/logo.svg";
import pkg from "../package.json";
import { admin } from "@/lib/supabase/admin";
import { story } from "@/lib/queries/story";
import { fmt } from "~/utils/fmt";
import { env } from "#internal/env";
import { auth } from "src/lib/missing_auth";
import { ghost } from "./missing_local";

export function Card() {
  return [React, useRouter, createClient, Slot, fs, path, crypto, readFile, logo, pkg, admin, story, fmt, env, auth, ghost];
}
""",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)

        # 1. No tsconfig.json yet: all 6 local/alias imports flagged; zero third-party/builtin/asset false positives
        s1 = collect_unresolved_js_ts_imports(repo, eidos_dir=eidos_dir)
        assert s1.has_ts_config is False
        assert s1.ts_config_files == ()
        assert s1.total_js_ts_imports == 17
        assert s1.unresolved_count == 6
        assert set(s1.sample_specifiers) == {
            "@/lib/supabase/admin",
            "@/lib/queries/story",
            "~/utils/fmt",
            "#internal/env",
            "src/lib/missing_auth",
            "./missing_local",
        }
        assert "@/" in s1.sample_prefixes
        assert "~/" in s1.sample_prefixes
        assert "#" in s1.sample_prefixes
        assert "src/" in s1.sample_prefixes
        assert "./" in s1.sample_prefixes
        warn1 = s1.format_warning()
        assert warn1 is not None
        assert "6 of 17" in warn1
        assert "No tsconfig.json/jsconfig.json was found" in warn1
        assert json.loads(json.dumps(s1.to_dict()))["unresolved_count"] == 6

        # 2. Add tsconfig.json resolving @/* + a custom alias @custom/* whose target is missing
        _write(
            repo / "tsconfig.json",
            json.dumps(
                {
                    "compilerOptions": {
                        "paths": {
                            "@/*": ["./src/*"],
                            "@custom/*": ["./custom/*"],
                        }
                    }
                }
            ),
        )
        idx.sync()
        s2 = collect_unresolved_js_ts_imports(repo, conn=idx._get_connection())
        assert s2.has_ts_config is True
        assert s2.ts_config_files == ("tsconfig.json",)
        # @/lib/supabase/admin and @/lib/queries/story now resolve! Only 4 remain unresolved.
        assert s2.unresolved_count == 4
        assert "@/lib/supabase/admin" not in s2.sample_specifiers
        assert "@/lib/queries/story" not in s2.sample_specifiers
        warn2 = s2.format_warning()
        assert warn2 is not None
        assert "verify compilerOptions.paths" in warn2

        # 3. Direct in-memory mode: configured custom alias missing -> flagged; all resolved -> warning is None
        s_custom = collect_unresolved_js_ts_imports(
            repo,
            imports=[("src/components/Card.tsx", "@custom/missing", 5), ("src/components/Card.tsx", "react", 1)],
            known_files={"src/components/Card.tsx"},
        )
        assert s_custom.unresolved_count == 1
        assert s_custom.sample_specifiers == ("@custom/missing",)
        assert s_custom.sample_locations == ("src/components/Card.tsx:5 -> @custom/missing",)

        s_clean = collect_unresolved_js_ts_imports(
            repo,
            imports=[("src/components/Card.tsx", "@/lib/supabase/admin", 2), ("src/components/Card.tsx", "node:fs", 1)],
            known_files={"src/components/Card.tsx", "src/lib/supabase/admin.ts"},
        )
        assert s_clean.unresolved_count == 0
        assert s_clean.format_warning() is None
    finally:
        idx.close()


def test_ts_config_edge_cases_and_boundary_guards(tmp_path: Path) -> None:
    """Cover JSONC escape errors, extends variants (trailing slash, ${configDir}, unscoped main/exports, malformed parent), nested/excluded discovery, and SvelteKit/$ classification."""
    from eidos.core.index.sync.ts_config import (
        _normalize_ts_template,
        _probe_js_ts_target,
        _resolve_nearest_ts_config_lazy,
        _resolve_ts_extends_target,
    )

    # 1. JSONC unterminated escape sequence
    with pytest.raises(ValueError, match="Unterminated escape"):
        parse_jsonc('{"a": "abc\\')

    # 2. _normalize_ts_template invalid/absolute/escape inputs
    assert _normalize_ts_template("   ", anchor_dir="", leaf_dir="") is None
    assert _normalize_ts_template("/etc/passwd", anchor_dir="", leaf_dir="") is None
    assert _normalize_ts_template("C:/Windows/sys/*", anchor_dir="", leaf_dir="") is None
    assert _normalize_ts_template("src/*/../bad", anchor_dir="", leaf_dir="") is None

    # 3. Extends variants: trailing-slash dir, ${configDir}, unscoped node_modules package (exports dict & main), malformed parent, empty spec
    repo = tmp_path / "ext_edges"
    _write(
        repo / "configs" / "shared" / "tsconfig.json",
        json.dumps({"compilerOptions": {"paths": {"@dir/*": ["../../src/dir/*"]}}}),
    )
    _write(repo / "configs" / "cd_base.json", json.dumps({"compilerOptions": {"paths": {"@cd/*": ["../src/cd/*"]}}}))
    _write(repo / "configs" / "broken_parent.json", "{ broken json")
    # Unscoped node_modules package with conditional exports dict
    _write(
        repo / "node_modules" / "my-cond-cfg" / "package.json",
        json.dumps({"name": "my-cond-cfg", "exports": {".": {"default": "./preset.json"}}}),
    )
    _write(
        repo / "node_modules" / "my-cond-cfg" / "preset.json",
        json.dumps({"compilerOptions": {"paths": {"@cond/*": ["../../src/cond/*"]}}}),
    )
    # Unscoped node_modules package using "main"
    _write(
        repo / "node_modules" / "my-main-cfg" / "package.json",
        json.dumps({"name": "my-main-cfg", "main": "base.json"}),
    )
    _write(
        repo / "node_modules" / "my-main-cfg" / "base.json",
        json.dumps({"compilerOptions": {"paths": {"@mainpkg/*": ["../../src/mainpkg/*"]}}}),
    )
    _write(
        repo / "apps" / "web" / "tsconfig.json",
        json.dumps(
            {
                "extends": [
                    "../../configs/shared/",
                    "${configDir}/../../configs/cd_base.json",
                    "my-cond-cfg",
                    "my-main-cfg",
                    "../../configs/broken_parent.json",
                ],
                "compilerOptions": {"paths": {"@/*": ["./src/*"]}},
            }
        ),
    )

    assert _resolve_ts_extends_target("   ", repo, repo.resolve(), repo.resolve()) is None
    known = {
        "apps/web/src/page.ts",
        "apps/web/src/ok.ts",
        "src/dir/a.ts",
        "src/cd/b.ts",
        "src/cond/c.ts",
        "src/mainpkg/d.ts",
    }
    ts_ctx = discover_ts_config_context(repo, known)
    # Root file has no root tsconfig -> for_file returns None
    assert ts_ctx.for_file("root_only.ts") is None
    assert resolve_import_target_file("apps/web/src/page.ts", "@dir/a", known, {}, ts_context=ts_ctx) == "src/dir/a.ts"
    assert resolve_import_target_file("apps/web/src/page.ts", "@cd/b", known, {}, ts_context=ts_ctx) == "src/cd/b.ts"
    assert (
        resolve_import_target_file("apps/web/src/page.ts", "@cond/c", known, {}, ts_context=ts_ctx) == "src/cond/c.ts"
    )
    assert (
        resolve_import_target_file("apps/web/src/page.ts", "@mainpkg/d", known, {}, ts_context=ts_ctx)
        == "src/mainpkg/d.ts"
    )

    # 4. Discovery guardrails: None, non-existent dir, zero JS/TS files, ignored dir in known_files, nested_roots, ws_exclude, symlink dir
    assert discover_ts_config_context(None).configs_by_dir == {}
    assert discover_ts_config_context(tmp_path / "does_not_exist").configs_by_dir == {}
    assert discover_ts_config_context(repo, known_files=["main.py"]).configs_by_dir == {}
    assert discover_package_json_dependencies(None) == frozenset()
    assert discover_package_json_dependencies(tmp_path / "does_not_exist") == frozenset()

    disc_repo = tmp_path / "disc_repo"
    _write(disc_repo / "subproj" / "tsconfig.json", json.dumps({"compilerOptions": {"baseUrl": "."}}))
    _write(disc_repo / "excluded_pkg" / "tsconfig.json", json.dumps({"compilerOptions": {"baseUrl": "."}}))
    _write(disc_repo / "excluded_pkg" / "package.json", json.dumps({"dependencies": {"secret-dep": "1.0.0"}}))
    _write(disc_repo / "real_target" / "tsconfig.json", json.dumps({"compilerOptions": {"baseUrl": "."}}))
    _write(disc_repo / "package.json", json.dumps({"dependencies": {"react": "19.0.0"}}))
    if os.name != "nt":
        (disc_repo / "sym_pkg").symlink_to(disc_repo / "real_target")

    nested = {(disc_repo / "subproj").resolve()}
    walk_ctx = discover_ts_config_context(disc_repo, nested_roots=nested, ws_exclude=("excluded_pkg/**",))
    assert "subproj" not in walk_ctx.configs_by_dir
    assert "excluded_pkg" not in walk_ctx.configs_by_dir
    assert "sym_pkg" not in walk_ctx.configs_by_dir
    assert "real_target" in walk_ctx.configs_by_dir

    known_ctx = discover_ts_config_context(
        disc_repo,
        known_files=[
            "node_modules/pkg/index.ts",
            "subproj/src/a.ts",
            "excluded_pkg/src/b.ts",
            "real_target/src/c.ts",
        ],
        nested_roots=nested,
        ws_exclude=("excluded_pkg/**",),
    )
    assert "subproj" not in known_ctx.configs_by_dir
    assert "excluded_pkg" not in known_ctx.configs_by_dir
    assert "real_target" in known_ctx.configs_by_dir

    deps = discover_package_json_dependencies(
        disc_repo,
        known_files=["excluded_pkg/src/b.ts", "real_target/src/c.ts"],
        nested_roots=nested,
        ws_exclude=("excluded_pkg/**",),
    )
    assert "react" in deps
    assert "secret-dep" not in deps

    # 5. Lazy lookup edge cases + _probe_js_ts_target escape / ESM miss + ../ and SvelteKit $ classification
    assert _resolve_nearest_ts_config_lazy(None, "src/a.ts") is None
    assert _resolve_nearest_ts_config_lazy(tmp_path / "does_not_exist", "src/a.ts") is None
    empty_dir = tmp_path / "no_ts_configs"
    empty_dir.mkdir()
    assert _resolve_nearest_ts_config_lazy(empty_dir, "nested/a.ts") is None

    assert _probe_js_ts_target("../escape", known) is None
    assert _probe_js_ts_target("src/nonexistent.js", known) is None

    s_svelte = collect_unresolved_js_ts_imports(
        empty_dir,
        imports=[
            ("src/routes/page.svelte", "../missing_parent", 1),
            ("src/routes/page.svelte", "$app/navigation", 2),
            ("src/routes/page.svelte", "$env/static/public", 3),
            ("src/routes/page.svelte", "$lib/store", 4),
            ("src/routes/page.svelte", "$custom_alias", 5),
        ],
        known_files={"src/routes/page.svelte"},
    )
    assert s_svelte.unresolved_count == 3
    assert set(s_svelte.sample_specifiers) == {"../missing_parent", "$lib/store", "$custom_alias"}
    assert set(s_svelte.sample_prefixes) == {"../", "$lib/", "$"}


def test_verifier_fixes_catchall_brownfield_and_solution_references(tmp_path: Path) -> None:
    """Cover Wave 3 review fixes #3 (catch-all '*' paths), #4 (brownfield unowned disk files), #5 (Vite solution-style references + dirty tracking), and coexisting jsconfig break."""
    from eidos.core.index.sync.ts_config import _resolve_ts_reference_target, _resolves_js_ts_import_on_disk

    # 1. Fix #3: Catch-all `"*": ["./types/*"]` must NOT spam false warnings on undeclared/transitive npm packages
    catchall_repo = tmp_path / "catchall_repo"
    _write(
        catchall_repo / "tsconfig.json",
        json.dumps(
            {
                "compilerOptions": {
                    "paths": {
                        "*": ["./types/*"],
                        "@custom/*": ["./custom/*"],
                    }
                }
            }
        ),
    )
    _write(catchall_repo / "types" / "my_ambient.d.ts", "export type T = string;\n")
    ca_known = {"src/app.tsx", "types/my_ambient.d.ts"}
    # Catch-all still resolves real files in ./types/*
    assert (
        resolve_import_target_file("src/app.tsx", "my_ambient", ca_known, {}, repo_root=catchall_repo)
        == "types/my_ambient.d.ts"
    )
    # Undeclared/transitive npm packages are NOT flagged, while specific missing @custom/* still IS flagged
    s_ca = collect_unresolved_js_ts_imports(
        catchall_repo,
        imports=[
            ("src/app.tsx", "@radix-ui/react-slot", 1),
            ("src/app.tsx", "lodash/merge", 2),
            ("src/app.tsx", "my_ambient", 3),
            ("src/app.tsx", "@custom/missing", 4),
        ],
        known_files=ca_known,
    )
    assert s_ca.unresolved_count == 1
    assert s_ca.sample_specifiers == ("@custom/missing",)

    # 2. Fix #4: Brownfield partial-ownership repo suppresses warnings for existing unowned files on disk (relative, paths, baseUrl),
    #    while still flagging missing targets and rejecting node_modules / repo-escape targets.
    bf_repo = tmp_path / "brownfield_repo"
    init_repository(bf_repo, title="Brownfield App")
    bf_eidos = bf_repo / "eidos"
    _write_container_spec(bf_eidos, filename="ui.md", cnt_id="CNT-UI", title="UI", source_path="components/**")
    _write_container_spec(bf_eidos, filename="db.md", cnt_id="CNT-DB", title="DB", source_path="lib/supabase/**")
    _write(
        bf_repo / "tsconfig.json",
        json.dumps(
            {
                "compilerOptions": {
                    "baseUrl": ".",
                    "paths": {"@/*": ["./*"]},
                }
            }
        ),
    )
    # Coexisting jsconfig.json must be skipped once tsconfig.json wins in the same dir
    _write(bf_repo / "jsconfig.json", json.dumps({"compilerOptions": {"baseUrl": "wrong"}}))
    bf_ctx = discover_ts_config_context(bf_repo)
    assert bf_ctx.all_config_files == ("tsconfig.json",)

    # Unowned files existing on disk (outside CNT-UI / CNT-DB source_paths)
    _write(bf_repo / "hooks" / "useAuth.ts", "export function useAuth() { return true; }\n")
    _write(bf_repo / "shared" / "date.ts", "export function fmtDate() { return ''; }\n")
    _write(bf_repo / "unowned_rel.ts", "export const rel = 1;\n")
    _write(bf_repo / "node_modules" / "fake_local" / "index.ts", "export const nm = 1;\n")
    _write(bf_repo / "lib" / "supabase" / "client.ts", "export const client = 1;\n")
    _write(
        bf_repo / "components" / "Nav.tsx",
        """import { client } from "@/lib/supabase/client";
import { useAuth } from "@/hooks/useAuth";
import { fmtDate } from "shared/date";
import { rel } from "../unowned_rel";
import { ghost } from "@/hooks/truly_missing";
export const Nav = [client, useAuth, fmtDate, rel, ghost];
""",
    )
    outside_file = tmp_path / "outside_escape.ts"
    _write(outside_file, "export const secret = 1;\n")
    if os.name != "nt":
        (bf_repo / "hooks" / "escape_link.ts").symlink_to(outside_file)

    bf_idx = ArchitecturalIndex(db_path=bf_eidos / ".cache" / "index.db", repo_root=bf_repo, eidos_dir=bf_eidos)
    try:
        bf_idx.sync(force=True)
        bf_summary = collect_unresolved_js_ts_imports(bf_repo, conn=bf_idx._get_connection())
        # Only @/hooks/truly_missing is unresolved; @/hooks/useAuth, shared/date (baseUrl), and ../unowned_rel exist on disk!
        assert bf_summary.unresolved_count == 1
        assert bf_summary.sample_specifiers == ("@/hooks/truly_missing",)
        # Direct containment & node_modules exclusion checks on disk helper
        ts_cfg = bf_ctx.configs_by_dir[""]
        assert _resolves_js_ts_import_on_disk("components/Nav.tsx", "@/hooks/useAuth", None, ts_cfg) is False
        assert _resolves_js_ts_import_on_disk("components/Nav.tsx", "   ", bf_repo.resolve(), ts_cfg) is False
        assert (
            _resolves_js_ts_import_on_disk("components/Nav.tsx", "../../outside_escape", bf_repo.resolve(), ts_cfg)
            is False
        )
        assert (
            _resolves_js_ts_import_on_disk("components/Nav.tsx", "@/node_modules/fake_local", bf_repo.resolve(), ts_cfg)
            is False
        )
        if os.name != "nt":
            assert (
                _resolves_js_ts_import_on_disk("components/Nav.tsx", "@/hooks/escape_link", bf_repo.resolve(), ts_cfg)
                is False
            )
    finally:
        bf_idx.close()

    # 3. Fix #5: Vite 5/6/7 solution-style tsconfig.json with references (+ chained extends, dir ref, cycle/escape guards, dirty tracking)
    vite_repo = tmp_path / "vite_solution_repo"
    init_repository(vite_repo, title="Vite Solution App")
    vite_eidos = vite_repo / "eidos"
    _write_container_spec(
        vite_eidos,
        filename="ui.md",
        cnt_id="CNT-UI",
        title="UI",
        source_path="src/components/**",
        deny=["CNT-DB"],
    )
    _write_container_spec(vite_eidos, filename="db.md", cnt_id="CNT-DB", title="DB", source_path="src/db/**")
    _write_container_spec(vite_eidos, filename="v2.md", cnt_id="CNT-V2", title="V2", source_path="src/v2/**")

    _write(
        vite_repo / "tsconfig.json",
        json.dumps(
            {
                "files": [],
                "references": [
                    {"path": "./tsconfig.app.json"},
                    {"path": "./tsconfig.node.json"},
                    {"path": "./configs/dir_ref/"},
                    {"path": "./missing_ref.json"},
                    {"path": "../outside_escape.ts"},
                ],
            }
        ),
    )
    app_ref = _write(
        vite_repo / "tsconfig.app.json",
        json.dumps(
            {
                "extends": "./tsconfig.shared",
                "compilerOptions": {
                    "paths": {
                        "@/*": ["./src/*"],
                        "@prio/*": ["./src/db/*"],
                    }
                },
                "include": ["src"],
            }
        ),
    )
    _write(
        vite_repo / "tsconfig.shared.json",
        json.dumps({"compilerOptions": {"paths": {"@shared/*": ["./src/v2/*"]}}}),
    )
    _write(
        vite_repo / "tsconfig.node.json",
        json.dumps(
            {
                "compilerOptions": {
                    "paths": {
                        "@prio/*": ["./src/v2/*"],  # Lower precedence than tsconfig.app.json (listed first)
                    }
                },
                "references": [{"path": "./tsconfig.json"}],  # Cyclic reference back to root: must be guarded!
            }
        ),
    )
    _write(
        vite_repo / "configs" / "dir_ref" / "tsconfig.json",
        json.dumps({"compilerOptions": {"paths": {"@dirref/*": ["../../src/v2/*"]}}}),
    )
    assert _resolve_ts_reference_target("   ", vite_repo, vite_repo.resolve()) is None
    assert _resolve_ts_reference_target("/etc/passwd", vite_repo, vite_repo.resolve()) is None

    _write(vite_repo / "src" / "db" / "client.ts", "export const db = 1;\n")
    _write(vite_repo / "src" / "v2" / "client.ts", "export const v2 = 2;\n")
    _write(
        vite_repo / "src" / "components" / "App.tsx",
        """import { db } from "@/db/client";
import { db as prioDb } from "@prio/client";
import { v2 } from "@shared/client";
import { v2 as dirV2 } from "@dirref/client";
export const App = [db, prioDb, v2, dirV2];
""",
    )

    vite_idx = ArchitecturalIndex(db_path=vite_eidos / ".cache" / "index.db", repo_root=vite_repo, eidos_dir=vite_eidos)
    try:
        vite_idx.sync(force=True)
        assert vite_idx.is_dirty() == (False, [], [])

        conn = vite_idx._get_connection()
        couplings = {
            (r["source_cnt_id"], r["target_cnt_id"], r["target_ref"])
            for r in conn.execute("SELECT source_cnt_id, target_cnt_id, target_ref FROM code_couplings;").fetchall()
        }
        assert ("CNT-UI", "CNT-DB", "src/db/client.ts") in couplings
        assert ("CNT-UI", "CNT-V2", "src/v2/client.ts") in couplings

        violations, _ = evaluate_import_boundaries(vite_eidos, repo_root=vite_repo)
        assert any(v["source"] == "CNT-UI" and v["target"] == "CNT-DB" for v in violations)

        # Unresolved diagnostics see all 4 imports resolved cleanly via tsconfig.app.json references
        vite_summary = collect_unresolved_js_ts_imports(vite_repo, conn=conn)
        assert vite_summary.unresolved_count == 0
        assert vite_summary.has_ts_config is True
        assert "tsconfig.app.json" in vite_summary.ts_config_files

        # Editing referenced tsconfig.app.json invalidates polyglot_manifests_sha256 and triggers re-sync!
        _write(
            app_ref,
            json.dumps(
                {
                    "extends": "./tsconfig.shared",
                    "compilerOptions": {"paths": {"@/*": ["./src/v2/*"], "@prio/*": ["./src/v2/*"]}},
                }
            ),
        )
        assert vite_idx.is_dirty()[0] is True
        vite_idx.sync()
        assert vite_idx.is_dirty() == (False, [], [])
        targets_after = {
            r[0]
            for r in conn.execute("SELECT target_cnt_id FROM code_couplings WHERE source_cnt_id = 'CNT-UI';").fetchall()
        }
        assert targets_after == {"CNT-V2"}
    finally:
        vite_idx.close()


def test_root_dirs_and_framework_virtual_relative_types(tmp_path: Path) -> None:
    """React Router ./+types/*, SvelteKit ./$types, astro:*, and tsconfig compilerOptions.rootDirs resolve cleanly without false warnings."""
    import subprocess

    from eidos.core.index.sync.ts_config import (
        _is_framework_virtual_relative_import,
        _iter_ts_root_dirs_candidates,
    )
    from eidos.core.workspace.config import load_repo_config
    from eidos.vcs.drift import detect_drift

    # 1. Direct helper checks for framework virtual relative route-type exemptions & bypass rejection
    for virtual_spec in (
        "./+types/home",
        "./+types/_index",
        "./+types/users.$id.edit",
        "../+types/root",
        "./routes/+types/home",
        "./+types/home.js",
        "./$types",
        "./$types.js",
        "./$types.ts",
        "./$types.d.ts",
        "../$types.mts",
    ):
        assert _is_framework_virtual_relative_import(virtual_spec) is True, virtual_spec

    for non_virtual_spec in (
        ".",
        "..",
        "./+types",
        "./+types/",
        "./+types/.",
        "./+types/sub/..",
        "./+types/../secret",
        "./$types/nested",
        "./missing_local",
        "../missing_parent",
    ):
        assert _is_framework_virtual_relative_import(non_virtual_spec) is False, non_virtual_spec

    # 2. End-to-end MeshBank-style React Router + SvelteKit + Astro repo with drift.fail_on_warnings=true
    rr_repo = tmp_path / "meshbank_rr_repo"
    rr_repo.mkdir()
    rr_eidos = rr_repo / "eidos"
    init_repository(rr_repo, title="MeshBankRR")
    _write(
        rr_eidos / "eidos.yaml",
        """version: 1
workspace:
  exclude:
    - "**/.react-router/**"
drift:
  fail_on_warnings: true
""",
    )
    _write(
        rr_eidos / "domains" / "core" / "domain.md",
        """---
type: product/domain
id: DOM-CORE
title: Core Domain
status: active
classification: core
---
# Core Domain
""",
    )
    _write_container_spec(
        rr_eidos,
        filename="web.md",
        cnt_id="CNT-WEB",
        title="Web Frontend",
        source_path=["apps/client_web_rr/app/**", "apps/svelte_app/src/**"],
    )
    _write(
        rr_repo / "apps" / "client_web_rr" / "tsconfig.json",
        json.dumps(
            {
                "compilerOptions": {
                    "rootDirs": [".", "./.react-router/types"],
                    "paths": {"~/*": ["./app/*"]},
                }
            }
        ),
    )
    _write(rr_repo / "apps" / "client_web_rr" / "app" / "lib" / "helper.ts", "export const helper = 1;\n")
    _write(
        rr_repo / "apps" / "client_web_rr" / "app" / "routes" / "home.tsx",
        """import type { Route } from "./+types/home";
import type { RootRoute } from "../+types/root";
import { helper } from "~/lib/helper";
export const meta = (_args: Route.MetaArgs, _root: RootRoute.LoaderArgs) => helper;
""",
    )
    _write(
        rr_repo / "apps" / "svelte_app" / "src" / "routes" / "+page.ts",
        """import type { PageLoad } from "./$types";
import type { LayoutData } from "../$types.js";
import { API_URL } from "astro:env/client";
export const load: PageLoad = (_d: LayoutData) => ({ api: API_URL });
""",
    )

    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Eidos Test",
        "GIT_AUTHOR_EMAIL": "test@eidos.dev",
        "GIT_COMMITTER_NAME": "Eidos Test",
        "GIT_COMMITTER_EMAIL": "test@eidos.dev",
    }
    subprocess.run(["git", "init", "-b", "main"], cwd=rr_repo, check=True, env=git_env, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=rr_repo, check=True, env=git_env, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=rr_repo, check=True, env=git_env, capture_output=True)

    rr_cfg = load_repo_config(rr_eidos)
    rr_idx = ArchitecturalIndex(db_path=rr_eidos / ".cache" / "index.db", repo_root=rr_repo, eidos_dir=rr_eidos)
    try:
        rr_idx.sync(force=True)
        rr_summary = collect_unresolved_js_ts_imports(
            rr_repo, conn=rr_idx._get_connection(), eidos_dir=rr_eidos, repo_config=rr_cfg
        )
        assert rr_summary.unresolved_count == 0
        assert rr_summary.format_warning() is None
    finally:
        rr_idx.close()

    # Clean working-tree drift under fail_on_warnings=true must report 0 warnings and is_clean=True
    drift_res = detect_drift(repo_root=rr_repo, eidos_dir=rr_eidos, uncommitted=True)
    assert drift_res.is_clean is True
    assert drift_res.validation_warnings == []

    # Bypass attempts and real broken relative imports must still be flagged
    broken_summary = collect_unresolved_js_ts_imports(
        rr_repo,
        imports=[
            ("apps/client_web_rr/app/routes/home.tsx", "./+types/home", 1),
            ("apps/client_web_rr/app/routes/home.tsx", "./+types/../secret", 2),
            ("apps/client_web_rr/app/routes/home.tsx", "./+types", 3),
            ("apps/client_web_rr/app/routes/home.tsx", "./truly_missing", 4),
            ("apps/client_web_rr/app/routes/home.tsx", "../missing_parent", 5),
        ],
        known_files={"apps/client_web_rr/app/routes/home.tsx"},
    )
    assert broken_summary.unresolved_count == 4
    assert "./+types/home" not in broken_summary.sample_specifiers
    assert set(broken_summary.sample_specifiers) == {
        "./+types/../secret",
        "./+types",
        "./truly_missing",
        "../missing_parent",
    }

    # 3. Committed cross-rootDirs import resolution (extends + ${configDir} + escape rejection + boundaries)
    roots_repo = tmp_path / "rootdirs_graph_repo"
    roots_repo.mkdir()
    roots_eidos = roots_repo / "eidos"
    init_repository(roots_repo, title="RootDirsGraph")
    _write_container_spec(
        roots_eidos,
        filename="ui.md",
        cnt_id="CNT-UI",
        title="UI",
        source_path="src/views/**",
        deny=["CNT-GEN"],
    )
    _write_container_spec(
        roots_eidos,
        filename="gen.md",
        cnt_id="CNT-GEN",
        title="Generated",
        source_path="generated/**",
    )
    _write(
        roots_repo / "tsconfig.base.json",
        json.dumps(
            {
                "compilerOptions": {
                    "rootDirs": ["${configDir}/src", "${configDir}/generated", "../../outside_escape"],
                }
            }
        ),
    )
    _write(roots_repo / "tsconfig.json", json.dumps({"extends": "./tsconfig.base.json"}))
    _write(roots_repo / "generated" / "views" / "profile.gen.ts", "export const genProfile = 1;\n")
    _write(
        roots_repo / "src" / "views" / "profile.ts",
        'import { genProfile } from "./profile.gen";\nexport const p = genProfile;\n',
    )

    roots_ctx = discover_ts_config_context(roots_repo, {"src/views/profile.ts", "generated/views/profile.gen.ts"})
    roots_cfg = roots_ctx.for_file("src/views/profile.ts")
    assert roots_cfg is not None
    assert roots_cfg.root_dirs == ("src", "generated")
    # Edge-case guards on _iter_ts_root_dirs_candidates & module_to_file fallback
    assert _iter_ts_root_dirs_candidates("other/file.ts", "./x", roots_cfg) == []
    assert _iter_ts_root_dirs_candidates("src/views/profile.ts", "../../../outside", roots_cfg) == []
    assert _iter_ts_root_dirs_candidates("src/views/profile.ts", "./profile.gen", None) == []
    assert (
        resolve_import_target_file(
            "src/views/profile.ts",
            "./mapped.js",
            {"src/views/profile.ts"},
            {"src/views/mapped": "src/views/mapped.custom"},
            repo_root=roots_repo,
            ts_context=roots_ctx,
        )
        == "src/views/mapped.custom"
    )
    assert (
        resolve_import_target_file(
            "src/views/profile.ts",
            "./profile.gen",
            {"src/views/profile.ts", "generated/views/profile.gen.ts"},
            {},
            repo_root=roots_repo,
            ts_context=roots_ctx,
        )
        == "generated/views/profile.gen.ts"
    )

    roots_idx = ArchitecturalIndex(
        db_path=roots_eidos / ".cache" / "index.db", repo_root=roots_repo, eidos_dir=roots_eidos
    )
    try:
        roots_idx.sync(force=True)
        couplings = {
            (r["source_cnt_id"], r["target_cnt_id"], r["target_ref"])
            for r in roots_idx._get_connection()
            .execute("SELECT source_cnt_id, target_cnt_id, target_ref FROM code_couplings;")
            .fetchall()
        }
        assert ("CNT-UI", "CNT-GEN", "generated/views/profile.gen.ts") in couplings
        violations, _ = evaluate_import_boundaries(roots_eidos, repo_root=roots_repo)
        assert any(v["source"] == "CNT-UI" and v["target"] == "CNT-GEN" for v in violations)
    finally:
        roots_idx.close()

    # 4. Excluded/unowned rootDirs disk-probe fallback (e.g. build/generated on disk) + symlink containment
    disk_repo = tmp_path / "rootdirs_disk_repo"
    disk_repo.mkdir()
    outside_secret = tmp_path / "outside_rootdir_secret.d.ts"
    _write(outside_secret, "export type Secret = string;\n")
    _write(
        disk_repo / "tsconfig.json",
        json.dumps({"compilerOptions": {"rootDirs": [".", "./build/generated"]}}),
    )
    _write(disk_repo / "views" / "page.ts", "export const page = 1;\n")
    _write(disk_repo / "build" / "generated" / "views" / "custom_codegen.d.ts", "export type Custom = 1;\n")
    symlink_escape_created = False
    try:
        (disk_repo / "build" / "generated" / "views" / "escape_target.d.ts").symlink_to(outside_secret)
        symlink_escape_created = True
    except OSError:
        pass

    # Longest-matching rootDir wins when resolving back from build/generated/views/custom.ts -> views/page.ts
    disk_ctx = discover_ts_config_context(disk_repo, {"views/page.ts"})
    assert (
        resolve_import_target_file(
            "build/generated/views/custom.ts",
            "./page",
            {"views/page.ts"},
            {},
            repo_root=disk_repo,
            ts_context=disk_ctx,
        )
        == "views/page.ts"
    )

    disk_imports = [
        ("views/page.ts", "./custom_codegen", 1),
        ("views/page.ts", "./truly_missing", 2),
    ]
    if symlink_escape_created:
        disk_imports.append(("views/page.ts", "./escape_target", 3))
    disk_summary = collect_unresolved_js_ts_imports(
        disk_repo,
        imports=disk_imports,
        known_files={"views/page.ts"},
    )
    expected_unresolved = {"./truly_missing"} | ({"./escape_target"} if symlink_escape_created else set())
    assert set(disk_summary.sample_specifiers) == expected_unresolved
    assert disk_summary.unresolved_count == len(expected_unresolved)
