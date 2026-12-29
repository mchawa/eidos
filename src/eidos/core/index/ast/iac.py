"""HCL (OpenTofu/Terraform/Vault) and dual-mode YAML structural AST extractor (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from eidos.core.index.ast.lexers import (
    blank_comments_outside_strings,
    is_comment_node,
    non_comment_named_children,
    parse_sg_root,
)
from eidos.core.index.ast.preprocess import CodeSymbol

IAC_CONFIG_EXTS: frozenset[str] = frozenset({".tf", ".tofu", ".hcl"})
YAML_CONFIG_EXTS: frozenset[str] = frozenset({".yaml", ".yml"})
STRUCTURAL_CONFIG_EXTS: frozenset[str] = IAC_CONFIG_EXTS | YAML_CONFIG_EXTS

_EXCLUDED_CONFIG_FILENAMES: frozenset[str] = frozenset(
    {
        "pnpm-lock.yaml",
        "package-lock.json",
        "yarn.lock",
        "cargo.lock",
        "uv.lock",
        "poetry.lock",
        "composer.lock",
        "gemfile.lock",
    }
)


def _is_leaf_config_source_pattern(pattern: str, exts: frozenset[str] = YAML_CONFIG_EXTS) -> bool:
    """Return True iff normalized single pattern ``pattern`` explicitly targets a leaf ending in ``exts``."""
    clean = str(pattern or "").strip().strip("\"'").strip().replace("\\", "/")
    if not clean or clean.endswith("/"):
        return False
    leaf = clean.rsplit("/", 1)[-1].lower()
    return any(leaf.endswith(ext) for ext in exts)


IAC_CONFIG_SYMBOL_KINDS: frozenset[str] = frozenset(
    {
        "hcl_resource",
        "hcl_data",
        "hcl_module",
        "hcl_variable",
        "hcl_output",
        "hcl_provider",
        "hcl_removed",
        "hcl_moved",
        "hcl_import",
        "hcl_check",
        "hcl_ephemeral",
        "vault_policy_path",
        "k8s_resource",
        "config_key",
    }
)

_STALE_SYMBOL_FILE_EXTS: frozenset[str] = frozenset(
    {
        "py",
        "pyi",
        "ts",
        "tsx",
        "mts",
        "cts",
        "js",
        "jsx",
        "mjs",
        "cjs",
        "java",
        "kt",
        "kts",
        "rs",
        "go",
        "cs",
        "csx",
        "php",
        "rb",
        "c",
        "h",
        "cc",
        "hh",
        "cpp",
        "hpp",
        "cxx",
        "hxx",
        "swift",
        "scala",
        "sh",
        "bash",
        "zsh",
        "ps1",
        "bat",
        "cmd",
        "lua",
        "zig",
        "ex",
        "exs",
        "erl",
        "dart",
        "css",
        "scss",
        "sass",
        "less",
        "html",
        "htm",
        "xml",
        "svg",
        "vue",
        "svelte",
        "proto",
        "graphql",
        "gql",
        "sql",
        "prisma",
        "tf",
        "tofu",
        "hcl",
        "adoc",
        "asciidoc",
        "md",
        "markdown",
        "rst",
        "txt",
        "pdf",
        "json",
        "jsonc",
        "json5",
        "yaml",
        "yml",
        "toml",
        "ini",
        "cfg",
        "conf",
        "env",
        "csv",
    }
)

_UNQUOTED_GO_TMPL_RE = re.compile(r"(?<!\$)\{\{.*?\}\}", re.DOTALL)
_YAML_SCALAR_KINDS: frozenset[str] = frozenset(
    {
        "plain_scalar",
        "double_quote_scalar",
        "single_quote_scalar",
        "string_scalar",
        "integer_scalar",
        "float_scalar",
        "boolean_scalar",
    }
)
_YAML_MAPPING_KINDS: frozenset[str] = frozenset({"block_mapping", "flow_mapping"})
_YAML_WRAPPER_KINDS: frozenset[str] = frozenset({"block_node", "flow_node"})
_YAML_META_KINDS: frozenset[str] = frozenset({"tag", "anchor", "comment"})
_HCL_PAIR_BLOCK_KINDS: dict[str, str] = {
    "resource": "hcl_resource",
    "data": "hcl_data",
    "ephemeral": "hcl_ephemeral",
}


def _unquote_literal(raw: str) -> str:
    """Strip one pair of matching surrounding single or double quotes and outer whitespace."""
    s = (raw or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        return s[1:-1].strip()
    return s


def _compact_ws(text: str, *, max_len: int = 240) -> str:
    """Collapse internal whitespace and cap long signatures deterministically."""
    compact = re.sub(r"\s+", " ", (text or "").strip())
    if len(compact) > max_len:
        return f"{compact[: max_len - 3].rstrip()}..."
    return compact


def _compact_hcl_expr(text: str, *, max_len: int = 240) -> str:
    """Strip HCL `#`, `//`, and `/* ... */` comments outside strings before collapsing whitespace."""
    raw = text or ""
    if not raw:
        return ""
    if "#" in raw or "//" in raw or "/*" in raw:
        stripped = blank_comments_outside_strings(f"__v = {raw}\n", ext=".hcl")[6:-1]
    else:
        stripped = raw
    return _compact_ws(stripped, max_len=max_len)


def _extract_hcl_block_attrs(block_node: Any) -> dict[str, Any]:
    """Return ``{attr_name: expr_node}`` for direct attributes inside an HCL ``block`` body."""
    body = next((c for c in non_comment_named_children(block_node) if c.kind() == "body"), None)
    if body is None:
        return {}
    attrs: dict[str, Any] = {}
    for item in non_comment_named_children(body):
        if item.kind() != "attribute":
            continue
        kids = non_comment_named_children(item)
        if len(kids) < 2 or kids[0].kind() != "identifier":
            continue
        attr_name = kids[0].text().strip()
        if attr_name and attr_name not in attrs:
            attrs[attr_name] = kids[1]
    return attrs


def _extract_hcl_string_list(expr_node: Any) -> list[str]:
    """Extract sorted unique string literal values from an HCL list/tuple expression."""
    values: list[str] = []
    for lit in expr_node.find_all(kind="string_lit"):
        val = _unquote_literal(lit.text())
        if val:
            values.append(val)
    return sorted(set(values))


def _extract_hcl_symbols(rel_path: str, content: str) -> list[CodeSymbol]:
    """Extract top-level OpenTofu/Terraform/Vault HCL block addresses via ``parse_sg_root``."""
    try:
        root = parse_sg_root(content, "hcl").root()
    except (RuntimeError, ValueError):
        return []

    body = next((c for c in non_comment_named_children(root) if c.kind() == "body"), None)
    if body is None:
        return []

    symbols: list[CodeSymbol] = []
    for blk in non_comment_named_children(body):
        if blk.kind() != "block":
            continue
        block_type = ""
        labels: list[str] = []
        for ch in blk.children():
            ck = ch.kind()
            if ck == "block_start" or ck == "{":
                break
            if is_comment_node(ch):
                continue
            if not block_type and ck == "identifier":
                block_type = ch.text().strip()
            elif ck in ("string_lit", "identifier"):
                lbl = _unquote_literal(ch.text())
                if lbl:
                    labels.append(lbl)
        if not block_type:
            continue

        attrs = _extract_hcl_block_attrs(blk)
        sym_kind = ""
        sym_name = ""
        sym_sig = ""

        if block_type in _HCL_PAIR_BLOCK_KINDS and len(labels) >= 2:
            sym_kind = _HCL_PAIR_BLOCK_KINDS[block_type]
            sym_name = f"{block_type}.{labels[0]}.{labels[1]}"
        elif block_type == "module" and len(labels) >= 1:
            sym_kind = "hcl_module"
            sym_name = f"module.{labels[0]}"
            src_node = attrs.get("source")
            if src_node is not None:
                src_val = _unquote_literal(_compact_hcl_expr(src_node.text()))
                if src_val:
                    sym_sig = f"source={src_val}"
        elif block_type == "variable" and len(labels) >= 1:
            sym_kind = "hcl_variable"
            sym_name = f"variable.{labels[0]}"
            typ_node = attrs.get("type")
            if typ_node is not None:
                typ_val = _compact_hcl_expr(typ_node.text())
                if typ_val:
                    sym_sig = f"type={typ_val}"
        elif block_type == "output" and len(labels) >= 1:
            sym_kind = "hcl_output"
            sym_name = f"output.{labels[0]}"
        elif block_type == "provider" and len(labels) >= 1:
            sym_kind = "hcl_provider"
            alias_node = attrs.get("alias")
            alias_val = _unquote_literal(alias_node.text()) if alias_node is not None else ""
            sym_name = f"provider.{labels[0]}.{alias_val}" if alias_val else f"provider.{labels[0]}"
        elif block_type == "check" and len(labels) >= 1:
            sym_kind = "hcl_check"
            sym_name = f"check.{labels[0]}"
        elif block_type == "removed":
            from_node = attrs.get("from")
            from_addr = _compact_hcl_expr(from_node.text()) if from_node is not None else ""
            if from_addr:
                sym_kind = "hcl_removed"
                sym_name = f"removed.{from_addr}"
        elif block_type == "moved":
            from_node = attrs.get("from")
            to_node = attrs.get("to")
            from_addr = _compact_hcl_expr(from_node.text()) if from_node is not None else ""
            to_addr = _compact_hcl_expr(to_node.text()) if to_node is not None else ""
            if from_addr and to_addr:
                sym_kind = "hcl_moved"
                sym_name = f"moved.{from_addr}->{to_addr}"
        elif block_type == "import":
            to_node = attrs.get("to")
            to_addr = _compact_hcl_expr(to_node.text()) if to_node is not None else ""
            if to_addr:
                sym_kind = "hcl_import"
                sym_name = f"import.{to_addr}"
        elif block_type == "path" and len(labels) >= 1:
            sym_kind = "vault_policy_path"
            sym_name = f"path:{labels[0]}"
            caps_node = attrs.get("capabilities")
            if caps_node is not None:
                caps = _extract_hcl_string_list(caps_node)
                if caps:
                    sym_sig = f"capabilities=[{','.join(caps)}]"

        if sym_kind and sym_name:
            rng = blk.range()
            symbols.append(
                CodeSymbol(
                    name=sym_name,
                    kind=sym_kind,
                    file_path=rel_path,
                    line_start=rng.start.line + 1,
                    line_end=rng.end.line + 1,
                    parent_symbol=None,
                    signature=sym_sig,
                    is_public=True,
                    is_boundary_export=True,
                )
            )
    return symbols


def _unwrap_yaml_node(node: Any) -> Any | None:
    """Unwrap ``block_node`` / ``flow_node`` wrappers skipping YAML tags, anchors, and comments."""
    cur = node
    while cur is not None and cur.kind() in _YAML_WRAPPER_KINDS:
        inner = next((c for c in non_comment_named_children(cur) if c.kind() not in _YAML_META_KINDS), None)
        if inner is None:
            return None
        cur = inner
    return cur


def _extract_yaml_scalar_text(node: Any) -> str | None:
    """Return unquoted scalar text iff ``node`` resolves strictly to a YAML scalar AST node."""
    inner = _unwrap_yaml_node(node)
    if inner is None:
        return None
    if inner.kind() not in _YAML_SCALAR_KINDS:
        return None
    if inner.kind() == "plain_scalar":
        scalar_kids = non_comment_named_children(inner)
        if scalar_kids and all(c.kind() == "null_scalar" for c in scalar_kids):
            return None
    text = _unquote_literal(inner.text())
    return text if text else None


def _extract_yaml_mapping_pairs(mapping_node: Any) -> list[tuple[str, Any, Any | None]]:
    """Return ``[(key_name, pair_node, val_node)]`` for a YAML ``block_mapping`` or ``flow_mapping``."""
    out: list[tuple[str, Any, Any | None]] = []
    for item in non_comment_named_children(mapping_node):
        if item.kind() not in ("block_mapping_pair", "flow_pair"):
            continue
        k_node = item.field("key")
        v_node = item.field("value")
        if k_node is None:
            continue
        k_name = _extract_yaml_scalar_text(k_node)
        if not k_name:
            continue
        out.append((k_name, item, v_node))
    return out


def _yaml_doc_has_unquoted_go_template(doc_node: Any) -> bool:
    """Return True when ``doc_node`` contains unquoted Go-template ``{{ ... }}`` directives (excluding ``${{ ... }}``)."""
    for fm in doc_node.find_all(kind="flow_mapping"):
        if fm.text().lstrip().startswith("{{"):
            return True
    return any(_UNQUOTED_GO_TMPL_RE.search(ps.text()) for ps in doc_node.find_all(kind="plain_scalar"))


def _extract_yaml_symbols(rel_path: str, content: str) -> list[CodeSymbol]:
    """Extract dual-mode YAML structural symbols (Kubernetes ``kind.name`` + key-addressed child-key signatures)."""
    try:
        root = parse_sg_root(content, "yaml").root()
    except (RuntimeError, ValueError):
        return []

    symbols: list[CodeSymbol] = []
    for doc in non_comment_named_children(root):
        if doc.kind() != "document":
            continue
        if doc.find(kind="ERROR") is not None or _yaml_doc_has_unquoted_go_template(doc):
            continue

        top_node = next(
            (c for c in non_comment_named_children(doc) if c.kind() in (_YAML_WRAPPER_KINDS | _YAML_MAPPING_KINDS)),
            None,
        )
        mapping = _unwrap_yaml_node(top_node) if top_node is not None else None
        if mapping is None or mapping.kind() not in _YAML_MAPPING_KINDS:
            continue

        pairs = _extract_yaml_mapping_pairs(mapping)
        if not pairs:
            continue

        pair_by_key = {k: v for k, _, v in pairs}
        api_ver = _extract_yaml_scalar_text(pair_by_key.get("apiVersion")) if "apiVersion" in pair_by_key else None
        k8s_kind = _extract_yaml_scalar_text(pair_by_key.get("kind")) if "kind" in pair_by_key else None
        meta_node = _unwrap_yaml_node(pair_by_key.get("metadata")) if "metadata" in pair_by_key else None
        if api_ver and k8s_kind and meta_node is not None and meta_node.kind() in _YAML_MAPPING_KINDS:
            meta_pairs = {mk: mv for mk, _, mv in _extract_yaml_mapping_pairs(meta_node)}
            res_name = _extract_yaml_scalar_text(meta_pairs.get("name")) if "name" in meta_pairs else None
            if res_name:
                ns = _extract_yaml_scalar_text(meta_pairs.get("namespace")) if "namespace" in meta_pairs else None
                sig = f"apiVersion={api_ver},namespace={ns}" if ns else f"apiVersion={api_ver}"
                doc_rng = doc.range()
                symbols.append(
                    CodeSymbol(
                        name=f"{k8s_kind}.{res_name}",
                        kind="k8s_resource",
                        file_path=rel_path,
                        line_start=doc_rng.start.line + 1,
                        line_end=doc_rng.end.line + 1,
                        parent_symbol=None,
                        signature=sig,
                        is_public=True,
                        is_boundary_export=True,
                    )
                )
                continue

        for key_name, pair_node, val_node in pairs:
            if key_name == "<<":
                continue
            val_unwrapped = _unwrap_yaml_node(val_node) if val_node is not None else None
            sig = ""
            if val_unwrapped is not None and val_unwrapped.kind() in _YAML_MAPPING_KINDS:
                child_keys = sorted(
                    {ck for ck, _, _ in _extract_yaml_mapping_pairs(val_unwrapped) if ck and ck != "<<"}
                )
                if child_keys:
                    sig = _compact_ws(f"keys=[{','.join(child_keys)}]", max_len=400)
            pair_rng = pair_node.range()
            symbols.append(
                CodeSymbol(
                    name=key_name,
                    kind="config_key",
                    file_path=rel_path,
                    line_start=pair_rng.start.line + 1,
                    line_end=pair_rng.end.line + 1,
                    parent_symbol=None,
                    signature=sig,
                    is_public=True,
                    is_boundary_export=True,
                )
            )
    return symbols


def extract_iac_config_symbols(file_path: Path | str, content: str | None = None) -> list[CodeSymbol]:
    """Extract structural IaC (``.tf``, ``.tofu``, ``.hcl``) and YAML (``.yaml``, ``.yml``) symbols via ``parse_sg_root``."""
    p = Path(file_path)
    suffix = p.suffix.lower()
    if suffix not in STRUCTURAL_CONFIG_EXTS:
        return []
    if content is None:
        try:
            content = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
    if not content or not content.strip():
        return []
    rel_path = str(p).replace("\\", "/")
    if suffix in IAC_CONFIG_EXTS:
        return _extract_hcl_symbols(rel_path, content)
    return _extract_yaml_symbols(rel_path, content)


def _is_iac_config_symbol_kind(kind: str | None) -> bool:
    """Return True when ``kind`` belongs to ``IAC_CONFIG_SYMBOL_KINDS``."""
    return bool(kind and kind in IAC_CONFIG_SYMBOL_KINDS)
