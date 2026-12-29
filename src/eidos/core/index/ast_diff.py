"""Structural public/boundary symbol diffing and frontend design change classifier (CMP-AST-DIFF-CLASSIFIER)."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eidos.core.index.ast.iac import (
    IAC_CONFIG_EXTS as IAC_CONFIG_EXTS,
)
from eidos.core.index.ast.iac import (
    IAC_CONFIG_SYMBOL_KINDS,
    extract_iac_config_symbols,
)
from eidos.core.index.ast.iac import (
    STRUCTURAL_CONFIG_EXTS as STRUCTURAL_CONFIG_EXTS,
)
from eidos.core.index.ast.iac import (
    YAML_CONFIG_EXTS as YAML_CONFIG_EXTS,
)
from eidos.core.index.ast.indexer import get_ast_indexer
from eidos.core.index.ast.preprocess import (
    _RUST_LIFETIME_AT_START_RE,
    CodeSymbol,
    _extract_python_dunder_all_from_source,
    _extract_sfc_script_blocks,
    _extract_sg_node_name,
    _strip_leading_decorators_from_signature,
    blank_comments_outside_strings,
    non_comment_named_children,
    parse_sg_root,
)
from eidos.core.index.ast.visibility import (
    _extract_ts_exported_names,
    _is_boundary_export_symbol,
    _is_public_symbol,
    _is_rust_plain_pub_visibility_node,
    _is_rust_test_or_private_mod_item,
    _ts_enclosing_namespace_name,
    classify_rust_visibility,
)
from eidos.core.index.ast.visibility import (
    _is_component_surface_symbol as _is_component_surface_symbol,
)

#: Source extensions whose public symbols are compared structurally.
AST_DIFF_EXTS = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".mts",
        ".cts",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".kts",
        ".c",
        ".cpp",
        ".h",
        ".hpp",
        ".cs",
        ".rb",
        ".php",
        ".swift",
        ".vue",
        ".svelte",
    }
)
_AST_DIFF_EXTS = AST_DIFF_EXTS


@dataclass
class PublicSymbolDiff:
    """Structured diff of public symbols between two versions of a source file (DLT-2026-039, DLT-2026-081).

    Each entry is a ``(kind, parent_symbol, name)`` key with ``parent_symbol == ""`` for top-level symbols.
    """

    added: list[tuple[str, str, str]] = field(default_factory=list)
    removed: list[tuple[str, str, str]] = field(default_factory=list)
    changed: list[tuple[str, str, str]] = field(default_factory=list)
    boundary_added: list[tuple[str, str, str]] = field(default_factory=list)
    boundary_removed: list[tuple[str, str, str]] = field(default_factory=list)

    @staticmethod
    def qualified_name(key: tuple[str, str, str]) -> str:
        _, parent, name = key
        return f"{parent}.{name}" if parent else name

    def reasons(self) -> list[str]:
        """Human-readable reasons in the stable order: added, removed, changed signature."""
        added_set = set(self.added)
        removed_set = set(self.removed)
        out = [f"added {k[0]} '{self.qualified_name(k)}'" for k in self.added]
        out += [f"added {k[0]} '{self.qualified_name(k)}'" for k in self.boundary_added if k not in added_set]
        out += [f"removed {k[0]} '{self.qualified_name(k)}'" for k in self.removed]
        out += [f"removed {k[0]} '{self.qualified_name(k)}'" for k in self.boundary_removed if k not in removed_set]
        out += [f"changed signature of {k[0]} '{self.qualified_name(k)}'" for k in self.changed]
        return out

    def __bool__(self) -> bool:
        return bool(self.added or self.removed or self.changed or self.boundary_added or self.boundary_removed)


def _extract_overload_param_suffix(sig: str, name: str) -> str:
    """Extract normalized ``(...)`` parameter suffix (plus generic ``<...>`` if present) for overload disambiguation."""
    stripped = _strip_leading_decorators_from_signature((sig or "").strip())
    if not stripped or "(" not in stripped:
        return ""
    search_start = 0
    if name:
        m_name = re.search(rf"(?<![A-Za-z0-9_$]){re.escape(name)}(?![A-Za-z0-9_$])", stripped)
        if m_name:
            search_start = m_name.end()
    tail = stripped[search_start:].lstrip()
    type_params = ""
    if tail.startswith("<"):
        angle_depth = 0
        in_q: str | None = None
        esc = False
        for idx, ch in enumerate(tail):
            if esc:
                esc = False
                continue
            if ch == "\\":
                esc = True
                continue
            if in_q is not None:
                if ch == in_q:
                    in_q = None
                continue
            if ch in ("'", '"', "`"):
                if ch == "'" and _RUST_LIFETIME_AT_START_RE.match(tail[idx:]):
                    continue
                in_q = ch
                continue
            if ch == "<":
                angle_depth += 1
            elif ch == ">" and (idx == 0 or tail[idx - 1] not in ("=", "-")):
                angle_depth -= 1
                if angle_depth == 0:
                    type_params = re.sub(r"\s+", " ", tail[: idx + 1].strip())
                    tail = tail[idx + 1 :].lstrip()
                    break
    open_idx = tail.find("(")
    if open_idx == -1:
        open_idx = stripped.find("(")
        if open_idx == -1:
            return type_params
        tail = stripped[open_idx:]
    else:
        tail = tail[open_idx:]
    depth = 0
    in_q: str | None = None
    esc = False
    for idx, ch in enumerate(tail):
        if esc:
            esc = False
            continue
        if ch == "\\":
            esc = True
            continue
        if in_q is not None:
            if ch == in_q:
                in_q = None
            continue
        if ch in ("'", '"', "`"):
            if ch == "'" and _RUST_LIFETIME_AT_START_RE.match(tail[idx:]):
                continue
            in_q = ch
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                raw_params = re.sub(r"\s+", " ", tail[: idx + 1].strip())
                raw_params = re.sub(r"\(\s+", "(", raw_params)
                raw_params = re.sub(r"\s+\)", ")", raw_params)
                raw_params = re.sub(r"\s*,\s*", ", ", raw_params)
                return f"{type_params}{raw_params}"
    return type_params


def _build_overload_safe_symbol_map(
    filtered_syms: list[CodeSymbol],
    *,
    collapse_same_params: bool = False,
) -> dict[tuple[str, str, str], str]:
    """Build ``(kind, parent, name) -> signature`` without clobbering overloaded functions or methods."""
    groups: dict[tuple[str, str, str], list[CodeSymbol]] = {}
    for s in filtered_syms:
        groups.setdefault((s.kind, s.parent_symbol or "", s.name), []).append(s)

    out: dict[tuple[str, str, str], str] = {}
    for base_key, group in groups.items():
        if len(group) == 1:
            out[base_key] = group[0].signature or ""
            continue
        kind, parent, name = base_key
        entries: list[tuple[str, str]] = []
        if collapse_same_params:
            by_param: dict[str, str] = {}
            for s in group:
                sig = s.signature or ""
                psuffix = _extract_overload_param_suffix(sig, name)
                if psuffix not in by_param or len(sig) > len(by_param[psuffix]):
                    by_param[psuffix] = sig
            entries = list(by_param.items())
        else:
            for s in group:
                sig = s.signature or ""
                entries.append((_extract_overload_param_suffix(sig, name), sig))

        if len(entries) == 1:
            out[base_key] = entries[0][1]
            continue

        entries.sort(key=lambda item: (item[0], item[1]))
        for idx, (psuffix, sig) in enumerate(entries):
            if idx == 0:
                out[base_key] = sig
            else:
                disambig = f"{name}{psuffix}" if psuffix else f"{name}#{idx + 1}"
                cand_key = (kind, parent, disambig)
                n = 2
                while cand_key in out:
                    cand_key = (kind, parent, f"{disambig}#{n}")
                    n += 1
                out[cand_key] = sig
    return out


_PY_ENUM_BASE_NAMES = frozenset({"Enum", "IntEnum", "StrEnum", "Flag", "IntFlag", "ReprEnum"})
_PY_FIELD_BASE_NAMES = frozenset({"TypedDict", "NamedTuple"})
_PY_DATACLASS_DECO_RE = re.compile(r"@(?:[\w.]+\.)?dataclass\b")


def _clean_member_text(raw: str, ext: str) -> str:
    txt = raw or ""
    if "//" in txt or "/*" in txt or (ext == ".py" and "#" in txt):
        txt = blank_comments_outside_strings(txt, ext)
    return re.sub(r"\s+", " ", txt).strip()


def _parse_diff_root(content: str, lang: str) -> Any | None:
    try:
        return parse_sg_root(content, lang).root()
    except (RuntimeError, ValueError):
        return None


def _extract_structural_member_summaries(content: str, suffix: str) -> dict[tuple[str, str, str], str]:
    """Extract normalized public enum members and struct/dataclass/TypedDict/TS class fields for structural diffing (C17)."""
    summaries: dict[tuple[str, str, str], str] = {}
    if suffix in (".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte"):
        ts_lang = "tsx" if suffix in (".tsx", ".vue", ".svelte") else "typescript"
        blocks = _extract_sfc_script_blocks(content) if suffix in (".vue", ".svelte") else [(content, 0)]
        for blk, _ in blocks:
            root = _parse_diff_root(blk, ts_lang)
            if root is None:
                continue
            for edecl in root.find_all(kind="enum_declaration"):
                ename = _extract_sg_node_name(edecl, ts_lang)
                body = edecl.field("body") or next((c for c in edecl.children() if c.kind() == "enum_body"), None)
                if not ename or body is None:
                    continue
                members = [
                    cleaned
                    for ch in non_comment_named_children(body)
                    if ch.kind() in ("property_identifier", "enum_assignment", "string")
                    and (cleaned := _clean_member_text(ch.text(), ".ts").rstrip(",").strip())
                ]
                if members:
                    summaries[("enum", _ts_enclosing_namespace_name(edecl) or "", ename)] = "; ".join(members)
            for ck in ("class_declaration", "abstract_class_declaration"):
                for cdecl in root.find_all(kind=ck):
                    cname = _extract_sg_node_name(cdecl, ts_lang)
                    body = cdecl.field("body") or next((c for c in cdecl.children() if c.kind() == "class_body"), None)
                    if not cname or body is None:
                        continue
                    fields: list[str] = []
                    for ch in non_comment_named_children(body):
                        if ch.kind() != "public_field_definition" or any(
                            gc.kind() == "private_property_identifier"
                            or (gc.kind() == "accessibility_modifier" and gc.text().strip() in ("private", "protected"))
                            for gc in ch.children()
                        ):
                            continue
                        fname_n = ch.field("name") or next(
                            (
                                gc
                                for gc in ch.children()
                                if gc.kind() in ("property_identifier", "string", "number", "computed_property_name")
                            ),
                            None,
                        )
                        if fname_n is None or fname_n.text().strip().startswith(("_", "#")):
                            continue
                        val_n = ch.field("value")
                        raw_fld = (
                            ch.text()[: max(0, val_n.range().start.index - ch.range().start.index)]
                            .rstrip()
                            .rstrip("=")
                            .rstrip()
                            if val_n is not None
                            else ch.text().rstrip(";").strip()
                        )
                        if cleaned := _clean_member_text(raw_fld, ".ts").rstrip(";").strip():
                            fields.append(cleaned)
                    if fields:
                        summaries[("class", _ts_enclosing_namespace_name(cdecl) or "", cname)] = "; ".join(fields)
        return summaries

    if suffix == ".py":
        root = _parse_diff_root(content, "python")
        if root is None:
            return summaries
        for cls in root.find_all(kind="class_definition"):
            cur = cls.parent()
            nested = False
            while cur is not None:
                if cur.kind() in ("function_definition", "class_definition"):
                    nested = True
                    break
                cur = cur.parent()
            cname = _extract_sg_node_name(cls, "python") if not nested else None
            body = cls.field("body") if cname else None
            if not cname or body is None:
                continue
            supers = cls.field("superclasses") or next((c for c in cls.children() if c.kind() == "argument_list"), None)
            base_leaves = {
                btxt.rsplit(".", 1)[-1].strip()
                for b in (non_comment_named_children(supers) if supers is not None else ())
                if b.kind() != "keyword_argument" and (btxt := b.text().split("[", 1)[0].strip())
            }
            is_enum = bool(base_leaves & _PY_ENUM_BASE_NAMES)
            is_typed_fields = bool(base_leaves & _PY_FIELD_BASE_NAMES)
            parent_n = cls.parent()
            is_dataclass = bool(
                parent_n is not None
                and parent_n.kind() == "decorated_definition"
                and any(
                    ch.kind() == "decorator" and _PY_DATACLASS_DECO_RE.search(ch.text()) for ch in parent_n.children()
                )
            )
            if not (is_enum or is_typed_fields or is_dataclass):
                continue
            members: list[str] = []
            for stmt in non_comment_named_children(body):
                assign = (
                    next((c for c in stmt.children() if c.kind() == "assignment"), None)
                    if stmt.kind() == "expression_statement"
                    else None
                )
                left = assign.field("left") if assign is not None else None
                if (
                    assign is None
                    or left is None
                    or left.kind() != "identifier"
                    or not (lname := left.text().strip())
                    or lname.startswith("_")
                    or (not is_enum and assign.field("type") is None)
                ):
                    continue
                if cleaned := _clean_member_text(assign.text(), ".py"):
                    members.append(cleaned)
            if members:
                summaries[("class", "", cname)] = "; ".join(members)
        return summaries

    if suffix == ".rs":
        root = _parse_diff_root(content, "rust")
        if root is None:
            return summaries
        for item in root.find_all(kind="enum_item"):
            ename = _extract_sg_node_name(item, "rust")
            vlist = item.field("body") or next((c for c in item.children() if c.kind() == "enum_variant_list"), None)
            if not ename or vlist is None:
                continue
            variants = [
                cleaned
                for v in non_comment_named_children(vlist)
                if v.kind() == "enum_variant" and (cleaned := _clean_member_text(v.text(), ".rs").rstrip(",").strip())
            ]
            if variants:
                summaries[("enum", "", ename)] = "; ".join(variants)
        for item in root.find_all(kind="struct_item"):
            sname = _extract_sg_node_name(item, "rust")
            body = item.field("body") or next(
                (
                    c
                    for c in item.children()
                    if c.kind() in ("field_declaration_list", "ordered_field_declaration_list")
                ),
                None,
            )
            if not sname or body is None:
                continue
            fields: list[str] = []
            if body.kind() == "field_declaration_list":
                for fld in non_comment_named_children(body):
                    if fld.kind() != "field_declaration":
                        continue
                    vis = next((c for c in fld.children() if c.kind() == "visibility_modifier"), None)
                    if classify_rust_visibility(vis) in ("pub", "restricted") and (
                        cleaned := _clean_member_text(fld.text(), ".rs").rstrip(",").strip()
                    ):
                        fields.append(cleaned)
            else:
                cur_vis: str | None = None
                f_idx = 0
                for ch in body.children():
                    ck = ch.kind()
                    if ck == "visibility_modifier":
                        cur_vis = classify_rust_visibility(ch)
                    elif ck == ",":
                        cur_vis = None
                    elif ch.is_named() and "comment" not in ck and ck != "attribute_item":
                        if cur_vis in ("pub", "restricted") and (cleaned := _clean_member_text(ch.text(), ".rs")):
                            fields.append(f"{f_idx}: {cleaned}")
                        f_idx += 1
                        cur_vis = None
            if fields:
                summaries[("struct", "", sname)] = "; ".join(fields)
        return summaries

    if suffix == ".go":
        root = _parse_diff_root(content, "go")
        if root is None:
            return summaries
        for tspec in root.find_all(kind="type_spec"):
            tname, tnode = _extract_sg_node_name(tspec, "go"), tspec.field("type")
            flist = (
                next((c for c in tnode.children() if c.kind() == "field_declaration_list"), None)
                if tname and tnode is not None and tnode.kind() == "struct_type"
                else None
            )
            if not tname or flist is None:
                continue
            fields: list[str] = []
            for fld in non_comment_named_children(flist):
                if fld.kind() != "field_declaration":
                    continue
                fnames = [c.text().strip() for c in fld.children() if c.kind() == "field_identifier"]
                if fnames:
                    exported = [n for n in fnames if n and n[0].isupper()]
                    if exported:
                        tail = " ".join(
                            p
                            for part in (fld.field("type"), fld.field("tag"))
                            if part is not None and (p := _clean_member_text(part.text(), ".go"))
                        )
                        fields.extend(f"{n} {tail}".strip() for n in exported)
                else:
                    cleaned = _clean_member_text(fld.text(), ".go")
                    base_tok = cleaned.split("`", 1)[0].strip().lstrip("*").split("[", 1)[0].rsplit(".", 1)[-1].strip()
                    if base_tok and base_tok[0].isupper():
                        fields.append(cleaned)
            if fields:
                summaries[("struct", "", tname)] = "; ".join(fields)
        return summaries

    if suffix == ".java":
        root = _parse_diff_root(content, "java")
        if root is None:
            return summaries
        for edecl in root.find_all(kind="enum_declaration"):
            ename = _extract_sg_node_name(edecl, "java")
            ebody = edecl.field("body") or next((c for c in edecl.children() if c.kind() == "enum_body"), None)
            if not ename or ebody is None:
                continue
            consts: list[str] = []
            for ec in non_comment_named_children(ebody):
                if ec.kind() != "enum_constant":
                    continue
                cn = ec.field("name") or next((c for c in ec.children() if c.kind() == "identifier"), None)
                if cn is None:
                    continue
                args_n = ec.field("arguments") or next((c for c in ec.children() if c.kind() == "argument_list"), None)
                consts.append(
                    f"{cn.text().strip()}{_clean_member_text(args_n.text(), '.java')}"
                    if args_n is not None
                    else cn.text().strip()
                )
            if consts:
                summaries[("enum", "", ename)] = "; ".join(consts)
        return summaries

    if suffix in (".cs", ".csx"):
        root = _parse_diff_root(content, "csharp")
        if root is None:
            return summaries
        for edecl in root.find_all(kind="enum_declaration"):
            ename = _extract_sg_node_name(edecl, "csharp")
            ebody = edecl.field("body") or next(
                (c for c in edecl.children() if c.kind() == "enum_member_declaration_list"), None
            )
            if not ename or ebody is None:
                continue
            members = [
                cleaned
                for em in non_comment_named_children(ebody)
                if em.kind() == "enum_member_declaration"
                and (cleaned := _clean_member_text(em.text(), ".cs").rstrip(",").strip())
            ]
            if members:
                summaries[("enum", "", ename)] = "; ".join(members)
    return summaries


def public_symbol_map(
    content: str | None,
    file_path: Path | str,
    *,
    _symbols: list[CodeSymbol] | None = None,
) -> dict[tuple[str, str, str], str]:
    """Map ``(kind, parent_symbol, name) -> signature`` of the public symbols in one file version.

    ``None`` content (absent file) and files without AST support yield an empty map.
    """
    p = Path(file_path)
    suffix = p.suffix.lower()
    if content is None:
        return {}
    if suffix in STRUCTURAL_CONFIG_EXTS:
        syms = _symbols if _symbols is not None else extract_iac_config_symbols(p, content)
        return _build_overload_safe_symbol_map(syms)
    if suffix not in _AST_DIFF_EXTS:
        return {}
    syms = _symbols if _symbols is not None else get_ast_indexer().extract_symbols(p, content)
    out = _build_overload_safe_symbol_map(
        [s for s in syms if _is_public_symbol(s)],
        collapse_same_params=suffix in (".c", ".cpp", ".h", ".hpp"),
    )
    if any(k[0] in ("enum", "struct", "class") for k in out):
        for key, summary in _extract_structural_member_summaries(content, suffix).items():
            if key in out and summary:
                out[key] = f"{out[key]} {{ {summary} }}"
    return out


def boundary_symbol_map(
    content: str | None,
    file_path: Path | str,
    *,
    _symbols: list[CodeSymbol] | None = None,
) -> dict[tuple[str, str, str], str]:
    """Map ``(kind, parent_symbol, name) -> signature`` of package/contract boundary symbols in one file version (DLT-2026-081)."""
    p = Path(file_path)
    suffix = p.suffix.lower()
    if content is None:
        return {}
    if suffix in STRUCTURAL_CONFIG_EXTS:
        return public_symbol_map(content, p, _symbols=_symbols)
    if suffix not in _AST_DIFF_EXTS:
        return {}
    py_dunder_all: set[str] | None = None
    reexported: dict[tuple[str, str, str], str] = {}
    fname_lower = p.name.lower()
    if suffix == ".py" and (fname_lower == "__init__.py" or "__all__" in content):
        try:
            py_root = parse_sg_root(content, "python").root()
            py_dunder_all = _extract_python_dunder_all_from_source(content, py_root=py_root)
            if fname_lower == "__init__.py":
                py_wrap_kinds = frozenset(
                    {
                        "try_statement",
                        "except_clause",
                        "else_clause",
                        "finally_clause",
                        "if_statement",
                        "elif_clause",
                        "block",
                    }
                )

                def _walk_py_init_exports(parent_n: Any) -> None:
                    for stmt in parent_n.children():
                        sk = stmt.kind()
                        if sk in py_wrap_kinds:
                            _walk_py_init_exports(stmt)
                            continue
                        if sk == "import_from_statement":
                            past_import_kw = False
                            mod_node = stmt.field("module_name")
                            mod_txt = re.sub(r"\s+", "", mod_node.text()) if mod_node is not None else ""
                            for ch in stmt.children():
                                if ch.kind() == "import":
                                    past_import_kw = True
                                elif (
                                    not past_import_kw
                                    and not mod_txt
                                    and ch.kind() in ("relative_import", "dotted_name")
                                ):
                                    mod_txt = re.sub(r"\s+", "", ch.text())
                                elif past_import_kw:
                                    if ch.kind() == "wildcard_import" and py_dunder_all is None:
                                        w_key = f"*:{mod_txt}" if mod_txt else "*"
                                        reexported[("export", "", w_key)] = f"reexport * from {mod_txt}"
                                        continue
                                    bound_name = ""
                                    if ch.kind() == "dotted_name":
                                        bound_name = ch.text().strip()
                                    elif ch.kind() == "aliased_import":
                                        alias_node = ch.field("alias") or ch.field("name")
                                        if alias_node is not None:
                                            bound_name = alias_node.text().strip()
                                    if (
                                        bound_name
                                        and bound_name != "*"
                                        and (
                                            not bound_name.startswith("_")
                                            or (py_dunder_all is not None and bound_name in py_dunder_all)
                                        )
                                        and (py_dunder_all is None or bound_name in py_dunder_all)
                                    ):
                                        reexported[("export", "", bound_name)] = f"reexport {bound_name}"
                        elif sk == "import_statement":
                            for ch in stmt.children():
                                bound_name = ""
                                if ch.kind() == "aliased_import":
                                    alias_node = ch.field("alias") or ch.field("name")
                                    if alias_node is not None:
                                        bound_name = alias_node.text().strip()
                                elif ch.kind() == "dotted_name" and py_dunder_all is not None:
                                    bound_name = ch.text().strip().split(".", 1)[0]
                                if (
                                    bound_name
                                    and (
                                        not bound_name.startswith("_")
                                        or (py_dunder_all is not None and bound_name in py_dunder_all)
                                    )
                                    and (py_dunder_all is None or bound_name in py_dunder_all)
                                ):
                                    reexported[("export", "", bound_name)] = f"reexport {bound_name}"

                _walk_py_init_exports(py_root)
        except (RuntimeError, ValueError):
            py_dunder_all = None
    elif suffix in (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"):
        ts_lang = (
            "tsx"
            if suffix in (".tsx", ".jsx")
            else ("typescript" if suffix in (".ts", ".mts", ".cts") else "javascript")
        )
        ts_root = None
        if "export" in content:
            try:
                ts_root = parse_sg_root(content, ts_lang).root()
            except (RuntimeError, ValueError):
                ts_root = None
        for name in _extract_ts_exported_names(content, ts_root=ts_root, lang=ts_lang, include_local_names=False):
            if not name.startswith("_"):
                reexported[("export", "", name)] = f"reexport {name}"
        if ts_root is not None:
            for exp in ts_root.find_all(kind="export_statement"):
                exp_children = list(exp.children())
                if any(c.kind() == "*" for c in exp_children) and not any(
                    c.kind() == "namespace_export" for c in exp_children
                ):
                    src_node = exp.field("source") or next((c for c in exp_children if c.kind() == "string"), None)
                    src_raw = src_node.text().strip() if src_node is not None else ""
                    if len(src_raw) >= 2 and src_raw[0] == src_raw[-1] and src_raw[0] in ('"', "'"):
                        src_raw = src_raw[1:-1].strip()
                    w_key = f"*:{src_raw}" if src_raw else "*"
                    reexported[("export", "", w_key)] = f"reexport * from {src_raw}"
    elif fname_lower in ("mod.rs", "lib.rs"):
        try:
            rs_root = parse_sg_root(content, "rust").root()
            for udecl in rs_root.find_all(kind="use_declaration"):
                if _is_rust_test_or_private_mod_item(udecl):
                    continue
                if not any(
                    ch.kind() == "visibility_modifier" and _is_rust_plain_pub_visibility_node(ch)
                    for ch in udecl.children()
                ):
                    continue
                anc_mod = udecl.parent()
                in_restricted_mod = False
                while anc_mod is not None:
                    if anc_mod.kind() == "mod_item" and not any(
                        ch.kind() == "visibility_modifier" and _is_rust_plain_pub_visibility_node(ch)
                        for ch in anc_mod.children()
                    ):
                        in_restricted_mod = True
                        break
                    anc_mod = anc_mod.parent()
                if in_restricted_mod:
                    continue
                arg = udecl.field("argument")
                if arg is None:
                    continue
                if arg.kind() == "identifier":
                    rname = arg.text().strip()
                    if rname and rname != "self":
                        reexported[("export", "", rname)] = f"pub use {rname}"
                elif arg.kind() == "use_wildcard":
                    wtxt = re.sub(r"\s+", "", arg.text())
                    if wtxt:
                        reexported[("export", "", wtxt)] = f"pub use {wtxt}"
                elif arg.kind() == "scoped_identifier":
                    name_node = arg.field("name")
                    if name_node is not None:
                        rname = name_node.text().strip()
                        if rname and rname != "*":
                            reexported[("export", "", rname)] = f"pub use {rname}"
                elif arg.kind() == "use_as_clause":
                    alias_node = arg.field("alias")
                    if alias_node is not None:
                        rname = alias_node.text().strip()
                        if rname and rname != "_":
                            reexported[("export", "", rname)] = f"pub use {rname}"
                else:
                    for ul in arg.find_all(kind="use_list"):
                        ul_parent = ul.parent()
                        ul_path_node = ul_parent.field("path") if ul_parent is not None else None
                        ul_self_name = (
                            ul_path_node.text().strip().rsplit("::", 1)[-1]
                            if ul_path_node is not None and ul_path_node.text().strip()
                            else ""
                        )
                        ul_prefix_parts: list[str] = []
                        cur_anc = ul.parent()
                        while cur_anc is not None and cur_anc.kind() != "use_declaration":
                            if cur_anc.kind() == "scoped_use_list":
                                p_node = cur_anc.field("path")
                                if p_node is not None:
                                    p_txt = re.sub(r"\s+", "", p_node.text())
                                    if p_txt:
                                        ul_prefix_parts.append(p_txt)
                            cur_anc = cur_anc.parent()
                        ul_prefix_parts.reverse()
                        for item in ul.children():
                            if item.kind() == "self" or (item.kind() == "identifier" and item.text().strip() == "self"):
                                if ul_self_name and ul_self_name not in ("self", "super", "crate"):
                                    reexported[("export", "", ul_self_name)] = f"pub use {ul_self_name}"
                            elif item.kind() == "identifier":
                                rname = item.text().strip()
                                if rname:
                                    reexported[("export", "", rname)] = f"pub use {rname}"
                            elif item.kind() == "use_as_clause":
                                alias_node = item.field("alias")
                                if alias_node is not None:
                                    rname = alias_node.text().strip()
                                    if rname and rname != "_":
                                        reexported[("export", "", rname)] = f"pub use {rname}"
                            elif item.kind() == "scoped_identifier":
                                name_node = item.field("name")
                                if name_node is not None:
                                    rname = name_node.text().strip()
                                    if rname and rname != "self":
                                        reexported[("export", "", rname)] = f"pub use {rname}"
                            elif item.kind() == "use_wildcard":
                                wtxt = re.sub(r"\s+", "", item.text())
                                if wtxt:
                                    full_wtxt = "::".join([*ul_prefix_parts, wtxt]) if ul_prefix_parts else wtxt
                                    reexported[("export", "", full_wtxt)] = f"pub use {full_wtxt}"
            for mdecl in rs_root.find_all(kind="mod_item"):
                if mdecl.field("body") is not None or _is_rust_test_or_private_mod_item(mdecl):
                    continue
                if not any(
                    ch.kind() == "visibility_modifier" and _is_rust_plain_pub_visibility_node(ch)
                    for ch in mdecl.children()
                ):
                    continue
                anc_m = mdecl.parent()
                restricted_m = False
                while anc_m is not None:
                    if anc_m.kind() == "mod_item" and not any(
                        ch.kind() == "visibility_modifier" and _is_rust_plain_pub_visibility_node(ch)
                        for ch in anc_m.children()
                    ):
                        restricted_m = True
                        break
                    anc_m = anc_m.parent()
                if restricted_m:
                    continue
                m_name_node = mdecl.field("name")
                if m_name_node is not None:
                    mname = m_name_node.text().strip()
                    if mname:
                        reexported[("export", "", mname)] = f"pub mod {mname}"
        except (RuntimeError, ValueError):
            pass

    syms = _symbols if _symbols is not None else get_ast_indexer().extract_symbols(p, content)
    out = _build_overload_safe_symbol_map(
        [s for s in syms if _is_boundary_export_symbol(s, py_dunder_all=py_dunder_all)],
        collapse_same_params=suffix in (".c", ".cpp", ".h", ".hpp"),
    )
    for k, v in reexported.items():
        if not any(existing_k[1] == "" and existing_k[2].split("(", 1)[0] == k[2] for existing_k in out):
            out[k] = v
    return out


_CLI_HELP_KWARGS = frozenset({"help", "rich_help_panel", "short_help", "epilog"})
_CLI_HELP_KWARG_RE = re.compile(r"\b(?:help|rich_help_panel|short_help|epilog)\s*=")
_CLI_DESCRIPTOR_CALLEES = frozenset({"Option", "Argument", "option", "argument", "command", "callback", "group"})


def _split_py_decorator_lines(dec_prefix: str) -> list[str]:
    """Split flattened single-line Python ``@decorator(...)`` prefixes into individual decorator lines."""
    lines: list[str] = []
    start = 0
    depth = 0
    in_q: str | None = None
    esc = False
    idx = 0
    n = len(dec_prefix)
    while idx < n:
        ch = dec_prefix[idx]
        if in_q is not None:
            if esc:
                esc = False
                idx += 1
                continue
            if ch == "\\":
                esc = True
                idx += 1
                continue
            if dec_prefix.startswith(in_q, idx):
                idx += len(in_q)
                in_q = None
                continue
            idx += 1
            continue
        if dec_prefix.startswith(('"""', "'''"), idx):
            in_q = dec_prefix[idx : idx + 3]
            idx += 3
            continue
        if ch in ("'", '"'):
            in_q = ch
            idx += 1
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "@" and depth == 0 and idx > start:
            chunk = dec_prefix[start:idx].strip()
            if chunk:
                lines.append(chunk)
            start = idx
        idx += 1
    tail = dec_prefix[start:].strip()
    if tail:
        lines.append(tail)
    return lines


