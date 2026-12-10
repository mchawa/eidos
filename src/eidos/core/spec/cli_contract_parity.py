"""Bidirectional CLI interface contract parity verification across Typer, Click, and argparse (CMP-CONTRACT-PARITY-VALIDATOR)."""

from __future__ import annotations

import ast
import contextlib
import re
from pathlib import Path
from typing import Any

from eidos.core.index.ast_preprocess import _parse_python_ast as _parse_python_ast
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.spec.parser import strip_asciidoc_comments as strip_asciidoc_comments
from eidos.core.workspace.project import resolve_spec_and_repo_roots

_LAZY_CMD_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_LAZY_MOD_PATH_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
_LAZY_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _collect_lazy_cli_group_context(
    mod_ast: ast.Module,
    typer_module_aliases: set[str],
    typer_class_aliases: set[str],
    click_module_aliases: set[str],
    click_group_decorators: set[str],
    click_group_classes: set[str],
) -> tuple[list[ast.ClassDef], list[ast.Call]]:
    """Return ``(lazy_group_classes, lazy_cli_calls)`` anchored strictly to Click/Typer group/app constructs."""
    lazy_classes: list[ast.ClassDef] = []
    lazy_calls: list[ast.Call] = []
    known_group_bases = {"TyperGroup", "Group", "MultiCommand"} | click_group_classes

    for node in ast.walk(mod_ast):
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                base_name = (
                    base.id if isinstance(base, ast.Name) else (base.attr if isinstance(base, ast.Attribute) else "")
                )
                if base_name in known_group_bases:
                    lazy_classes.append(node)
                    break
        elif isinstance(node, ast.Call) and any(kw.arg == "cls" for kw in node.keywords):
            fn = node.func
            is_typer_or_click_call = (
                isinstance(fn, ast.Name) and (fn.id in typer_class_aliases or fn.id in click_group_decorators)
            ) or (
                isinstance(fn, ast.Attribute)
                and isinstance(fn.value, ast.Name)
                and (
                    (fn.value.id in typer_module_aliases and fn.attr == "Typer")
                    or (fn.value.id in click_module_aliases and fn.attr == "group")
                )
            )
            if is_typer_or_click_call:
                lazy_calls.append(node)
    return lazy_classes, lazy_calls


def _extract_lazy_cli_registry_entries(
    mod_ast: ast.Module,
    typer_module_aliases: set[str],
    typer_class_aliases: set[str],
    click_module_aliases: set[str],
    click_group_decorators: set[str],
    click_group_classes: set[str],
) -> list[tuple[str, str, str]]:
    """Extract ``(cmd_name, module_path, attr_name)`` pairs strictly from Click/Typer lazy group dicts."""
    lazy_classes, lazy_calls = _collect_lazy_cli_group_context(
        mod_ast,
        typer_module_aliases,
        typer_class_aliases,
        click_module_aliases,
        click_group_decorators,
        click_group_classes,
    )
    if not lazy_classes and not lazy_calls:
        return []

    referenced_names: set[str] = set()
    dict_nodes: list[ast.Dict] = []

    for cls_node in lazy_classes:
        for child in ast.walk(cls_node):
            if isinstance(child, ast.Name):
                referenced_names.add(child.id)
        for c_stmt in cls_node.body:
            if isinstance(c_stmt, (ast.Assign, ast.AnnAssign)) and isinstance(c_stmt.value, ast.Dict):
                dict_nodes.append(c_stmt.value)

    for call_node in lazy_calls:
        for kw in call_node.keywords:
            if kw.arg == "cls":
                continue
            if isinstance(kw.value, ast.Dict):
                dict_nodes.append(kw.value)
            elif isinstance(kw.value, ast.Name):
                referenced_names.add(kw.value.id)

    for stmt in mod_ast.body:
        if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Dict):
            if any(isinstance(t, ast.Name) and t.id in referenced_names for t in stmt.targets):
                dict_nodes.append(stmt.value)
        elif (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.value, ast.Dict)
            and isinstance(stmt.target, ast.Name)
            and stmt.target.id in referenced_names
        ):
            dict_nodes.append(stmt.value)

    entries: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for dnode in dict_nodes:
        for k_node, v_node in zip(dnode.keys, dnode.values, strict=False):
            if not (isinstance(k_node, ast.Constant) and isinstance(k_node.value, str)):
                continue
            cmd_name = k_node.value.strip()
            if not _LAZY_CMD_SLUG_RE.fullmatch(cmd_name):
                continue
            mod_path = ""
            attr_name = ""
            if isinstance(v_node, ast.Constant) and isinstance(v_node.value, str) and ":" in v_node.value:
                raw_mod, raw_attr = v_node.value.split(":", 1)
                mod_path, attr_name = raw_mod.strip(), raw_attr.strip()
            elif isinstance(v_node, (ast.Tuple, ast.List)) and len(v_node.elts) >= 2:
                e0, e1 = v_node.elts[0], v_node.elts[1]
                if (
                    isinstance(e0, ast.Constant)
                    and isinstance(e0.value, str)
                    and isinstance(e1, ast.Constant)
                    and isinstance(e1.value, str)
                ):
                    mod_path, attr_name = e0.value.strip(), e1.value.strip()
            if _LAZY_MOD_PATH_RE.fullmatch(mod_path) and _LAZY_IDENT_RE.fullmatch(attr_name):
                triple = (cmd_name, mod_path, attr_name)
                if triple not in seen:
                    seen.add(triple)
                    entries.append(triple)
    return entries


def _is_typer_registrar_function(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """Return the first parameter name if ``fn_node`` registers Typer commands/sub-apps onto it."""
    params = [*fn_node.args.posonlyargs, *fn_node.args.args]
    if not params:
        return None
    param_name = params[0].arg
    for child in ast.walk(fn_node):
        if (
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Attribute)
            and isinstance(child.func.value, ast.Name)
            and child.func.value.id == param_name
            and child.func.attr in ("command", "add_typer")
        ):
            return param_name
    return None


def _extract_dotted_module_attr(
    expr: ast.expr,
    mod_aliases: dict[str, str],
) -> tuple[str, str] | None:
    """Resolve ``mod.attr`` or ``pkg.sub.attr`` AST expressions into ``(module_ref, attr_name)``."""
    if not isinstance(expr, ast.Attribute):
        return None
    parts: list[str] = [expr.attr]
    cur: ast.expr = expr.value
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if not isinstance(cur, ast.Name):
        return None
    base_ref = mod_aliases.get(cur.id, cur.id)
    parts.reverse()
    attr_name = parts[-1]
    mod_parts = parts[:-1]
    mod_ref = ".".join([base_ref, *mod_parts]) if mod_parts else base_ref
    return mod_ref, attr_name


def _extract_add_command_explicit_name(call_node: ast.Call) -> str | None:
    """Extract explicit command name from ``group.add_command(cmd, name=...)`` or ``group.add_command(cmd, 'name')``."""
    explicit_name = next(
        (
            kw.value.value
            for kw in call_node.keywords
            if kw.arg == "name" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str)
        ),
        None,
    )
    if (
        not explicit_name
        and len(call_node.args) >= 2
        and isinstance(call_node.args[1], ast.Constant)
        and isinstance(call_node.args[1].value, str)
    ):
        explicit_name = call_node.args[1].value
    return explicit_name


