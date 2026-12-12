"""Bidirectional CLI interface contract parity verification across Typer, Click, and argparse."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from eidos.core.index.ast.preprocess import _parse_python_ast as _parse_python_ast
from eidos.core.spec.contracts.cli_lazy import (
    _LAZY_CMD_SLUG_RE as _LAZY_CMD_SLUG_RE,
)
from eidos.core.spec.contracts.cli_lazy import (
    _LAZY_IDENT_RE as _LAZY_IDENT_RE,
)
from eidos.core.spec.contracts.cli_lazy import (
    _LAZY_MOD_PATH_RE as _LAZY_MOD_PATH_RE,
)
from eidos.core.spec.contracts.cli_lazy import (
    _collect_lazy_cli_group_context as _collect_lazy_cli_group_context,
)
from eidos.core.spec.contracts.cli_lazy import (
    _extract_add_command_explicit_name as _extract_add_command_explicit_name,
)
from eidos.core.spec.contracts.cli_lazy import (
    _extract_click_sibling_details as _extract_click_sibling_details,
)
from eidos.core.spec.contracts.cli_lazy import (
    _extract_click_sibling_model as _extract_click_sibling_model,
)
from eidos.core.spec.contracts.cli_lazy import (
    _extract_dotted_module_attr as _extract_dotted_module_attr,
)
from eidos.core.spec.contracts.cli_lazy import (
    _extract_lazy_cli_registry_entries as _extract_lazy_cli_registry_entries,
)
from eidos.core.spec.contracts.cli_lazy import (
    _is_typer_registrar_function as _is_typer_registrar_function,
)
from eidos.core.spec.contracts.cli_python import (
    _extract_python_cli_model as _extract_python_cli_model,
)
from eidos.core.spec.contracts.cli_python import (
    _PythonCliExtractor as _PythonCliExtractor,
)
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.spec.parser import strip_asciidoc_comments as strip_asciidoc_comments


def _verify_extracted_cli_model(
    doc: SpecDocument,
    cli_label: str,
    body: str,
    commands: set[str],
    subcommands_by_group: dict[str, set[str]],
    nested_subcommands_by_group: dict[tuple[str, str], set[str]],
    cmd_pos_args: dict[str, list[tuple[str, str | None, bool]]],
    sub_pos_args: dict[tuple[str, ...], list[tuple[str, str | None, bool]]],
    report: ValidationReport,
) -> None:
    if not commands:
        return

    clean_body = strip_asciidoc_comments(body)

    # 1. Forward verification (Code -> Spec): every discovered top-level CLI command must be documented
    for cmd_name in sorted(commands):
        if not re.search(rf"(?<![A-Za-z0-9_-]){re.escape(cmd_name)}(?![A-Za-z0-9_-])", clean_body):
            report.broken_references.append(
                f"Contract drift in {doc.file_path.name}: CLI command '{cmd_name}' defined in '{cli_label}' is not documented in contract '{doc.doc_id}'"
            )

    def _parse_doc_positional_placeholders(sig_expr: str, cmd_token: str) -> list[tuple[str, bool]]:
        """Extract (placeholder_name, is_required) after cmd_token, stripping [--opt ...] and --opt <val>."""
        cleaned = re.sub(r"\[-[^\]]*\]", " ", sig_expr)

        def _expand_multi_optional(m: re.Match[str]) -> str:
            inner_grp = m.group(1).strip()
            parts = inner_grp.split()
            if len(parts) <= 1:
                return m.group(0)
            expanded: list[str] = []
            for p in parts:
                if p.startswith("-"):
                    continue
                expanded.append(f"[{p}]")
            return " ".join(expanded)

        cleaned = re.sub(r"\[(?!-)([^\]]+\s+[^\]]+)\]", _expand_multi_optional, cleaned)
        toks = cleaned.strip().split()
        if cmd_token in toks:
            toks = toks[toks.index(cmd_token) + 1 :]
        out: list[tuple[str, bool]] = []
        idx_t = 0
        while idx_t < len(toks):
            t = toks[idx_t]
            if t.startswith("-"):
                if (
                    "=" not in t
                    and idx_t + 1 < len(toks)
                    and not toks[idx_t + 1].startswith("-")
                    and (toks[idx_t + 1].startswith("<") or toks[idx_t + 1].isupper())
                ):
                    idx_t += 2
                    continue
                idx_t += 1
                continue
            t_clean = t.rstrip(".")
            if t_clean.startswith("<") and t_clean.endswith(">") and len(t_clean) > 2:
                inner = t_clean[1:-1].rstrip(".").strip()
                if inner:
                    out.append((inner, True))
            elif (
                t_clean.startswith("[")
                and t_clean.endswith("]")
                and len(t_clean) > 2
                and not t_clean[1:-1].startswith("-")
            ):
                inner = t_clean[1:-1].strip()
                if inner.startswith("<") and inner.endswith(">") and len(inner) > 2:
                    inner = inner[1:-1].strip()
                inner = inner.rstrip(".").strip()
                if inner.startswith("<") and inner.endswith(">") and len(inner) > 2:
                    inner = inner[1:-1].strip()
                if inner and inner.lower() not in ("options", "flags", "opts"):
                    out.append((inner, False))
            idx_t += 1
        return out

    def _verify_positional_parity(
        cmd_label: str,
        doc_pos: list[tuple[str, bool]],
        code_pos: list[tuple[str, str | None, bool]],
    ) -> None:
        if not doc_pos and not code_pos:
            return
        doc_req_cnt = sum(1 for _, r in doc_pos if r)
        code_req_cnt = sum(1 for _, _, r in code_pos if r)
        if len(doc_pos) != len(code_pos) or doc_req_cnt != code_req_cnt:
            report.broken_references.append(
                f"Contract drift in {doc.file_path.name}: CLI command '{cmd_label}' in contract '{doc.doc_id}' documents "
                f"{len(doc_pos)} positional argument(s) ({doc_req_cnt} required) but '{cli_label}' defines {len(code_pos)} ({code_req_cnt} required)"
            )
            return
        for (doc_ph, _), (param_name, metavar, _) in zip(doc_pos, code_pos, strict=False):
            doc_norm = doc_ph.lower().replace("-", "_").strip()
            param_norm = param_name.lower().replace("-", "_").strip()
            meta_norm = (metavar or "").lower().replace("-", "_").strip()
            doc_parts = {p for p in doc_norm.split("_") if p and p not in ("or", "and")}
            param_parts = {p for p in param_norm.split("_") if p and p not in ("or", "and")}
            meta_parts = {p for p in meta_norm.split("_") if p and p not in ("or", "and")}
            aligned = (
                doc_norm in (param_norm, meta_norm)
                or bool(doc_parts & (param_parts | meta_parts))
                or (param_norm == "target" and doc_norm in ("id_or_path", "target"))
            )
            if not aligned:
                report.broken_references.append(
                    f"Contract drift in {doc.file_path.name}: CLI command '{cmd_label}' positional placeholder '{doc_ph}' "
                    f"in contract '{doc.doc_id}' does not align with parameter '{param_name}' in '{cli_label}'"
                )

    # 2. Reverse verification (Spec -> Code) & Subcommand verification
    heading_matches = list(re.finditer(r"^===\s+`([^`]+)`(?:\s*/\s*`([^`]+)`)?", clean_body, re.MULTILINE))
    for idx, hm in enumerate(heading_matches):
        sec_start = hm.end()
        sec_end = heading_matches[idx + 1].start() if idx + 1 < len(heading_matches) else len(clean_body)
        next_h2 = re.search(r"^==\s+", clean_body[sec_start:sec_end], re.MULTILINE)
        if next_h2:
            sec_end = sec_start + next_h2.start()
        sec_body = clean_body[sec_start:sec_end]

        candidates = [hm.group(1)]
        if hm.group(2):
            candidates.append(hm.group(2))
        parsed_heading_cmds: list[tuple[str, str]] = []
        for cand_expr in candidates:
            cleaned_cand = re.sub(r"\[-[^\]]*\]", " ", cand_expr)
            tokens = cleaned_cand.strip().split()
            if not tokens:
                continue
            tok = tokens[0]
            if len(tokens) >= 2 and tok not in commands:
                ti = 1
                found_sub = False
                while ti < len(tokens):
                    cur_t = tokens[ti]
                    if cur_t.startswith("-"):
                        if (
                            "=" not in cur_t
                            and ti + 1 < len(tokens)
                            and not tokens[ti + 1].startswith("-")
                            and (tokens[ti + 1].startswith("<") or tokens[ti + 1].isupper())
                        ):
                            ti += 2
                            continue
                        ti += 1
                        continue
                    if (
                        cur_t.startswith("[")
                        and cur_t.endswith("]")
                        and cur_t[1:-1].strip().lower() in ("options", "flags", "opts")
                    ):
                        ti += 1
                        continue
                    if not cur_t.startswith(("[", "<", "{")):
                        tok = cur_t
                        found_sub = True
                    break
                if not found_sub and ti > 1:
                    continue
            if tok.startswith(("-", "[", "<", "{")) or any(ch in tok for ch in ("*", "|", ".", "/")):
                continue
            parsed_heading_cmds.append((tok, cand_expr))

        verified_groups: set[str] = set()
        for resolved_cmd, matched_cand_expr in parsed_heading_cmds:
            if resolved_cmd not in commands:
                report.broken_references.append(
                    f"Contract drift in {doc.file_path.name}: documented CLI command '{resolved_cmd}' in contract '{doc.doc_id}' does not exist in '{cli_label}'"
                )
                continue
            if resolved_cmd in cmd_pos_args and resolved_cmd not in subcommands_by_group:
                doc_pos_top = _parse_doc_positional_placeholders(matched_cand_expr, resolved_cmd)
                _verify_positional_parity(resolved_cmd, doc_pos_top, cmd_pos_args[resolved_cmd])
            elif (
                resolved_cmd in subcommands_by_group
                and re.search(r"\bsub[- ]?commands\b", sec_body, re.IGNORECASE)
                and resolved_cmd not in verified_groups
            ):
                verified_groups.add(resolved_cmd)
                expected_subs = subcommands_by_group[resolved_cmd]
                for sub_cmd in sorted(expected_subs):
                    if not re.search(rf"(?<![A-Za-z0-9_-]){re.escape(sub_cmd)}(?![A-Za-z0-9_-])", sec_body):
                        report.broken_references.append(
                            f"Contract drift in {doc.file_path.name}: CLI subcommand '{resolved_cmd} {sub_cmd}' is not documented under '{resolved_cmd}' in contract '{doc.doc_id}'"
                        )
                    for nested_leaf_cmd in sorted(nested_subcommands_by_group.get((resolved_cmd, sub_cmd), set())):
                        if not re.search(rf"(?<![A-Za-z0-9_-]){re.escape(nested_leaf_cmd)}(?![A-Za-z0-9_-])", sec_body):
                            report.broken_references.append(
                                f"Contract drift in {doc.file_path.name}: CLI subcommand '{resolved_cmd} {sub_cmd} {nested_leaf_cmd}' is not documented under '{resolved_cmd}' in contract '{doc.doc_id}'"
                            )
                sub_sec_m = re.search(
                    r"\*\s+\*\*Sub[- ]?commands\*\*\s*:(.*?)(?=^\*\s+\*\*|^={2,}\s+|\Z)",
                    sec_body,
                    re.MULTILINE | re.DOTALL | re.IGNORECASE,
                )
                sub_bullets_text = sub_sec_m.group(1) if sub_sec_m else sec_body
                for bullet_m in re.finditer(
                    r"^\s*-\s+`([^`]+)`",
                    sub_bullets_text,
                    re.MULTILINE,
                ):
                    raw_bullet_sig = bullet_m.group(1).strip()
                    cleaned_sig = re.sub(r"\[-[^\]]*\]", " ", raw_bullet_sig)
                    raw_toks = cleaned_sig.split()
                    bullet_tokens: list[str] = []
                    bi = 0
                    while bi < len(raw_toks):
                        bt = raw_toks[bi]
                        if bt.startswith("-") and bt != "-":
                            if "=" not in bt and bi + 1 < len(raw_toks):
                                nxt = raw_toks[bi + 1]
                                if not nxt.startswith("-") and (
                                    nxt.startswith(("<", "[", "{"))
                                    or nxt.isupper()
                                    or (
                                        bullet_tokens
                                        and nxt not in expected_subs
                                        and not any(
                                            nxt in leaves
                                            for (g, _s), leaves in nested_subcommands_by_group.items()
                                            if g == resolved_cmd
                                        )
                                    )
                                ):
                                    bi += 2
                                    continue
                            bi += 1
                            continue
                        if not bt.startswith(("[", "<", "{")) and not any(ch in bt for ch in ("*", "|", ".", "/")):
                            bullet_tokens.append(bt)
                        bi += 1
                    if not bullet_tokens:
                        continue
                    if resolved_cmd in bullet_tokens:
                        rc_idx = bullet_tokens.index(resolved_cmd)
                        if rc_idx + 1 < len(bullet_tokens):
                            sub_idx = rc_idx + 1
                            doc_sub = bullet_tokens[sub_idx]
                        else:
                            continue
                    else:
                        sub_idx = 0
                        doc_sub = bullet_tokens[0]
                    if not re.match(r"^[a-zA-Z][a-zA-Z0-9_-]*$", doc_sub):
                        continue
                    nested_leaf: str | None = None
                    if (
                        (resolved_cmd, doc_sub) in nested_subcommands_by_group
                        and sub_idx + 1 < len(bullet_tokens)
                        and re.match(r"^[a-zA-Z][a-zA-Z0-9_-]*$", bullet_tokens[sub_idx + 1])
                    ):
                        nested_leaf = bullet_tokens[sub_idx + 1]
                    if doc_sub not in expected_subs:
                        report.broken_references.append(
                            f"Contract drift in {doc.file_path.name}: documented CLI subcommand '{resolved_cmd} {doc_sub}' in contract '{doc.doc_id}' does not exist in '{cli_label}'"
                        )
                    elif nested_leaf is not None:
                        if nested_leaf not in nested_subcommands_by_group[(resolved_cmd, doc_sub)]:
                            report.broken_references.append(
                                f"Contract drift in {doc.file_path.name}: documented CLI subcommand '{resolved_cmd} {doc_sub} {nested_leaf}' in contract '{doc.doc_id}' does not exist in '{cli_label}'"
                            )
                        elif (resolved_cmd, doc_sub, nested_leaf) in sub_pos_args:
                            doc_pos_nested = _parse_doc_positional_placeholders(raw_bullet_sig, nested_leaf)
                            _verify_positional_parity(
                                f"{resolved_cmd} {doc_sub} {nested_leaf}",
                                doc_pos_nested,
                                sub_pos_args[(resolved_cmd, doc_sub, nested_leaf)],
                            )
                    elif (resolved_cmd, doc_sub) in sub_pos_args:
                        doc_pos_sub = _parse_doc_positional_placeholders(raw_bullet_sig, doc_sub)
                        _verify_positional_parity(
                            f"{resolved_cmd} {doc_sub}",
                            doc_pos_sub,
                            sub_pos_args[(resolved_cmd, doc_sub)],
                        )


def verify_cli_contract_commands(doc: SpecDocument, cli_file: Path, report: ValidationReport) -> None:
    """Verify bidirectional CLI command parity across Typer (including sub-apps), Click, and argparse entrypoints."""
    body = doc.body or ""
    (
        commands,
        subcommands_by_group,
        nested_subcommands_by_group,
        cmd_pos_args,
        sub_pos_args,
        _consumed,
        _root_vars,
    ) = _extract_python_cli_model(cli_file, body)
    _verify_extracted_cli_model(
        doc,
        cli_file.name,
        body,
        commands,
        subcommands_by_group,
        nested_subcommands_by_group,
        cmd_pos_args,
        sub_pos_args,
        report,
    )


def verify_cli_contract_commands_multi(
    doc: SpecDocument,
    py_files: list[Path],
    report: ValidationReport,
    *,
    target_label: str | None = None,
) -> None:
    """Verify bidirectional CLI command parity across multiple Python CLI files by resolving root entrypoints and aggregating unconsumed modules."""
    if not py_files:
        return
    if len(py_files) == 1:
        verify_cli_contract_commands(doc, py_files[0], report)
        return

    body = doc.body or ""
    entry_stems = {"__main__", "main", "app", "cli", "__init__"}

    def _entry_priority(p: Path) -> tuple[int, int, str]:
        try:
            txt = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            txt = ""
        mounts_children = (
            0
            if any(
                tok in txt
                for tok in (".add_typer(", ".register(", ".add_command(", "TyperGroup)", "click.Group)", "cls=")
            )
            else 1
        )
        is_entry_stem = 0 if p.stem.lower() in entry_stems else 1
        return (mounts_children, is_entry_stem, p.name)

    ordered_files = sorted(py_files, key=_entry_priority)
    all_consumed: set[Path] = set()
    per_file_results: list[
        tuple[
            Path,
            set[str],
            dict[str, set[str]],
            dict[tuple[str, str], set[str]],
            dict[str, list[tuple[str, str | None, bool]]],
            dict[tuple[str, ...], list[tuple[str, str | None, bool]]],
            set[Path],
            set[str],
        ]
    ] = []

    for pf in ordered_files:
        res_pf = pf.resolve()
        if res_pf in all_consumed:
            continue
        cmds, subs, nested, c_pos, s_pos, consumed, root_vars = _extract_python_cli_model(pf, body)
        all_consumed.update(consumed)
        per_file_results.append((pf, cmds, subs, nested, c_pos, s_pos, consumed, root_vars))

    # Detect modules that mount local Typer sub-apps onto an imported root app before Pass 1 aggregation
    known_root_vars: set[str] = set()
    for pf, _cmds, _subs, _nested, _c_pos, _s_pos, _consumed, root_vars in per_file_results:
        if pf.resolve() not in all_consumed:
            known_root_vars.update(root_vars)

    mounted_on_imported_root: set[Path] = set()
    mounted_root_results: list[
        tuple[
            set[str],
            dict[str, set[str]],
            dict[str, list[tuple[str, str | None, bool]]],
            dict[tuple[str, ...], list[tuple[str, str | None, bool]]],
            dict[tuple[str, str], set[str]],
        ]
    ] = []
    if known_root_vars:
        from eidos.core.spec.contracts.cli_lazy import _extract_first_or_kw_arg
        from eidos.core.spec.contracts.cli_python import _PythonCliExtractor, _scan_module_imports
        from eidos.core.workspace.project import resolve_spec_and_repo_roots

        for pf, _cmds, _subs, _nested, _c_pos, _s_pos, _consumed, _rv in per_file_results:
            res_pf = pf.resolve()
            if res_pf in all_consumed:
                continue
            try:
                mod_tree = _parse_python_ast(pf.read_text(encoding="utf-8", errors="replace"))
            except (OSError, SyntaxError, ValueError):
                continue
            local_aliases: set[str] = set()
            for n_i in ast.walk(mod_tree):
                if isinstance(n_i, ast.ImportFrom):
                    for al in n_i.names:
                        if al.name in known_root_vars:
                            local_aliases.add(al.asname or al.name)
            if not local_aliases:
                continue
            for n_c in ast.walk(mod_tree):
                if (
                    isinstance(n_c, ast.Call)
                    and isinstance(n_c.func, ast.Attribute)
                    and isinstance(n_c.func.value, ast.Name)
                    and n_c.func.value.id in local_aliases
                    and n_c.func.attr == "add_typer"
                    and _extract_first_or_kw_arg(n_c, "typer_instance") is not None
                ):
                    mounted_on_imported_root.add(res_pf)
                    _, cli_repo_root = resolve_spec_and_repo_roots(None, pf)
                    ext = _PythonCliExtractor(pf, mod_tree, cli_repo_root, False)
                    ext._register_typer_aliases(mod_tree)
                    ext.sibling_module_aliases, ext.imported_symbol_modules = _scan_module_imports(mod_tree)
                    s_res = ext._collect_commands_from_ast(mod_tree, local_aliases, mod_tree)
                    all_consumed.update(ext.consumed_siblings)
                    mounted_root_results.append(s_res)
                    break

    agg_commands: set[str] = set()
    agg_subs: dict[str, set[str]] = {}
    agg_nested: dict[tuple[str, str], set[str]] = {}
    agg_cmd_pos: dict[str, list[tuple[str, str | None, bool]]] = {}
    agg_sub_pos: dict[tuple[str, ...], list[tuple[str, str | None, bool]]] = {}

    for pf, cmds, subs, nested, c_pos, s_pos, _consumed, _root_vars in per_file_results:
        res_pf = pf.resolve()
        if res_pf in all_consumed or res_pf in mounted_on_imported_root:
            continue
        agg_commands.update(cmds)
        for gk, gv in subs.items():
            agg_subs.setdefault(gk, set()).update(gv)
        for nk, nv in nested.items():
            agg_nested.setdefault(nk, set()).update(nv)
        for ck, cv in c_pos.items():
            agg_cmd_pos.setdefault(ck, cv)
        for sk, sv in s_pos.items():
            agg_sub_pos.setdefault(sk, sv)

    for s_cmds, s_subs, s_c_pos, s_s_pos, s_nested in mounted_root_results:
        agg_commands.update(s_cmds)
        for gk, gv in s_subs.items():
            agg_subs.setdefault(gk, set()).update(gv)
        for nk, nv in s_nested.items():
            agg_nested.setdefault(nk, set()).update(nv)
        for ck, cv in s_c_pos.items():
            agg_cmd_pos.setdefault(ck, cv)
        for sk, sv in s_s_pos.items():
            agg_sub_pos.setdefault(sk, sv)

    # Also harvest side-effect `@imported_app.command(...)` in sibling modules
    if known_root_vars:
        from eidos.core.spec.contracts.cli_python import _extract_typer_positional_args

        for pf in ordered_files:
            res_pf = pf.resolve()
            if res_pf in all_consumed or res_pf in mounted_on_imported_root:
                continue
            try:
                src = pf.read_text(encoding="utf-8", errors="replace")
                mod_tree = _parse_python_ast(src)
            except (OSError, SyntaxError, ValueError):
                continue
            local_aliases = set()
            for n_i in ast.walk(mod_tree):
                if isinstance(n_i, ast.ImportFrom):
                    for al in n_i.names:
                        if al.name in known_root_vars:
                            local_aliases.add(al.asname or al.name)
            if not local_aliases:
                continue
            for node in ast.walk(mod_tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for dec in node.decorator_list:
                        if (
                            isinstance(dec, ast.Call)
                            and isinstance(dec.func, ast.Attribute)
                            and isinstance(dec.func.value, ast.Name)
                            and dec.func.value.id in local_aliases
                            and dec.func.attr == "command"
                        ):
                            if any(
                                kw.arg == "hidden" and isinstance(kw.value, ast.Constant) and kw.value.value is True
                                for kw in dec.keywords
                            ):
                                continue
                            explicit = next(
                                (
                                    kw.value.value
                                    for kw in dec.keywords
                                    if kw.arg == "name"
                                    and isinstance(kw.value, ast.Constant)
                                    and isinstance(kw.value.value, str)
                                ),
                                None,
                            )
                            if (
                                not explicit
                                and dec.args
                                and isinstance(dec.args[0], ast.Constant)
                                and isinstance(dec.args[0].value, str)
                            ):
                                explicit = dec.args[0].value
                            c_lbl = explicit or node.name.replace("_", "-")
                            agg_commands.add(c_lbl)
                            agg_cmd_pos.setdefault(c_lbl, _extract_typer_positional_args(node))
                        elif (
                            isinstance(dec, ast.Attribute)
                            and isinstance(dec.value, ast.Name)
                            and dec.value.id in local_aliases
                            and dec.attr == "command"
                        ):
                            c_lbl = node.name.replace("_", "-")
                            agg_commands.add(c_lbl)
                            agg_cmd_pos.setdefault(c_lbl, _extract_typer_positional_args(node))

    label = target_label or (py_files[0].name if len(py_files) == 1 else f"{len(py_files)} files")
    _verify_extracted_cli_model(
        doc,
        label,
        body,
        agg_commands,
        agg_subs,
        agg_nested,
        agg_cmd_pos,
        agg_sub_pos,
        report,
    )