def _normalize_signature_for_diff(sig: str) -> str:
    """Strip prose-only CLI help keyword strings inside Typer/Click descriptors before structural signature diffing."""
    cleaned = (sig or "").strip()
    if not cleaned:
        return cleaned
    body_raw = _strip_leading_decorators_from_signature(cleaned)
    body_sig = body_raw.strip()
    if not body_sig.startswith(("def ", "async def ")):
        return cleaned
    dec_prefix = cleaned[: len(cleaned) - len(body_raw)].strip()
    dec_lines = _split_py_decorator_lines(dec_prefix) if dec_prefix else []
    header = body_sig[:-1].rstrip() if body_sig.endswith(":") else body_sig
    stub_src = "\n".join([*dec_lines, f"{header}:", "    pass"])
    try:
        tree = ast.parse(stub_src)
    except SyntaxError:
        return cleaned
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        callee = (
            node.func.id
            if isinstance(node.func, ast.Name)
            else (node.func.attr if isinstance(node.func, ast.Attribute) else "")
        )
        if callee not in _CLI_DESCRIPTOR_CALLEES:
            continue
        node.keywords = [
            kw
            for kw in node.keywords
            if not (
                kw.arg in _CLI_HELP_KWARGS and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str)
            )
        ]
    return ast.unparse(tree)


