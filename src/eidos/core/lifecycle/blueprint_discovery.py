"""Deterministic brownfield repository blueprint discovery (CMP-LIFECYCLE-SCAFFOLDER)."""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Any

import orjson

from eidos.core.spec.parser import parse_spec_file
from eidos.core.workspace.project import (
    _POLYGLOT_TEST_CODE_EXTS,
    STANDARD_EXCLUDED_DIRS,
    _is_test_dir_segment,
    _safe_resolve_or_none,
    extract_entity_paths,
    is_dotnet_bin_dir,
    is_polyglot_test_file,
    match_path_pattern,
)
from eidos.core.workspace.project_git import discover_nested_subproject_prefixes


def _scan_live_specs_by_id(eidos_dir: Path) -> dict[str, tuple[Path, str, dict[str, Any]]]:
    """Scan live .md files under eidos_dir directly without warming or mutating ArchitecturalIndex."""
    if not eidos_dir.is_dir():
        return {}
    specs_by_id: dict[str, tuple[Path, str, dict[str, Any]]] = {}
    resolved_root = _safe_resolve_or_none(eidos_dir)
    if resolved_root is None:
        return {}
    for p in sorted(eidos_dir.rglob("*.md")):
        if p.is_symlink() or not p.is_file():
            continue
        if p.name.startswith("_") or p.name.lower() == "readme.md":
            continue
        try:
            rel_parts = p.resolve().relative_to(resolved_root).parts
        except ValueError:
            continue
        if any(part in (".cache", "deltas", "archive") for part in rel_parts) or (
            rel_parts and rel_parts[0].lower() == "memory"
        ):
            continue
        doc = parse_spec_file(p)
        if (
            doc.doc_id
            and doc.doc_type
            and doc.doc_id != "SYS-UNINITIALIZED"
            and doc.doc_type not in ("delta/mutation", "agent/memory")
        ):
            specs_by_id[doc.doc_id] = (p.resolve(), doc.doc_type, doc.frontmatter)
    return specs_by_id


def _slugify_entity_id(prefix: str, raw_name: str, seen_ids: set[str]) -> str:
    """Build a unique uppercase Eidos ID (e.g. CNT-ORDERS-API or CTR-ORDERS-OPENAPI)."""
    stem = re.sub(r"[^A-Za-z0-9]+", "-", raw_name.strip()).strip("-").upper() or "MODULE"
    base = f"{prefix}-{stem}"
    candidate = base
    suffix = 2
    while candidate in seen_ids:
        candidate = f"{base}-{suffix}"
        suffix += 1
    seen_ids.add(candidate)
    return candidate


def _is_source_path_mapped(candidate_path: str, owned_patterns: list[str]) -> bool:
    """Return True when candidate_path is covered by (or encloses) an active CNT-*/CMP-* source_path pattern."""
    norm = candidate_path.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.strip("/")
    if not norm or norm == ".":
        return bool(owned_patterns)
    for pat in owned_patterns:
        raw_pat = pat.strip().replace("\\", "/")
        if not raw_pat:
            continue
        norm_pat = raw_pat
        while norm_pat.startswith("./"):
            norm_pat = norm_pat[2:]
        norm_pat = norm_pat.strip("/")
        if norm_pat == "." or (not norm_pat and raw_pat.startswith("./")):
            return True
        if not norm_pat:
            continue
        if (
            norm_pat == norm
            or norm.startswith(f"{norm_pat}/")
            or norm_pat.startswith(f"{norm}/")
            or match_path_pattern(norm, norm_pat)
            or match_path_pattern(f"{norm}/index", norm_pat)
        ):
            return True
    return False


_CANONICAL_SQL_SCHEMA_RE = re.compile(r"^(?:schema|ddl|[a-z][a-z0-9_-]*schema[a-z0-9_-]*)\.sql$", re.IGNORECASE)


def _detect_contract_protocol(filename: str) -> str | None:
    """Classify a candidate interface specification filename into its canonical tech/contract protocol."""
    lower = filename.lower()
    if lower.endswith(".proto"):
        return "protobuf"
    if lower.endswith((".graphql", ".gql")):
        return "graphql"
    if lower.endswith(".wsdl"):
        return "wsdl"
    if lower.endswith((".avsc", ".avdl")):
        return "avro"
    if lower.endswith(".prisma"):
        return "sql_ddl"
    if lower.endswith(".sql"):
        if _CANONICAL_SQL_SCHEMA_RE.fullmatch(lower):
            return "sql_ddl"
        return None
    if lower.endswith((".yaml", ".yml", ".json")):
        if "openapi" in lower or "swagger" in lower:
            return "openapi"
        if "asyncapi" in lower:
            return "asyncapi"
        if "openrpc" in lower:
            return "json_rpc_stdio"
    return None


