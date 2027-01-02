"""Validator for living specifications against JSON/YAML schemas, references, boundaries, and contracts."""

from __future__ import annotations

import contextlib
import hashlib
import os
import sqlite3
from pathlib import Path
from typing import Any, ClassVar

import jsonschema
import orjson

from eidos.core.spec.boundary_validator import (
    _build_doc_path_to_id_map as _build_doc_path_to_id_map,
)
from eidos.core.spec.boundary_validator import (
    _rel_doc_path as _rel_doc_path,
)
from eidos.core.spec.boundary_validator import (
    evaluate_import_boundaries as _evaluate_import_boundaries,
)
from eidos.core.spec.boundary_validator import (
    format_boundary_violation_message,
    validate_import_boundary_declarations,
)
from eidos.core.spec.contracts.cli import _parse_python_ast as _parse_python_ast
from eidos.core.spec.contracts.parity import ContractParityValidator
from eidos.core.spec.design_validation import VALID_DTCG_TYPES, validate_design_systems
from eidos.core.spec.markdown_dialect import lint_markdown_dialect
from eidos.core.spec.models import (
    ENTITY_ID_PREFIXES,
    TYPE_TO_SCHEMA_NAME,
    SpecDocument,
    ValidationReport,
)
from eidos.core.spec.parser import (
    YamlError,
    is_root_system_spec_file,
    resolve_spec_line_offset,
    safe_load_yaml,
)
from eidos.core.spec.references import (
    _DYNAMIC_ENTITY_ID_PREFIXES as _DYNAMIC_ENTITY_ID_PREFIXES,
)
from eidos.core.spec.references import (
    _ENTITY_ID_TOKEN_RE as _ENTITY_ID_TOKEN_RE,
)
from eidos.core.spec.references import (
    _ID_PATTERN_PREFIX_RE as _ID_PATTERN_PREFIX_RE,
)
from eidos.core.spec.references import (
    check_dict_references,
    check_eidos_ref,
    index_catalog_and_sibling_entities,
    resolve_contained_spec_ref,
    resolve_raw_config_roots,
    schema_error_key,
    validate_architectural_invariants,
    validate_schema_references,
    warn_if_deprecated_dependency,
)
from eidos.core.spec.references import (
    extract_prefixes_from_schema as _extract_prefixes_from_schema,
)
from eidos.core.spec.references import (
    extract_prefixes_from_schema as extract_prefixes_from_schema,
)
from eidos.core.spec.references import (
    is_entity_id as is_entity_id,
)
from eidos.core.spec.surface_validator import (
    PublicSurfaceValidator,
    resolve_all_source_paths,
    resolve_source_path,
)
from eidos.core.spec.surface_validator import (
    _safe_glob as _safe_glob,
)
from eidos.core.spec.test_bindings import (
    TEST_SYMBOL_CACHE,
    extract_cached_test_symbols,
    forward_report_as_warnings,
    test_symbol_exists,
    validate_source_and_contract_paths,
    validate_test_bindings,
)
from eidos.core.workspace.assets import get_v1_schemas_dir
from eidos.core.workspace.config import (
    CONFIG_FILENAME,
    DriftChecksConfig,
    EidosConfig,
    load_repo_config_with_errors,
    validate_config_file,
)
from eidos.core.workspace.project import (
    WorkspaceContext,
    _has_symlink_loop,
    _safe_resolve_or_none,
    find_symlink_ancestor,
    resolve_spec_and_repo_roots,
)


