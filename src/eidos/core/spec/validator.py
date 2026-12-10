"""Validator for Eidos specifications against JSON/YAML schemas."""

from __future__ import annotations

import ast
import contextlib
import hashlib
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, ClassVar

import jsonschema
import orjson

from eidos.core.index.ast.indexer import get_ast_indexer
from eidos.core.index.ast_diff import AST_DIFF_EXTS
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
    validate_import_boundary_declarations,
)
from eidos.core.spec.contracts.cli import _parse_python_ast as _parse_python_ast
from eidos.core.spec.contracts.parity import ContractParityValidator
from eidos.core.spec.design_validation import VALID_DTCG_TYPES, validate_design_systems
from eidos.core.spec.models import (
    ENTITY_ID_PREFIXES,
    TYPE_TO_SCHEMA_NAME,
    SpecDocument,
    ValidationReport,
    infer_entity_type_from_path,
    resolve_entity_prefix_meta,
)
from eidos.core.spec.parser import (
    YamlError,
    is_root_system_spec_file,
    resolve_local_schema_ref,
    safe_load_yaml,
)
from eidos.core.spec.surface_validator import (
    PublicSurfaceValidator,
    resolve_all_source_paths,
    resolve_source_path,
)
from eidos.core.spec.surface_validator import (
    _safe_glob as _safe_glob,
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

_ID_PATTERN_PREFIX_RE = re.compile(r"^\^?([A-Z][A-Z0-9]*-)")
_ENTITY_ID_TOKEN_RE = re.compile(r"^[A-Z][A-Z0-9]*-[A-Z0-9][A-Z0-9_-]*$")
_DYNAMIC_ENTITY_ID_PREFIXES: set[str] = set(ENTITY_ID_PREFIXES)


def _extract_prefixes_from_schema(schema: dict[str, Any]) -> set[str]:
    """Extract entity ID prefixes from a schema's top-level id.pattern and all x-eidos-ref annotations."""
    found: set[str] = set()
    if not isinstance(schema, dict):
        return found
    props = schema.get("properties")
    if isinstance(props, dict) and isinstance(props.get("id"), dict):
        pat = props["id"].get("pattern")
        if isinstance(pat, str):
            m = _ID_PATTERN_PREFIX_RE.match(pat.strip())
            if m:
                found.add(m.group(1).upper())

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            ref_meta = node.get("x-eidos-ref")
            if isinstance(ref_meta, dict):
                for p in ref_meta.get("prefixes") or ():
                    if isinstance(p, str) and p.strip():
                        found.add(p.strip().upper())
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(schema)
    return found


def is_entity_id(val: Any) -> bool:
    """Return True if val looks like a standardized Eidos entity ID."""
    if not isinstance(val, str):
        return False
    val_clean = val.strip()
    if not _ENTITY_ID_TOKEN_RE.fullmatch(val_clean):
        return False
    return any(val_clean.startswith(prefix) for prefix in _DYNAMIC_ENTITY_ID_PREFIXES)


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
    ) -> list[str]:
        """Validate a single parsed document against its schema, document-local invariants, and optional Mermaid blocks."""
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
        if check_mermaid and doc.body and "mermaid" in doc.body.lower():
            from eidos.core.spec.mermaid_validator import (
                extract_mermaid_blocks,
                resolve_adoc_line_offset,
                validate_mermaid_blocks,
            )

            blocks = extract_mermaid_blocks(doc.body)
            if blocks:
                cache_dir = (root_dir.resolve() / ".cache") if root_dir is not None and root_dir.is_dir() else None
                results, _ = validate_mermaid_blocks(blocks, cache_dir=cache_dir)
                for res in results:
                    if not res.is_valid:
                        line_no = resolve_adoc_line_offset(doc.file_path, res.block.body_line)
                        msg = f"Mermaid syntax error in [{res.block.header_kind}] block at line {line_no}: {res.error_message}"
                        if msg not in doc.errors:
                            doc.errors.append(msg)
        return doc.errors

    @staticmethod
    def _forward_report_as_warnings(src_report: ValidationReport, dst_report: ValidationReport) -> None:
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

    def validate_directory(
        self,
        root_dir: Path,
        *,
        check_import_boundaries: bool = True,
        repo_config: EidosConfig | None = None,
        workspace: WorkspaceContext | None = None,
    ) -> ValidationReport:
        """Scan a directory for .adoc files, parse, and validate each against its schema."""
        report = ValidationReport()
        adoc_files = sorted(root_dir.rglob("*.adoc"))

        effective_schema_hash = (
            self.schema_hash if self.schema_hash != self._schema_hash else self._compute_schema_hash()
        )
        self.schema_hash = effective_schema_hash

        if workspace is not None:
            resolved_root = workspace.resolved_eidos_dir
            spec_root = workspace.resolved_eidos_dir
            resolved_repo_root = workspace.resolved_repo_root
            raw_spec_root = workspace.raw_eidos_dir
            raw_repo_root = workspace.raw_repo_root
        else:
            resolved_root = _safe_resolve_or_none(root_dir) or root_dir
            spec_root, resolved_repo_root = resolve_spec_and_repo_roots(root_dir)
            raw_spec_root, raw_repo_root = self._resolve_raw_config_roots(root_dir, spec_root, resolved_repo_root)
        eidos_cache_root = spec_root
        db_path = eidos_cache_root / ".cache" / "index.db"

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
                cfg_err_key = self._schema_error_key(
                    raw_cfg_path,
                    root_dir=root_dir,
                    repo_root=raw_repo_root,
                )
            cfg_bucket = report.schema_errors.setdefault(cfg_err_key, [])
            for err_msg in config_errors:
                if err_msg not in cfg_bucket:
                    cfg_bucket.append(err_msg)
        else:
            # Fail closed on symlinked/looping specifications directories even under zero-config (no eidos.yaml),
            # while still allowing valid symlinked mount parents above repo_root and symlinked git repo roots.
            spec_sym_parent = find_symlink_ancestor(raw_spec_root / CONFIG_FILENAME, repo_root=raw_repo_root)
            if spec_sym_parent is None and raw_spec_root != raw_repo_root:
                with contextlib.suppress(OSError):
                    if raw_spec_root.is_symlink() or _has_symlink_loop(raw_spec_root):
                        spec_sym_parent = raw_spec_root
            if spec_sym_parent is not None or (workspace is not None and workspace.is_symlink_or_escape):
                try:
                    spec_err_key = (
                        Path(os.path.normpath(str(raw_spec_root)))
                        .relative_to(Path(os.path.normpath(str(raw_repo_root))))
                        .as_posix()
                    )
                except ValueError:
                    spec_err_key = self._schema_error_key(
                        raw_spec_root,
                        root_dir=root_dir,
                        repo_root=raw_repo_root,
                    )
                if not spec_err_key or spec_err_key == ".":
                    spec_err_key = raw_spec_root.name or "eidos"
                spec_err_msg = (
                    workspace.containment_error
                    if (workspace is not None and workspace.containment_error)
                    else (
                        f"Specifications directory '{raw_spec_root}' traverses a symbolic link loop."
                        if _has_symlink_loop(raw_spec_root)
                        else (
                            f"Specifications directory '{raw_spec_root}' traverses symbolic link '{spec_sym_parent}'; "
                            "specifications must reside inside a real directory inside the repository."
                        )
                    )
                )
                spec_bucket = report.schema_errors.setdefault(spec_err_key, [])
                if spec_err_msg not in spec_bucket:
                    spec_bucket.append(spec_err_msg)
        checks = cfg.drift.checks

        cached_rows: dict[str, sqlite3.Row] = {}
        if eidos_cache_root.exists():
            from eidos.core.index.graph.storage import (
                get_cached_spec_document,
                load_spec_validation_cache,
                save_spec_validation_cache,
            )

            cached_rows = load_spec_validation_cache(db_path)
        else:
            from eidos.core.index.graph.storage import (
                get_cached_spec_document,
                save_spec_validation_cache,
            )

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
            try:
                rel_fp_parts = fp.resolve().relative_to(spec_root).parts
            except ValueError:
                try:
                    rel_fp_parts = fp.resolve().relative_to(resolved_repo_root).parts
                except ValueError:
                    rel_fp_parts = (fp.name,)
            # Skip README, partial include files, symlinks, and empty files
            if fp.name.lower() == "readme.adoc" or fp.name.startswith("_") or fp.is_symlink():
                return None
            try:
                st = fp.stat()
            except OSError:
                return None
            is_root_system = rel_fp_parts == ("system.adoc",) and is_root_system_spec_file(fp)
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
                    to_upsert.append(
                        (
                            rel_key,
                            mtime_ns,
                            sha256,
                            effective_schema_hash,
                            updated_json,
                        )
                    )
                    doc.errors = list(schema_errs)
                    if (
                        doc.doc_type == "delta/mutation"
                        and (doc.model.status or "").lower() == "applied"
                        and not schema_errs
                    ):
                        fast_pathed_applied_deltas.add(str(fp.resolve()))
                    return doc
            parse_errs = list(doc.errors)
            self.validate_document(doc, root_dir=root_dir, check_mermaid=False)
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

        for file_path in adoc_files:
            doc = _load_or_validate(file_path)
            if doc is None:
                continue
            report.documents.append(doc)
            if not doc.is_valid:
                err_key = self._schema_error_key(file_path, root_dir=root_dir, repo_root=resolved_repo_root)
                report.schema_errors[err_key] = list(doc.errors)

        deleted_keys = [k for k in cached_rows if k not in seen_rel_keys] if resolved_root == eidos_cache_root else []
        if eidos_cache_root.exists() and (to_upsert or deleted_keys):
            save_spec_validation_cache(db_path, to_upsert, deleted_keys)

        # Batch embedded Mermaid diagram syntax validation (CMP-MERMAID-VALIDATOR), skipping historical applied/rejected SpecDeltas
        mermaid_pairs: list[tuple[SpecDocument, Any]] = []
        if checks.mermaid != "off":
            for doc in report.documents:
                if doc.doc_type == "delta/mutation" and (doc.model.status or "").lower() in ("applied", "rejected"):
                    continue
                if doc.body and "mermaid" in doc.body.lower():
                    from eidos.core.spec.mermaid_validator import extract_mermaid_blocks

                    for blk in extract_mermaid_blocks(doc.body):
                        mermaid_pairs.append((doc, blk))
        if mermaid_pairs:
            from eidos.core.index.graph.storage import (
                load_mermaid_validation_cache,
                save_mermaid_validation_cache,
            )
            from eidos.core.spec.mermaid_validator import (
                get_mermaid_engine_version,
                resolve_adoc_line_offset,
                validate_mermaid_blocks,
            )

            mermaid_engine_ver = get_mermaid_engine_version()
            preloaded_mermaid = (
                load_mermaid_validation_cache(db_path, mermaid_engine_ver) if eidos_cache_root.exists() else {}
            )
            mermaid_results, new_mermaid_rows = validate_mermaid_blocks(
                [blk for _, blk in mermaid_pairs],
                cache_dir=eidos_cache_root / ".cache" if eidos_cache_root.exists() else None,
                preloaded_cache=preloaded_mermaid,
            )
            if eidos_cache_root.exists() and new_mermaid_rows:
                save_mermaid_validation_cache(db_path, new_mermaid_rows)
            for (doc, _blk), m_res in zip(mermaid_pairs, mermaid_results, strict=True):
                if not m_res.is_valid:
                    line_no = resolve_adoc_line_offset(doc.file_path, m_res.block.body_line)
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

        # Cross-reference validation
        self._validate_cross_references(
            report,
            root_dir,
            fast_pathed_applied_deltas=fast_pathed_applied_deltas,
            checks=checks,
        )

        if check_import_boundaries and resolved_root == spec_root and checks.import_boundaries != "off":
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
                spec_key = str(v.get("spec_path") or "eidos/architecture/system-architecture.adoc")
                ev_list = v.get("evidence") or []
                ev_sample = f" (e.g. {ev_list[0]})" if ev_list else ""
                max_imp = int(v.get("max_imports") or 0)
                obs_imp = int(v.get("observed_imports") or 0)
                limit_str = (
                    f"observed {obs_imp} > ratchet max_imports {max_imp}"
                    if max_imp > 0
                    else f"{obs_imp} forbidden coupling(s)"
                )
                msg = (
                    f"Import boundary violation [{v['rule']}]: {v['source']} -> {v['target']} ({limit_str}){ev_sample}"
                )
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

        return report

    def _validate_cross_references(
        self,
        report: ValidationReport,
        root_dir: Path,
        fast_pathed_applied_deltas: set[str] | None = None,
        *,
        checks: DriftChecksConfig | None = None,
    ):
        """Ensure all relative file links in YAML frontmatters and entity ID cross-references resolve."""
        eff_checks = checks or DriftChecksConfig()
        # 1. Index all document IDs across the specification catalog and detect duplicate IDs
        report.entity_index = {}
        for doc in report.documents:
            if isinstance(doc.doc_id, str) and doc.doc_id:
                if doc.doc_id in report.entity_index:
                    prev_doc = report.entity_index[doc.doc_id]
                    report.broken_references.append(
                        f"Duplicate entity ID '{doc.doc_id}' found in {doc.file_path.name} (already defined in {prev_doc.file_path.name})"
                    )
                else:
                    report.entity_index[doc.doc_id] = doc

        catalog_ids = set(report.entity_index.keys())
        entity_types: dict[str, str] = {
            doc_id: doc.doc_type
            for doc_id, doc in report.entity_index.items()
            if isinstance(doc.doc_type, str) and doc.doc_type
        }

        # Register embedded invariant IDs declared within documents in catalog_ids
        # and enforce global uniqueness across the catalog.
        inv_owners: dict[str, SpecDocument] = {}
        for doc in report.documents:
            if doc.frontmatter:
                for inv in doc.model.all_invariants():
                    if not inv.id:
                        continue
                    if inv.id in inv_owners or inv.id in catalog_ids:
                        prev_doc = inv_owners.get(inv.id) or report.entity_index.get(inv.id)
                        prev_name = prev_doc.file_path.name if prev_doc else doc.file_path.name
                        report.broken_references.append(
                            f"Duplicate entity ID '{inv.id}' found in {doc.file_path.name} (already defined in {prev_name})"
                        )
                    else:
                        inv_owners[inv.id] = doc
                        catalog_ids.add(inv.id)
                        entity_types.setdefault(inv.id, "invariant")

        # Register embedded architectural decision IDs (DEC-*) and enforce global uniqueness across the catalog
        decision_owners: dict[str, SpecDocument] = {}
        for doc in report.documents:
            if not doc.frontmatter:
                continue
            for dec in doc.model.all_decisions():
                dec_id = dec.id
                if not dec_id:
                    continue
                if dec_id in decision_owners or dec_id in catalog_ids:
                    prev_doc = decision_owners.get(dec_id) or report.entity_index.get(dec_id)
                    prev_name = prev_doc.file_path.name if prev_doc else doc.file_path.name
                    msg = (
                        f"Duplicate entity ID '{dec_id}' found in {doc.file_path.name} (already defined in {prev_name})"
                    )
                    if doc.doc_type == "delta/mutation" or (
                        prev_doc is not None and prev_doc.doc_type == "delta/mutation"
                    ):
                        msg += (
                            " — Hint: record planned DEC-* decisions solely on the owning CNT-*/CMP-* specification "
                            "(not duplicated in the SpecDelta's decisions frontmatter)."
                        )
                    report.broken_references.append(msg)
                else:
                    decision_owners[dec_id] = doc
                    catalog_ids.add(dec_id)
                    entity_types[dec_id] = "tech/decision"

        # When validating a subdirectory of an existing spec_root (eidos/domains), seed
        # catalog_ids and entity_types from sibling specs in spec_root so cross-directory
        # references (such as SYS-* or CNT-*) do not falsely fail.
        spec_root, _ = resolve_spec_and_repo_roots(root_dir)
        resolved_root = _safe_resolve_or_none(root_dir)
        sibling_docs: dict[str, SpecDocument] = {}
        if (
            resolved_root is not None
            and spec_root != resolved_root
            and resolved_root.is_relative_to(spec_root)
            and ((spec_root / "system.adoc").is_file() or (spec_root / "architecture").is_dir())
        ):
            from eidos.core.index.graph.storage import get_cached_spec_document

            scanned_paths = {d.file_path.resolve() for d in report.documents}
            for ext_fp in sorted(spec_root.rglob("*.adoc")):
                if (
                    ext_fp.name.lower() == "readme.adoc"
                    or ext_fp.name.startswith("_")
                    or ext_fp.is_symlink()
                    or ext_fp.resolve() in scanned_paths
                ):
                    continue
                with contextlib.suppress(OSError):
                    ext_doc, _, _ = get_cached_spec_document(ext_fp)
                    if ext_doc is None:
                        continue
                    if isinstance(ext_doc.doc_id, str) and ext_doc.doc_id:
                        catalog_ids.add(ext_doc.doc_id)
                        sibling_docs.setdefault(ext_doc.doc_id, ext_doc)
                        if isinstance(ext_doc.doc_type, str) and ext_doc.doc_type:
                            entity_types.setdefault(ext_doc.doc_id, ext_doc.doc_type)
                    for inv in ext_doc.model.all_invariants():
                        if inv.id:
                            catalog_ids.add(inv.id)
                            entity_types.setdefault(inv.id, "invariant")

        prev_sibling_docs = getattr(self, "_sibling_entity_docs", None)
        self._sibling_entity_docs = sibling_docs
        try:
            for doc in report.documents:
                # 2. Check relative file paths ending in .adoc
                self._check_dict_references(doc.frontmatter, doc.file_path, root_dir, report, doc_type=doc.doc_type)

                # 3. Check semantic entity ID cross-references
                self._validate_semantic_references(
                    doc,
                    catalog_ids,
                    report,
                    root_dir,
                    entity_types,
                    deprecated_severity=eff_checks.deprecated_references,
                )
        finally:
            self._sibling_entity_docs = prev_sibling_docs or {}

        # 4. Check source/contract file paths on disk and CLI contract command parity
        self._validate_source_and_contract_paths(report, root_dir, checks=eff_checks)

        # 5. Check design/system W3C DTCG token manifests and acyclic DS-* inheritance
        self._validate_design_systems(report, root_dir)

        # 6. Check static import_boundary / import_boundaries disjointness and tier resolution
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
        self._validate_architectural_invariants(doc, fm, report, root_dir=root_dir)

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
        if value is None or not isinstance(schema_node, dict):
            return

        if "$ref" in schema_node:
            if str(schema_node["$ref"]).startswith("#/$defs/"):
                root_schema = self.resolve_schema(doc) or {}
                defs = root_schema.get("$defs")
                if isinstance(defs, dict):
                    merged_node = resolve_local_schema_ref(schema_node, defs)
                    if "$ref" not in merged_node:
                        self._validate_schema_references(
                            merged_node,
                            value,
                            field_path,
                            doc,
                            catalog_ids,
                            report,
                            entity_types,
                            root_dir=root_dir,
                            deprecated_severity=deprecated_severity,
                        )
            return

        ref_meta = schema_node.get("x-eidos-ref")
        if isinstance(ref_meta, dict):
            if isinstance(value, str):
                self._check_eidos_ref(
                    ref_meta,
                    value,
                    field_path,
                    doc,
                    catalog_ids,
                    report,
                    entity_types,
                    root_dir=root_dir,
                    deprecated_severity=deprecated_severity,
                )
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, str):
                        self._check_eidos_ref(
                            ref_meta,
                            item,
                            field_path,
                            doc,
                            catalog_ids,
                            report,
                            entity_types,
                            root_dir=root_dir,
                            deprecated_severity=deprecated_severity,
                        )

        if isinstance(value, str):
            for combiner in ("oneOf", "anyOf", "allOf"):
                for branch in schema_node.get(combiner, []) or []:
                    if isinstance(branch, dict):
                        self._validate_schema_references(
                            branch,
                            value,
                            field_path,
                            doc,
                            catalog_ids,
                            report,
                            entity_types,
                            root_dir=root_dir,
                            deprecated_severity=deprecated_severity,
                        )
        elif isinstance(value, dict):
            props = schema_node.get("properties")
            if isinstance(props, dict):
                for prop_key, prop_val in value.items():
                    if prop_key in props:
                        sub_path = f"{field_path}.{prop_key}" if field_path else prop_key
                        self._validate_schema_references(
                            props[prop_key],
                            prop_val,
                            sub_path,
                            doc,
                            catalog_ids,
                            report,
                            entity_types,
                            root_dir=root_dir,
                            deprecated_severity=deprecated_severity,
                        )
            for combiner in ("oneOf", "anyOf", "allOf"):
                for branch in schema_node.get(combiner, []) or []:
                    if isinstance(branch, dict):
                        if "$ref" in branch:
                            self._validate_schema_references(
                                branch,
                                value,
                                field_path,
                                doc,
                                catalog_ids,
                                report,
                                entity_types,
                                root_dir=root_dir,
                                deprecated_severity=deprecated_severity,
                            )
                        elif isinstance(branch.get("properties"), dict):
                            for prop_key, prop_val in value.items():
                                if prop_key in branch["properties"]:
                                    sub_path = f"{field_path}.{prop_key}" if field_path else prop_key
                                    self._validate_schema_references(
                                        branch["properties"][prop_key],
                                        prop_val,
                                        sub_path,
                                        doc,
                                        catalog_ids,
                                        report,
                                        entity_types,
                                        root_dir=root_dir,
                                        deprecated_severity=deprecated_severity,
                                    )
        elif isinstance(value, list):
            items_schema = schema_node.get("items")
            if isinstance(items_schema, dict):
                for item in value:
                    self._validate_schema_references(
                        items_schema,
                        item,
                        field_path,
                        doc,
                        catalog_ids,
                        report,
                        entity_types,
                        root_dir=root_dir,
                        deprecated_severity=deprecated_severity,
                    )
            for combiner in ("oneOf", "anyOf", "allOf"):
                for branch in schema_node.get(combiner, []) or []:
                    if isinstance(branch, dict) and ("$ref" in branch or "items" in branch or "x-eidos-ref" in branch):
                        self._validate_schema_references(
                            branch,
                            value,
                            field_path,
                            doc,
                            catalog_ids,
                            report,
                            entity_types,
                            root_dir=root_dir,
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
        val = raw_val.strip()
        if not val:
            return
        if val.endswith(".adoc"):
            if root_dir is not None:
                resolved_cand, escaped_repo = self._resolve_contained_adoc_ref(val, doc.file_path, root_dir)
                if escaped_repo:
                    msg = f"Broken reference in {doc.file_path.name}: '{val}' resolves outside repository root"
                    if msg not in report.broken_references:
                        report.broken_references.append(msg)
                    return
                target_types = tuple(str(t) for t in (ref_meta.get("target_types") or ()))
                if target_types and resolved_cand is not None:
                    from eidos.core.index.graph.storage import get_cached_spec_document

                    ref_doc, _, _ = get_cached_spec_document(resolved_cand)
                    actual_type = ref_doc.doc_type if ref_doc is not None else None
                    if actual_type and actual_type not in target_types:
                        label = ref_meta.get("entity_label") or "entity"
                        expected_types = ", ".join(target_types)
                        report.broken_references.append(
                            f"Invalid entity reference type in {doc.file_path.name}: "
                            f"{label} '{val}' in {field_path} has type '{actual_type}', expected {expected_types}"
                        )
                    elif ref_doc is not None:
                        self._warn_if_deprecated_dependency(
                            doc,
                            ref_doc,
                            val,
                            field_path,
                            report,
                            severity=deprecated_severity,
                        )
            return

        prefixes = tuple(str(p).upper() for p in (ref_meta.get("prefixes") or ()))
        target_types = tuple(str(t) for t in (ref_meta.get("target_types") or ()))
        allow_non_id = bool(ref_meta.get("allow_non_id_string", False))
        is_id_token = bool(_ENTITY_ID_TOKEN_RE.fullmatch(val))
        matches_id = is_id_token and (
            is_entity_id(val)
            or val.startswith(self.entity_id_prefixes)
            or (bool(prefixes) and val.startswith(prefixes))
        )

        if allow_non_id and not matches_id:
            return
        if not allow_non_id and not matches_id and ("/" in val or " " in val):
            return

        if matches_id and prefixes and not val.startswith(prefixes):
            label = ref_meta.get("entity_label") or "entity"
            expected_prefixes = ", ".join(prefixes)
            actual_type = (entity_types or {}).get(val)
            type_detail = f" (type '{actual_type}')" if actual_type else ""
            report.broken_references.append(
                f"Invalid entity reference type in {doc.file_path.name}: "
                f"{label} '{val}'{type_detail} in {field_path} must start with {expected_prefixes}"
            )
            return

        if val not in catalog_ids:
            if doc.doc_type == "delta/mutation":
                fm = doc.frontmatter or {}
                delta_status = str(fm.get("status") or "").strip().lower()
                if delta_status in ("applied", "rejected"):
                    return
                exempt_targets: set[str] = set()
                for mut in fm.get("mutations") or []:
                    if not isinstance(mut, dict):
                        continue
                    op = str(mut.get("operation") or "").strip().lower()
                    if op in ("add", "remove") and mut.get("target"):
                        exempt_targets.add(str(mut["target"]).strip())
                if val in exempt_targets:
                    return

            rule_id = ref_meta.get("rule_id") or (
                "INV-COMPONENT-CONTAINER-AFFINITY"
                if doc.doc_type == "tech/component" and field_path == "container"
                else None
            )
            label = ref_meta.get("entity_label")
            if rule_id:
                report.broken_references.append(
                    f"{rule_id} violation in {doc.file_path.name}: "
                    f"Component '{doc.doc_id}' references {label or 'entity'} '{val}' which does not exist in catalog"
                )
            elif label:
                report.broken_references.append(
                    f"Broken entity reference in {doc.file_path.name}: "
                    f"{label} '{val}' in {field_path} does not exist in catalog"
                )
            else:
                report.broken_references.append(
                    f"Broken entity reference in {doc.file_path.name}: "
                    f"'{val}' referenced in {field_path} does not exist in catalog"
                )
            return

        actual_type = (entity_types or {}).get(val)
        if target_types and actual_type and actual_type not in target_types:
            label = ref_meta.get("entity_label") or "entity"
            expected_types = ", ".join(target_types)
            report.broken_references.append(
                f"Invalid entity reference type in {doc.file_path.name}: "
                f"{label} '{val}' in {field_path} has type '{actual_type}', expected {expected_types}"
            )
            return

        if actual_type and field_path == "mutations.target":
            p_meta = resolve_entity_prefix_meta(val)
            if p_meta is not None and actual_type != p_meta[2]:
                label = ref_meta.get("entity_label") or "entity"
                report.broken_references.append(
                    f"Invalid entity reference type in {doc.file_path.name}: "
                    f"{label} '{val}' in {field_path} has type '{actual_type}', expected {p_meta[2]}"
                )
                return

        target_doc = report.entity_index.get(val) or getattr(self, "_sibling_entity_docs", {}).get(val)
        if target_doc is not None:
            self._warn_if_deprecated_dependency(
                doc,
                target_doc,
                val,
                field_path,
                report,
                severity=deprecated_severity,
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
        if severity == "off":
            return
        if doc.doc_type in ("delta/mutation", "product/exploration", "agent/memory"):
            return
        if str(doc.model.status or "").strip().lower() != "active":
            return
        target_status = str(target_doc.model.status or "").strip().lower()
        if target_status not in ("deprecated", "retired"):
            return
        target_label = target_doc.doc_id or ref_val
        if severity == "error":
            err = (
                f"Deprecated dependency violation in {doc.file_path.name}: "
                f"active {doc.doc_type} '{doc.doc_id}' references {target_status} entity '{target_label}' in '{field_path}'"
            )
            if err not in report.broken_references:
                report.broken_references.append(err)
            return
        warn = (
            f"Deprecated dependency warning in {doc.file_path.name}: "
            f"active {doc.doc_type} '{doc.doc_id}' references {target_status} entity '{target_label}' in '{field_path}'"
        )
        if warn not in report.warnings:
            report.warnings.append(warn)

    @staticmethod
    def _resolve_raw_config_roots(
        root_dir: Path,
        spec_root: Path,
        resolved_repo_root: Path,
    ) -> tuple[Path, Path]:
        """Map resolved ``(spec_root, resolved_repo_root)`` back to non-dereferenced paths for config symlink checks."""
        import tempfile

        raw_root = root_dir if root_dir.is_absolute() else (Path.cwd() / root_dir)
        raw_spec_root = spec_root
        if _has_symlink_loop(raw_root):
            raw_spec_root = raw_root
        elif _safe_resolve_or_none(raw_root) == spec_root:
            if spec_root == resolved_repo_root:
                eidos_child = raw_root / "eidos"
                is_bad_eidos = False
                with contextlib.suppress(OSError):
                    is_bad_eidos = eidos_child.is_symlink() and (
                        _has_symlink_loop(eidos_child) or not eidos_child.exists()
                    )
                raw_spec_root = eidos_child if is_bad_eidos else raw_root
            else:
                raw_spec_root = raw_root
        else:
            matched_child = False
            for child_name in ("eidos", ".spec", "specs"):
                child_cand = raw_root / child_name
                if _safe_resolve_or_none(child_cand) == spec_root:
                    raw_spec_root = child_cand
                    matched_child = True
                    break
            if not matched_child:
                for depth, anc in enumerate(raw_root.parents):
                    if depth >= 8:
                        break
                    if _safe_resolve_or_none(anc) == spec_root:
                        raw_spec_root = anc
                        break

        ambient_stops: set[Path] = set()
        for base in (Path(tempfile.gettempdir()), Path.cwd(), Path.home()):
            ambient_stops.add(base)
            ambient_stops.add(Path(os.path.normpath(str(base))))
            res_base = _safe_resolve_or_none(base)
            if res_base is not None:
                ambient_stops.add(res_base)

        def _find_enclosing_git_root(path: Path) -> Path | None:
            for anc in path.parents:
                if anc.is_absolute() and anc.parent == Path(anc.anchor) and anc.name in ("tmp", "var", "etc"):
                    break
                with contextlib.suppress(OSError):
                    if (anc / ".git").exists():
                        return anc
                if anc in ambient_stops:
                    break
            return None

        # Derive cand_repo from raw_spec_root first so valid symlinked mount parents above non-git repos
        # and valid symlinked git repo roots keep their repo_root boundary instead of walking above it.
        cand_repo: Path | None = None
        fallback_cand_repo: Path | None = None
        if _has_symlink_loop(raw_spec_root):
            is_direct_sym = False
            with contextlib.suppress(OSError):
                is_direct_sym = raw_spec_root.is_symlink()
            if is_direct_sym:
                cand_repo = raw_spec_root.parent
        elif spec_root == resolved_repo_root:
            if raw_spec_root != raw_root and _safe_resolve_or_none(raw_root) == resolved_repo_root:
                cand_repo = raw_root
            else:
                raw_is_sym = False
                raw_exists = False
                raw_has_git = False
                with contextlib.suppress(OSError):
                    raw_is_sym = raw_spec_root.is_symlink()
                    raw_exists = raw_spec_root.exists()
                    raw_has_git = (raw_spec_root / ".git").exists()
                if (
                    raw_is_sym
                    and not raw_has_git
                    and (not raw_exists or raw_spec_root.name in ("eidos", ".spec", "specs", "spec"))
                ):
                    cand_repo = raw_spec_root.parent
                else:
                    cand_repo = raw_spec_root
        elif spec_root.is_relative_to(resolved_repo_root):
            rel_depth = len(spec_root.relative_to(resolved_repo_root).parts)
            cand = raw_spec_root
            for _ in range(rel_depth):
                cand = cand.parent
            fallback_cand_repo = cand
            if _safe_resolve_or_none(cand) == resolved_repo_root:
                cand_repo = cand
        elif _safe_resolve_or_none(raw_root) == resolved_repo_root:
            cand_repo = raw_root

        if cand_repo is not None:
            # If cand_repo is not itself a .git root but sits inside an enclosing .git repo via an in-repo
            # symlinked ancestor (e.g. repo_anc/link_sub/eidos -> repo_anc/real_sub/eidos), anchor at enclosing .git.
            has_own_git = False
            with contextlib.suppress(OSError):
                has_own_git = (cand_repo / ".git").exists()
            if not has_own_git:
                enclosing_git = _find_enclosing_git_root(cand_repo)
                if (
                    enclosing_git is not None
                    and find_symlink_ancestor(raw_spec_root / CONFIG_FILENAME, repo_root=enclosing_git) is not None
                ):
                    return raw_spec_root, enclosing_git
            return raw_spec_root, cand_repo

        # cand_repo did not resolve to resolved_repo_root (e.g. external symlink repo/eidos -> outside/eidos).
        # Check enclosing git root or derived candidate parent first before falling back to repo_root=None.
        enclosing_git = _find_enclosing_git_root(raw_spec_root)
        if (
            enclosing_git is not None
            and find_symlink_ancestor(raw_spec_root / CONFIG_FILENAME, repo_root=enclosing_git) is not None
        ):
            return raw_spec_root, enclosing_git
        if (
            fallback_cand_repo is not None
            and find_symlink_ancestor(raw_spec_root / CONFIG_FILENAME, repo_root=fallback_cand_repo) is not None
        ):
            return raw_spec_root, fallback_cand_repo

        sym_parent = find_symlink_ancestor(raw_spec_root / CONFIG_FILENAME, repo_root=None)
        if sym_parent is not None:
            return raw_spec_root, sym_parent.parent

        return raw_spec_root, resolved_repo_root

    @staticmethod
    def _resolve_contained_adoc_ref(
        val: str,
        source_file: Path,
        root_dir: Path,
    ) -> tuple[Path | None, bool]:
        """Resolve an ``.adoc`` reference strictly inside ``repo_root`` without reading file contents.

        Returns ``(resolved_file, escaped_repo)``.
        """
        if "\x00" in val:
            return None, True

        spec_root, repo_root = resolve_spec_and_repo_roots(root_dir, source_file)
        resolved_repo = _safe_resolve_or_none(repo_root)
        if resolved_repo is None:
            return None, True

        raw_norm = val.replace("\\", "/")
        is_abs_or_anchored = (
            raw_norm.startswith("/")
            or val.startswith(("/", "\\"))
            or Path(val).is_absolute()
            or Path(raw_norm).is_absolute()
            or bool(Path(val).anchor)
            or bool(Path(raw_norm).anchor)
            or (len(raw_norm) >= 2 and raw_norm[0].isalpha() and raw_norm[1] == ":")
        )
        if is_abs_or_anchored:
            cand = Path(val)
            if not cand.is_absolute():
                return None, True
            resolved_cand = _safe_resolve_or_none(cand)
            if resolved_cand is None or not resolved_cand.is_relative_to(resolved_repo):
                return None, True
            return (resolved_cand if resolved_cand.is_file() else None), False

        bases = (source_file.parent, spec_root, root_dir, repo_root)
        has_parent_traversal = ".." in Path(raw_norm).parts
        escaped_existing = False
        all_escaped = True
        for base in bases:
            cand = base / val
            is_link = False
            with contextlib.suppress(OSError):
                is_link = cand.is_symlink()
            is_loop = _has_symlink_loop(cand)
            resolved_cand = None if is_loop else _safe_resolve_or_none(cand)
            is_inside = resolved_cand is not None and resolved_cand.is_relative_to(resolved_repo)
            if is_inside:
                all_escaped = False
                if resolved_cand.is_file():
                    return resolved_cand, False
            else:
                cand_exists = False
                with contextlib.suppress(OSError):
                    cand_exists = cand.exists()
                if is_link or is_loop or cand_exists:
                    escaped_existing = True
                    if not has_parent_traversal:
                        return None, True

        if escaped_existing or all_escaped:
            return None, True
        return None, False

    @staticmethod
    def _schema_error_key(doc_path: Path, root_dir: Path | None = None, repo_root: Path | None = None) -> str:
        """Return a repo-relative POSIX path key for ValidationReport.schema_errors."""
        eff_repo = (
            repo_root.resolve()
            if repo_root is not None
            else resolve_spec_and_repo_roots(root_dir, doc_path)[1].resolve()
        )
        if doc_path.is_symlink():
            try:
                return (doc_path.parent.resolve() / doc_path.name).relative_to(eff_repo).as_posix()
            except (ValueError, OSError):
                pass
        try:
            return doc_path.resolve().relative_to(eff_repo).as_posix()
        except ValueError:
            return str(doc_path)

    def _validate_architectural_invariants(
        self,
        doc: SpecDocument,
        fm: dict[str, Any],
        report: ValidationReport | None = None,
        root_dir: Path | None = None,
    ) -> None:
        """Enforce structural boundary invariants across contracts, dedicated components, and composable SpecDeltas."""

        def _record_err(msg: str) -> None:
            if msg not in doc.errors:
                doc.errors.append(msg)
            if report is not None:
                err_key = self._schema_error_key(doc.file_path, root_dir=root_dir)
                bucket = report.schema_errors.setdefault(err_key, [])
                if msg not in bucket:
                    bucket.append(msg)

        dtype = doc.doc_type
        if dtype == "delta/mutation":
            for mut in fm.get("mutations") or []:
                if not isinstance(mut, dict):
                    continue
                op_val = str(mut.get("operation") or "").strip().lower()
                target_val = str(mut.get("target") or "").strip()
                if not op_val or not target_val:
                    continue
                target_upper = target_val.upper()
                effective_target_upper = target_upper
                if target_upper.endswith(".ADOC"):
                    inferred = infer_entity_type_from_path(target_val)
                    if inferred is not None:
                        effective_target_upper = inferred[2]
                if op_val == "deprecate" and effective_target_upper.startswith("INV-"):
                    _record_err(
                        f"Invalid composable mutation in {doc.file_path.name}: "
                        f"operation 'deprecate' is not supported for INV-* targets (got '{target_val}')."
                    )
        elif dtype == "tech/contract":
            owning_ref = str(fm.get("container") or "").strip()
            if owning_ref:
                ref_upper = owning_ref.upper()
                is_cmp_ref = ref_upper.startswith("CMP-") or (
                    ref_upper.endswith(".ADOC")
                    and (
                        Path(owning_ref).stem.upper().startswith("CMP-")
                        or "components" in [p.lower() for p in Path(owning_ref.replace("\\", "/")).parts]
                    )
                )
                if is_cmp_ref:
                    _record_err(
                        f"INV-INTERFACE-BOUNDARY-GOVERNANCE violation: Contract '{doc.doc_id}' specifies in-process component '{owning_ref}' as owner. "
                        f"Boundary Protocol Contracts (CTR-*) must be owned by a Container (CNT-*)."
                    )
        elif dtype == "tech/component":
            if doc.file_path.suffix == ".adoc":
                spec_root, repo_root = resolve_spec_and_repo_roots(root_dir, doc.file_path)
                res_doc = doc.file_path.resolve()
                try:
                    rel_to_spec = res_doc.relative_to(spec_root.resolve()).parts
                except ValueError:
                    rel_to_spec = ()

                try:
                    rel_to_repo = res_doc.relative_to(repo_root.resolve()).parts
                except ValueError:
                    rel_to_repo = rel_to_spec

                is_centralized = (
                    len(rel_to_spec) >= 2 and rel_to_spec[0] == "architecture" and rel_to_spec[1] == "components"
                )
                if not is_centralized or "src" in rel_to_repo:
                    _record_err(
                        f"INV-COMPONENT-CENTRALIZATION-MANDATE violation: Component manifest '{doc.doc_id}' must reside "
                        f"centrally in 'eidos/architecture/components/'. Eidos specifications must never be placed inside source code directories."
                    )

            if fm.get("contracts"):
                _record_err(
                    f"INV-INTERFACE-BOUNDARY-GOVERNANCE violation: Component '{doc.doc_id}' cannot declare boundary protocol contracts. "
                    f"Boundary contracts (CTR-*) must be declared on a Container (CNT-*)."
                )
        elif dtype == "design/screen" and doc.file_path.suffix == ".adoc":
            spec_root, _ = resolve_spec_and_repo_roots(root_dir, doc.file_path)
            res_doc = doc.file_path.resolve()
            try:
                rel_to_spec = tuple(p.lower() for p in res_doc.relative_to(spec_root.resolve()).parts)
            except ValueError:
                rel_to_spec = ()
            if not rel_to_spec or rel_to_spec[0] != "design":
                lower_parts = tuple(p.lower() for p in res_doc.parts)
                if "design" in lower_parts:
                    design_idx = len(lower_parts) - 1 - lower_parts[::-1].index("design")
                    rel_to_spec = lower_parts[design_idx:]
            is_client_scoped = (
                len(rel_to_spec) >= 5
                and rel_to_spec[0] == "design"
                and rel_to_spec[1] == "clients"
                and bool(rel_to_spec[2])
                and rel_to_spec[3] == "screens"
            )
            if not is_client_scoped:
                _record_err(
                    f"INV-DESIGN-SCREEN-CLIENT-OWNERSHIP violation: Screen manifest '{doc.doc_id}' must reside "
                    f"under 'eidos/design/clients/<client>/screens/<screen>.adoc'."
                )
        elif dtype == "agent/memory" and doc.file_path.suffix == ".adoc" and root_dir is not None:
            spec_root, _ = resolve_spec_and_repo_roots(root_dir, doc.file_path)
            res_doc = doc.file_path.resolve()
            res_spec_root = spec_root.resolve()
            if res_doc.is_relative_to(res_spec_root):
                rel_to_spec = tuple(p.lower() for p in res_doc.relative_to(res_spec_root).parts)
                if not rel_to_spec or rel_to_spec[0] != "memory":
                    _record_err(
                        f"Team memory '{doc.doc_id}' (agent/memory) must reside under 'eidos/memory/' "
                        f"(or 'eidos/memory/archive/')."
                    )

    def _check_dict_references(
        self,
        val,
        source_file: Path,
        root_dir: Path,
        report: ValidationReport,
        doc_type: str | None = None,
    ):
        """Recursively check string fields ending in .adoc to verify they exist."""
        if doc_type is None and isinstance(val, dict):
            raw_type = str(val.get("type") or "").strip()
            if raw_type in ("delta/mutation", "agent/memory"):
                doc_type = raw_type
        eff_doc_type = doc_type if doc_type is not None else ""
        if eff_doc_type == "agent/memory":
            return
        is_delta = eff_doc_type == "delta/mutation"
        _prose_fm_keys = frozenset(
            {
                "title",
                "description",
                "summary",
                "decision",
                "rationale",
                "rule",
                "motivation",
                "details",
                "option",
                "reason",
                "notes",
                "jtbd",
                "role",
                "goal",
                "pain_point",
                "action",
                "outcome",
                "trigger",
                "condition",
                "label",
            }
        )
        if isinstance(val, dict):
            delta_status = str(val.get("status") or "").strip().lower() if is_delta else ""
            for k, v in val.items():
                if k in _prose_fm_keys:
                    continue
                if is_delta:
                    if k in ("tombstone", "expect"):
                        continue
                    if k == "mutations":
                        if delta_status in ("applied", "rejected"):
                            continue
                        if isinstance(v, list):
                            for mut in v:
                                if isinstance(mut, dict):
                                    op = str(mut.get("operation") or "").strip().lower()
                                    for mk, mv in mut.items():
                                        if mk in ("expect", "details"):
                                            continue
                                        if op not in ("modify", "deprecate"):
                                            continue
                                        self._check_dict_references(
                                            mv, source_file, root_dir, report, doc_type=eff_doc_type
                                        )
                                else:
                                    self._check_dict_references(
                                        mut, source_file, root_dir, report, doc_type=eff_doc_type
                                    )
                        continue
                self._check_dict_references(v, source_file, root_dir, report, doc_type=eff_doc_type)
        elif isinstance(val, list):
            for item in val:
                self._check_dict_references(item, source_file, root_dir, report, doc_type=eff_doc_type)
        elif isinstance(val, str) and val.endswith(".adoc") and not any(ch.isspace() for ch in val):
            resolved_cand, escaped_repo = self._resolve_contained_adoc_ref(val, source_file, root_dir)
            if escaped_repo:
                msg = f"Broken reference in {source_file.name}: '{val}' resolves outside repository root"
                if msg not in report.broken_references:
                    report.broken_references.append(msg)
            elif resolved_cand is None:
                report.broken_references.append(f"Broken reference in {source_file.name}: cannot locate '{val}'")

    def _resolve_all_source_paths(self, repo_root: Path, root_dir: Path, raw_path: str) -> list[Path]:
        """Resolve a non-.adoc source path or glob pattern (including {a,b} brace globs) to all matching paths."""
        return resolve_all_source_paths(repo_root, root_dir, raw_path)

    def _resolve_source_path(self, repo_root: Path, root_dir: Path, raw_path: str) -> Path | None:
        """Resolve a non-.adoc source path or glob pattern (including {a,b} brace globs) against repo_root or root_dir."""
        return resolve_source_path(repo_root, root_dir, raw_path)

    _TEST_SYMBOL_CACHE: ClassVar[dict[tuple[str, int, str], tuple[set[str], set[str]]]] = {}

    @classmethod
    def _extract_cached_test_symbols(cls, test_file: Path, raw_bytes: bytes, source: str) -> tuple[set[str], set[str]]:
        """Return cached (unqualified_names, qualified_names) for test_file via the polyglot AST indexer."""
        digest = hashlib.sha256(raw_bytes).hexdigest()
        cache_key = (str(test_file), len(raw_bytes), digest)
        cached = cls._TEST_SYMBOL_CACHE.get(cache_key)
        if cached is not None:
            return cached

        unqualified_names: set[str] = set()
        qualified_names: set[str] = set()

        if test_file.suffix.lower() == ".py":
            tree = _parse_python_ast(source)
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
                if len(cls._TEST_SYMBOL_CACHE) >= 512:
                    cls._TEST_SYMBOL_CACHE.clear()
                cls._TEST_SYMBOL_CACHE[cache_key] = (unqualified_names, qualified_names)
                return unqualified_names, qualified_names

        indexer = get_ast_indexer()
        test_funcs = indexer.list_test_functions(test_file, content=source)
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

        if len(cls._TEST_SYMBOL_CACHE) >= 512:
            cls._TEST_SYMBOL_CACHE.clear()
        cls._TEST_SYMBOL_CACHE[cache_key] = (unqualified_names, qualified_names)
        return unqualified_names, qualified_names

    @classmethod
    def _test_symbol_exists(cls, test_file: Path, symbol_parts: list[str]) -> bool:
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

            unqualified_names, qualified_names = cls._extract_cached_test_symbols(test_file, raw_bytes, source)
            joined_colons = "::".join(symbol_parts)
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

    def _validate_source_and_contract_paths(
        self,
        report: ValidationReport,
        root_dir: Path,
        *,
        checks: DriftChecksConfig | None = None,
    ) -> None:
        """Verify container and component source_path, contract specification_file, and invariant test_binding references when source/test trees exist on disk."""
        eff_checks = checks or DriftChecksConfig()
        spec_root, repo_root = resolve_spec_and_repo_roots(root_dir)

        candidate_paths: list[str] = []
        candidate_test_files: list[str] = []
        for doc in report.documents:
            model = doc.model
            if doc.doc_type in ("tech/container", "tech/component"):
                candidate_paths.extend(model.source_paths())
            elif doc.doc_type == "tech/contract":
                sf = model.specification_file
                if isinstance(sf, str) and sf.strip() and not sf.strip().endswith(".adoc"):
                    candidate_paths.append(sf.strip())
            for inv in model.all_invariants():
                raw_bind = inv.effective_test_binding()
                if isinstance(raw_bind, str):
                    bind_val = raw_bind.strip()
                    if (
                        bind_val
                        and bind_val.upper() not in ("N/A", "TBD", "NONE")
                        and not bind_val.endswith(".adoc")
                        and "::" in bind_val
                    ):
                        tf = bind_val.split("::", 1)[0].strip()
                        if tf:
                            candidate_test_files.append(tf)

        _non_code_top_dirs = {
            "eidos",
            ".spec",
            "tests",
            "test",
            "docs",
            "doc",
            "assets",
            "schemas",
        }
        _code_manifest_files = {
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
                        if child.is_dir() and cname.lower() not in _non_code_top_dirs:
                            has_repo_code_footprint = True
                            break
                        if child.is_file() and (
                            cname.lower() in _code_manifest_files or child.suffix.lower() in AST_DIFF_EXTS
                        ):
                            has_repo_code_footprint = True
                            break

        has_source_tree = has_repo_code_footprint or any(
            self._resolve_source_path(repo_root, root_dir, p) is not None for p in candidate_paths
        )

        has_test_tree = (
            (repo_root / "tests").exists()
            or (root_dir / "tests").exists()
            or (repo_root / "test").exists()
            or (root_dir / "test").exists()
            or any(self._resolve_source_path(repo_root, root_dir, tf) is not None for tf in candidate_test_files)
            or (
                has_source_tree
                and any(tf and not tf.replace("\\", "/").startswith(("tests/", "test/")) for tf in candidate_test_files)
            )
        )

        self._validate_test_bindings(report, repo_root, root_dir, has_test_tree)

        if not has_source_tree:
            return

        inactive_statuses = {
            "planned",
            "proposed",
            "draft",
            "deprecated",
            "retired",
            "discarded",
            "rejected",
        }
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
                self._forward_report_as_warnings(scratch, report)
                return
            surface_validator._verify_entity_public_surface(
                target_doc, repo_root, root_dir, report, repo_symbol_acc=repo_symbol_acc
            )

        def _run_contract_parity(proto: str, target_doc: SpecDocument, target_path: Path | list[Path]) -> None:
            if eff_checks.contract_parity == "off":
                return
            if eff_checks.contract_parity == "warn":
                scratch = ValidationReport()
                self._verify_contract_protocol(proto, target_doc, target_path, scratch)
                self._forward_report_as_warnings(scratch, report)
                return
            self._verify_contract_protocol(proto, target_doc, target_path, report)

        for doc in report.documents:
            model = doc.model
            status = str(model.status or "active").strip().lower()
            if status in inactive_statuses:
                continue

            if doc.doc_type in ("tech/container", "tech/component"):
                entity_label = "Container" if doc.doc_type == "tech/container" else "Component"
                missing_sp = False
                for raw_sp in model.source_paths():
                    if (
                        raw_sp.strip().upper() not in ("N/A", "TBD", "NONE")
                        and self._resolve_source_path(repo_root, root_dir, raw_sp) is None
                    ):
                        missing_sp = True
                        report.broken_references.append(
                            f"Broken source_path in {doc.file_path.name}: "
                            f"{entity_label} '{doc.doc_id}' references '{raw_sp}' which does not exist on disk"
                        )
                if not missing_sp:
                    active_arch_docs.append(doc)
                    _run_surface_check(doc)
            elif doc.doc_type == "tech/contract":
                sf = model.specification_file
                if (
                    isinstance(sf, str)
                    and sf.strip()
                    and sf.strip().upper() not in ("N/A", "TBD", "NONE")
                    and not sf.strip().endswith(".adoc")
                ):
                    protocol = str(model.protocol or "").strip().lower()
                    if protocol in {"rest_http", "cli_args", "code_interface", "sql_ddl", "trpc", "websocket", "mcp"}:
                        resolved_targets = self._resolve_all_source_paths(repo_root, root_dir, sf)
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
                        resolved_sf = self._resolve_source_path(repo_root, root_dir, sf)
                        if resolved_sf is None:
                            report.broken_references.append(
                                f"Broken specification_file in {doc.file_path.name}: "
                                f"Contract '{doc.doc_id}' references '{sf}' which does not exist on disk"
                            )
                        else:
                            _run_contract_parity(protocol, doc, resolved_sf)

        if active_arch_docs:
            active_cmp_docs = [d for d in active_arch_docs if d.doc_type == "tech/component"]
            surface_validator.check_overlapping_component_source_paths(active_cmp_docs, repo_root, root_dir, report)
            if eff_checks.public_surface != "off":
                surface_validator._verify_prose_symbol_drift(
                    active_arch_docs, repo_root, root_dir, report, repo_symbol_acc
                )
        if ps_spec_root.is_dir():
            surface_validator.flush_persistent_cache(ps_db_path)

    def _validate_test_bindings(
        self,
        report: ValidationReport,
        repo_root: Path,
        root_dir: Path,
        has_test_tree: bool,
    ) -> None:
        """Enforce concrete file::symbol test_binding rules on status: active specs (CAP-*, POL-*, CNT-*, CMP-*, UIC-*)."""
        sunset_statuses = {
            "proposed",
            "deprecated",
            "retired",
            "discarded",
            "rejected",
        }
        for doc in report.documents:
            if doc.doc_type == "delta/mutation":
                continue
            model = doc.model
            status = str(model.status or "active").strip().lower()
            if status in sunset_statuses:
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
                parts = [p.strip() for p in raw_tb.split("::") if p.strip()]
                if not parts:
                    report.broken_references.append(
                        f"Broken test_binding in {doc.file_path.name}: "
                        f"Invariant '{inv_id}' has invalid test_binding '{raw_tb}'"
                    )
                    continue
                if any(not p.strip() for p in raw_tb.split("::")):
                    report.broken_references.append(
                        f"Broken test_binding in {doc.file_path.name}: "
                        f"Invariant '{inv_id}' has Malformed test_binding '{raw_tb}' (empty symbol after '::')"
                    )
                    continue
                if has_test_tree:
                    file_part = parts[0]
                    sym_parts = parts[1:]
                    resolved_tf = self._resolve_source_path(repo_root, root_dir, file_part)
                    if resolved_tf is None:
                        report.broken_references.append(
                            f"Broken test_binding in {doc.file_path.name}: "
                            f"Invariant '{inv_id}' references '{file_part}' which does not exist on disk"
                        )
                    elif sym_parts and not self._test_symbol_exists(resolved_tf, sym_parts):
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

    _VALID_DTCG_TYPES = VALID_DTCG_TYPES
    _CONTRACT_PROTOCOL_VERIFIERS = ContractParityValidator._CONTRACT_PROTOCOL_VERIFIERS
    _PUBLIC_SURFACE_CACHE_MAX_ENTRIES = PublicSurfaceValidator._PUBLIC_SURFACE_CACHE_MAX_ENTRIES
    _PUBLIC_SURFACE_SYMBOL_CACHE = PublicSurfaceValidator._PUBLIC_SURFACE_SYMBOL_CACHE

    def _validate_design_systems(self, report: ValidationReport, root_dir: Path) -> None:
        validate_design_systems(report, root_dir)

    def _verify_cli_contract_commands(self, doc: SpecDocument, cli_file: Path, report: ValidationReport) -> None:
        ContractParityValidator()._verify_cli_contract_commands(doc, cli_file, report)

    @staticmethod
    def _strip_asciidoc_comments(body: str) -> str:
        return ContractParityValidator._strip_asciidoc_comments(body)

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
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Evaluate ARCH-*.import_boundaries and CNT-*/CMP-*.import_boundary against synced AST/HTTP code_couplings."""
    return _evaluate_import_boundaries(eidos_dir, repo_root=repo_root, documents=documents)