def _rel_dir_str(cur: Path, root: Path) -> str:
    rel = cur.relative_to(root).as_posix()
    return rel or "."


def _preferred_source_path(cur: Path, root: Path, sub_candidates: tuple[str, ...] = ("src",)) -> str:
    rel_dir = _rel_dir_str(cur, root)
    for sub in sub_candidates:
        if (cur / sub).is_dir():
            return sub if rel_dir == "." else f"{rel_dir}/{sub}"
    return rel_dir


def _inspect_manifest_container(cur: Path, root: Path, filenames: list[str]) -> list[dict[str, str]]:
    """Extract deterministic container candidates from build/package manifests in a single directory."""
    found: list[dict[str, str]] = []
    rel_dir = _rel_dir_str(cur, root)
    dir_label = root.name if rel_dir == "." else cur.name

    for fn in sorted(filenames):
        lower = fn.lower()
        manifest_rel = fn if rel_dir == "." else f"{rel_dir}/{fn}"
        full = cur / fn
        if full.is_symlink() or not full.is_file():
            continue

        if lower.endswith((".csproj", ".fsproj")):
            stem = Path(fn).stem
            if _is_test_dir_segment(stem) or _is_test_dir_segment(cur.name):
                continue
            try:
                text = full.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            is_web = "microsoft.net.sdk.web" in text.lower() or (cur / "Controllers").is_dir()
            is_exe = "<outputtype>exe</outputtype>" in text.lower()
            ctype = "service" if is_web else ("cli" if is_exe else "library")
            runtime = ".NET / F#" if lower.endswith(".fsproj") else ".NET / C#"
            found.append(
                {
                    "title": stem,
                    "runtime": runtime,
                    "container_type": ctype,
                    "source_path": rel_dir,
                    "manifest": manifest_rel,
                }
            )
            continue

        if fn == "pyproject.toml":
            try:
                text = full.read_text(encoding="utf-8", errors="ignore")
                parsed_toml = tomllib.loads(text)
            except (OSError, tomllib.TOMLDecodeError, ValueError):
                continue
            raw_proj = parsed_toml.get("project")
            proj_tbl = raw_proj if isinstance(raw_proj, dict) else {}
            raw_tool = parsed_toml.get("tool")
            raw_poetry = raw_tool.get("poetry") if isinstance(raw_tool, dict) else None
            poetry_tbl = raw_poetry if isinstance(raw_poetry, dict) else {}
            if not proj_tbl and not poetry_tbl:
                continue
            py_web_deps = {
                "fastapi",
                "flask",
                "django",
                "uvicorn",
                "litestar",
                "starlette",
                "aiohttp",
                "sanic",
                "tornado",
                "gunicorn",
                "hypercorn",
            }
            raw_title = proj_tbl.get("name") or poetry_tbl.get("name")
            title = raw_title.strip() if isinstance(raw_title, str) and raw_title.strip() else dir_label

            py_dep_names: set[str] = set()
            for raw_dep in proj_tbl.get("dependencies") or ():
                if isinstance(raw_dep, str):
                    dep_pkg = re.split(r"[\s\[<>=!~;]", raw_dep.strip(), maxsplit=1)[0].lower().replace("_", "-")
                    if dep_pkg:
                        py_dep_names.add(dep_pkg)
            poetry_deps = poetry_tbl.get("dependencies")
            if isinstance(poetry_deps, dict):
                py_dep_names.update(str(k).lower().replace("_", "-") for k in poetry_deps)

            proj_scripts = proj_tbl.get("scripts")
            poetry_scripts = poetry_tbl.get("scripts")
            has_scripts = bool(
                (isinstance(proj_scripts, dict) and proj_scripts)
                or (isinstance(poetry_scripts, dict) and poetry_scripts)
            )
            if py_dep_names & py_web_deps:
                ctype = "service"
            elif has_scripts:
                ctype = "cli"
            else:
                ctype = "library"
            found.append(
                {
                    "title": title,
                    "runtime": "Python",
                    "container_type": ctype,
                    "source_path": _preferred_source_path(cur, root, ("src",)),
                    "manifest": manifest_rel,
                }
            )
            continue

        if fn == "package.json":
            try:
                pkg = orjson.loads(full.read_bytes())
            except (OSError, orjson.JSONDecodeError):
                continue
            if not isinstance(pkg, dict):
                continue
            if "workspaces" in pkg and not any((cur / d).is_dir() for d in ("src", "app", "pages")):
                continue
            raw_name = str(pkg.get("name") or dir_label).split("/")[-1]
            deps: set[str] = set()
            for dep_key in ("dependencies", "devDependencies"):
                val = pkg.get(dep_key)
                if isinstance(val, dict):
                    deps.update(str(k).lower() for k in val)
            is_ts = (cur / "tsconfig.json").is_file() or "typescript" in deps
            if deps & {"react", "vue", "svelte", "next", "vite", "@angular/core"}:
                ctype = "webapp"
            elif deps & {"express", "@nestjs/core", "fastify", "koa", "hono"}:
                ctype = "service"
            elif pkg.get("bin"):
                ctype = "cli"
            else:
                ctype = "library"
            found.append(
                {
                    "title": raw_name,
                    "runtime": "TypeScript / Node.js" if is_ts else "Node.js",
                    "container_type": ctype,
                    "source_path": _preferred_source_path(cur, root, ("src", "app")),
                    "manifest": manifest_rel,
                }
            )
            continue

        if fn == "go.mod":
            try:
                text = full.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            m_mod = re.search(r"^\s*module\s+(\S+)", text, re.MULTILINE)
            if m_mod:
                mod_path = m_mod.group(1).strip('"`').rstrip("/")
                mod_parts = [seg for seg in mod_path.split("/") if seg]
                if len(mod_parts) > 1 and re.fullmatch(r"v\d+", mod_parts[-1]):
                    mod_parts.pop()
                title = mod_parts[-1] if mod_parts else dir_label
            else:
                title = dir_label
            ctype = "service" if (cur / "cmd").is_dir() else "library"
            found.append(
                {
                    "title": title,
                    "runtime": "Go",
                    "container_type": ctype,
                    "source_path": rel_dir,
                    "manifest": manifest_rel,
                }
            )
            continue

        if fn == "Cargo.toml":
            try:
                text = full.read_text(encoding="utf-8", errors="ignore")
                parsed_cargo = tomllib.loads(text)
            except (OSError, tomllib.TOMLDecodeError, ValueError):
                continue
            raw_pkg = parsed_cargo.get("package")
            if not isinstance(raw_pkg, dict) or not raw_pkg:
                continue
            raw_name = raw_pkg.get("name")
            title = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else dir_label
            ctype = "cli" if (cur / "src" / "main.rs").is_file() else "library"
            found.append(
                {
                    "title": title,
                    "runtime": "Rust",
                    "container_type": ctype,
                    "source_path": _preferred_source_path(cur, root, ("src",)),
                    "manifest": manifest_rel,
                }
            )
            continue

        if fn in ("pom.xml", "build.gradle", "build.gradle.kts"):
            try:
                text = full.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            lower_txt = text.lower()
            is_kt = fn.endswith(".kts") or (cur / "src" / "main" / "kotlin").is_dir()
            ctype = "service" if any(k in lower_txt for k in ("spring-boot", "quarkus", "micronaut")) else "library"
            found.append(
                {
                    "title": dir_label,
                    "runtime": "Kotlin / JVM" if is_kt else "Java / JVM",
                    "container_type": ctype,
                    "source_path": _preferred_source_path(cur, root, ("src/main", "src")),
                    "manifest": manifest_rel,
                }
            )

    return found