class SpecValidator:
    """Validates specification documents using bundled and custom schemas."""

    def __init__(self):
        self._schema_cache: dict[str, dict] = {}
        self._schema_hash: str = ""
        self.schema_hash: str = ""
        self.entity_id_prefixes: tuple[str, ...] = ENTITY_ID_PREFIXES
        self._load_bundled_schemas()

    def _compute_schema_hash(self) -> str:
        """Compute a deterministic SHA-256 digest across loaded bundled schemas."""
        canonical = {
            k: self._schema_cache[k]
            for k in sorted(self._schema_cache)
            if k.startswith("schemas/v1/") and "/" in k.removeprefix("schemas/v1/")
        }
        return hashlib.sha256(
            orjson.dumps(canonical, option=orjson.OPT_SORT_KEYS | orjson.OPT_NON_STR_KEYS, default=str)
        ).hexdigest()

    def _load_bundled_schemas(self):
        """Preload standard schemas recursively from the assets directory or package data."""
        try:
            schema_dir = get_v1_schemas_dir()
            common_defs_path = schema_dir / "common" / "defs.yaml"
            shared_defs: dict[str, Any] = {}
            if common_defs_path.is_file():
                defs_doc = safe_load_yaml(common_defs_path.read_text(encoding="utf-8")) or {}
                if isinstance(defs_doc, dict) and isinstance(defs_doc.get("$defs"), dict):
                    shared_defs = defs_doc["$defs"]

            extracted_prefixes: set[str] = set(ENTITY_ID_PREFIXES)
            for defs_item in shared_defs.values():
                if isinstance(defs_item, dict):
                    extracted_prefixes.update(_extract_prefixes_from_schema(defs_item))

            all_schema_paths = sorted(p for ext in ("*.schema.yaml", "*.schema.json") for p in schema_dir.rglob(ext))

            for p in all_schema_paths:
                content = p.read_text(encoding="utf-8")
                data = safe_load_yaml(content)
                if isinstance(data, dict):
                    if shared_defs and b'"#/$defs/' in orjson.dumps(data, option=orjson.OPT_NON_STR_KEYS, default=str):
                        merged_defs = dict(shared_defs)
                        if isinstance(data.get("$defs"), dict):
                            merged_defs.update(data["$defs"])
                        data["$defs"] = merged_defs
                    extracted_prefixes.update(_extract_prefixes_from_schema(data))
                rel_path = str(p.relative_to(schema_dir)).replace("\\", "/")
                self._schema_cache[rel_path] = data
                self._schema_cache[f"schemas/v1/{rel_path}"] = data

            _DYNAMIC_ENTITY_ID_PREFIXES.update(extracted_prefixes)
            self.entity_id_prefixes = tuple(sorted(extracted_prefixes))
            self._schema_hash = self._compute_schema_hash()
            self.schema_hash = self._schema_hash
        except (OSError, YamlError) as exc:
            raise RuntimeError(f"Failed to load bundled Eidos schemas: {exc}") from exc

    def resolve_schema(self, doc: SpecDocument) -> dict | None:
        """Resolve the JSON schema for a document deterministically from its type."""
        doc_type_str = doc.doc_type if isinstance(doc.doc_type, str) else None
        if doc_type_str and doc_type_str in TYPE_TO_SCHEMA_NAME:
            schema_name = TYPE_TO_SCHEMA_NAME[doc_type_str]
            return self._schema_cache.get(schema_name)
        return None

    def validate_document(
        self,
        doc: SpecDocument,
        root_dir: Path | None = None,
        *,
        check_mermaid: bool = True,
        check_markdown_dialect: bool = True,
    ) -> list[str]:
        """Validate a single parsed document against its schema, document-local invariants, Markdown dialect, and optional Mermaid blocks."""
        if not doc.frontmatter:
            return doc.errors

        schema = self.resolve_schema(doc)
        if not schema:
            no_schema_msg = f"No schema found for document type '{doc.doc_type}'"
            if no_schema_msg not in doc.errors:
                doc.errors.append(no_schema_msg)
            return doc.errors

        validator = jsonschema.Draft202012Validator(
            schema,
            format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER,
        )
        errors = []
        for err in validator.iter_errors(doc.frontmatter):
            loc = ".".join(str(p) for p in err.absolute_path)
            prefix = f"Property '{loc}'" if loc else "Root frontmatter"
            errors.append(f"{prefix}: {err.message}")

        for err_msg in errors:
            if err_msg not in doc.errors:
                doc.errors.append(err_msg)
        self._validate_architectural_invariants(doc, doc.frontmatter, report=None, root_dir=root_dir)
        if (
            check_markdown_dialect
            and doc.body
            and not (doc.doc_type == "delta/mutation" and (doc.model.status or "").lower() in ("applied", "rejected"))
        ):
            for violation in lint_markdown_dialect(doc.body):
                line_no = resolve_spec_line_offset(doc.file_path, violation.body_line)
                msg = f"Markdown dialect error [{violation.rule}] at line {line_no}: {violation.message}"
                if msg not in doc.errors:
                    doc.errors.append(msg)
        if check_mermaid and doc.body and "mermaid" in doc.body.lower():
            from eidos.core.spec.mermaid_validator import (
                extract_mermaid_blocks,
                validate_mermaid_blocks,
            )

            blocks = extract_mermaid_blocks(doc.body)
            if blocks:
                cache_dir: Path | None = None
                if root_dir is not None and root_dir.is_dir():
                    spec_root, _ = resolve_spec_and_repo_roots(root_dir, doc.file_path)
                    if spec_root.is_dir():
                        cache_dir = spec_root.resolve() / ".cache"
                results, _ = validate_mermaid_blocks(blocks, cache_dir=cache_dir)
                for res in results:
                    if not res.is_valid:
                        line_no = resolve_spec_line_offset(doc.file_path, res.block.body_line)
                        msg = f"Mermaid syntax error in [{res.block.header_kind}] block at line {line_no}: {res.error_message}"
                        if msg not in doc.errors:
                            doc.errors.append(msg)
        return doc.errors

    @staticmethod
    def _forward_report_as_warnings(src_report: ValidationReport, dst_report: ValidationReport) -> None:
        """Route errors and warnings from a scratch ValidationReport exclusively into dst_report.warnings."""
        forward_report_as_warnings(src_report, dst_report)

    def _validate_directory_config_and_containment(
        self,
        root_dir: Path,
        report: ValidationReport,
        *,
        repo_config: EidosConfig | None,
        workspace: WorkspaceContext | None,
    ) -> tuple[Path, Path, Path, DriftChecksConfig, bool]:
        """Resolve spec/repo roots, validate optional eidos.yaml config, and enforce symlink containment."""
        resolved_root = _safe_resolve_or_none(root_dir) or root_dir
        if workspace is not None:
            spec_root = workspace.resolved_eidos_dir
            resolved_repo_root = workspace.resolved_repo_root
            raw_spec_root = workspace.raw_eidos_dir
            raw_repo_root = workspace.raw_repo_root
        else:
            spec_root, resolved_repo_root = resolve_spec_and_repo_roots(root_dir)
            raw_spec_root, raw_repo_root = self._resolve_raw_config_roots(root_dir, spec_root, resolved_repo_root)

        if workspace is not None and repo_config is None:
            cfg = workspace.repo_config
            config_errors = list(workspace.config_errors)
        elif repo_config is None:
            cfg, config_errors = load_repo_config_with_errors(eidos_dir=raw_spec_root, repo_root=raw_repo_root)
        else:
            cfg = repo_config
            cfg_cand = raw_spec_root / CONFIG_FILENAME
            config_errors = (
                validate_config_file(cfg_cand, repo_root=raw_repo_root)
                if (cfg_cand.exists() or cfg_cand.is_symlink() or _has_symlink_loop(cfg_cand))
                else []
            )
        if config_errors:
            raw_cfg_path = raw_spec_root / CONFIG_FILENAME
            try:
                cfg_err_key = (
                    Path(os.path.normpath(str(raw_cfg_path)))
                    .relative_to(Path(os.path.normpath(str(raw_repo_root))))
                    .as_posix()
                )
            except ValueError:
                cfg_err_key = self._schema_error_key(raw_cfg_path, root_dir=root_dir, repo_root=raw_repo_root)
            cfg_bucket = report.schema_errors.setdefault(cfg_err_key, [])
            for err_msg in config_errors:
                if err_msg not in cfg_bucket:
                    cfg_bucket.append(err_msg)

        # Fail closed on symlinked/looping specifications directories even under zero-config (no eidos.yaml),
        # while still allowing valid symlinked mount parents above repo_root, symlinked git repo roots,
        # and continuing spec validation when only eidos/eidos.yaml inside a real eidos/ dir is a symlink.
        norm_root_dir = Path(os.path.normpath(str(root_dir if root_dir.is_absolute() else (Path.cwd() / root_dir))))
        norm_raw_spec = Path(os.path.normpath(str(raw_spec_root)))
        norm_raw_repo = Path(os.path.normpath(str(raw_repo_root)))
        is_valid_git_repo_root = False
        with contextlib.suppress(OSError):
            is_valid_git_repo_root = resolved_root == resolved_repo_root and (resolved_repo_root / ".git").exists()

        blocked_target: Path = raw_spec_root
        spec_sym_parent = find_symlink_ancestor(raw_spec_root / CONFIG_FILENAME, repo_root=raw_repo_root)
        if spec_sym_parent is None and not (norm_raw_spec == norm_raw_repo and is_valid_git_repo_root):
            with contextlib.suppress(OSError):
                if raw_spec_root.is_symlink() or _has_symlink_loop(raw_spec_root):
                    spec_sym_parent = raw_spec_root
        if (
            spec_sym_parent is None
            and norm_root_dir != norm_raw_spec
            and norm_root_dir != norm_raw_repo
            and not is_valid_git_repo_root
        ):
            spec_sym_parent = find_symlink_ancestor(norm_root_dir / CONFIG_FILENAME, repo_root=raw_repo_root)
            if spec_sym_parent is None:
                with contextlib.suppress(OSError):
                    if norm_root_dir.is_symlink() or _has_symlink_loop(norm_root_dir):
                        spec_sym_parent = norm_root_dir
            if spec_sym_parent is not None:
                blocked_target = norm_root_dir
        if spec_sym_parent is None and not is_valid_git_repo_root:
            for anc in norm_root_dir.parents:
                if anc.name in ("eidos", ".spec", "specs", "spec") or (anc / "system.md").is_file():
                    anc_sym = find_symlink_ancestor(norm_root_dir / CONFIG_FILENAME, repo_root=anc)
                    if anc_sym is not None:
                        spec_sym_parent = anc_sym
                        blocked_target = norm_root_dir
                    break
        dir_blocked = bool(spec_sym_parent is not None or (workspace is not None and workspace.is_symlink_or_escape))
        if dir_blocked:
            blocked_str = str(blocked_target)
            already_reported_dir_error = any(
                ("symbolic link" in err.lower() or "symlink" in err.lower()) and blocked_str in err
                for err in config_errors
            )
            if not already_reported_dir_error:
                try:
                    spec_err_key = Path(os.path.normpath(str(blocked_target))).relative_to(norm_raw_repo).as_posix()
                except ValueError:
                    spec_err_key = self._schema_error_key(blocked_target, root_dir=root_dir, repo_root=raw_repo_root)
                if not spec_err_key or spec_err_key == ".":
                    spec_err_key = blocked_target.name or "eidos"
                use_ws_error = (
                    workspace is not None and bool(workspace.containment_error) and blocked_target == raw_spec_root
                )
                spec_err_msg = (
                    str(workspace.containment_error)
                    if use_ws_error and workspace is not None
                    else (
                        f"Specifications directory '{blocked_target}' traverses a symbolic link loop."
                        if _has_symlink_loop(blocked_target)
                        else (
                            f"Specifications directory '{blocked_target}' traverses symbolic link '{spec_sym_parent}'; "
                            "specifications must reside inside a real directory inside the repository."
                        )
                    )
                )
                spec_bucket = report.schema_errors.setdefault(spec_err_key, [])
                if spec_err_msg not in spec_bucket:
                    spec_bucket.append(spec_err_msg)
        return resolved_root, spec_root, resolved_repo_root, cfg.drift.checks, dir_blocked

    def _load_and_validate_directory_docs(
        self,
        root_dir: Path,
        spec_files: list[Path],
        report: ValidationReport,
        *,
        resolved_root: Path,
        spec_root: Path,
        resolved_repo_root: Path,
        effective_schema_hash: str,
    ) -> set[str]:
        """Load, schema-validate, and persist cached per-document verdicts across ``spec_files``."""
        db_path = spec_root / ".cache" / "index.db"
        cached_rows: dict[str, sqlite3.Row] = {}
        from eidos.core.index.graph.storage import (
            get_cached_spec_document,
            load_spec_validation_cache,
            save_spec_validation_cache,
        )

        if spec_root.exists():
            cached_rows = load_spec_validation_cache(db_path)

        seen_rel_keys: set[str] = set()
        to_upsert: list[tuple[str, int, str, str, str]] = []
        fast_pathed_applied_deltas: set[str] = set()

        def _rel_key(fp: Path) -> str:
            res_fp = fp.resolve()
            for base in (resolved_repo_root, spec_root, resolved_root):
                try:
                    return str(res_fp.relative_to(base)).replace("\\", "/")
                except ValueError:
                    continue
            return str(res_fp).replace("\\", "/")

        def _load_or_validate(fp: Path) -> SpecDocument | None:
            if fp.name.lower() == "readme.md" or fp.name.startswith("_") or fp.is_symlink():
                return None
            try:
                rel_fp_parts = fp.resolve().relative_to(spec_root).parts
            except (ValueError, OSError, RuntimeError):
                try:
                    rel_fp_parts = fp.resolve().relative_to(resolved_repo_root).parts
                except (ValueError, OSError, RuntimeError):
                    rel_fp_parts = (fp.name,)
            try:
                st = fp.stat()
            except OSError:
                return None
            is_root_system = rel_fp_parts == ("system.md",) and is_root_system_spec_file(fp)
            if st.st_size == 0 and is_root_system:
                return None

            mtime_ns = st.st_mtime_ns
            rel_key = _rel_key(fp)
            seen_rel_keys.add(rel_key)
            row = cached_rows.get(rel_key)

            if row is not None and row["mtime_ns"] == mtime_ns and row["schema_hash"] == effective_schema_hash:
                with contextlib.suppress(ValueError, TypeError, KeyError):
                    doc_data = orjson.loads(row["doc_json"])
                    cached_size = doc_data.get("st_size") if isinstance(doc_data, dict) else None
                    if cached_size == st.st_size:
                        schema_errs = list(doc_data.get("errors", [])) if isinstance(doc_data, dict) else []
                        cached_doc, _, _ = get_cached_spec_document(
                            fp, mtime_ns=mtime_ns, st_size=st.st_size, cached_row=row
                        )
                        if cached_doc is not None:
                            cached_doc.errors = list(schema_errs)
                            if (
                                cached_doc.doc_type == "delta/mutation"
                                and (cached_doc.model.status or "").lower() == "applied"
                                and not schema_errs
                            ):
                                fast_pathed_applied_deltas.add(str(fp.resolve()))
                            return cached_doc

            doc, sha256, mtime_ns = get_cached_spec_document(fp, mtime_ns=mtime_ns, st_size=st.st_size, cached_row=row)
            if doc is None or not sha256:
                return None
            if is_root_system and not doc.frontmatter and not doc.body.strip() and not doc.errors:
                return None

            if row is not None and row["sha256"] == sha256 and row["schema_hash"] == effective_schema_hash:
                with contextlib.suppress(ValueError, TypeError, KeyError):
                    doc_data = orjson.loads(row["doc_json"])
                    schema_errs = list(doc_data.get("errors", [])) if isinstance(doc_data, dict) else []
                    if isinstance(doc_data, dict) and doc_data.get("st_size") != st.st_size:
                        doc_data["st_size"] = st.st_size
                        updated_json = orjson.dumps(
                            doc_data, default=str, option=orjson.OPT_SORT_KEYS | orjson.OPT_NON_STR_KEYS
                        ).decode("utf-8")
                    else:
                        updated_json = row["doc_json"]
                    to_upsert.append((rel_key, mtime_ns, sha256, effective_schema_hash, updated_json))
                    doc.errors = list(schema_errs)
                    if (
                        doc.doc_type == "delta/mutation"
                        and (doc.model.status or "").lower() == "applied"
                        and not schema_errs
                    ):
                        fast_pathed_applied_deltas.add(str(fp.resolve()))
                    return doc
            parse_errs = list(doc.errors)
            self.validate_document(doc, root_dir=root_dir, check_mermaid=False, check_markdown_dialect=False)
            schema_errs = list(doc.errors)
            doc_payload = {
                "doc_id": doc.doc_id,
                "doc_type": doc.doc_type,
                "schema_ref": doc.schema_ref,
                "title": doc.title,
                "frontmatter": doc.frontmatter,
                "body": doc.body,
                "parse_errors": parse_errs,
                "errors": schema_errs,
                "st_size": st.st_size,
            }
            to_upsert.append(
                (
                    rel_key,
                    mtime_ns,
                    sha256,
                    effective_schema_hash,
                    orjson.dumps(
                        doc_payload, default=str, option=orjson.OPT_SORT_KEYS | orjson.OPT_NON_STR_KEYS
                    ).decode("utf-8"),
                )
            )
            return doc

        for file_path in spec_files:
            doc = _load_or_validate(file_path)
            if doc is None:
                continue
            report.documents.append(doc)
            if not doc.is_valid:
                err_key = self._schema_error_key(file_path, root_dir=root_dir, repo_root=resolved_repo_root)
                report.schema_errors[err_key] = list(doc.errors)

        deleted_keys = [k for k in cached_rows if k not in seen_rel_keys] if resolved_root == spec_root else []
        if spec_root.exists() and (to_upsert or deleted_keys):
            save_spec_validation_cache(db_path, to_upsert, deleted_keys)
        return fast_pathed_applied_deltas

    def _validate_directory_markdown_dialect(
        self,
        root_dir: Path,
        report: ValidationReport,
        *,
        resolved_repo_root: Path,
        checks: DriftChecksConfig,
    ) -> None:
        """Enforce strict Eidos Markdown (CommonMark/GFM) dialect rules across active specifications."""
        if checks.markdown_dialect == "off":
            return
        for doc in report.documents:
            if doc.doc_type == "delta/mutation" and (doc.model.status or "").lower() in ("applied", "rejected"):
                continue
            if not doc.body:
                continue
            violations = lint_markdown_dialect(doc.body)
            if not violations:
                continue
            err_key = self._schema_error_key(doc.file_path, root_dir=root_dir, repo_root=resolved_repo_root)
            for violation in violations:
                line_no = resolve_spec_line_offset(doc.file_path, violation.body_line)
                msg = f"Markdown dialect error [{violation.rule}] at line {line_no}: {violation.message}"
                if checks.markdown_dialect == "warn":
                    warn_msg = f"{err_key}: {msg}"
                    if warn_msg not in report.warnings:
                        report.warnings.append(warn_msg)
                else:
                    if msg not in doc.errors:
                        doc.errors.append(msg)
                    bucket = report.schema_errors.setdefault(err_key, [])
                    if msg not in bucket:
                        bucket.append(msg)

    def _validate_directory_mermaid_blocks(
        self,
        root_dir: Path,
        report: ValidationReport,
        *,
        spec_root: Path,
        resolved_repo_root: Path,
        checks: DriftChecksConfig,
    ) -> None:
        """Batch-validate embedded Mermaid diagrams across active documents with persistent SHA-256 caching."""
        if checks.mermaid == "off":
            return
        mermaid_pairs: list[tuple[SpecDocument, Any]] = []
        for doc in report.documents:
            if doc.doc_type == "delta/mutation" and (doc.model.status or "").lower() in ("applied", "rejected"):
                continue
            if doc.body and "mermaid" in doc.body.lower():
                from eidos.core.spec.mermaid_validator import extract_mermaid_blocks

                for blk in extract_mermaid_blocks(doc.body):
                    mermaid_pairs.append((doc, blk))
        if not mermaid_pairs:
            return

        from eidos.core.index.graph.storage import (
            load_mermaid_validation_cache,
            save_mermaid_validation_cache,
        )
        from eidos.core.spec.mermaid_validator import (
            get_mermaid_engine_version,
            validate_mermaid_blocks,
        )

        db_path = spec_root / ".cache" / "index.db"
        mermaid_engine_ver = get_mermaid_engine_version()
        preloaded_mermaid = load_mermaid_validation_cache(db_path, mermaid_engine_ver) if spec_root.exists() else {}
        mermaid_results, new_mermaid_rows = validate_mermaid_blocks(
            [blk for _, blk in mermaid_pairs],
            cache_dir=spec_root / ".cache" if spec_root.exists() else None,
            preloaded_cache=preloaded_mermaid,
        )
        if spec_root.exists() and new_mermaid_rows:
            save_mermaid_validation_cache(db_path, new_mermaid_rows)
        for (doc, _blk), m_res in zip(mermaid_pairs, mermaid_results, strict=True):
            if not m_res.is_valid:
                line_no = resolve_spec_line_offset(doc.file_path, m_res.block.body_line)
                msg = f"Mermaid syntax error in [{m_res.block.header_kind}] block at line {line_no}: {m_res.error_message}"
                err_key = self._schema_error_key(doc.file_path, root_dir=root_dir, repo_root=resolved_repo_root)
                if checks.mermaid == "warn":
                    warn_msg = f"{err_key}: {msg}"
                    if warn_msg not in report.warnings:
                        report.warnings.append(warn_msg)
                else:
                    if msg not in doc.errors:
                        doc.errors.append(msg)
                    bucket = report.schema_errors.setdefault(err_key, [])
                    if msg not in bucket:
                        bucket.append(msg)

    def _validate_directory_import_boundaries(
        self,
        root_dir: Path,
        report: ValidationReport,
        *,
        spec_root: Path,
        resolved_repo_root: Path,
        checks: DriftChecksConfig,
    ) -> None:
        """Evaluate declarative import boundaries and route findings according to ``checks.import_boundaries``."""
        violations, _shrink = evaluate_import_boundaries(
            spec_root,
            repo_root=resolved_repo_root,
            documents=report.documents,
        )
        doc_by_key = {
            self._schema_error_key(d.file_path, root_dir=root_dir, repo_root=resolved_repo_root): d
            for d in report.documents
        }
        for v in violations:
            spec_key = str(v.get("spec_path") or "eidos/architecture/system-architecture.md")
            msg = format_boundary_violation_message(v, max_evidence=3)
            if checks.import_boundaries == "warn":
                if msg not in report.warnings:
                    report.warnings.append(msg)
            else:
                bucket = report.schema_errors.setdefault(spec_key, [])
                if msg not in bucket:
                    bucket.append(msg)
                target_doc = doc_by_key.get(spec_key)
                if target_doc is not None and msg not in target_doc.errors:
                    target_doc.errors.append(msg)

    def validate_directory(
        self,
        root_dir: Path,
        *,
        check_import_boundaries: bool = True,
        repo_config: EidosConfig | None = None,
        workspace: WorkspaceContext | None = None,
        boundaries_only: bool = False,
    ) -> ValidationReport:
        """Scan a directory for .md files, parse, and validate each against its schema."""
        report = ValidationReport()

        effective_schema_hash = (
            self.schema_hash if self.schema_hash != self._schema_hash else self._compute_schema_hash()
        )
        self.schema_hash = effective_schema_hash

        resolved_root, spec_root, resolved_repo_root, checks, dir_blocked = (
            self._validate_directory_config_and_containment(
                root_dir,
                report,
                repo_config=repo_config,
                workspace=workspace,
            )
        )
        if dir_blocked:
            return report
        if boundaries_only:
            checks = DriftChecksConfig(
                mermaid="off",
                markdown_dialect="off",
                import_boundaries="error",
                public_surface="off",
                contract_parity="off",
                deprecated_references="off",
                spec_coverage="off",
            )
        spec_files = sorted(root_dir.rglob("*.md"))
        fast_pathed_applied_deltas = self._load_and_validate_directory_docs(
            root_dir,
            spec_files,
            report,
            resolved_root=resolved_root,
            spec_root=spec_root,
            resolved_repo_root=resolved_repo_root,
            effective_schema_hash=effective_schema_hash,
        )
        self._validate_directory_markdown_dialect(
            root_dir,
            report,
            resolved_repo_root=resolved_repo_root,
            checks=checks,
        )
        self._validate_directory_mermaid_blocks(
            root_dir,
            report,
            spec_root=spec_root,
            resolved_repo_root=resolved_repo_root,
            checks=checks,
        )
        self._validate_cross_references(
            report,
            root_dir,
            fast_pathed_applied_deltas=fast_pathed_applied_deltas,
            checks=checks,
            resolved_repo_root=resolved_repo_root,
            boundaries_only=boundaries_only,
        )
        if check_import_boundaries and resolved_root == spec_root and checks.import_boundaries != "off":
            self._validate_directory_import_boundaries(
                root_dir,
                report,
                spec_root=spec_root,
                resolved_repo_root=resolved_repo_root,
                checks=checks,
            )
        return report

    def _validate_cross_references(
        self,
        report: ValidationReport,
        root_dir: Path,
        fast_pathed_applied_deltas: set[str] | None = None,
        *,
        checks: DriftChecksConfig | None = None,
        resolved_repo_root: Path | None = None,
        boundaries_only: bool = False,
    ):
        """Ensure all relative file links in YAML frontmatters and entity ID cross-references resolve."""
        eff_checks = checks or DriftChecksConfig()
        catalog_ids, entity_types, sibling_docs = index_catalog_and_sibling_entities(report, root_dir)

        prev_sibling_docs = getattr(self, "_sibling_entity_docs", None)
        self._sibling_entity_docs = sibling_docs
        try:
            for doc in report.documents:
                self._check_dict_references(doc.frontmatter, doc.file_path, root_dir, report, doc_type=doc.doc_type)
                self._validate_semantic_references(
                    doc,
                    catalog_ids,
                    report,
                    root_dir,
                    entity_types,
                    deprecated_severity=eff_checks.deprecated_references,
                    resolved_repo_root=resolved_repo_root,
                )
        finally:
            self._sibling_entity_docs = prev_sibling_docs or {}

        self._validate_source_and_contract_paths(report, root_dir, checks=eff_checks, boundaries_only=boundaries_only)
        self._validate_design_systems(report, root_dir)
        self._validate_import_boundary_declarations(report, root_dir)

    def _validate_semantic_references(
        self,
        doc: SpecDocument,
        catalog_ids: set[str],
        report: ValidationReport,
        root_dir: Path,
        entity_types: dict[str, str] | None = None,
        *,
        deprecated_severity: str = "warn",
        resolved_repo_root: Path | None = None,
    ):
        """Validate semantic entity ID references via schema-driven x-eidos-ref annotations."""
        fm = doc.frontmatter or {}
        schema = self.resolve_schema(doc)
        if schema:
            self._validate_schema_references(
                schema,
                fm,
                "",
                doc,
                catalog_ids,
                report,
                entity_types,
                root_dir=root_dir,
                deprecated_severity=deprecated_severity,
            )
        self._validate_architectural_invariants(
            doc, fm, report, root_dir=root_dir, resolved_repo_root=resolved_repo_root
        )

    def _validate_schema_references(
        self,
        schema_node: dict[str, Any],
        value: Any,
        field_path: str,
        doc: SpecDocument,
        catalog_ids: set[str],
        report: ValidationReport,
        entity_types: dict[str, str] | None = None,
        root_dir: Path | None = None,
        *,
        deprecated_severity: str = "warn",
    ) -> None:
        """Recursively walk schema and frontmatter to enforce x-eidos-ref reference rules."""
        validate_schema_references(
            schema_node,
            value,
            field_path,
            doc,
            catalog_ids,
            report,
            entity_types,
            root_dir=root_dir,
            resolve_schema_fn=self.resolve_schema,
            entity_id_prefixes=self.entity_id_prefixes,
            sibling_entity_docs=getattr(self, "_sibling_entity_docs", None),
            deprecated_severity=deprecated_severity,
        )

    def _check_eidos_ref(
        self,
        ref_meta: dict[str, Any],
        raw_val: str,
        field_path: str,
        doc: SpecDocument,
        catalog_ids: set[str],
        report: ValidationReport,
        entity_types: dict[str, str] | None = None,
        root_dir: Path | None = None,
        *,
        deprecated_severity: str = "warn",
    ) -> None:
        """Check a single string reference against x-eidos-ref metadata."""
        check_eidos_ref(
            ref_meta,
            raw_val,
            field_path,
            doc,
            catalog_ids,
            report,
            entity_types,
            root_dir=root_dir,
            entity_id_prefixes=self.entity_id_prefixes,
            sibling_entity_docs=getattr(self, "_sibling_entity_docs", None),
            deprecated_severity=deprecated_severity,
        )

    @staticmethod
    def _warn_if_deprecated_dependency(
        doc: SpecDocument,
        target_doc: SpecDocument,
        ref_val: str,
        field_path: str,
        report: ValidationReport,
        *,
        severity: str = "warn",
    ) -> None:
        """Report when an active living spec references a deprecated or retired entity according to severity."""
        warn_if_deprecated_dependency(doc, target_doc, ref_val, field_path, report, severity=severity)

    @staticmethod
    def _resolve_raw_config_roots(
        root_dir: Path,
        spec_root: Path,
        resolved_repo_root: Path,
    ) -> tuple[Path, Path]:
        """Map resolved ``(spec_root, resolved_repo_root)`` back to non-dereferenced paths for config symlink checks."""
        return resolve_raw_config_roots(root_dir, spec_root, resolved_repo_root)

    @staticmethod
    def _resolve_contained_spec_ref(
        val: str,
        source_file: Path,
        root_dir: Path,
    ) -> tuple[Path | None, bool]:
        """Resolve a ``.md`` reference strictly inside ``repo_root`` without reading file contents."""
        return resolve_contained_spec_ref(val, source_file, root_dir)

    @staticmethod
    def _schema_error_key(doc_path: Path, root_dir: Path | None = None, repo_root: Path | None = None) -> str:
        """Return a repo-relative POSIX path key for ValidationReport.schema_errors."""
        return schema_error_key(doc_path, root_dir=root_dir, repo_root=repo_root)

    def _validate_architectural_invariants(
        self,
        doc: SpecDocument,
        fm: dict[str, Any],
        report: ValidationReport | None = None,
        root_dir: Path | None = None,
        resolved_repo_root: Path | None = None,
    ) -> None:
        """Enforce structural boundary invariants across contracts, dedicated components, and composable SpecDeltas."""
        validate_architectural_invariants(
            doc, fm, report=report, root_dir=root_dir, resolved_repo_root=resolved_repo_root
        )

    def _check_dict_references(
        self,
        val: Any,
        source_file: Path,
        root_dir: Path,
        report: ValidationReport,
        doc_type: str | None = None,
    ) -> None:
        """Recursively check string fields ending in .md to verify they exist."""
        check_dict_references(val, source_file, root_dir, report, doc_type=doc_type)

    def _resolve_all_source_paths(self, repo_root: Path, root_dir: Path, raw_path: str) -> list[Path]:
        """Resolve a non-spec source path or glob pattern (including {a,b} brace globs) to all matching paths."""
        return resolve_all_source_paths(repo_root, root_dir, raw_path)

    def _resolve_source_path(self, repo_root: Path, root_dir: Path, raw_path: str) -> Path | None:
        """Resolve a non-spec source path or glob pattern (including {a,b} brace globs) against repo_root or root_dir."""
        return resolve_source_path(repo_root, root_dir, raw_path)

    _TEST_SYMBOL_CACHE: ClassVar[dict[tuple[str, int, str], tuple[set[str], set[str]]]] = TEST_SYMBOL_CACHE

    @classmethod
    def _extract_cached_test_symbols(cls, test_file: Path, raw_bytes: bytes, source: str) -> tuple[set[str], set[str]]:
        """Return cached (unqualified_names, qualified_names) for test_file via the polyglot AST indexer."""
        return extract_cached_test_symbols(test_file, raw_bytes, source, cache=cls._TEST_SYMBOL_CACHE)

    @classmethod
    def _test_symbol_exists(cls, test_file: Path, symbol_parts: list[str]) -> bool:
        """Return True if the target test function/method/subtest symbol exists inside test_file."""
        return test_symbol_exists(test_file, symbol_parts, extract_symbols_fn=cls._extract_cached_test_symbols)

    def _validate_source_and_contract_paths(
        self,
        report: ValidationReport,
        root_dir: Path,
        *,
        checks: DriftChecksConfig | None = None,
        boundaries_only: bool = False,
    ) -> None:
        """Verify container/component source_path, contract specification_file, and invariant test_binding references."""
        validate_source_and_contract_paths(
            report,
            root_dir,
            checks=checks,
            resolve_source_path_fn=self._resolve_source_path,
            resolve_all_source_paths_fn=self._resolve_all_source_paths,
            verify_contract_protocol_fn=self._verify_contract_protocol,
            validate_test_bindings_fn=(
                (lambda *_args, **_kwargs: None) if boundaries_only else self._validate_test_bindings
            ),
        )

    def _validate_test_bindings(
        self,
        report: ValidationReport,
        repo_root: Path,
        root_dir: Path,
        has_test_tree: bool,
    ) -> None:
        """Enforce concrete file::symbol test_binding rules on status: active specs."""
        validate_test_bindings(
            report,
            repo_root,
            root_dir,
            has_test_tree,
            resolve_source_path_fn=self._resolve_source_path,
            test_symbol_exists_fn=self._test_symbol_exists,
        )

    _VALID_DTCG_TYPES = VALID_DTCG_TYPES
    _CONTRACT_PROTOCOL_VERIFIERS = ContractParityValidator._CONTRACT_PROTOCOL_VERIFIERS
    _PUBLIC_SURFACE_CACHE_MAX_ENTRIES = PublicSurfaceValidator._PUBLIC_SURFACE_CACHE_MAX_ENTRIES
    _PUBLIC_SURFACE_SYMBOL_CACHE = PublicSurfaceValidator._PUBLIC_SURFACE_SYMBOL_CACHE
    _PUBLIC_SURFACE_SHA_CACHE = PublicSurfaceValidator._PUBLIC_SURFACE_SHA_CACHE

    def _validate_design_systems(self, report: ValidationReport, root_dir: Path) -> None:
        validate_design_systems(report, root_dir)

    def _verify_cli_contract_commands(self, doc: SpecDocument, cli_file: Path, report: ValidationReport) -> None:
        ContractParityValidator()._verify_cli_contract_commands(doc, cli_file, report)

    @staticmethod
    def _strip_markdown_comments(body: str) -> str:
        return ContractParityValidator._strip_markdown_comments(body)

    def _verify_python_protocol_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        ContractParityValidator()._verify_python_protocol_contract(doc, spec_file, report)

    def _verify_rest_openapi_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        ContractParityValidator()._verify_rest_openapi_contract(doc, spec_file, report)

    def _verify_json_schema_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        ContractParityValidator()._verify_json_schema_contract(doc, spec_file, report)

    def _verify_grpc_proto_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        ContractParityValidator()._verify_grpc_proto_contract(doc, spec_file, report)

    def _verify_graphql_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        ContractParityValidator()._verify_graphql_contract(doc, spec_file, report)

    def _verify_contract_protocol(
        self, protocol: str, doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport
    ) -> None:
        ContractParityValidator()._verify_contract_protocol(protocol, doc, spec_file, report)

    def _verify_entity_public_surface(
        self,
        doc: SpecDocument,
        repo_root: Path,
        root_dir: Path,
        report: ValidationReport,
        *,
        repo_symbol_acc: dict[str, Any] | None = None,
    ) -> None:
        PublicSurfaceValidator()._verify_entity_public_surface(
            doc, repo_root, root_dir, report, repo_symbol_acc=repo_symbol_acc
        )

    def _validate_import_boundary_declarations(self, report: ValidationReport, root_dir: Path) -> None:
        validate_import_boundary_declarations(report, root_dir, self._schema_error_key)


def evaluate_import_boundaries(
    eidos_dir: Path,
    *,
    repo_root: Path | None = None,
    documents: list[SpecDocument] | None = None,
    git_repo_root: Path | None = None,
    source_ref: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Evaluate ARCH-*.import_boundaries and CNT-*/CMP-*.import_boundary against synced AST/HTTP code_couplings."""
    return _evaluate_import_boundaries(
        eidos_dir,
        repo_root=repo_root,
        documents=documents,
        git_repo_root=git_repo_root,
        source_ref=source_ref,
    )