def _extract_click_sibling_details(
    sib_ast: ast.Module,
    target_attr: str,
    extract_cmd_name_fn: Any,
    *,
    get_sibling_tree_fn: Any | None = None,
    scan_imports_fn: Any | None = None,
    _visited: set[tuple[int, str]] | None = None,
) -> tuple[bool, bool, str | None, bool, set[str], dict[str, set[str]]]:
    """Inspect ``target_attr`` in ``sib_ast`` and return ``(is_valid_click, is_group, declared_name, is_hidden, direct_subs, nested_subs)``."""
    visited = set(_visited) if _visited is not None else set()
    visit_key = (id(sib_ast), target_attr)
    if visit_key in visited:
        return False, False, None, False, set(), {}
    visited.add(visit_key)

    click_mods: set[str] = set()
    click_grps: set[str] = set()
    click_cmds: set[str] = set()
    click_grp_classes: set[str] = set()
    click_cmd_classes: set[str] = set()
    for n in ast.walk(sib_ast):
        if isinstance(n, ast.Import):
            for al in n.names:
                if al.name == "click" or al.name.startswith("click."):
                    click_mods.add(al.asname or al.name.split(".")[0])
        elif isinstance(n, ast.ImportFrom) and n.module and (n.module == "click" or n.module.startswith("click.")):
            for al in n.names:
                if al.name == "group":
                    click_grps.add(al.asname or al.name)
                elif al.name == "command":
                    click_cmds.add(al.asname or al.name)
                elif al.name in ("Group", "MultiCommand"):
                    click_grp_classes.add(al.asname or al.name)
                elif al.name == "Command":
                    click_cmd_classes.add(al.asname or al.name)

    for n in sib_ast.body:
        if isinstance(n, ast.ClassDef):
            for base in n.bases:
                if (
                    isinstance(base, ast.Attribute)
                    and isinstance(base.value, ast.Name)
                    and base.value.id in click_mods
                    and base.attr in ("Group", "MultiCommand")
                ) or (isinstance(base, ast.Name) and base.id in click_grp_classes):
                    click_grp_classes.add(n.name)
                    break
                if (
                    isinstance(base, ast.Attribute)
                    and isinstance(base.value, ast.Name)
                    and base.value.id in click_mods
                    and base.attr == "Command"
                ) or (isinstance(base, ast.Name) and base.id in click_cmd_classes):
                    click_cmd_classes.add(n.name)
                    break

    def _is_click_dec(dec: ast.expr, names: set[str], attr_names: tuple[str, ...]) -> bool:
        dec_target = dec.func if isinstance(dec, ast.Call) else dec
        return (
            isinstance(dec_target, ast.Attribute)
            and isinstance(dec_target.value, ast.Name)
            and dec_target.value.id in click_mods
            and dec_target.attr in attr_names
        ) or (isinstance(dec_target, ast.Name) and dec_target.id in names)

    def _is_click_ctor(call_node: ast.AST | None, class_names: set[str], attr_names: tuple[str, ...]) -> bool:
        if not isinstance(call_node, ast.Call):
            return False
        fn = call_node.func
        if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
            return fn.value.id in click_mods and fn.attr in attr_names
        if isinstance(fn, ast.Name):
            return fn.id in class_names
        return False

    target_is_click = False
    target_is_group = False
    target_declared_name: str | None = None
    target_is_hidden = False
    standalone_funcs: dict[str, str] = {}
    local_groups: set[str] = set()
    hidden_funcs: set[str] = set()
    nested_groups: dict[str, str] = {}  # fn_name -> group_cmd_name

    def _record_sib_ctor(var_name: str, call_node: ast.Call, is_grp_ctor: bool) -> None:
        nonlocal target_is_click, target_is_group, target_declared_name, target_is_hidden
        cmd_lbl = extract_cmd_name_fn(call_node, var_name)
        if is_grp_ctor:
            local_groups.add(var_name)
        if var_name == target_attr:
            target_is_click = True
            target_is_group = is_grp_ctor
            target_declared_name = cmd_lbl
            target_is_hidden = cmd_lbl is None
        if cmd_lbl:
            standalone_funcs[var_name] = cmd_lbl
        else:
            hidden_funcs.add(var_name)

    for n in sib_ast.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in n.decorator_list:
                dec_call = dec if isinstance(dec, ast.Call) else None
                if _is_click_dec(dec, click_grps, ("group",)):
                    cmd_lbl = extract_cmd_name_fn(dec_call, n.name) if dec_call else n.name.replace("_", "-")
                    local_groups.add(n.name)
                    if n.name == target_attr:
                        target_is_click = True
                        target_is_group = True
                        target_declared_name = cmd_lbl
                        target_is_hidden = cmd_lbl is None
                    if cmd_lbl:
                        standalone_funcs[n.name] = cmd_lbl
                    else:
                        hidden_funcs.add(n.name)
                elif _is_click_dec(dec, click_cmds, ("command",)):
                    cmd_lbl = extract_cmd_name_fn(dec_call, n.name) if dec_call else n.name.replace("_", "-")
                    if n.name == target_attr:
                        target_is_click = True
                        target_declared_name = cmd_lbl
                        target_is_hidden = cmd_lbl is None
                    if cmd_lbl:
                        standalone_funcs[n.name] = cmd_lbl
                    else:
                        hidden_funcs.add(n.name)
        elif isinstance(n, ast.Assign) and isinstance(n.value, ast.Call):
            is_grp_ctor = _is_click_ctor(n.value, click_grp_classes, ("Group", "MultiCommand"))
            is_cmd_ctor = not is_grp_ctor and _is_click_ctor(n.value, click_cmd_classes, ("Command",))
            if is_grp_ctor or is_cmd_ctor:
                for tgt in n.targets:
                    if isinstance(tgt, ast.Name):
                        _record_sib_ctor(tgt.id, n.value, is_grp_ctor)
        elif isinstance(n, ast.AnnAssign) and isinstance(n.value, ast.Call) and isinstance(n.target, ast.Name):
            is_grp_ctor = _is_click_ctor(n.value, click_grp_classes, ("Group", "MultiCommand"))
            is_cmd_ctor = not is_grp_ctor and _is_click_ctor(n.value, click_cmd_classes, ("Command",))
            if is_grp_ctor or is_cmd_ctor:
                _record_sib_ctor(n.target.id, n.value, is_grp_ctor)

    sib_mods: dict[str, str] = {}
    sib_imps: dict[str, tuple[str, str]] = {}
    if scan_imports_fn is not None:
        sib_mods, sib_imps = scan_imports_fn(sib_ast)

    if not target_is_click:
        if get_sibling_tree_fn is not None and target_attr in sib_imps:
            re_mod, re_attr = sib_imps[target_attr]
            re_ast = get_sibling_tree_fn(re_mod)
            if re_ast is not None:
                return _extract_click_sibling_details(
                    re_ast,
                    re_attr,
                    extract_cmd_name_fn,
                    get_sibling_tree_fn=get_sibling_tree_fn,
                    scan_imports_fn=scan_imports_fn,
                    _visited=visited,
                )
        return False, False, None, False, set(), {}
    if not target_is_group:
        return True, False, target_declared_name, target_is_hidden, set(), {}

    direct_subs: set[str] = set()
    nested_subs: dict[str, set[str]] = {}
    handled_add_calls: set[int] = set()
    changed = True
    while changed:
        changed = False
        known = {target_attr} | set(nested_groups)
        for n in ast.walk(sib_ast):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name not in known:
                for dec in n.decorator_list:
                    dec_call = dec if isinstance(dec, ast.Call) else None
                    dec_target = dec_call.func if dec_call else dec
                    if (
                        isinstance(dec_target, ast.Attribute)
                        and isinstance(dec_target.value, ast.Name)
                        and dec_target.value.id in known
                        and dec_target.attr in ("command", "group")
                    ):
                        sub_lbl = extract_cmd_name_fn(dec_call, n.name) if dec_call else n.name.replace("_", "-")
                        if not sub_lbl:
                            continue
                        parent_id = dec_target.value.id
                        if dec_target.attr == "group":
                            nested_groups[n.name] = sub_lbl
                            changed = True
                        if parent_id == target_attr:
                            direct_subs.add(sub_lbl)
                        else:
                            nested_subs.setdefault(nested_groups[parent_id], set()).add(sub_lbl)
                            direct_subs.add(sub_lbl)
            elif (
                isinstance(n, ast.Call)
                and id(n) not in handled_add_calls
                and isinstance(n.func, ast.Attribute)
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id in known
                and n.func.attr == "add_command"
                and n.args
            ):
                handled_add_calls.add(id(n))
                parent_id = n.func.value.id
                explicit_name = _extract_add_command_explicit_name(n)
                arg0 = n.args[0]
                child_direct: set[str] = set()
                child_nested: dict[str, set[str]] = {}
                sub_lbl: str | None = None

                if isinstance(arg0, ast.Name) and (
                    arg0.id in standalone_funcs or arg0.id in local_groups or arg0.id in hidden_funcs
                ):
                    if arg0.id in hidden_funcs:
                        continue
                    sub_lbl = explicit_name or standalone_funcs.get(arg0.id) or arg0.id.replace("_", "-")
                    if arg0.id in local_groups and arg0.id not in known:
                        nested_groups[arg0.id] = sub_lbl
                        changed = True
                elif get_sibling_tree_fn is not None:
                    sib_target: tuple[str, str] | None = None
                    if isinstance(arg0, ast.Name) and arg0.id in sib_imps:
                        sib_target = sib_imps[arg0.id]
                    elif isinstance(arg0, ast.Attribute):
                        sib_target = _extract_dotted_module_attr(arg0, sib_mods)
                    if sib_target is not None:
                        c_mod, c_attr = sib_target
                        c_ast = get_sibling_tree_fn(c_mod)
                        if c_ast is not None:
                            c_valid, c_is_grp, c_decl, c_hidden, c_direct, c_nested = _extract_click_sibling_details(
                                c_ast,
                                c_attr,
                                extract_cmd_name_fn,
                                get_sibling_tree_fn=get_sibling_tree_fn,
                                scan_imports_fn=scan_imports_fn,
                                _visited=visited,
                            )
                            if c_valid:
                                if c_hidden:
                                    continue
                                sub_lbl = explicit_name or c_decl or c_attr.replace("_", "-")
                                if c_is_grp:
                                    child_direct = c_direct
                                    child_nested = c_nested
                                    if isinstance(arg0, ast.Name) and arg0.id not in known:
                                        nested_groups[arg0.id] = sub_lbl
                                        changed = True
                    if sub_lbl is None:
                        sub_lbl = explicit_name or (arg0.id.replace("_", "-") if isinstance(arg0, ast.Name) else None)
                else:
                    sub_lbl = explicit_name or (arg0.id.replace("_", "-") if isinstance(arg0, ast.Name) else None)

                if sub_lbl:
                    if parent_id == target_attr:
                        direct_subs.add(sub_lbl)
                        if child_direct:
                            nested_subs.setdefault(sub_lbl, set()).update(child_direct)
                            direct_subs.update(child_direct)
                        for gc_set in child_nested.values():
                            nested_subs.setdefault(sub_lbl, set()).update(gc_set)
                            direct_subs.update(gc_set)
                    else:
                        p_grp_name = nested_groups[parent_id]
                        nested_subs.setdefault(p_grp_name, set()).add(sub_lbl)
                        direct_subs.add(sub_lbl)
                        if child_direct:
                            nested_subs.setdefault(p_grp_name, set()).update(child_direct)
                            direct_subs.update(child_direct)

    return True, True, target_declared_name, target_is_hidden, direct_subs, nested_subs