_REST_HTTP_DISCOVERY_EXTS: frozenset[str] = frozenset(
    {".cs", ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".java", ".kt", ".kts", ".go"}
)
_REST_HTTP_GROUP_DIR_NAMES: frozenset[str] = frozenset(
    {"controllers", "controller", "routers", "router", "routes", "endpoints", "handlers", "api"}
)
_REST_HTTP_GENERIC_PARENTS: frozenset[str] = frozenset(
    {"src", "app", "main", "java", "kotlin", "pkg", "internal", "cmd", "lib"}
)


def _has_modern_http_route_hint(suffix: str, content: str) -> bool:
    """Fast substring pre-filter before AST HTTP route extraction (DEC-CORE-MODERN-REST-PARITY-ONLY)."""
    if not content:
        return False
    if suffix == ".cs":
        return "Http" in content or ".Map" in content
    if suffix == ".py":
        if "@" in content and any(
            tok in content
            for tok in (
                ".get(",
                ".post(",
                ".put(",
                ".delete(",
                ".patch(",
                ".options(",
                ".head(",
                ".route(",
                ".api_route(",
            )
        ):
            return True
        return any(tok in content for tok in (".add_api_route(", ".add_route(", "Route("))
    if suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
        return any(
            tok in content
            for tok in (
                "@Controller",
                "@Get",
                "@Post",
                "@Put",
                "@Delete",
                "@Patch",
                ".get(",
                ".post(",
                ".put(",
                ".delete(",
                ".patch(",
                ".route(",
            )
        )
    if suffix in (".java", ".kt", ".kts"):
        return "Mapping" in content or any(tok in content for tok in ("@GET", "@POST", "@PUT", "@DELETE", "@PATCH"))
    if suffix == ".go":
        return "HandleFunc" in content or any(
            tok in content
            for tok in (
                ".GET(",
                ".POST(",
                ".PUT(",
                ".DELETE(",
                ".PATCH(",
                ".Get(",
                ".Post(",
                ".Put(",
                ".Delete(",
                ".Patch(",
            )
        )
    return False


