"""Polyglot test_binding AST verification and source/contract path validation helpers."""

from __future__ import annotations

import ast
import contextlib
import hashlib
import re
from collections.abc import Callable
from pathlib import Path

from eidos.core.index.ast.indexer import get_ast_indexer
from eidos.core.index.ast_diff import AST_DIFF_EXTS
from eidos.core.spec.contracts.cli import _parse_python_ast
from eidos.core.spec.contracts.parity import ContractParityValidator
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.spec.surface_validator import (
    PublicSurfaceValidator,
    resolve_all_source_paths,
    resolve_source_path,
)
from eidos.core.workspace.config import DriftChecksConfig
from eidos.core.workspace.project import parse_test_binding, resolve_spec_and_repo_roots

TEST_SYMBOL_CACHE: dict[tuple[str, int, str], tuple[set[str], set[str]]] = {}

_NON_CODE_TOP_DIRS: frozenset[str] = frozenset({"eidos", ".spec", "tests", "test", "docs", "doc", "assets", "schemas"})
_CODE_MANIFEST_FILES: frozenset[str] = frozenset(
    {
        "go.mod",
        "cargo.toml",
        "package.json",
        "pyproject.toml",
        "setup.py",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "cmakelists.txt",
        "mix.exs",
        "gemfile",
        "composer.json",
    }
)
_INACTIVE_STATUSES: frozenset[str] = frozenset(
    {"planned", "proposed", "draft", "deprecated", "retired", "discarded", "rejected"}
)
_SUNSET_STATUSES: frozenset[str] = frozenset({"proposed", "deprecated", "retired", "discarded", "rejected"})
_MULTI_TARGET_PROTOCOLS: frozenset[str] = frozenset(
    {"rest_http", "cli_args", "code_interface", "sql_ddl", "trpc", "websocket", "mcp"}
)


def forward_report_as_warnings(src_report: ValidationReport, dst_report: ValidationReport) -> None:
    """Route errors and warnings from a scratch ValidationReport exclusively into dst_report.warnings."""
    for msgs in src_report.schema_errors.values():
        for msg in msgs:
            if msg not in dst_report.warnings:
                dst_report.warnings.append(msg)
    for ref in src_report.broken_references:
        if ref not in dst_report.warnings:
            dst_report.warnings.append(ref)
    for warn in src_report.warnings:
        if warn not in dst_report.warnings:
            dst_report.warnings.append(warn)