_PHP_DEFINE_NAMED_CONST_RE = re.compile(r"\bconstant_name\s*:\s*('(?:\\.|[^'])*'|\"(?:\\.|[^\"])*\")")


def _normalize_constant_signature_for_diff(sig: str) -> str:
    """Strip initializer RHS values from constant declarations so value tweaks remain body-only while type/modifier edits remain structural."""
    cleaned = re.sub(r"\s+", " ", (sig or "").strip())
    if not cleaned:
        return cleaned
    is_php_define = bool(re.match(r"^\\?define\s*\(", cleaned, re.IGNORECASE))
    depth = 0
    angle_depth = 0
    in_q: str | None = None
    esc = False
    n = len(cleaned)
    i = 0
    first_comma_sig: str | None = None
    while i < n:
        ch = cleaned[i]
        if in_q is not None:
            if esc:
                esc = False
            elif ch == "\\" and in_q != "`":
                esc = True
            elif ch == in_q:
                in_q = None
            i += 1
            continue
        if ch == "/" and i + 1 < n and cleaned[i + 1] == "*":
            end_cmt = cleaned.find("*/", i + 2)
            i = (end_cmt + 2) if end_cmt != -1 else n
            continue
        if is_php_define and depth == 1 and cleaned.startswith("constant_name", i):
            m_named = _PHP_DEFINE_NAMED_CONST_RE.match(cleaned, i)
            if m_named and (i == 0 or not (cleaned[i - 1].isalnum() or cleaned[i - 1] == "_")):
                return f"define({m_named.group(1)})"
        if ch in ("'", '"', "`"):
            if ch == "'" and _RUST_LIFETIME_AT_START_RE.match(cleaned[i:]):
                i += 1
                continue
            in_q = ch
            i += 1
            continue
        if ch in "([{":
            depth += 1
            i += 1
            continue
        if ch in ")]}":
            depth = max(0, depth - 1)
            i += 1
            continue
        if ch == "<" and depth == 0:
            next_ch = cleaned[i + 1] if i + 1 < n else ""
            if next_ch not in ("=", "<", " "):
                angle_depth += 1
            i += 1
            continue
        if ch == ">" and depth == 0 and angle_depth > 0:
            prev_ch = cleaned[i - 1] if i > 0 else ""
            if prev_ch not in ("-", "="):
                angle_depth -= 1
            i += 1
            continue
        if is_php_define and depth == 1 and ch == "," and first_comma_sig is None:
            first_comma_sig = cleaned[:i].strip() + ")"
        if depth == 0 and angle_depth == 0 and ch == "=":
            prev_ch = cleaned[i - 1] if i > 0 else ""
            next_ch = cleaned[i + 1] if i + 1 < n else ""
            if prev_ch not in ("=", "!", "<", ">") and next_ch not in ("=", ">"):
                return cleaned[:i].strip()
        i += 1
    return first_comma_sig if first_comma_sig is not None else cleaned