def _rest_contract_label(spec_target: str, is_dir: bool) -> str:
    """Derive a descriptive uppercase-friendly slug label for a discovered rest_http contract candidate."""
    parts = [p for p in spec_target.replace("\\", "/").split("/") if p and p != "."]
    if not parts:
        return "API-HTTP"
    if not is_dir:
        stem = Path(parts[-1]).stem
        parents = [p for p in parts[:-1] if p.lower() not in _REST_HTTP_GENERIC_PARENTS]
        if stem.lower() in ("main", "app", "index", "server", "routes", "router", "program") and parents:
            return f"{parents[-1]}-HTTP"
        if parents:
            return f"{parents[-1]}-{stem}-HTTP"
        return f"{stem}-HTTP"
    tail = parts[-1]
    if tail.lower() in (_REST_HTTP_GROUP_DIR_NAMES | _REST_HTTP_GENERIC_PARENTS):
        meaningful = [p for p in parts[:-1] if p.lower() not in _REST_HTTP_GENERIC_PARENTS]
        if meaningful:
            return f"{meaningful[-1]}-HTTP"
    return f"{tail}-HTTP"


def _is_path_covered_by_contract_patterns(candidate_path: str, patterns: list[str]) -> bool:
    """Return True when ``candidate_path`` itself is covered by at least one pattern (never by a narrower child pattern)."""
    norm = candidate_path.strip().replace("\\", "/").strip("/")
    if not norm or not patterns:
        return False
    for pat in patterns:
        norm_pat = pat.strip().replace("\\", "/").strip("/")
        if not norm_pat:
            continue
        if norm_pat == ".":
            return True
        if norm == ".":
            continue
        if norm_pat == norm or norm.startswith(f"{norm_pat}/") or match_path_pattern(norm, norm_pat):
            return True
    return False


def _is_contract_target_mapped(
    spec_target: str,
    member_files: list[str],
    mapped_contract_patterns: list[str],
) -> bool:
    """Return True when a discovered rest_http directory or file set is covered by an active CTR-* specification_file."""
    if not mapped_contract_patterns:
        return False
    if (len(member_files) <= 1 or spec_target not in member_files) and _is_path_covered_by_contract_patterns(
        spec_target, mapped_contract_patterns
    ):
        return True
    return bool(member_files) and all(
        _is_path_covered_by_contract_patterns(rf, mapped_contract_patterns) for rf in member_files
    )