def extract_cached_test_symbols(
    test_file: Path,
    raw_bytes: bytes,
    source: str,
    *,
    cache: dict[tuple[str, int, str], tuple[set[str], set[str]]] | None = None,
) -> tuple[set[str], set[str]]:
    """Return cached (unqualified_names, qualified_names) for test_file via the polyglot AST indexer."""
    eff_cache = TEST_SYMBOL_CACHE if cache is None else cache
    digest = hashlib.sha256(raw_bytes).hexdigest()
    cache_key = (str(test_file), len(raw_bytes), digest)
    cached = eff_cache.get(cache_key)
    if cached is not None:
        return cached

    unqualified_names: set[str] = set()
    qualified_names: set[str] = set()

    if test_file.suffix.lower() == ".py":
        try:
            tree = _parse_python_ast(source)
        except (SyntaxError, ValueError):
            tree = None
        if tree is not None:

            def _walk_py_stmts(stmts: list[ast.stmt], class_stack: tuple[str, ...]) -> None:
                for stmt in stmts:
                    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        unqualified_names.add(stmt.name)
                        if class_stack:
                            full_parent = "::".join(class_stack)
                            qualified_names.add(f"{full_parent}::{stmt.name}")
                            qualified_names.add(f"{full_parent}/{stmt.name}")
                            if len(class_stack) > 1:
                                qualified_names.add(f"{class_stack[-1]}::{stmt.name}")
                                qualified_names.add(f"{class_stack[-1]}/{stmt.name}")
                        _walk_py_stmts(stmt.body, ())
                    elif isinstance(stmt, ast.ClassDef):
                        unqualified_names.add(stmt.name)
                        next_stack = (*class_stack, stmt.name)
                        _walk_py_stmts(stmt.body, next_stack)
                    elif isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While)):
                        _walk_py_stmts(stmt.body, class_stack)
                        _walk_py_stmts(stmt.orelse, class_stack)
                    elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                        _walk_py_stmts(stmt.body, class_stack)
                    elif isinstance(stmt, (ast.Try, ast.TryStar)):
                        _walk_py_stmts(stmt.body, class_stack)
                        _walk_py_stmts(stmt.orelse, class_stack)
                        _walk_py_stmts(stmt.finalbody, class_stack)
                        for handler in stmt.handlers:
                            _walk_py_stmts(handler.body, class_stack)
                    elif isinstance(stmt, ast.Match):
                        for case in stmt.cases:
                            _walk_py_stmts(case.body, class_stack)
                    elif not class_stack and isinstance(stmt, ast.Assign):
                        for tgt in stmt.targets:
                            if isinstance(tgt, ast.Name):
                                unqualified_names.add(tgt.id)
                    elif not class_stack and isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                        unqualified_names.add(stmt.target.id)

            _walk_py_stmts(tree.body, ())
            if len(eff_cache) >= 512:
                eff_cache.clear()
            eff_cache[cache_key] = (unqualified_names, qualified_names)
            return unqualified_names, qualified_names

    indexer = get_ast_indexer()
    test_funcs = indexer.list_test_functions(test_file, content=source)
    if test_file.suffix.lower() in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte"}:
        from eidos.core.index.ast.test_spans import iter_test_function_spans

        test_funcs = {
            *test_funcs,
            *(name for name, *_ in iter_test_function_spans(test_file, source, include_ts_suite_prefix=True)),
        }
    symbols = indexer.extract_symbols(test_file, content=source)

    unqualified_names.update(sym.name for sym in symbols if sym.name)
    for k in test_funcs:
        if "::" in k or "/" in k or ("." in k and " " not in k):
            qualified_names.add(k)
            norm_k = k.replace("/", "::")
            if " " not in norm_k:
                norm_k = norm_k.replace(".", "::")
            qualified_names.add(norm_k)
            qualified_names.add(norm_k.replace("::", "/"))
            unqualified_names.add(norm_k.rsplit("::", 1)[-1])
        else:
            unqualified_names.add(k)
    for sym in symbols:
        if sym.parent_symbol and sym.name:
            qualified_names.add(f"{sym.parent_symbol}::{sym.name}")
            qualified_names.add(f"{sym.parent_symbol}/{sym.name}")
            if "." in sym.parent_symbol and " " not in sym.parent_symbol:
                norm_parent = sym.parent_symbol.replace(".", "::")
                qualified_names.add(f"{norm_parent}::{sym.name}")
                qualified_names.add(f"{norm_parent}/{sym.name}")

    if len(eff_cache) >= 512:
        eff_cache.clear()
    eff_cache[cache_key] = (unqualified_names, qualified_names)
    return unqualified_names, qualified_names


def test_symbol_exists(
    test_file: Path,
    symbol_parts: list[str],
    *,
    extract_symbols_fn: Callable[[Path, bytes, str], tuple[set[str], set[str]]] | None = None,
) -> bool:
    """Return True if the target test function/method/subtest symbol exists inside test_file."""
    if not symbol_parts:
        return True
    try:
        raw_bytes = test_file.read_bytes()
        source = raw_bytes.decode("utf-8", errors="replace")
    except OSError:
        return False

    suffix = test_file.suffix.lower()
    leaf_sym = symbol_parts[-1]
    if suffix == ".php":
        return "::".join(symbol_parts) in get_ast_indexer().list_test_functions(test_file, source)
    if suffix in AST_DIFF_EXTS:
        from eidos.core.index.ast.preprocess import matches_bound_test_symbol

        extract_fn = extract_symbols_fn or extract_cached_test_symbols
        unqualified_names, qualified_names = extract_fn(test_file, raw_bytes, source)
        joined_colons = "::".join(symbol_parts)
        if suffix == ".py" and joined_colons.endswith("]") and "[" in joined_colons:
            bracket_idx = joined_colons.find("[")
            if bracket_idx > 0:
                joined_colons = joined_colons[:bracket_idx]
                eff_parts = joined_colons.split("::")
                leaf_sym = eff_parts[-1]
                symbol_parts = eff_parts
        joined_slashes = "/".join(symbol_parts)
        has_dot_qualified = " " not in joined_colons and "." in joined_colons
        norm_colons = joined_colons.replace(".", "::") if has_dot_qualified else joined_colons
        if len(symbol_parts) >= 2 or has_dot_qualified:
            return bool(
                joined_colons in qualified_names
                or norm_colons in qualified_names
                or joined_slashes in qualified_names
                or joined_colons in unqualified_names
                or joined_slashes in unqualified_names
                or any(matches_bound_test_symbol(q, joined_colons, test_file.name) for q in qualified_names)
            )
        return bool(leaf_sym in unqualified_names or leaf_sym in qualified_names)

    stripped_source = re.sub(r"/\*.*?\*/", " ", source, flags=re.DOTALL)
    stripped_source = re.sub(r"(?:^|\s)(?://|#)[^\r\n]*", " ", stripped_source)
    return bool(re.search(rf"\b{re.escape(leaf_sym)}\b", stripped_source))