def _extract_click_sibling_model(
    sib_ast: ast.Module,
    target_attr: str,
    extract_cmd_name_fn: Any,
) -> tuple[bool, set[str], dict[str, set[str]]]:
    """Verify ``target_attr`` is a Click command/group in ``sib_ast`` and collect its subcommands/nested groups."""
    is_valid, _is_grp, _decl, is_hidden, direct_subs, nested_subs = _extract_click_sibling_details(
        sib_ast, target_attr, extract_cmd_name_fn
    )
    if not is_valid or is_hidden:
        return False, set(), {}
    return True, direct_subs, nested_subs


def _extract_python_cli_model(
    cli_file: Path,
    body: str,
) -> tuple[
    set[str],
    dict[str, set[str]],
    dict[tuple[str, str], set[str]],
    dict[str, list[tuple[str, str | None, bool]]],
    dict[tuple[str, ...], list[tuple[str, str | None, bool]]],
    set[Path],
    set[str],
]:
    """Extract (commands, subcommands_by_group, nested_subcommands_by_group, cmd_pos_args, sub_pos_args, consumed_siblings, root_app_vars)."""
    empty_res: tuple[
        set[str],
        dict[str, set[str]],
        dict[tuple[str, str], set[str]],
        dict[str, list[tuple[str, str | None, bool]]],
        dict[tuple[str, ...], list[tuple[str, str | None, bool]]],
        set[Path],
        set[str],
    ] = (set(), {}, {}, {}, {}, set(), set())
    try:
        source = cli_file.read_text(encoding="utf-8")
        tree = _parse_python_ast(source)
    except (OSError, SyntaxError, ValueError):
        return empty_res

    source_lower = source.lower()
    has_typer = "typer" in source_lower
    has_click = "click" in source_lower
    has_argparse = "argparse" in source_lower
    if not (has_typer or has_click or has_argparse):
        return empty_res

    _, cli_repo_root = resolve_spec_and_repo_roots(None, cli_file)

    typer_module_aliases: set[str] = set()
    typer_class_aliases: set[str] = set()
    click_module_aliases: set[str] = set()
    click_group_decorators: set[str] = set()
    click_cmd_decorators: set[str] = set()
    click_group_classes: set[str] = set()
    click_cmd_classes: set[str] = set()

    def _register_typer_aliases(mod_ast: ast.AST) -> None:
        for n_imp in ast.walk(mod_ast):
            if isinstance(n_imp, ast.Import):
                for al in n_imp.names:
                    if al.name == "typer" or al.name.startswith("typer."):
                        typer_module_aliases.add(al.asname or al.name.split(".")[0])
            elif (
                isinstance(n_imp, ast.ImportFrom)
                and n_imp.module
                and (n_imp.module == "typer" or n_imp.module.startswith("typer."))
            ):
                for al in n_imp.names:
                    if al.name == "Typer":
                        typer_class_aliases.add(al.asname or al.name)
                    elif al.name == "typer":
                        typer_module_aliases.add(al.asname or al.name)

    _register_typer_aliases(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "click" or alias.name.startswith("click."):
                    click_module_aliases.add(alias.asname or alias.name.split(".")[0])
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module
            and (node.module == "click" or node.module.startswith("click."))
        ):
            for alias in node.names:
                if alias.name == "group":
                    click_group_decorators.add(alias.asname or alias.name)
                elif alias.name == "command":
                    click_cmd_decorators.add(alias.asname or alias.name)
                elif alias.name in ("Group", "MultiCommand"):
                    click_group_classes.add(alias.asname or alias.name)
                elif alias.name == "Command":
                    click_cmd_classes.add(alias.asname or alias.name)

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                if (
                    isinstance(base, ast.Attribute)
                    and isinstance(base.value, ast.Name)
                    and base.value.id in click_module_aliases
                    and base.attr in ("Group", "MultiCommand")
                ) or (isinstance(base, ast.Name) and base.id in click_group_classes):
                    click_group_classes.add(node.name)
                    break
                if (
                    isinstance(base, ast.Attribute)
                    and isinstance(base.value, ast.Name)
                    and base.value.id in click_module_aliases
                    and base.attr == "Command"
                ) or (isinstance(base, ast.Name) and base.id in click_cmd_classes):
                    click_cmd_classes.add(node.name)
                    break

    def _is_typer_ctor(call_node: ast.AST | None) -> bool:
        if not isinstance(call_node, ast.Call):
            return False
        func = call_node.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            return func.value.id in typer_module_aliases and func.attr == "Typer"
        if isinstance(func, ast.Name):
            return func.id in typer_class_aliases
        return False

    def _extract_typer_ctor_name(call_node: ast.AST | None) -> str | None:
        if not isinstance(call_node, ast.Call):
            return None
        for kw in call_node.keywords:
            if (
                kw.arg == "name"
                and isinstance(kw.value, ast.Constant)
                and isinstance(kw.value.value, str)
                and kw.value.value.strip()
            ):
                return kw.value.value.strip()
        if (
            call_node.args
            and isinstance(call_node.args[0], ast.Constant)
            and isinstance(call_node.args[0].value, str)
            and call_node.args[0].value.strip()
        ):
            return call_node.args[0].value.strip()
        return None

    def _collect_typer_vars(scope_node: ast.AST) -> tuple[set[str], dict[str, str]]:
        vars_found: set[str] = set()
        ctor_names: dict[str, str] = {}
        for n in ast.walk(scope_node):
            if isinstance(n, ast.Assign) and _is_typer_ctor(n.value):
                c_name = _extract_typer_ctor_name(n.value)
                for target in n.targets:
                    if isinstance(target, ast.Name):
                        vars_found.add(target.id)
                        if c_name:
                            ctor_names[target.id] = c_name
            elif isinstance(n, ast.AnnAssign) and _is_typer_ctor(n.value) and isinstance(n.target, ast.Name):
                vars_found.add(n.target.id)
                c_name = _extract_typer_ctor_name(n.value)
                if c_name:
                    ctor_names[n.target.id] = c_name
        return vars_found, ctor_names

    typer_app_vars, root_ctor_names = (
        _collect_typer_vars(tree) if (typer_module_aliases or typer_class_aliases) else (set(), {})
    )

    # Preserve DLT-2026-049 compatibility: for non-Typer-app files (Click/argparse), only enforce CLI command
    # parity when the contract body declares command sections (===), tables (|===), or backtick command literals.
    if not typer_app_vars and not any(tok in body for tok in ("===", "|===", "`")):
        return empty_res

    def _extract_command_name_from_call(cmd_call: ast.Call, fallback_func_name: str | None) -> str | None:
        hidden = any(
            kw.arg == "hidden" and isinstance(kw.value, ast.Constant) and kw.value.value is True
            for kw in cmd_call.keywords
        )
        if hidden:
            return None
        name = next(
            (
                kw.value.value
                for kw in cmd_call.keywords
                if kw.arg == "name" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str)
            ),
            None,
        )
        if (
            not name
            and cmd_call.args
            and isinstance(cmd_call.args[0], ast.Constant)
            and isinstance(cmd_call.args[0].value, str)
        ):
            name = cmd_call.args[0].value
        if name:
            return name
        if fallback_func_name:
            return fallback_func_name.replace("_", "-")
        return None

    commands: set[str] = set()
    subcommands_by_group: dict[str, set[str]] = {}
    nested_subcommands_by_group: dict[tuple[str, str], set[str]] = {}
    cmd_pos_args: dict[str, list[tuple[str, str | None, bool]]] = {}
    sub_pos_args: dict[tuple[str, ...], list[tuple[str, str | None, bool]]] = {}

    def _scan_module_imports(
        mod_ast: ast.AST,
    ) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
        mod_aliases: dict[str, str] = {}
        sym_imports: dict[str, tuple[str, str]] = {}
        for n_i in ast.walk(mod_ast):
            if isinstance(n_i, ast.ImportFrom):
                full_mod = (n_i.module or "").strip(".")
                for al in n_i.names:
                    local_name = al.asname or al.name
                    cand_submod = f"{full_mod}.{al.name}".strip(".") if full_mod else al.name
                    mod_aliases[local_name] = cand_submod
                    if full_mod:
                        sym_imports[local_name] = (full_mod, al.name)
            elif isinstance(n_i, ast.Import):
                for al in n_i.names:
                    local_name = al.asname or al.name.rsplit(".", 1)[-1]
                    mod_aliases[local_name] = al.name
        return mod_aliases, sym_imports

    sibling_module_aliases, imported_symbol_modules = _scan_module_imports(tree)
    sibling_trees: dict[str, ast.Module] = {}
    consumed_siblings: set[Path] = set()
    root_app_vars: set[str] = set()

    def _get_sibling_tree(mod_ref: str) -> ast.Module | None:
        if not mod_ref:
            return None
        if mod_ref in sibling_trees:
            return sibling_trees[mod_ref]
        mod_clean = mod_ref.strip(".")
        mod_parts = [p for p in mod_clean.split(".") if p]
        if not mod_parts:
            return None
        candidates: list[Path] = []
        search_bases: list[Path] = [cli_file.parent]
        if cli_file.parent.parent != cli_file.parent and cli_file.parent.parent.is_relative_to(cli_repo_root):
            search_bases.append(cli_file.parent.parent)
        search_bases.extend((cli_repo_root / "src", cli_repo_root))
        for i in range(len(mod_parts)):
            rel_sub = Path(*mod_parts[i:])
            for search_base in search_bases:
                candidates.append(search_base / rel_sub.with_suffix(".py"))
                candidates.append(search_base / rel_sub / "__init__.py")
        seen_cands: set[Path] = set()
        for cand_py in candidates:
            if cand_py in seen_cands:
                continue
            seen_cands.add(cand_py)
            if cand_py.is_file() and cand_py.resolve() != cli_file.resolve():
                with contextlib.suppress(OSError, SyntaxError, ValueError):
                    parsed = _parse_python_ast(cand_py.read_text(encoding="utf-8"))
                    _register_typer_aliases(parsed)
                    consumed_siblings.add(cand_py.resolve())
                    sibling_trees[mod_ref] = parsed
                    return parsed
        return None

    if typer_app_vars:

        def _resolve_sub_typer_name(
            call_node: ast.Call,
            sub_var: str | None,
            ctor_names_map: dict[str, str],
            imp_map: dict[str, tuple[str, str]],
            attr_target: tuple[str, str] | None = None,
        ) -> str | None:
            sub_name = next(
                (
                    kw.value.value
                    for kw in call_node.keywords
                    if kw.arg == "name" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str)
                ),
                None,
            )
            if (
                not sub_name
                and len(call_node.args) >= 2
                and isinstance(call_node.args[1], ast.Constant)
                and isinstance(call_node.args[1].value, str)
            ):
                sub_name = call_node.args[1].value
            if not sub_name and attr_target is not None:
                sib_mod_ref, orig_attr = attr_target
                sib_ast = _get_sibling_tree(sib_mod_ref)
                if sib_ast is not None:
                    _, sib_ctors = _collect_typer_vars(sib_ast)
                    sub_name = sib_ctors.get(orig_attr)
            if not sub_name and sub_var:
                sub_name = ctor_names_map.get(sub_var)
                if not sub_name and sub_var in imp_map:
                    sib_mod, orig_var = imp_map[sub_var]
                    sib_ast = _get_sibling_tree(sib_mod)
                    if sib_ast is not None:
                        _, sib_ctors = _collect_typer_vars(sib_ast)
                        sub_name = sib_ctors.get(orig_var)
            return sub_name

        mounted_sub_apps: dict[str, str | None] = {}  # var_name -> group_name (or None if unnamed)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in typer_app_vars
                and node.func.attr == "add_typer"
                and node.args
            ):
                arg0 = node.args[0]
                if isinstance(arg0, ast.Name):
                    sub_var = arg0.id
                    sub_name = _resolve_sub_typer_name(node, sub_var, root_ctor_names, imported_symbol_modules)
                    mounted_sub_apps[sub_var] = sub_name
                elif isinstance(arg0, ast.Attribute) and isinstance(arg0.value, ast.Name):
                    mod_ref = sibling_module_aliases.get(arg0.value.id, arg0.value.id)
                    sub_name = _resolve_sub_typer_name(
                        node, None, root_ctor_names, imported_symbol_modules, attr_target=(mod_ref, arg0.attr)
                    )
                    mounted_sub_apps[f"{arg0.value.id}.{arg0.attr}"] = sub_name

        root_app_vars = typer_app_vars - set(mounted_sub_apps) or (
            {"app"} if "app" in typer_app_vars else typer_app_vars
        )

        def _find_typer_param_call(node: ast.AST | None, attr_name: str = "Argument") -> ast.Call | None:
            if node is None:
                return None
            for child in ast.walk(node):
                if isinstance(child, ast.Call):
                    func_node = child.func
                    if (isinstance(func_node, ast.Attribute) and func_node.attr == attr_name) or (
                        isinstance(func_node, ast.Name) and func_node.id == attr_name
                    ):
                        return child
            return None

        def _is_typer_context_annotation(node: ast.AST | None) -> bool:
            if node is None:
                return False
            for child in ast.walk(node):
                if isinstance(child, ast.Name) and child.id == "Context":
                    return True
                if isinstance(child, ast.Attribute) and child.attr == "Context":
                    return True
            return False

        def _extract_typer_positional_args(
            fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
        ) -> list[tuple[str, str | None, bool]]:
            pos_out: list[tuple[str, str | None, bool]] = []
            args_list = [*fn_node.args.posonlyargs, *fn_node.args.args]
            defaults_list = list(fn_node.args.defaults)
            default_offset = len(args_list) - len(defaults_list)
            param_pairs: list[tuple[ast.arg, ast.expr | None]] = [
                (arg_node, defaults_list[idx_a - default_offset] if idx_a >= default_offset else None)
                for idx_a, arg_node in enumerate(args_list)
            ]
            param_pairs.extend(zip(fn_node.args.kwonlyargs, fn_node.args.kw_defaults, strict=False))
            for arg_node, def_val in param_pairs:
                if arg_node.arg in ("self", "cls") or _is_typer_context_annotation(arg_node.annotation):
                    continue
                arg_call = _find_typer_param_call(def_val, "Argument") if isinstance(def_val, ast.Call) else None
                from_annotation = False
                if arg_call is None:
                    arg_call = _find_typer_param_call(arg_node.annotation, "Argument")
                    from_annotation = arg_call is not None
                if arg_call is None:
                    opt_call = (
                        _find_typer_param_call(def_val, "Option") if isinstance(def_val, ast.Call) else None
                    ) or _find_typer_param_call(arg_node.annotation, "Option")
                    if opt_call is None and def_val is None:
                        pos_out.append((arg_node.arg, None, True))
                    continue
                call_has_default = bool(
                    (
                        arg_call.args
                        and not (isinstance(arg_call.args[0], ast.Constant) and arg_call.args[0].value is Ellipsis)
                    )
                    or any(
                        kw.arg == "default" and not (isinstance(kw.value, ast.Constant) and kw.value.value is Ellipsis)
                        for kw in arg_call.keywords
                    )
                )
                if from_annotation:
                    param_has_default = def_val is not None and not (
                        isinstance(def_val, ast.Constant) and def_val.value is Ellipsis
                    )
                    is_req = not (param_has_default or call_has_default)
                else:
                    is_req = not call_has_default
                metavar_val = next(
                    (
                        kw.value.value
                        for kw in arg_call.keywords
                        if kw.arg == "metavar"
                        and isinstance(kw.value, ast.Constant)
                        and isinstance(kw.value.value, str)
                    ),
                    None,
                )
                pos_out.append((arg_node.arg, metavar_val, is_req))
            return pos_out

        def _collect_commands_from_ast(
            scope_node: ast.AST,
            target_vars: set[str],
            full_module_node: ast.AST | None = None,
            local_imports: dict[str, tuple[str, str]] | None = None,
            local_mod_aliases: dict[str, str] | None = None,
            _visited: set[tuple[int, str]] | None = None,
        ) -> tuple[
            set[str],
            dict[str, set[str]],
            dict[str, list[tuple[str, str | None, bool]]],
            dict[tuple[str, ...], list[tuple[str, str | None, bool]]],
            dict[tuple[str, str], set[str]],
        ]:
            found: set[str] = set()
            sub_found: dict[str, set[str]] = {}
            found_pos: dict[str, list[tuple[str, str | None, bool]]] = {}
            sub_found_pos: dict[tuple[str, ...], list[tuple[str, str | None, bool]]] = {}
            nested_sub_found: dict[tuple[str, str], set[str]] = {}
            search_root = full_module_node or scope_node
            imp_map = local_imports if local_imports is not None else imported_symbol_modules
            mod_alias_map = local_mod_aliases if local_mod_aliases is not None else sibling_module_aliases
            visited = set(_visited) if _visited is not None else set()
            for tv in target_vars:
                visited.add((id(search_root), tv))
            _, scope_ctor_names = _collect_typer_vars(search_root)
            fn_defs_in_scope = {
                n.name: n for n in ast.walk(search_root) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            for node in ast.walk(scope_node):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in target_vars
                    and node.func.attr == "add_typer"
                ):
                    arg0 = node.args[0] if node.args else None
                    child_var = arg0.id if isinstance(arg0, ast.Name) else None
                    attr_target: tuple[str, str] | None = None
                    if isinstance(arg0, ast.Attribute) and isinstance(arg0.value, ast.Name):
                        attr_mod_ref = mod_alias_map.get(arg0.value.id, arg0.value.id)
                        attr_target = (attr_mod_ref, arg0.attr)
                    sub_name = _resolve_sub_typer_name(
                        node, child_var, scope_ctor_names, imp_map, attr_target=attr_target
                    )
                    child_cmds: set[str] = set()
                    grandchild_map: dict[str, set[str]] = {}
                    child_pos: dict[str, list[tuple[str, str | None, bool]]] = {}
                    grandchild_pos: dict[tuple[str, ...], list[tuple[str, str | None, bool]]] = {}
                    if child_var:
                        if (id(search_root), child_var) not in visited:
                            c_cmds, gc_map, c_pos, gc_pos, _ = _collect_commands_from_ast(
                                search_root,
                                {child_var},
                                search_root,
                                imp_map,
                                mod_alias_map,
                                _visited=visited,
                            )
                            child_cmds.update(c_cmds)
                            child_pos.update(c_pos)
                            grandchild_pos.update(gc_pos)
                            for gk, gv in gc_map.items():
                                grandchild_map.setdefault(gk, set()).update(gv)
                        if child_var in imp_map:
                            sib_mod, orig_var = imp_map[child_var]
                            sib_ast = _get_sibling_tree(sib_mod)
                            if sib_ast is not None and (id(sib_ast), orig_var) not in visited:
                                sib_mods, sib_imp = _scan_module_imports(sib_ast)
                                ext_cmds, ext_gc, ext_pos, ext_gc_pos, _ = _collect_commands_from_ast(
                                    sib_ast,
                                    {orig_var},
                                    sib_ast,
                                    sib_imp,
                                    sib_mods,
                                    _visited=visited,
                                )
                                child_cmds.update(ext_cmds)
                                child_pos.update(ext_pos)
                                grandchild_pos.update(ext_gc_pos)
                                for gk, gv in ext_gc.items():
                                    grandchild_map.setdefault(gk, set()).update(gv)
                    elif attr_target is not None:
                        sib_mod, orig_var = attr_target
                        sib_ast = _get_sibling_tree(sib_mod)
                        if sib_ast is not None and (id(sib_ast), orig_var) not in visited:
                            sib_mods, sib_imp = _scan_module_imports(sib_ast)
                            ext_cmds, ext_gc, ext_pos, ext_gc_pos, _ = _collect_commands_from_ast(
                                sib_ast,
                                {orig_var},
                                sib_ast,
                                sib_imp,
                                sib_mods,
                                _visited=visited,
                            )
                            child_cmds.update(ext_cmds)
                            child_pos.update(ext_pos)
                            grandchild_pos.update(ext_gc_pos)
                            for gk, gv in ext_gc.items():
                                grandchild_map.setdefault(gk, set()).update(gv)
                    if sub_name:
                        found.add(sub_name)
                        grp_set = sub_found.setdefault(sub_name, set())
                        grp_set.update(child_cmds)
                        for c_name, p_list in child_pos.items():
                            sub_found_pos[(sub_name, c_name)] = p_list
                        for gc_grp, gc_set in grandchild_map.items():
                            grp_set.update(gc_set)
                            nested_sub_found.setdefault((sub_name, gc_grp), set()).update(gc_set)
                        for gc_key, p_list in grandchild_pos.items():
                            sub_found_pos[(sub_name, *gc_key)] = p_list
                            if (sub_name, gc_key[-1]) not in sub_found_pos:
                                sub_found_pos[(sub_name, gc_key[-1])] = p_list
                    else:
                        # Unnamed add_typer(sub_app) mounts sub_app's commands at the parent level
                        found.update(child_cmds)
                        found_pos.update(child_pos)
                        for gk, gv in grandchild_map.items():
                            sub_found.setdefault(gk, set()).update(gv)
                        sub_found_pos.update(grandchild_pos)
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Call)
                    and isinstance(node.func.func, ast.Attribute)
                    and isinstance(node.func.func.value, ast.Name)
                    and node.func.func.value.id in target_vars
                    and node.func.func.attr == "command"
                ):
                    fn_arg_name = node.args[0].id if node.args and isinstance(node.args[0], ast.Name) else None
                    cmd_name = _extract_command_name_from_call(node.func, fn_arg_name)
                    if cmd_name:
                        found.add(cmd_name)
                        if fn_arg_name and fn_arg_name in fn_defs_in_scope:
                            found_pos[cmd_name] = _extract_typer_positional_args(fn_defs_in_scope[fn_arg_name])
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for dec in node.decorator_list:
                        if (
                            isinstance(dec, ast.Call)
                            and isinstance(dec.func, ast.Attribute)
                            and isinstance(dec.func.value, ast.Name)
                            and dec.func.value.id in target_vars
                            and dec.func.attr == "command"
                        ):
                            cmd_name = _extract_command_name_from_call(dec, node.name)
                            if cmd_name:
                                found.add(cmd_name)
                                found_pos[cmd_name] = _extract_typer_positional_args(node)
                        elif (
                            isinstance(dec, ast.Attribute)
                            and isinstance(dec.value, ast.Name)
                            and dec.value.id in target_vars
                            and dec.attr == "command"
                        ):
                            c_name = node.name.replace("_", "-")
                            found.add(c_name)
                            found_pos[c_name] = _extract_typer_positional_args(node)
            return found, sub_found, found_pos, sub_found_pos, nested_sub_found

        (
            commands,
            subcommands_by_group,
            cmd_pos_args,
            sub_pos_args,
            nested_subcommands_by_group,
        ) = _collect_commands_from_ast(tree, root_app_vars, tree)

        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "register"
                and isinstance(node.func.value, ast.Name)
                and node.args
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id in root_app_vars
            ):
                mod_name = sibling_module_aliases.get(node.func.value.id, node.func.value.id)
                sib_tree = _get_sibling_tree(mod_name)
                if sib_tree is not None:
                    sib_mods_map, sib_imp_map = _scan_module_imports(sib_tree)
                    for sib_node in sib_tree.body:
                        if (
                            isinstance(sib_node, (ast.FunctionDef, ast.AsyncFunctionDef))
                            and sib_node.name == "register"
                        ):
                            sib_params = [*sib_node.args.posonlyargs, *sib_node.args.args]
                            if not sib_params:
                                continue
                            app_param = sib_params[0].arg
                            sib_cmds, sib_subs, sib_c_pos, sib_s_pos, sib_nested = _collect_commands_from_ast(
                                sib_node, {app_param}, sib_tree, sib_imp_map, sib_mods_map
                            )
                            commands.update(sib_cmds)
                            cmd_pos_args.update(sib_c_pos)
                            sub_pos_args.update(sib_s_pos)
                            for g_name, g_cmds in sib_subs.items():
                                subcommands_by_group.setdefault(g_name, set()).update(g_cmds)
                            for nk, nv in sib_nested.items():
                                nested_subcommands_by_group.setdefault(nk, set()).update(nv)
                            # Also check if sibling register() mounts subcommands onto an imported sub-typer (e.g. spec_app.add_typer(component_app, ...))
                            for sub_call in ast.walk(sib_node):
                                if (
                                    isinstance(sub_call, ast.Call)
                                    and isinstance(sub_call.func, ast.Attribute)
                                    and isinstance(sub_call.func.value, ast.Name)
                                    and sub_call.func.attr == "add_typer"
                                ):
                                    parent_var = sub_call.func.value.id
                                    parent_group = mounted_sub_apps.get(parent_var)
                                    if parent_group:
                                        extra_c, extra_sub, extra_c_pos, extra_s_pos, _ = _collect_commands_from_ast(
                                            sib_node, {parent_var}, sib_tree, sib_imp_map, sib_mods_map
                                        )
                                        grp_s = subcommands_by_group.setdefault(parent_group, set())
                                        grp_s.update(extra_c)
                                        for ec_name, ec_pos in extra_c_pos.items():
                                            sub_pos_args[(parent_group, ec_name)] = ec_pos
                                        for es_key, es_pos in extra_s_pos.items():
                                            sub_pos_args[(parent_group, *es_key)] = es_pos
                                            if (parent_group, es_key[-1]) not in sub_pos_args:
                                                sub_pos_args[(parent_group, es_key[-1])] = es_pos
                                        for gc_grp, gc_s in extra_sub.items():
                                            grp_s.update(gc_s)
                                            nested_subcommands_by_group.setdefault(
                                                (parent_group, gc_grp), set()
                                            ).update(gc_s)

        # Resolve declarative lazy Typer command and subcommand registries (e.g. LazyTyperGroup)
        lazy_entries = _extract_lazy_cli_registry_entries(
            tree,
            typer_module_aliases,
            typer_class_aliases,
            click_module_aliases,
            click_group_decorators,
            click_group_classes,
        )
        for lazy_cmd, lazy_mod, lazy_attr in lazy_entries:
            sib_tree = _get_sibling_tree(lazy_mod)
            if sib_tree is None:
                continue
            sib_mods_map, sib_imp_map = _scan_module_imports(sib_tree)
            sib_typer_vars, _ = _collect_typer_vars(sib_tree)
            sib_fn_defs = {n.name: n for n in sib_tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
            if lazy_attr in sib_typer_vars:
                child_cmds, gc_map, child_pos, gc_pos, _ = _collect_commands_from_ast(
                    sib_tree, {lazy_attr}, sib_tree, sib_imp_map, sib_mods_map
                )
                commands.add(lazy_cmd)
                grp_set = subcommands_by_group.setdefault(lazy_cmd, set())
                grp_set.update(child_cmds)
                for c_name, p_list in child_pos.items():
                    sub_pos_args[(lazy_cmd, c_name)] = p_list
                for gc_grp, gc_set in gc_map.items():
                    grp_set.update(gc_set)
                    nested_subcommands_by_group.setdefault((lazy_cmd, gc_grp), set()).update(gc_set)
                for gc_key, p_list in gc_pos.items():
                    sub_pos_args[(lazy_cmd, *gc_key)] = p_list
                    if (lazy_cmd, gc_key[-1]) not in sub_pos_args:
                        sub_pos_args[(lazy_cmd, gc_key[-1])] = p_list
            elif lazy_attr in sib_fn_defs:
                fn_node = sib_fn_defs[lazy_attr]
                app_param = _is_typer_registrar_function(fn_node)
                if app_param is not None:
                    sib_cmds, sib_subs, sib_c_pos, sib_s_pos, sib_nested = _collect_commands_from_ast(
                        fn_node, {app_param}, sib_tree, sib_imp_map, sib_mods_map
                    )
                    if lazy_cmd in sib_cmds:
                        commands.add(lazy_cmd)
                        if lazy_cmd in sib_c_pos:
                            cmd_pos_args[lazy_cmd] = sib_c_pos[lazy_cmd]
                        if lazy_cmd in sib_subs:
                            subcommands_by_group.setdefault(lazy_cmd, set()).update(sib_subs[lazy_cmd])
                    else:
                        commands.update(sib_cmds)
                        cmd_pos_args.update(sib_c_pos)
                        for g_name, g_cmds in sib_subs.items():
                            subcommands_by_group.setdefault(g_name, set()).update(g_cmds)
                    for sk, sv in sib_s_pos.items():
                        if lazy_cmd not in sib_cmds or sk[0] == lazy_cmd:
                            sub_pos_args[sk] = sv
                    for nk, nv in sib_nested.items():
                        if lazy_cmd not in sib_cmds or nk[0] == lazy_cmd:
                            nested_subcommands_by_group.setdefault(nk, set()).update(nv)
                else:
                    commands.add(lazy_cmd)
                    cmd_pos_args[lazy_cmd] = _extract_typer_positional_args(fn_node)

    # Click CLI extraction (@click.group / @click.command / @<group>.group / @<group>.command / <group>.add_command)
    if not commands and (
        click_module_aliases
        or click_group_decorators
        or click_cmd_decorators
        or click_group_classes
        or click_cmd_classes
    ):
        root_click_groups: set[str] = set()
        sub_click_groups: dict[str, str] = {}  # func_name -> group_command_name
        standalone_click_funcs: dict[str, str] = {}  # func_name -> default_command_name
        hidden_click_funcs: set[str] = set()

        def _is_click_group_ctor(call_node: ast.AST | None) -> bool:
            if not isinstance(call_node, ast.Call):
                return False
            fn = call_node.func
            if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
                return fn.value.id in click_module_aliases and fn.attr in ("Group", "MultiCommand")
            if isinstance(fn, ast.Name):
                return fn.id in click_group_classes
            return False

        def _is_click_cmd_ctor(call_node: ast.AST | None) -> bool:
            if not isinstance(call_node, ast.Call):
                return False
            fn = call_node.func
            if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
                return fn.value.id in click_module_aliases and fn.attr == "Command"
            if isinstance(fn, ast.Name):
                return fn.id in click_cmd_classes
            return False

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    dec_call = dec if isinstance(dec, ast.Call) else None
                    dec_target = dec_call.func if dec_call else dec
                    is_root_grp = (
                        isinstance(dec_target, ast.Attribute)
                        and isinstance(dec_target.value, ast.Name)
                        and dec_target.value.id in click_module_aliases
                        and dec_target.attr == "group"
                    ) or (isinstance(dec_target, ast.Name) and dec_target.id in click_group_decorators)
                    if is_root_grp:
                        grp_cmd = (
                            _extract_command_name_from_call(dec_call, node.name)
                            if dec_call
                            else node.name.replace("_", "-")
                        )
                        if grp_cmd:
                            root_click_groups.add(node.name)
                            standalone_click_funcs[node.name] = grp_cmd
                        else:
                            hidden_click_funcs.add(node.name)
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                if _is_click_group_ctor(node.value):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            grp_cmd = _extract_command_name_from_call(node.value, target.id)
                            if grp_cmd:
                                root_click_groups.add(target.id)
                                standalone_click_funcs[target.id] = grp_cmd
                            else:
                                hidden_click_funcs.add(target.id)
                elif _is_click_cmd_ctor(node.value):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            cmd_lbl = _extract_command_name_from_call(node.value, target.id)
                            if cmd_lbl:
                                standalone_click_funcs[target.id] = cmd_lbl
                            else:
                                hidden_click_funcs.add(target.id)
            elif (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.value, ast.Call)
                and isinstance(node.target, ast.Name)
            ):
                if _is_click_group_ctor(node.value):
                    grp_cmd = _extract_command_name_from_call(node.value, node.target.id)
                    if grp_cmd:
                        root_click_groups.add(node.target.id)
                        standalone_click_funcs[node.target.id] = grp_cmd
                    else:
                        hidden_click_funcs.add(node.target.id)
                elif _is_click_cmd_ctor(node.value):
                    cmd_lbl = _extract_command_name_from_call(node.value, node.target.id)
                    if cmd_lbl:
                        standalone_click_funcs[node.target.id] = cmd_lbl
                    else:
                        hidden_click_funcs.add(node.target.id)

        def _resolve_click_sibling_arg(
            first_arg: ast.expr,
        ) -> tuple[bool, bool, str | None, bool, set[str], dict[str, set[str]], str | None]:
            """Resolve an imported Click command/group expression to sibling details plus original attr name."""
            sib_target: tuple[str, str] | None = None
            if isinstance(first_arg, ast.Name) and first_arg.id in imported_symbol_modules:
                sib_target = imported_symbol_modules[first_arg.id]
            elif isinstance(first_arg, ast.Attribute):
                sib_target = _extract_dotted_module_attr(first_arg, sibling_module_aliases)
            if sib_target is None:
                return False, False, None, False, set(), {}, None
            sib_mod, orig_attr = sib_target
            sib_ast = _get_sibling_tree(sib_mod)
            if sib_ast is None:
                return False, False, None, False, set(), {}, orig_attr
            is_valid, is_grp, decl_name, is_hidden, direct_subs, nested_subs = _extract_click_sibling_details(
                sib_ast,
                orig_attr,
                _extract_command_name_from_call,
                get_sibling_tree_fn=_get_sibling_tree,
                scan_imports_fn=_scan_module_imports,
            )
            return is_valid, is_grp, decl_name, is_hidden, direct_subs, nested_subs, orig_attr

        def _mount_click_group_subcommands(
            parent_grp: str,
            grp_cmd: str,
            direct_subs: set[str],
            nested_subs: dict[str, set[str]],
        ) -> None:
            if parent_grp in sub_click_groups:
                parent_g_name = sub_click_groups[parent_grp]
                subcommands_by_group.setdefault(parent_g_name, set()).add(grp_cmd)
                if direct_subs:
                    subcommands_by_group.setdefault(parent_g_name, set()).update(direct_subs)
                    nested_subcommands_by_group.setdefault((parent_g_name, grp_cmd), set()).update(direct_subs)
                for gc_set in nested_subs.values():
                    subcommands_by_group.setdefault(parent_g_name, set()).update(gc_set)
                    nested_subcommands_by_group.setdefault((parent_g_name, grp_cmd), set()).update(gc_set)
            else:
                commands.add(grp_cmd)
                if direct_subs:
                    subcommands_by_group.setdefault(grp_cmd, set()).update(direct_subs)
                for gc_grp, gc_set in nested_subs.items():
                    nested_subcommands_by_group.setdefault((grp_cmd, gc_grp), set()).update(gc_set)
                    subcommands_by_group.setdefault(grp_cmd, set()).update(gc_set)

        # Iteratively discover nested @<group>.group() definitions and <group>.add_command(<sub_group>) mounts
        resolved_sibling_add_cmds: set[int] = set()
        changed = True
        while changed:
            changed = False
            known_groups = root_click_groups | set(sub_click_groups)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name not in known_groups:
                    for dec in node.decorator_list:
                        dec_call = dec if isinstance(dec, ast.Call) else None
                        dec_target = dec_call.func if dec_call else dec
                        if (
                            isinstance(dec_target, ast.Attribute)
                            and isinstance(dec_target.value, ast.Name)
                            and dec_target.value.id in known_groups
                            and dec_target.attr == "group"
                        ):
                            grp_cmd = (
                                _extract_command_name_from_call(dec_call, node.name)
                                if dec_call
                                else node.name.replace("_", "-")
                            )
                            if grp_cmd:
                                sub_click_groups[node.name] = grp_cmd
                                parent_grp = dec_target.value.id
                                if parent_grp in sub_click_groups:
                                    subcommands_by_group.setdefault(sub_click_groups[parent_grp], set()).add(grp_cmd)
                                else:
                                    commands.add(grp_cmd)
                                changed = True
                            else:
                                hidden_click_funcs.add(node.name)
                elif (
                    isinstance(node, ast.Call)
                    and id(node) not in resolved_sibling_add_cmds
                    and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in known_groups
                    and node.func.attr == "add_command"
                    and node.args
                ):
                    parent_grp = node.func.value.id
                    first_arg = node.args[0]
                    explicit_name = _extract_add_command_explicit_name(node)
                    if isinstance(first_arg, ast.Name) and first_arg.id in hidden_click_funcs:
                        resolved_sibling_add_cmds.add(id(node))
                        continue
                    if isinstance(first_arg, ast.Name) and first_arg.id in root_click_groups:
                        target_var = first_arg.id
                        grp_cmd = (
                            explicit_name or standalone_click_funcs.get(target_var) or target_var.replace("_", "-")
                        )
                        root_click_groups.discard(target_var)
                        sub_click_groups[target_var] = grp_cmd
                        if parent_grp in sub_click_groups:
                            subcommands_by_group.setdefault(sub_click_groups[parent_grp], set()).add(grp_cmd)
                        else:
                            commands.add(grp_cmd)
                        changed = True
                    elif not (
                        isinstance(first_arg, ast.Name)
                        and (
                            first_arg.id in standalone_click_funcs
                            or first_arg.id in known_groups
                            or first_arg.id in hidden_click_funcs
                        )
                    ):
                        is_valid, is_grp, decl_name, is_hidden, direct_subs, nested_subs, orig_attr = (
                            _resolve_click_sibling_arg(first_arg)
                        )
                        if is_valid and is_grp:
                            resolved_sibling_add_cmds.add(id(node))
                            if is_hidden:
                                continue
                            fallback_attr = orig_attr or (first_arg.id if isinstance(first_arg, ast.Name) else "")
                            grp_cmd = explicit_name or decl_name or fallback_attr.replace("_", "-")
                            if grp_cmd:
                                if isinstance(first_arg, ast.Name) and first_arg.id not in sub_click_groups:
                                    sub_click_groups[first_arg.id] = grp_cmd
                                    changed = True
                                _mount_click_group_subcommands(parent_grp, grp_cmd, direct_subs, nested_subs)

        all_click_groups = root_click_groups | set(sub_click_groups)

        # Collect @click.command / @<group>.command functions
        decorated_Group_cmds: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    dec_call = dec if isinstance(dec, ast.Call) else None
                    dec_target = dec_call.func if dec_call else dec
                    is_Group_cmd = (
                        isinstance(dec_target, ast.Attribute)
                        and isinstance(dec_target.value, ast.Name)
                        and dec_target.value.id in all_click_groups
                        and dec_target.attr == "command"
                    )
                    is_standalone_cmd = (
                        isinstance(dec_target, ast.Attribute)
                        and isinstance(dec_target.value, ast.Name)
                        and dec_target.value.id in click_module_aliases
                        and dec_target.attr == "command"
                    ) or (isinstance(dec_target, ast.Name) and dec_target.id in click_cmd_decorators)
                    if is_Group_cmd or (is_standalone_cmd and node.name not in all_click_groups):
                        cmd_name = (
                            _extract_command_name_from_call(dec_call, node.name)
                            if dec_call
                            else node.name.replace("_", "-")
                        )
                        if cmd_name:
                            standalone_click_funcs[node.name] = cmd_name
                            if is_Group_cmd:
                                decorated_Group_cmds.add(node.name)
                                parent_grp = dec_target.value.id  # type: ignore[union-attr]
                                if parent_grp in sub_click_groups:
                                    subcommands_by_group.setdefault(sub_click_groups[parent_grp], set()).add(cmd_name)
                                else:
                                    commands.add(cmd_name)
                        else:
                            hidden_click_funcs.add(node.name)

        # Inspect <group>.add_command(cmd_obj, name=...) calls (including imported sibling commands & groups)
        mounted_via_add_cmd: set[str] = set()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in hidden_click_funcs
                and node.func.attr == "add_command"
                and node.args
                and isinstance(node.args[0], ast.Name)
            ):
                mounted_via_add_cmd.add(node.args[0].id)
                continue
            if (
                isinstance(node, ast.Call)
                and id(node) not in resolved_sibling_add_cmds
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in all_click_groups
                and node.func.attr == "add_command"
                and node.args
            ):
                parent_grp = node.func.value.id
                explicit_name = _extract_add_command_explicit_name(node)
                first_arg = node.args[0]
                if isinstance(first_arg, ast.Name) and first_arg.id in hidden_click_funcs:
                    mounted_via_add_cmd.add(first_arg.id)
                    continue
                is_local_symbol = isinstance(first_arg, ast.Name) and (
                    first_arg.id in standalone_click_funcs or first_arg.id in all_click_groups
                )
                if not is_local_symbol:
                    is_valid, is_grp, decl_name, is_hidden, direct_subs, nested_subs, orig_attr = (
                        _resolve_click_sibling_arg(first_arg)
                    )
                    if is_valid:
                        if isinstance(first_arg, ast.Name):
                            mounted_via_add_cmd.add(first_arg.id)
                        if is_hidden:
                            continue
                        fallback_attr = orig_attr or (first_arg.id if isinstance(first_arg, ast.Name) else "")
                        resolved_name = explicit_name or decl_name or fallback_attr.replace("_", "-")
                        if resolved_name:
                            if is_grp:
                                _mount_click_group_subcommands(parent_grp, resolved_name, direct_subs, nested_subs)
                            elif parent_grp in sub_click_groups:
                                subcommands_by_group.setdefault(sub_click_groups[parent_grp], set()).add(resolved_name)
                            else:
                                commands.add(resolved_name)
                        continue
                if isinstance(first_arg, ast.Name):
                    target_var = first_arg.id
                    mounted_via_add_cmd.add(target_var)
                    resolved_name = (
                        explicit_name or standalone_click_funcs.get(target_var) or target_var.replace("_", "-")
                    )
                    if resolved_name:
                        if target_var in root_click_groups:
                            root_click_groups.discard(target_var)
                            sub_click_groups[target_var] = resolved_name
                        if parent_grp in sub_click_groups:
                            subcommands_by_group.setdefault(sub_click_groups[parent_grp], set()).add(resolved_name)
                        else:
                            commands.add(resolved_name)
                elif explicit_name:
                    if parent_grp in sub_click_groups:
                        subcommands_by_group.setdefault(sub_click_groups[parent_grp], set()).add(explicit_name)
                    else:
                        commands.add(explicit_name)

        # Include standalone @click.command functions when not mounted via add_command
        for fn_name, cmd_name in standalone_click_funcs.items():
            if (
                fn_name not in all_click_groups
                and fn_name not in decorated_Group_cmds
                and fn_name not in mounted_via_add_cmd
            ):
                commands.add(cmd_name)

        # Resolve declarative lazy Click subcommand registries (e.g. click.Group subclass or @click.group(cls=..., lazy_subcommands=...))
        click_lazy_entries = _extract_lazy_cli_registry_entries(
            tree,
            typer_module_aliases,
            typer_class_aliases,
            click_module_aliases,
            click_group_decorators,
            click_group_classes,
        )
        for lazy_cmd, lazy_mod, lazy_attr in click_lazy_entries:
            sib_tree = _get_sibling_tree(lazy_mod)
            if sib_tree is None:
                continue
            is_valid_click, direct_subs, nested_subs = _extract_click_sibling_model(
                sib_tree, lazy_attr, _extract_command_name_from_call
            )
            if not is_valid_click:
                continue
            commands.add(lazy_cmd)
            if direct_subs:
                subcommands_by_group.setdefault(lazy_cmd, set()).update(direct_subs)
            for gc_grp, gc_set in nested_subs.items():
                nested_subcommands_by_group.setdefault((lazy_cmd, gc_grp), set()).update(gc_set)

    # argparse CLI extraction (subparsers.add_parser("cmd"))
    if not commands and has_argparse:
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_parser"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                commands.add(node.args[0].value)

    return (
        commands,
        subcommands_by_group,
        nested_subcommands_by_group,
        cmd_pos_args,
        sub_pos_args,
        consumed_siblings,
        root_app_vars,
    )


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
        if not re.search(rf"(?:`|\b){re.escape(cmd_name)}\b", clean_body):
            report.broken_references.append(
                f"Contract drift in {doc.file_path.name}: CLI command '{cmd_name}' defined in '{cli_label}' is not documented in contract '{doc.doc_id}'"
            )

    def _parse_doc_positional_placeholders(sig_expr: str, cmd_token: str) -> list[tuple[str, bool]]:
        """Extract (placeholder_name, is_required) after cmd_token, stripping [--opt ...] and --opt <val>."""
        cleaned = re.sub(r"\[-[^\]]*\]", " ", sig_expr)
        toks = cleaned.strip().split()
        if cmd_token in toks:
            toks = toks[toks.index(cmd_token) + 1 :]
        out: list[tuple[str, bool]] = []
        idx_t = 0
        while idx_t < len(toks):
            t = toks[idx_t]
            if t.startswith("-"):
                if (
                    idx_t + 1 < len(toks)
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
                inner = t_clean[1:-1].rstrip(".").strip()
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

    # 2. Reverse verification (Spec -> Code) & Subcommand verification (DLT-2026-082, DLT-2026-114)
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
        resolved_cmd: str | None = None
        matched_cand_expr = candidates[0]
        for cand_expr in candidates:
            tokens = cand_expr.strip().split()
            if not tokens:
                continue
            tok = tokens[0]
            if len(tokens) >= 2 and tok not in commands and not tokens[1].startswith(("[", "<", "{")):
                tok = tokens[1]
            if tok.startswith(("-", "[", "<", "{")) or any(ch in tok for ch in ("*", "|", ".", "/")):
                continue
            resolved_cmd = tok
            matched_cand_expr = cand_expr
            if tok in commands:
                break

        if resolved_cmd and resolved_cmd not in commands:
            report.broken_references.append(
                f"Contract drift in {doc.file_path.name}: documented CLI command '{resolved_cmd}' in contract '{doc.doc_id}' does not exist in '{cli_label}'"
            )
        elif resolved_cmd and resolved_cmd in cmd_pos_args and resolved_cmd not in subcommands_by_group:
            doc_pos_top = _parse_doc_positional_placeholders(matched_cand_expr, resolved_cmd)
            _verify_positional_parity(resolved_cmd, doc_pos_top, cmd_pos_args[resolved_cmd])
        elif resolved_cmd and resolved_cmd in subcommands_by_group and "Sub-commands" in sec_body:
            expected_subs = subcommands_by_group[resolved_cmd]
            for sub_cmd in sorted(expected_subs):
                if not re.search(rf"(?:`|\b){re.escape(sub_cmd)}\b", sec_body):
                    report.broken_references.append(
                        f"Contract drift in {doc.file_path.name}: CLI subcommand '{resolved_cmd} {sub_cmd}' is not documented under '{resolved_cmd}' in contract '{doc.doc_id}'"
                    )
            sub_sec_m = re.search(
                r"\*\s+\*\*Sub-commands\*\*\s*:(.*?)(?=^\*\s+\*\*|^={2,}\s+|\Z)",
                sec_body,
                re.MULTILINE | re.DOTALL,
            )
            sub_bullets_text = sub_sec_m.group(1) if sub_sec_m else sec_body
            for bullet_m in re.finditer(
                r"^\s*-\s+`([^`]+)`",
                sub_bullets_text,
                re.MULTILINE,
            ):
                raw_bullet_sig = bullet_m.group(1).strip()
                bullet_tokens = [
                    t
                    for t in raw_bullet_sig.split()
                    if not t.startswith(("-", "[", "<", "{")) and not any(ch in t for ch in ("*", "|", ".", "/"))
                ]
                if not bullet_tokens:
                    continue
                if resolved_cmd in bullet_tokens:
                    rc_idx = bullet_tokens.index(resolved_cmd)
                    if rc_idx + 1 < len(bullet_tokens):
                        doc_sub = bullet_tokens[rc_idx + 1]
                    else:
                        continue
                else:
                    rc_idx = -1
                    doc_sub = bullet_tokens[0]
                if not re.match(r"^[a-zA-Z][a-zA-Z0-9_-]*$", doc_sub):
                    continue
                nested_leaf: str | None = None
                if (
                    (resolved_cmd, doc_sub) in nested_subcommands_by_group
                    and rc_idx >= 0
                    and rc_idx + 2 < len(bullet_tokens)
                    and re.match(r"^[a-zA-Z][a-zA-Z0-9_-]*$", bullet_tokens[rc_idx + 2])
                ):
                    nested_leaf = bullet_tokens[rc_idx + 2]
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
    """Verify bidirectional CLI command parity across Typer (including sub-apps), Click, and argparse entrypoints (DLT-2026-082)."""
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

    agg_commands: set[str] = set()
    agg_subs: dict[str, set[str]] = {}
    agg_nested: dict[tuple[str, str], set[str]] = {}
    agg_cmd_pos: dict[str, list[tuple[str, str | None, bool]]] = {}
    agg_sub_pos: dict[tuple[str, ...], list[tuple[str, str | None, bool]]] = {}
    known_root_vars: set[str] = set()

    for pf, cmds, subs, nested, c_pos, s_pos, _consumed, root_vars in per_file_results:
        if pf.resolve() in all_consumed:
            continue
        known_root_vars.update(root_vars)
        agg_commands.update(cmds)
        for gk, gv in subs.items():
            agg_subs.setdefault(gk, set()).update(gv)
        for nk, nv in nested.items():
            agg_nested.setdefault(nk, set()).update(nv)
        for ck, cv in c_pos.items():
            agg_cmd_pos.setdefault(ck, cv)
        for sk, sv in s_pos.items():
            agg_sub_pos.setdefault(sk, sv)

    # Also harvest side-effect `@imported_app.command(...)` decorators in sibling modules that import a root Typer app
    if known_root_vars:
        for pf in ordered_files:
            if pf.resolve() in all_consumed:
                continue
            try:
                src = pf.read_text(encoding="utf-8", errors="replace")
                mod_tree = _parse_python_ast(src)
            except (OSError, SyntaxError, ValueError):
                continue
            has_local_typer = "Typer(" in src
            if has_local_typer:
                continue
            local_aliases: set[str] = set()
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
                            agg_commands.add(explicit or node.name.replace("_", "-"))
                        elif (
                            isinstance(dec, ast.Attribute)
                            and isinstance(dec.value, ast.Name)
                            and dec.value.id in local_aliases
                            and dec.attr == "command"
                        ):
                            agg_commands.add(node.name.replace("_", "-"))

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