def _signature_changed(old_sig: str, new_sig: str, *, kind: str = "") -> bool:
    """Return True when two signatures differ structurally after normalizing prose-only CLI help kwargs and constant values."""
    if old_sig == new_sig:
        return False
    if kind in ("constant", "variable"):
        return _normalize_constant_signature_for_diff(old_sig) != _normalize_constant_signature_for_diff(new_sig)
    if not (_CLI_HELP_KWARG_RE.search(old_sig) or _CLI_HELP_KWARG_RE.search(new_sig)):
        return True
    return _normalize_signature_for_diff(old_sig) != _normalize_signature_for_diff(new_sig)


def _split_overload_base_name(raw_name: str, known_bases: set[str]) -> str:
    """Recover the base symbol name from a possibly parameter-disambiguated overload key."""
    for base in sorted(known_bases, key=len, reverse=True):
        if raw_name == base:
            return base
        if raw_name.startswith(base) and len(raw_name) > len(base) and raw_name[len(base)] in ("(", "<", "#"):
            return base
    return re.split(r"[<(#]", raw_name, maxsplit=1)[0] or raw_name


def _canonicalize_overload_maps_for_diff(
    old_map: dict[tuple[str, str, str], str],
    new_map: dict[tuple[str, str, str], str],
) -> tuple[dict[tuple[str, str, str], str], dict[tuple[str, str, str], str]]:
    """Canonicalize overloaded symbol families by parameter suffix on both sides before diffing.

    Prevents key-shift false changes/additions when an added or removed overload sorts first, or when a
    symbol transitions between single-signature and overloaded forms.
    """
    known_bases_by_scope: dict[tuple[str, str], set[str]] = {}
    for sym_map in (old_map, new_map):
        by_scope: dict[tuple[str, str], list[str]] = {}
        for kind, parent, raw_name in sym_map:
            if kind in ("http_endpoint", "http_request") or kind in IAC_CONFIG_SYMBOL_KINDS:
                continue
            by_scope.setdefault((kind, parent), []).append(raw_name)
            if "(" not in raw_name and "<" not in raw_name and "#" not in raw_name:
                known_bases_by_scope.setdefault((kind, parent), set()).add(raw_name)
        for scope, names in by_scope.items():
            if len(names) < 2:
                continue
            for n in names:
                if any(
                    other != n and other.startswith(n) and len(other) > len(n) and other[len(n)] in ("(", "<", "#")
                    for other in names
                ):
                    known_bases_by_scope.setdefault(scope, set()).add(n)

    old_groups: dict[tuple[str, str, str], list[tuple[tuple[str, str, str], str]]] = {}
    new_groups: dict[tuple[str, str, str], list[tuple[tuple[str, str, str], str]]] = {}
    for side_map, groups in ((old_map, old_groups), (new_map, new_groups)):
        for key, sig in side_map.items():
            kind, parent, raw_name = key
            if kind in ("http_endpoint", "http_request"):
                groups[key] = [(key, sig)]
                continue
            if kind in IAC_CONFIG_SYMBOL_KINDS:
                base = re.sub(r"#\d+$", "", raw_name) or raw_name
                groups.setdefault((kind, parent, base), []).append((key, sig))
                continue
            base = _split_overload_base_name(raw_name, known_bases_by_scope.get((kind, parent), set()))
            groups.setdefault((kind, parent, base), []).append((key, sig))

    old_out: dict[tuple[str, str, str], str] = {}
    new_out: dict[tuple[str, str, str], str] = {}
    for fam_key in set(old_groups) | set(new_groups):
        o_items = old_groups.get(fam_key, [])
        n_items = new_groups.get(fam_key, [])
        kind, parent, base = fam_key
        if kind in IAC_CONFIG_SYMBOL_KINDS:
            if len(o_items) <= 1 and len(n_items) <= 1:
                for _, sig in o_items:
                    old_out[(kind, parent, base)] = sig
                for _, sig in n_items:
                    new_out[(kind, parent, base)] = sig
                continue
            o_rem = sorted(sig for _, sig in o_items)
            n_rem = sorted(sig for _, sig in n_items)
            matched_sigs: list[str] = []
            n_unmatched: list[str] = []
            o_counts: dict[str, int] = {}
            for s in o_rem:
                o_counts[s] = o_counts.get(s, 0) + 1
            for s in n_rem:
                if o_counts.get(s, 0) > 0:
                    matched_sigs.append(s)
                    o_counts[s] -= 1
                else:
                    n_unmatched.append(s)
            o_unmatched: list[str] = []
            for s, cnt in sorted(o_counts.items()):
                o_unmatched.extend([s] * cnt)
            slot = 1
            for s in matched_sigs:
                k_slot = (kind, parent, base if slot == 1 else f"{base}#{slot}")
                old_out[k_slot] = s
                new_out[k_slot] = s
                slot += 1
            for idx_u in range(max(len(o_unmatched), len(n_unmatched))):
                k_slot = (kind, parent, base if slot == 1 else f"{base}#{slot}")
                if idx_u < len(o_unmatched):
                    old_out[k_slot] = o_unmatched[idx_u]
                if idx_u < len(n_unmatched):
                    new_out[k_slot] = n_unmatched[idx_u]
                slot += 1
            continue
        if len(o_items) <= 1 and len(n_items) <= 1:
            for k, sig in o_items:
                old_out[k] = sig
            for k, sig in n_items:
                new_out[k] = sig
            continue
        for side_items, target_out in ((o_items, old_out), (n_items, new_out)):
            if not side_items:
                continue
            scored = [(_extract_overload_param_suffix(sig, base), sig, orig_k) for orig_k, sig in side_items]
            if all(not ps for ps, _, _ in scored):
                for _, sig, orig_k in scored:
                    target_out[orig_k] = sig
                continue
            scored.sort(key=lambda item: (item[0], item[1]))
            for psuffix, sig, _orig_k in scored:
                disambig = f"{base}{psuffix}" if psuffix else base
                cand_key = (kind, parent, disambig)
                n = 2
                while cand_key in target_out:
                    cand_key = (kind, parent, f"{disambig}#{n}")
                    n += 1
                target_out[cand_key] = sig
    return old_out, new_out