def validate_test_bindings(
    report: ValidationReport,
    repo_root: Path,
    root_dir: Path,
    has_test_tree: bool,
    *,
    resolve_source_path_fn: Callable[[Path, Path, str], Path | None] = resolve_source_path,
    test_symbol_exists_fn: Callable[[Path, list[str]], bool] = test_symbol_exists,
) -> None:
    """Enforce concrete file::symbol test_binding rules on status: active specs."""
    for doc in report.documents:
        if doc.doc_type == "delta/mutation":
            continue
        model = doc.model
        status = str(model.status or "active").strip().lower()
        if status in _SUNSET_STATUSES:
            continue
        invariants_to_check = model.all_invariants()
        if not invariants_to_check:
            continue

        if status in ("draft", "planned"):
            for inv in invariants_to_check:
                inv_id = str(inv.id or "unknown")
                raw_tb = inv.effective_test_binding()
                if raw_tb and raw_tb.upper() in ("N/A", "NONE"):
                    report.broken_references.append(
                        f"Broken test_binding in {doc.file_path.name}: "
                        f"Invariant '{inv_id}' has invalid test_binding '{raw_tb}' (N/A is not permitted; use TBD while {status})"
                    )
            continue

        for inv in invariants_to_check:
            inv_id = str(inv.id or "unknown")
            raw_tb = inv.effective_test_binding()
            if not raw_tb or raw_tb.upper() in ("N/A", "TBD", "NONE"):
                report.broken_references.append(
                    f"Broken test_binding in {doc.file_path.name}: "
                    f"Invariant '{inv_id}' on status: active specification '{doc.doc_id}' has invalid test_binding '{raw_tb or '<empty>'}' (must declare 'file::symbol')"
                )
                continue
            if "::" not in raw_tb:
                report.broken_references.append(
                    f"Broken test_binding in {doc.file_path.name}: "
                    f"Invariant '{inv_id}' on status: active specification '{doc.doc_id}' has bare file test_binding '{raw_tb}' (missing '::symbol')"
                )
                continue
            parsed_tb = parse_test_binding(raw_tb)
            if parsed_tb is None:
                split_parts = raw_tb.split("::")
                if any(p.strip() for p in split_parts) and any(not p.strip() for p in split_parts):
                    detail = f"has Malformed test_binding '{raw_tb}' (empty symbol after '::')"
                else:
                    detail = f"has invalid test_binding '{raw_tb}'"
                report.broken_references.append(
                    f"Broken test_binding in {doc.file_path.name}: Invariant '{inv_id}' {detail}"
                )
                continue
            file_part, raw_sym = parsed_tb
            sym_parts = (
                re.split(r"(?<!\s)::(?!\s)", raw_sym) if any(ch.isspace() for ch in raw_sym) else raw_sym.split("::")
            )
            if not sym_parts or any(not p.strip() for p in sym_parts):
                report.broken_references.append(
                    f"Broken test_binding in {doc.file_path.name}: "
                    f"Invariant '{inv_id}' has Malformed test_binding '{raw_tb}' (empty symbol after '::')"
                )
                continue
            if has_test_tree:
                resolved_tf = resolve_source_path_fn(repo_root, root_dir, file_part)
                if resolved_tf is None:
                    report.broken_references.append(
                        f"Broken test_binding in {doc.file_path.name}: "
                        f"Invariant '{inv_id}' references '{file_part}' which does not exist on disk"
                    )
                elif sym_parts and not test_symbol_exists_fn(resolved_tf, sym_parts):
                    hint = (
                        "; PHP tests must be enabled and unique: use a namespace-qualified Class::method "
                        "or a complete Pest describe::title binding"
                        if resolved_tf.suffix.lower() == ".php"
                        else ""
                    )
                    report.broken_references.append(
                        f"Broken test_binding in {doc.file_path.name}: "
                        f"Invariant '{inv_id}' references symbol '{'::'.join(sym_parts)}' which does not exist in '{file_part}'{hint}"
                    )
                elif resolved_tf.suffix.lower() == ".php":
                    from eidos.core.index.ast.indexer import extract_test_file_cache_payload

                    php_funcs, php_file_tokens, _, _ = extract_test_file_cache_payload(
                        file_part, resolved_tf.read_text(encoding="utf-8", errors="replace")
                    )
                    tokens = php_funcs.get("::".join(sym_parts), []) if sym_parts else php_file_tokens
                    if inv_id not in tokens:
                        report.broken_references.append(
                            f"Broken test_binding in {doc.file_path.name}: Invariant '{inv_id}' "
                            f"must occur in its own enabled, uniquely qualified PHP test '{raw_tb}'"
                        )