def discover_repository_blueprint(
    repo_root: Path,
    eidos_dir: Path | None = None,
) -> dict[str, Any]:
    """Deterministically scan a polyglot repository to propose CNT-* containers, CTR-* contracts, test roots, and unmapped source_path gaps.

    Zero AI calls (read-only static filesystem inspection). Prunes standard excluded directories,
    dot-directories, the specification root, and .NET bin/obj build outputs.
    """
    root = repo_root.resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Repository directory '{repo_root}' not found.")
    spec_dir = (eidos_dir if eidos_dir is not None else root / "eidos").resolve()

    owned_source_patterns: list[str] = []
    mapped_contract_patterns: list[str] = []
    openapi_covered_source_patterns: list[str] = []
    if spec_dir.is_dir():
        active_code_owners: dict[str, list[str]] = {}
        comp_parent_cnt: dict[str, str] = {}
        owner_provides: dict[str, set[str]] = {}
        active_openapi_ids: set[str] = set()
        openapi_provider_ids: set[str] = set()
        for eid, (_p, doc_type, fm) in _scan_live_specs_by_id(spec_dir).items():
            if str(fm.get("status", "active")).lower() in ("deprecated", "retired"):
                continue
            if doc_type in ("tech/container", "tech/component"):
                epaths = extract_entity_paths(fm)
                owned_source_patterns.extend(epaths)
                active_code_owners[eid] = epaths
                if doc_type == "tech/component":
                    p_cnt = str(fm.get("container") or "").strip()
                    if p_cnt:
                        comp_parent_cnt[eid] = p_cnt
                ctrs_block = fm.get("contracts")
                if isinstance(ctrs_block, dict):
                    provides = ctrs_block.get("provides")
                    if isinstance(provides, list):
                        owner_provides[eid] = {str(x).strip() for x in provides if isinstance(x, str) and x.strip()}
            elif doc_type == "tech/contract":
                mapped_contract_patterns.extend(extract_entity_paths(fm))
                if str(fm.get("protocol", "")).strip().lower() == "openapi":
                    active_openapi_ids.add(eid)
                    prov = fm.get("container") or fm.get("provider")
                    if isinstance(prov, str) and prov.strip():
                        openapi_provider_ids.add(prov.strip())
        if active_openapi_ids:
            for owner_id, provided_ids in owner_provides.items():
                if provided_ids & active_openapi_ids:
                    openapi_provider_ids.add(owner_id)
            for cmp_id, parent_cnt in comp_parent_cnt.items():
                if parent_cnt in openapi_provider_ids:
                    openapi_provider_ids.add(cmp_id)
            for owner_id in openapi_provider_ids:
                openapi_covered_source_patterns.extend(active_code_owners.get(owner_id, ()))

    containers: list[dict[str, Any]] = []
    contracts: list[dict[str, Any]] = []
    test_roots: list[str] = []
    code_top_dirs: set[str] = set()
    rest_routes_by_dir: dict[str, list[tuple[str, int]]] = {}
    discovered_openapi_files: list[str] = []
    container_manifest_dirs: list[tuple[str, str]] = []
    http_indexer: Any = None
    seen_cnt_ids: set[str] = set()
    seen_ctr_ids: set[str] = set()
    skip_top_non_code = {"docs", "assets", "eidos", "scripts", "examples", "samples"}
    nested_subproject_prefixes = {
        pfx.strip("/")
        for pfx in discover_nested_subproject_prefixes(root)
        if _safe_resolve_or_none(root / pfx / "eidos") != spec_dir
    }

    for dirpath, dirnames, filenames in os.walk(root):
        cur = Path(dirpath)
        cur_rel = _rel_dir_str(cur, root)

        # Record test directories and avoid treating test projects as production containers
        pruned_dirs: list[str] = []
        for d in sorted(dirnames):
            child = cur / d
            if child.is_symlink():
                continue
            child_res = _safe_resolve_or_none(child)
            child_rel = d if cur_rel == "." else f"{cur_rel}/{d}"
            if (
                child_res is None
                or not child_res.is_relative_to(root)
                or d in STANDARD_EXCLUDED_DIRS
                or d.startswith(".")
                or child_res == spec_dir
                or child_rel in nested_subproject_prefixes
                or is_dotnet_bin_dir(child)
            ):
                continue
            if _is_test_dir_segment(d, allow_root_names=(cur == root)):
                test_roots.append(child_rel)
                continue
            pruned_dirs.append(d)
        dirnames[:] = pruned_dirs

        for item in _inspect_manifest_container(cur, root, filenames):
            sp = item["source_path"]
            container_manifest_dirs.append((cur_rel, sp))
            containers.append(
                {
                    "suggested_id": _slugify_entity_id("CNT", item["title"], seen_cnt_ids),
                    "title": item["title"],
                    "runtime": item["runtime"],
                    "container_type": item["container_type"],
                    "source_path": sp,
                    "manifest": item["manifest"],
                    "already_mapped": _is_source_path_mapped(sp, owned_source_patterns),
                }
            )

        top_seg = cur_rel.split("/", 1)[0] if cur_rel != "." else ""
        in_non_code_top = bool(top_seg and top_seg.lower() in skip_top_non_code)

        for fn in sorted(filenames):
            full_file = cur / fn
            if full_file.is_symlink():
                continue
            res_file = _safe_resolve_or_none(full_file)
            if res_file is None or not res_file.is_relative_to(root):
                continue
            rel_file = fn if cur_rel == "." else f"{cur_rel}/{fn}"
            protocol = _detect_contract_protocol(fn)
            if protocol == "sql_ddl" and fn.lower().endswith(".sql") and in_non_code_top:
                protocol = None
            if protocol is not None:
                stem = Path(fn).stem
                label = (
                    f"{cur.name}-{stem}"
                    if cur_rel != "." and stem.lower() in ("openapi", "swagger", "schema", "asyncapi", "ddl")
                    else stem
                )
                already_mapped = any(match_path_pattern(rel_file, pat) for pat in mapped_contract_patterns)
                if protocol == "openapi":
                    discovered_openapi_files.append(rel_file)
                contracts.append(
                    {
                        "suggested_id": _slugify_entity_id("CTR", label, seen_ctr_ids),
                        "protocol": protocol,
                        "specification_file": rel_file,
                        "already_mapped": already_mapped,
                    }
                )
            else:
                suffix = Path(fn).suffix.lower()
                if suffix in _POLYGLOT_TEST_CODE_EXTS and cur_rel != "." and not in_non_code_top:
                    code_top_dirs.add(top_seg)
                if (
                    suffix in _REST_HTTP_DISCOVERY_EXTS
                    and not in_non_code_top
                    and not is_polyglot_test_file(Path(rel_file), repo_root=root, eidos_dir=spec_dir)
                    and not is_polyglot_test_file(Path(fn))
                ):
                    full_file = cur / fn
                    try:
                        if full_file.stat().st_size > 262_144:
                            continue
                        content = full_file.read_text(encoding="utf-8", errors="ignore")
                    except OSError:
                        continue
                    if _has_modern_http_route_hint(suffix, content):
                        if http_indexer is None:
                            from eidos.core.index.ast.indexer import get_ast_indexer

                            http_indexer = get_ast_indexer()
                        from eidos.core.index.http.ast_http import extract_http_endpoints_with_metadata

                        endpoints = extract_http_endpoints_with_metadata(http_indexer, full_file, content)
                        if endpoints:
                            rest_routes_by_dir.setdefault(cur_rel, []).append((rel_file, len(endpoints)))

    # Promote cli/library containers to 'service' when modern HTTP routes are discovered under their source_path
    discovered_route_files = [rf for entries in rest_routes_by_dir.values() for rf, _ in entries]
    single_container = len(containers) == 1
    if discovered_route_files:
        for cnt in containers:
            sp = cnt["source_path"]
            if cnt["container_type"] in ("cli", "library") and (
                (sp != "." and any(rf == sp or rf.startswith(f"{sp}/") for rf in discovered_route_files))
                or (sp == "." and single_container)
            ):
                cnt["container_type"] = "service"

    # Co-located OpenAPI files inside a container directory (or root in a single-container repo) cover its routes
    for manifest_dir, sp in container_manifest_dirs:
        if manifest_dir == ".":
            if single_container and discovered_openapi_files:
                openapi_covered_source_patterns.append(sp)
            continue
        if any(oapi == manifest_dir or oapi.startswith(f"{manifest_dir}/") for oapi in discovered_openapi_files):
            openapi_covered_source_patterns.append(manifest_dir)
            if sp != ".":
                openapi_covered_source_patterns.append(sp)

    for dir_rel in sorted(rest_routes_by_dir):
        entries = rest_routes_by_dir[dir_rel]
        if dir_rel == "." and len(entries) > 1:
            # Multiple route files at repository root cannot share a directory target; evaluate each file individually.
            for rf, cnt in entries:
                if _is_path_covered_by_contract_patterns(rf, mapped_contract_patterns):
                    file_mapped = True
                elif _is_path_covered_by_contract_patterns(rf, openapi_covered_source_patterns):
                    continue
                else:
                    file_mapped = False
                label = _rest_contract_label(rf, is_dir=False)
                contracts.append(
                    {
                        "suggested_id": _slugify_entity_id("CTR", label, seen_ctr_ids),
                        "protocol": "rest_http",
                        "specification_file": rf,
                        "route_count": cnt,
                        "already_mapped": file_mapped,
                    }
                )
            continue
        dir_leaf = dir_rel.rsplit("/", 1)[-1].lower() if dir_rel != "." else ""
        use_dir = dir_rel != "." and (len(entries) > 1 or dir_leaf in _REST_HTTP_GROUP_DIR_NAMES)
        spec_target = dir_rel if use_dir else entries[0][0]
        route_count = sum(cnt for _, cnt in entries)
        member_files = [rf for rf, _ in entries]
        is_rest_mapped = _is_contract_target_mapped(spec_target, member_files, mapped_contract_patterns)
        if is_rest_mapped:
            label = _rest_contract_label(spec_target, is_dir=use_dir)
            contracts.append(
                {
                    "suggested_id": _slugify_entity_id("CTR", label, seen_ctr_ids),
                    "protocol": "rest_http",
                    "specification_file": spec_target,
                    "route_count": route_count,
                    "already_mapped": True,
                }
            )
            continue
        if _is_contract_target_mapped(spec_target, member_files, openapi_covered_source_patterns):
            continue

        mapped_files_set = {
            rf for rf, _ in entries if _is_path_covered_by_contract_patterns(rf, mapped_contract_patterns)
        }
        openapi_files_set = {
            rf
            for rf, _ in entries
            if rf not in mapped_files_set and _is_path_covered_by_contract_patterns(rf, openapi_covered_source_patterns)
        }
        covered_files_set = mapped_files_set | openapi_files_set

        if not covered_files_set:
            label = _rest_contract_label(spec_target, is_dir=use_dir)
            contracts.append(
                {
                    "suggested_id": _slugify_entity_id("CTR", label, seen_ctr_ids),
                    "protocol": "rest_http",
                    "specification_file": spec_target,
                    "route_count": route_count,
                    "already_mapped": False,
                }
            )
            continue

        # Partial directory coverage: report mapped and uncovered route files individually (and omit OpenAPI-covered
        # files) so unmapped sibling route files are surfaced rather than hidden or grouped with covered ones.
        for rf, cnt in entries:
            if rf in mapped_files_set:
                file_mapped = True
            elif rf in covered_files_set:
                continue
            else:
                file_mapped = False
            label = _rest_contract_label(rf, is_dir=False)
            contracts.append(
                {
                    "suggested_id": _slugify_entity_id("CTR", label, seen_ctr_ids),
                    "protocol": "rest_http",
                    "specification_file": rf,
                    "route_count": cnt,
                    "already_mapped": file_mapped,
                }
            )

    unmapped_roots_set: set[str] = set()
    for cnt in containers:
        sp = cnt["source_path"]
        if not cnt["already_mapped"] and sp != ".":
            unmapped_roots_set.add(sp)
    for top_dir in sorted(code_top_dirs):
        if not _is_source_path_mapped(top_dir, owned_source_patterns) and not any(
            r == top_dir or r.startswith(f"{top_dir}/") for r in unmapped_roots_set
        ):
            unmapped_roots_set.add(top_dir)

    test_roots_sorted = sorted(set(test_roots))
    unmapped_code_roots = sorted(unmapped_roots_set)
    return {
        "repo_root": str(root),
        "eidos_dir": str(spec_dir),
        "eidos_initialized": spec_dir.is_dir(),
        "containers": containers,
        "contracts": contracts,
        "test_roots": test_roots_sorted,
        "unmapped_code_roots": unmapped_code_roots,
        "summary": {
            "containers_found": len(containers),
            "containers_unmapped": sum(1 for c in containers if not c["already_mapped"]),
            "contracts_found": len(contracts),
            "contracts_unmapped": sum(1 for c in contracts if not c["already_mapped"]),
            "test_roots_found": len(test_roots_sorted),
            "unmapped_code_roots_found": len(unmapped_code_roots),
        },
    }