def diff_symbol_maps(
    old_map: dict[tuple[str, str, str], str],
    new_map: dict[tuple[str, str, str], str],
    *,
    old_boundary_map: dict[tuple[str, str, str], str] | None = None,
    new_boundary_map: dict[tuple[str, str, str], str] | None = None,
) -> PublicSymbolDiff:
    """Diff two ``public_symbol_map()`` results, optionally tracking boundary-only symbol additions and removals."""
    old_canon, new_canon = _canonicalize_overload_maps_for_diff(old_map, new_map)
    added = sorted(set(new_canon) - set(old_canon))
    removed = sorted(set(old_canon) - set(new_canon))
    if old_boundary_map is not None and new_boundary_map is not None:
        old_b_canon, new_b_canon = _canonicalize_overload_maps_for_diff(old_boundary_map, new_boundary_map)
        boundary_added = sorted(set(new_b_canon) - set(old_b_canon))
        boundary_removed = sorted(set(old_b_canon) - set(new_b_canon))
    else:
        boundary_added = list(added)
        boundary_removed = list(removed)
    return PublicSymbolDiff(
        added=added,
        removed=removed,
        changed=sorted(
            k for k in set(old_canon) & set(new_canon) if _signature_changed(old_canon[k], new_canon[k], kind=k[0])
        ),
        boundary_added=boundary_added,
        boundary_removed=boundary_removed,
    )