def _detect_source_and_test_trees(
    report: ValidationReport,
    spec_root: Path,
    repo_root: Path,
    root_dir: Path,
    *,
    resolve_source_path_fn: Callable[[Path, Path, str], Path | None],
) -> tuple[bool, bool]:
    """Return ``(has_source_tree, has_test_tree)`` indicating whether code/test trees exist on disk."""
    candidate_paths: list[str] = []
    candidate_test_files: list[str] = []
    for doc in report.documents:
        model = doc.model
        if doc.doc_type in ("tech/container", "tech/component"):
            candidate_paths.extend(model.source_paths())
        elif doc.doc_type == "tech/contract":
            sf = model.specification_file
            if isinstance(sf, str) and sf.strip() and not sf.strip().lower().endswith(".md"):
                candidate_paths.append(sf.strip())
        for inv in model.all_invariants():
            raw_bind = inv.effective_test_binding()
            if isinstance(raw_bind, str):
                bind_val = raw_bind.strip()
                if (
                    bind_val
                    and bind_val.upper() not in ("N/A", "TBD", "NONE")
                    and not bind_val.lower().endswith(".md")
                    and "::" in bind_val
                ):
                    tf = bind_val.split("::", 1)[0].strip()
                    if tf:
                        candidate_test_files.append(tf)

    has_repo_code_footprint = False
    if repo_root != spec_root or repo_root != root_dir.resolve():
        if (repo_root / "src").exists():
            has_repo_code_footprint = True
        else:
            with contextlib.suppress(OSError):
                for child in repo_root.iterdir():
                    cname = child.name
                    if cname.startswith("."):
                        continue
                    if child.is_dir() and cname.lower() not in _NON_CODE_TOP_DIRS:
                        has_repo_code_footprint = True
                        break
                    if child.is_file() and (
                        cname.lower() in _CODE_MANIFEST_FILES or child.suffix.lower() in AST_DIFF_EXTS
                    ):
                        has_repo_code_footprint = True
                        break

    has_source_tree = has_repo_code_footprint or any(
        resolve_source_path_fn(repo_root, root_dir, p) is not None for p in candidate_paths
    )
    has_test_tree = (
        (repo_root / "tests").exists()
        or (root_dir / "tests").exists()
        or (repo_root / "test").exists()
        or (root_dir / "test").exists()
        or any(resolve_source_path_fn(repo_root, root_dir, tf) is not None for tf in candidate_test_files)
        or (
            has_source_tree
            and any(tf and not tf.replace("\\", "/").startswith(("tests/", "test/")) for tf in candidate_test_files)
        )
    )
    return has_source_tree, has_test_tree