def diff_public_symbols(
    old_content: str | None,
    new_content: str | None,
    file_path: Path | str,
) -> PublicSymbolDiff:
    """Compute added / removed / signature-changed public symbols between two file versions.

    ``None`` content is treated as an empty file (so every public symbol of an added file is ``added``).
    Files without AST or structural-config support yield an empty diff.
    """
    p = Path(file_path)
    suffix = p.suffix.lower()
    if suffix in STRUCTURAL_CONFIG_EXTS:
        old_syms = extract_iac_config_symbols(p, old_content) if old_content is not None else []
        new_syms = extract_iac_config_symbols(p, new_content) if new_content is not None else []
        old_map = public_symbol_map(old_content, p, _symbols=old_syms)
        new_map = public_symbol_map(new_content, p, _symbols=new_syms)
        return diff_symbol_maps(old_map, new_map, old_boundary_map=old_map, new_boundary_map=new_map)
    if suffix not in _AST_DIFF_EXTS:
        return PublicSymbolDiff()
    indexer = get_ast_indexer()
    old_syms = indexer.extract_symbols(p, old_content) if old_content is not None else []
    new_syms = indexer.extract_symbols(p, new_content) if new_content is not None else []
    return diff_symbol_maps(
        public_symbol_map(old_content, p, _symbols=old_syms),
        public_symbol_map(new_content, p, _symbols=new_syms),
        old_boundary_map=boundary_symbol_map(old_content, p, _symbols=old_syms),
        new_boundary_map=boundary_symbol_map(new_content, p, _symbols=new_syms),
    )


def has_structural_changes(
    old_content: str | None,
    new_content: str | None,
    file_path: Path | str,
) -> tuple[bool, list[str]]:
    """Determine if a file change alters public structural symbols (DLT-2026-028, DLT-2026-242).

    Returns (is_structural, reasons).
    - File additions and deletions are always structural.
    - For source code files (.py, .ts, .tsx, .js, .jsx, .go, .rs, .java, ...):
      compares public classes, functions, and methods and their signatures.
      Body-only edits inside existing functions or private _helpers return (False, []).
    - For structural IaC/YAML files (.tf, .tofu, .hcl, .yaml, .yml):
      compares HCL block/policy addresses and YAML keys/child-key-sets/K8s resources.
    - For non-AST schema/config files (e.g., .json, .toml): any content change is structural.
    """
    p = Path(file_path)
    if old_content is None:
        return True, [f"added file '{p}'"]
    if new_content is None:
        return True, [f"deleted file '{p}'"]
    if old_content == new_content:
        return False, []

    suffix = p.suffix.lower()
    if suffix not in _AST_DIFF_EXTS and suffix not in STRUCTURAL_CONFIG_EXTS:
        return True, [f"modified '{p.name}'"]

    reasons = diff_public_symbols(old_content, new_content, p).reasons()
    return bool(reasons), reasons


# ---------------------------------------------------------------------------
# Design-structural change classification (DLT-2026-030)
# ---------------------------------------------------------------------------

STYLE_EXTS = {".css", ".scss", ".sass", ".less"}
UI_COMPONENT_EXTS = {".tsx", ".jsx", ".vue", ".svelte", ".ts", ".js", ".html"}
DESIGN_EXTS = STYLE_EXTS | UI_COMPONENT_EXTS

_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_AT_TOKEN_BLOCK_RE = re.compile(r"@(theme|keyframes|font-face)\b([^{]*)\{", re.IGNORECASE)
_ROUTE_RE = re.compile(r"""\bpath\s*[:=]\s*\{?\s*["'`]([^"'`]+)["'`]""")
_SVELTE_PROP_RE = re.compile(r"\bexport\s+let\s+([A-Za-z_$][\w$]*)")
_VUE_PROPS_START_RE = re.compile(r"\bdefineProps\b")


def _strip_css_and_preproc_comments(content: str, *, allow_line_comments: bool = True) -> str:
    """Strip /* ... */ and (in SCSS/Less/Sass) // ... comments outside quoted strings and url(...) expressions."""
    out: list[str] = []
    i = 0
    n = len(content)
    in_q: str | None = None
    while i < n:
        ch = content[i]
        if in_q is not None:
            if ch == "\\" and i + 1 < n:
                out.append(content[i : i + 2])
                i += 2
                continue
            out.append(ch)
            if ch == in_q:
                in_q = None
            i += 1
            continue
        if ch in ('"', "'"):
            in_q = ch
            out.append(ch)
            i += 1
            continue
        if (
            ch in ("u", "U")
            and content[i : i + 4].lower() == "url("
            and (i == 0 or not (content[i - 1].isalnum() or content[i - 1] in ("_", "-")))
        ):
            out.append(content[i : i + 4])
            i += 4
            url_q: str | None = None
            saw_unquoted_url = False
            while i < n:
                uch = content[i]
                if url_q is not None:
                    if uch == "\\" and i + 1 < n:
                        out.append(content[i : i + 2])
                        i += 2
                        continue
                    out.append(uch)
                    if uch == url_q:
                        url_q = None
                    i += 1
                    continue
                if uch == "\\" and i + 1 < n:
                    saw_unquoted_url = True
                    out.append(content[i : i + 2])
                    i += 2
                    continue
                if not saw_unquoted_url and uch == "/" and i + 1 < n and content[i + 1] == "*":
                    end_c = content.find("*/", i + 2)
                    i = (end_c + 2) if end_c != -1 else n
                    out.append(" ")
                    continue
                if uch in ('"', "'"):
                    url_q = uch
                    out.append(uch)
                    i += 1
                    continue
                if not uch.isspace() and uch != ")":
                    saw_unquoted_url = True
                out.append(uch)
                i += 1
                if uch == ")":
                    break
            continue
        if ch == "/" and i + 1 < n:
            if content[i + 1] == "*":
                end_c = content.find("*/", i + 2)
                i = (end_c + 2) if end_c != -1 else n
                out.append(" ")
                continue
            if allow_line_comments and content[i + 1] == "/":
                end_nl = content.find("\n", i + 2)
                if end_nl == -1:
                    break
                out.append("\n")
                i = end_nl + 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_html_and_script_comments(content: str, suffix: str) -> str:
    """Strip HTML comments and JS/TS comments outside string literals for UI contract extraction."""
    from eidos.core.index.ast.preprocess import blank_comments_outside_strings

    if suffix == ".html":
        return re.sub(r"<!--.*?-->", " ", content, flags=re.DOTALL)
    if suffix in (".vue", ".svelte"):
        no_html_cmt = re.sub(r"<!--.*?-->", " ", content, flags=re.DOTALL)
        return blank_comments_outside_strings(no_html_cmt, ".tsx")
    return blank_comments_outside_strings(content, suffix)


def _extract_vue_define_props(content: str) -> list[tuple[str, str]]:
    """Extract (type_arg, runtime_arg) pairs from Vue 3 defineProps<...>(...) calls with balanced delimiters."""
    results: list[tuple[str, str]] = []
    n = len(content)
    for m in _VUE_PROPS_START_RE.finditer(content):
        i = m.end()
        while i < n and content[i].isspace():
            i += 1
        type_arg = ""
        if i < n and content[i] == "<":
            depth = 0
            start = i + 1
            in_q: str | None = None
            esc = False
            while i < n:
                ch = content[i]
                if esc:
                    esc = False
                elif in_q is not None:
                    if ch == "\\":
                        esc = True
                    elif ch == in_q:
                        in_q = None
                elif ch == "/" and i + 1 < n and content[i + 1] == "*":
                    end_c = content.find("*/", i + 2)
                    i = (end_c + 2) if end_c != -1 else n
                    continue
                elif ch == "/" and i + 1 < n and content[i + 1] == "/":
                    end_nl = content.find("\n", i + 2)
                    i = (end_nl + 1) if end_nl != -1 else n
                    continue
                elif ch in ("'", '"', "`"):
                    in_q = ch
                elif ch == "<":
                    depth += 1
                elif ch == ">" and (i == 0 or content[i - 1] != "="):
                    depth -= 1
                    if depth == 0:
                        type_arg = content[start:i]
                        i += 1
                        break
                i += 1
            while i < n and content[i].isspace():
                i += 1
        if i < n and content[i] == "(":
            depth = 0
            start = i + 1
            in_q = None
            esc = False
            while i < n:
                ch = content[i]
                if esc:
                    esc = False
                elif in_q is not None:
                    if ch == "\\":
                        esc = True
                    elif ch == in_q:
                        in_q = None
                elif ch == "/" and i + 1 < n and content[i + 1] == "*":
                    end_c = content.find("*/", i + 2)
                    i = (end_c + 2) if end_c != -1 else n
                    continue
                elif ch == "/" and i + 1 < n and content[i + 1] == "/":
                    end_nl = content.find("\n", i + 2)
                    i = (end_nl + 1) if end_nl != -1 else n
                    continue
                elif ch in ("'", '"', "`"):
                    in_q = ch
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        results.append((type_arg, content[start:i]))
                        break
                i += 1
    return results


def _balanced_block(content: str, open_idx: int) -> str:
    """Return the text of a brace-balanced block starting at content[open_idx] == '{', ignoring quoted braces."""
    depth = 0
    in_q: str | None = None
    i = open_idx
    n = len(content)
    while i < n:
        ch = content[i]
        if in_q is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_q:
                in_q = None
        elif ch in ('"', "'"):
            in_q = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return content[open_idx : i + 1]
        i += 1
    return content[open_idx:]


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


_CSS_CUSTOM_PROP_DECL_RE = re.compile(r"(--[A-Za-z0-9_-]+)\s*:")
_PREPROC_VAR_DECL_RE = re.compile(r"^[ \t]*([$@][A-Za-z0-9_-]+)\s*:", re.MULTILINE)


def _scan_style_value(
    clean: str,
    start: int,
    *,
    stop_on_newline: bool = False,
    require_semicolon: bool = False,
) -> tuple[str, int] | None:
    """Scan a CSS/preprocessor declaration value respecting quotes, parentheses, and #{...}/@{...} interpolations."""
    n = len(clean)
    i = start
    in_q: str | None = None
    paren_depth = 0
    interp_depth = 0
    while i < n:
        ch = clean[i]
        if in_q is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_q:
                in_q = None
            i += 1
            continue
        if ch in ('"', "'"):
            in_q = ch
            i += 1
            continue
        if ch in ("#", "@") and i + 1 < n and clean[i + 1] == "{":
            interp_depth += 1
            i += 2
            continue
        if ch == "}" and interp_depth > 0:
            interp_depth -= 1
            i += 1
            continue
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            if paren_depth > 0:
                paren_depth -= 1
            i += 1
            continue
        if paren_depth == 0 and interp_depth == 0:
            if ch == ";":
                return clean[start:i], i + 1
            if ch in ("{", "}"):
                return None if require_semicolon else (clean[start:i], i)
            if stop_on_newline and ch in ("\r", "\n"):
                return clean[start:i], i
        i += 1
    if require_semicolon:
        return None
    return clean[start:n], n