def validate_source_and_contract_paths(
    report: ValidationReport,
    root_dir: Path,
    *,
    checks: DriftChecksConfig | None = None,
    resolve_source_path_fn: Callable[[Path, Path, str], Path | None] = resolve_source_path,
    resolve_all_source_paths_fn: Callable[[Path, Path, str], list[Path]] = resolve_all_source_paths,
    verify_contract_protocol_fn: Callable[[str, SpecDocument, Path | list[Path], ValidationReport], None] | None = None,
    validate_test_bindings_fn: Callable[[ValidationReport, Path, Path, bool], None] | None = None,
) -> None:
    """Verify container/component source_path, contract specification_file, public surface, and invariant test_binding references."""
    eff_checks = checks or DriftChecksConfig()
    spec_root, repo_root = resolve_spec_and_repo_roots(root_dir)
    has_source_tree, has_test_tree = _detect_source_and_test_trees(
        report,
        spec_root,
        repo_root,
        root_dir,
        resolve_source_path_fn=resolve_source_path_fn,
    )

    if validate_test_bindings_fn is not None:
        validate_test_bindings_fn(report, repo_root, root_dir, has_test_tree)
    else:
        validate_test_bindings(
            report,
            repo_root,
            root_dir,
            has_test_tree,
            resolve_source_path_fn=resolve_source_path_fn,
        )

    if not has_source_tree:
        return

    verify_proto = verify_contract_protocol_fn or ContractParityValidator()._verify_contract_protocol
    active_arch_docs: list[SpecDocument] = []
    surface_validator = PublicSurfaceValidator()
    ps_spec_root, _ = resolve_spec_and_repo_roots(root_dir)
    ps_db_path = ps_spec_root / ".cache" / "index.db"
    if ps_db_path.is_file():
        surface_validator.hydrate_persistent_cache(ps_db_path)
    repo_symbol_acc = surface_validator._new_repo_symbol_accumulator()

    def _run_surface_check(target_doc: SpecDocument) -> None:
        if eff_checks.public_surface == "off":
            return
        if eff_checks.public_surface == "warn":
            scratch = ValidationReport()
            surface_validator._verify_entity_public_surface(
                target_doc, repo_root, root_dir, scratch, repo_symbol_acc=repo_symbol_acc
            )
            forward_report_as_warnings(scratch, report)
            return
        surface_validator._verify_entity_public_surface(
            target_doc, repo_root, root_dir, report, repo_symbol_acc=repo_symbol_acc
        )

    def _run_contract_parity(proto: str, target_doc: SpecDocument, target_path: Path | list[Path]) -> None:
        if eff_checks.contract_parity == "off":
            return
        if eff_checks.contract_parity == "warn":
            scratch = ValidationReport()
            verify_proto(proto, target_doc, target_path, scratch)
            forward_report_as_warnings(scratch, report)
            return
        verify_proto(proto, target_doc, target_path, report)

    for doc in report.documents:
        model = doc.model
        status = str(model.status or "active").strip().lower()
        if status in _INACTIVE_STATUSES:
            continue

        if doc.doc_type in ("tech/container", "tech/component"):
            entity_label = "Container" if doc.doc_type == "tech/container" else "Component"
            missing_sp = False
            for raw_sp in model.source_paths():
                if (
                    raw_sp.strip().upper() not in ("N/A", "TBD", "NONE")
                    and resolve_source_path_fn(repo_root, root_dir, raw_sp) is None
                ):
                    missing_sp = True
                    report.broken_references.append(
                        f"Broken source_path in {doc.file_path.name}: "
                        f"{entity_label} '{doc.doc_id}' references '{raw_sp}' which does not exist on disk"
                    )
            if not missing_sp:
                active_arch_docs.append(doc)
        elif doc.doc_type == "tech/contract":
            sf = model.specification_file
            if (
                isinstance(sf, str)
                and sf.strip()
                and sf.strip().upper() not in ("N/A", "TBD", "NONE")
                and not sf.strip().lower().endswith(".md")
            ):
                protocol = str(model.protocol or "").strip().lower()
                if protocol in _MULTI_TARGET_PROTOCOLS:
                    resolved_targets = resolve_all_source_paths_fn(repo_root, root_dir, sf)
                    if not resolved_targets:
                        report.broken_references.append(
                            f"Broken specification_file in {doc.file_path.name}: "
                            f"Contract '{doc.doc_id}' references '{sf}' which does not exist on disk"
                        )
                    else:
                        target_arg: Path | list[Path] = (
                            resolved_targets[0] if len(resolved_targets) == 1 else resolved_targets
                        )
                        _run_contract_parity(protocol, doc, target_arg)
                else:
                    resolved_sf = resolve_source_path_fn(repo_root, root_dir, sf)
                    if resolved_sf is None:
                        report.broken_references.append(
                            f"Broken specification_file in {doc.file_path.name}: "
                            f"Contract '{doc.doc_id}' references '{sf}' which does not exist on disk"
                        )
                    else:
                        _run_contract_parity(protocol, doc, resolved_sf)

    if active_arch_docs:
        if eff_checks.public_surface != "off":
            for arch_doc in active_arch_docs:
                for raw_sp in arch_doc.model.source_paths():
                    for cf in surface_validator._resolve_entry_code_files(raw_sp, repo_root, root_dir):
                        surface_validator._accumulate_file_symbols(cf, repo_symbol_acc)
            for arch_doc in active_arch_docs:
                _run_surface_check(arch_doc)
        active_cmp_docs = [d for d in active_arch_docs if d.doc_type == "tech/component"]
        surface_validator.check_overlapping_component_source_paths(active_cmp_docs, repo_root, root_dir, report)
        if eff_checks.public_surface != "off":
            surface_validator._verify_prose_symbol_drift(active_arch_docs, repo_root, root_dir, report, repo_symbol_acc)
    if ps_spec_root.is_dir():
        surface_validator.flush_persistent_cache(ps_db_path)