def _extract_css_custom_props(clean: str, *, indented_sass: bool = False) -> list[tuple[str, str]]:
    """Extract ``(--prop, value)`` declarations outside quoted strings and parentheses."""
    out: list[tuple[str, str]] = []
    n = len(clean)
    i = 0
    in_q: str | None = None
    paren_depth = 0
    while i < n:
        ch = clean[i]
        if in_q is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_q:
                in_q = None
            i += 1
            continue
        if ch in ('"', "'"):
            in_q = ch
            i += 1
            continue
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            if paren_depth > 0:
                paren_depth -= 1
            i += 1
            continue
        if paren_depth == 0 and ch == "-" and i + 1 < n and clean[i + 1] == "-":
            m = _CSS_CUSTOM_PROP_DECL_RE.match(clean, i)
            if m is not None and (i == 0 or not (clean[i - 1].isalnum() or clean[i - 1] in ("_", "-"))):
                scanned = _scan_style_value(clean, m.end(), stop_on_newline=indented_sass)
                if scanned is not None:
                    val, next_i = scanned
                    norm_val = _normalize_ws(val)
                    if norm_val:
                        out.append((m.group(1), norm_val))
                    i = next_i
                    continue
        i += 1
    return out


def _extract_preproc_vars(clean: str, *, indented_sass: bool = False) -> list[tuple[str, str]]:
    """Extract ``($var/@var, value)`` declarations supporting indented ``.sass`` and data-URI semicolons."""
    out: list[tuple[str, str]] = []
    for m in _PREPROC_VAR_DECL_RE.finditer(clean):
        scanned = _scan_style_value(
            clean,
            m.end(),
            stop_on_newline=indented_sass,
            require_semicolon=not indented_sass,
        )
        if scanned is None:
            continue
        val, _ = scanned
        norm_val = _normalize_ws(val)
        if norm_val:
            out.append((m.group(1), norm_val))
    return out


def _extract_style_tokens(content: str, *, suffix: str = "") -> set[str]:
    """Extract design-token declarations from a stylesheet (custom props, preprocessor vars, @theme/@keyframes/@font-face)."""
    clean = _strip_css_and_preproc_comments(content, allow_line_comments=(suffix != ".css"))
    indented_sass = suffix == ".sass"
    tokens: set[str] = set()
    for name, value in _extract_css_custom_props(clean, indented_sass=indented_sass):
        tokens.add(f"prop:{name}={value}")
    for name, value in _extract_preproc_vars(clean, indented_sass=indented_sass):
        tokens.add(f"var:{name}={value}")
    for m in _AT_TOKEN_BLOCK_RE.finditer(clean):
        brace_idx = clean.find("{", m.end() - 1)
        block = _balanced_block(clean, brace_idx)
        tokens.add(f"at:{m.group(1).lower()}:{_normalize_ws(m.group(2))}:{_normalize_ws(block)}")
    return tokens


def _extract_ui_contract(content: str, suffix: str) -> dict[str, set[str]]:
    """Extract the public UI contract surface: exported names, *Props shapes, routes, and framework props."""
    from eidos.core.index.ast.preprocess import blank_comments_outside_strings

    exports: set[str] = set()
    props: set[str] = set()
    blocks = _extract_sfc_script_blocks(content) if suffix in (".vue", ".svelte") else [(content, 0)]
    ts_lang = (
        "tsx"
        if suffix in (".tsx", ".jsx", ".vue", ".svelte")
        else ("typescript" if suffix in (".ts", ".mts", ".cts") else "javascript")
    )
    if suffix != ".html":
        for block_text, _ in blocks:
            try:
                ts_root = parse_sg_root(block_text, ts_lang).root()
            except (RuntimeError, ValueError):
                continue
            exports.update(
                _extract_ts_exported_names(block_text, ts_root=ts_root, lang=ts_lang, include_local_names=False)
            )
            if ts_lang != "javascript":
                for k in ("interface_declaration", "type_alias_declaration"):
                    for decl in ts_root.find_all(kind=k):
                        pname = _extract_sg_node_name(decl, ts_lang)
                        if pname and pname.endswith("Props"):
                            body_node = decl.field("body") or decl.field("value")
                            if body_node is not None:
                                body_no_cmt = blank_comments_outside_strings(body_node.text(), ".ts")
                                props.add(f"{pname}:{_normalize_ws(body_no_cmt)}")

    comment_free = _strip_html_and_script_comments(content, suffix)
    routes = set(_ROUTE_RE.findall(comment_free))
    framework_props: set[str] = set()
    if suffix == ".svelte":
        for block_text, _ in blocks:
            blk_clean = blank_comments_outside_strings(block_text, ".tsx")
            framework_props.update(_SVELTE_PROP_RE.findall(blk_clean))
    if suffix == ".vue":
        for block_text, _ in blocks:
            blk_clean = blank_comments_outside_strings(block_text, ".tsx")
            for type_arg, runtime_arg in _extract_vue_define_props(blk_clean):
                framework_props.add(_normalize_ws(f"{type_arg}|{runtime_arg}"))

    return {"exports": exports, "props": props, "routes": routes, "framework_props": framework_props}


def classify_design_changes(
    old_content: str | None,
    new_content: str | None,
    file_path: Path | str,
) -> tuple[str, list[str]]:
    """Classify a frontend/styling diff into a design-drift category (DLT-2026-030).

    Returns (category, reasons) where category is one of:
    - ``"none"``: not a frontend/styling file.
    - ``"token"``: design token mutation (CSS custom properties, preprocessor variables,
      ``@theme`` / ``@keyframes`` / ``@font-face`` blocks, or token/theme module edits).
    - ``"ui_contract"``: exported UI component, ``*Props`` shape, route, or framework prop changes.
    - ``"body_only"``: internal layout tweaks or component internals with no token/contract impact.
    """
    p = Path(file_path)
    suffix = p.suffix.lower()
    if suffix not in DESIGN_EXTS:
        return "none", []

    is_style = suffix in STYLE_EXTS
    if old_content is None or new_content is None:
        verb = "added" if old_content is None else "deleted"
        return ("token" if is_style else "ui_contract"), [f"{verb} file '{p.name}'"]
    if old_content == new_content:
        return "body_only", []

    if is_style:
        old_t = _extract_style_tokens(old_content, suffix=suffix)
        new_t = _extract_style_tokens(new_content, suffix=suffix)
        if old_t != new_t:
            changed = sorted(t.split("=", 1)[0] for t in (old_t ^ new_t))
            return "token", [f"design token declarations changed: {', '.join(changed[:5])}"]
        return "body_only", []

    # Token / theme modules in TS/JS (e.g. md3-tokens.ts, theme.ts): any substantive (non-comment) edit is a token change.
    stem = p.stem.lower()
    if suffix in (".ts", ".js") and ("token" in stem or "theme" in stem):
        old_clean = _normalize_ws(_strip_html_and_script_comments(old_content, suffix))
        new_clean = _normalize_ws(_strip_html_and_script_comments(new_content, suffix))
        if old_clean != new_clean:
            return "token", [f"token/theme module '{p.name}' modified"]
        return "body_only", []

    old_c, new_c = _extract_ui_contract(old_content, suffix), _extract_ui_contract(new_content, suffix)
    reasons: list[str] = []
    for key, label in (
        ("exports", "exported UI symbols"),
        ("props", "component Props contracts"),
        ("routes", "route definitions"),
        ("framework_props", "framework component props"),
    ):
        if old_c[key] != new_c[key]:
            diff = sorted(x.split(":", 1)[0] for x in (old_c[key] ^ new_c[key]))
            reasons.append(f"{label} changed: {', '.join(diff[:5])}")
    if reasons:
        return "ui_contract", reasons
    return "body_only", []
