"""Lazy CLI registry inspection and Click sibling command extraction helpers."""

from __future__ import annotations

import ast
import re
from typing import Any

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

    lazy_class_names = {c.name for c in lazy_classes} | click_group_classes
    for node in ast.walk(mod_ast):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        has_cls_kw = any(kw.arg == "cls" for kw in node.keywords)
        is_direct_lazy_ctor = (isinstance(fn, ast.Name) and fn.id in lazy_class_names) or (
            isinstance(fn, ast.Attribute) and fn.attr in lazy_class_names
        )
        if is_direct_lazy_ctor:
            lazy_calls.append(node)
        elif has_cls_kw:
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
            elif isinstance(child, (ast.Assign, ast.AnnAssign)) and isinstance(child.value, ast.Dict):
                dict_nodes.append(child.value)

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
            if isinstance(v_node, ast.Constant) and isinstance(v_node.value, str):
                raw_val = v_node.value.strip()
                if ":" in raw_val:
                    raw_mod, raw_attr = raw_val.split(":", 1)
                    mod_path, attr_name = raw_mod.strip(), raw_attr.strip()
                elif "." in raw_val:
                    raw_mod, raw_attr = raw_val.rsplit(".", 1)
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

    def _fetch_sib_tree(mod_ref: str) -> ast.Module | None:
        if get_sibling_tree_fn is None:
            return None
        try:
            return get_sibling_tree_fn(mod_ref, from_tree=sib_ast)
        except TypeError:
            return get_sibling_tree_fn(mod_ref)

    if not target_is_click:
        if get_sibling_tree_fn is not None and target_attr in sib_imps:
            re_mod, re_attr = sib_imps[target_attr]
            re_ast = _fetch_sib_tree(re_mod)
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
            elif (
                isinstance(n, ast.Call)
                and id(n) not in handled_add_calls
                and isinstance(n.func, ast.Attribute)
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id in known
                and n.func.attr == "add_command"
                and (arg0 := _extract_first_or_kw_arg(n, "cmd")) is not None
            ):
                handled_add_calls.add(id(n))
                parent_id = n.func.value.id
                explicit_name = _extract_add_command_explicit_name(n)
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
                        c_ast = _fetch_sib_tree(c_mod)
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
                        for gc_set in child_nested.values():
                            nested_subs.setdefault(sub_lbl, set()).update(gc_set)
                    else:
                        p_grp_name = nested_groups[parent_id]
                        nested_subs.setdefault(p_grp_name, set()).add(sub_lbl)
                        if child_direct:
                            nested_subs.setdefault(p_grp_name, set()).update(child_direct)

    return True, True, target_declared_name, target_is_hidden, direct_subs, nested_subs


def _extract_click_sibling_model(
    sib_ast: ast.Module,
    target_attr: str,
    extract_cmd_name_fn: Any,
    *,
    get_sibling_tree_fn: Any | None = None,
    scan_imports_fn: Any | None = None,
) -> tuple[bool, set[str], dict[str, set[str]]]:
    """Verify ``target_attr`` is a Click command/group in ``sib_ast`` and collect its subcommands/nested groups."""
    is_valid, _is_grp, _decl, is_hidden, direct_subs, nested_subs = _extract_click_sibling_details(
        sib_ast,
        target_attr,
        extract_cmd_name_fn,
        get_sibling_tree_fn=get_sibling_tree_fn,
        scan_imports_fn=scan_imports_fn,
    )
    if not is_valid or is_hidden:
        return False, set(), {}
    return True, direct_subs, nested_subs


def _extract_first_or_kw_arg(call_node: ast.Call, kw_name: str) -> ast.expr | None:
    """Return ``call_node.args[0]`` if present, else the value of keyword argument ``kw_name``."""
    if call_node.args:
        return call_node.args[0]
    for kw in call_node.keywords:
        if kw.arg == kw_name:
            return kw.value
    return None


def _extract_argparse_cli_commands(
    tree: ast.Module,
) -> tuple[set[str], dict[str, set[str]], dict[tuple[str, str], set[str]]]:
    """Extract hierarchical argparse subparsers (including ``aliases=[...]`` and nested ``add_subparsers``)."""
    commands: set[str] = set()
    subcommands_by_group: dict[str, set[str]] = {}
    nested_subcommands_by_group: dict[tuple[str, str], set[str]] = {}

    parser_chains: dict[str, list[tuple[str, ...]]] = {}
    subparsers_parent: dict[str, str] = {}

    def _assign_var(stmt: ast.AST) -> tuple[str | None, ast.Call | None]:
        if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call) and len(stmt.targets) == 1:
            if isinstance(stmt.targets[0], ast.Name):
                return stmt.targets[0].id, stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.value, ast.Call) and isinstance(stmt.target, ast.Name):
            return stmt.target.id, stmt.value
        return None, None

    def _add_parser_names(call: ast.Call) -> list[str]:
        names: list[str] = []
        primary: str | None = None
        if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
            primary = call.args[0].value.strip()
        else:
            for kw in call.keywords:
                if kw.arg == "name" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    primary = kw.value.value.strip()
                    break
        if primary:
            names.append(primary)
        for kw in call.keywords:
            if kw.arg == "aliases" and isinstance(kw.value, (ast.List, ast.Tuple, ast.Set)):
                for elt in kw.value.elts:
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str) and elt.value.strip():
                        names.append(elt.value.strip())
        return list(dict.fromkeys(names))

    # Pass 1: record add_subparsers() bindings (sub_var -> owner_parser_var)
    for node in ast.walk(tree):
        var_name, call = _assign_var(node)
        if (
            var_name
            and call is not None
            and isinstance(call.func, ast.Attribute)
            and call.func.attr == "add_subparsers"
            and isinstance(call.func.value, ast.Name)
        ):
            subparsers_parent[var_name] = call.func.value.id

    # Pass 2: collect add_parser() calls (assigned and unassigned) in source order
    add_parser_calls: list[tuple[str | None, ast.Call]] = []
    assigned_call_ids: set[int] = set()
    for node in ast.walk(tree):
        var_name, call = _assign_var(node)
        if var_name and call is not None and isinstance(call.func, ast.Attribute) and call.func.attr == "add_parser":
            assigned_call_ids.add(id(call))
            add_parser_calls.append((var_name, call))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and id(node) not in assigned_call_ids
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_parser"
        ):
            add_parser_calls.append((None, node))

    def _record_chain(chain: tuple[str, ...]) -> None:
        if len(chain) == 1:
            commands.add(chain[0])
        elif len(chain) == 2:
            commands.add(chain[0])
            subcommands_by_group.setdefault(chain[0], set()).add(chain[1])
        elif len(chain) >= 3:
            commands.add(chain[0])
            subcommands_by_group.setdefault(chain[0], set()).add(chain[1])
            nested_subcommands_by_group.setdefault((chain[0], chain[1]), set()).add(chain[2])

    # Fixed-point resolution across nested parser -> subparsers -> child_parser chains
    resolved_calls: set[int] = set()
    for _ in range(len(add_parser_calls) + 2):
        progressed = False
        for target_var, call in add_parser_calls:
            if id(call) in resolved_calls:
                continue
            names = _add_parser_names(call)
            if not names:
                resolved_calls.add(id(call))
                continue
            sp_var = (
                call.func.value.id
                if isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name)
                else None
            )
            owner_parser = subparsers_parent.get(sp_var) if sp_var else None
            if owner_parser and owner_parser in parser_chains:
                parent_chains = parser_chains[owner_parser]
                new_chains: list[tuple[str, ...]] = []
                for pc in parent_chains:
                    for nm in names:
                        ch = (*pc, nm)
                        _record_chain(ch)
                        new_chains.append(ch)
                if target_var:
                    parser_chains.setdefault(target_var, []).extend(new_chains)
                resolved_calls.add(id(call))
                progressed = True
            elif owner_parser is None or owner_parser not in {tv for tv, _ in add_parser_calls if tv}:
                new_chains = [(nm,) for nm in names]
                for ch in new_chains:
                    _record_chain(ch)
                if target_var:
                    parser_chains.setdefault(target_var, []).extend(new_chains)
                resolved_calls.add(id(call))
                progressed = True
        if not progressed:
            break

    return commands, subcommands_by_group, nested_subcommands_by_group


def _find_typer_param_call(
    node: ast.AST | None,
    attr_name: str | set[str] | frozenset[str] = "Argument",
) -> ast.Call | None:
    """Locate a ``typer.Argument(...)`` or ``typer.Option(...)`` (or aliased) call inside a default or annotation AST."""
    if node is None:
        return None
    names = {attr_name} if isinstance(attr_name, str) else attr_name
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            func_node = child.func
            if (isinstance(func_node, ast.Attribute) and func_node.attr in names) or (
                isinstance(func_node, ast.Name) and func_node.id in names
            ):
                return child
    return None


def _is_typer_context_annotation(node: ast.AST | None) -> bool:
    """Return True if a parameter annotation references ``typer.Context`` / ``Context`` (including stringified annotations)."""
    if node is None:
        return False
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and child.id == "Context":
            return True
        if isinstance(child, ast.Attribute) and child.attr == "Context":
            return True
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            val = child.value.strip().strip("'\"")
            if val == "Context" or val.endswith(".Context"):
                return True
    return False


def _extract_typer_positional_args(
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    option_aliases: set[str] | None = None,
    argument_aliases: set[str] | None = None,
) -> list[tuple[str, str | None, bool]]:
    """Extract ``(param_name, metavar, is_required)`` positional argument specs for a Typer command handler."""
    arg_names = {"Argument"} | (argument_aliases or set())
    opt_names = {"Option"} | (option_aliases or set())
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
        arg_call = _find_typer_param_call(def_val, arg_names) if isinstance(def_val, ast.Call) else None
        from_annotation = False
        if arg_call is None:
            arg_call = _find_typer_param_call(arg_node.annotation, arg_names)
            from_annotation = arg_call is not None
        if arg_call is None:
            opt_call = (
                _find_typer_param_call(def_val, opt_names) if isinstance(def_val, ast.Call) else None
            ) or _find_typer_param_call(arg_node.annotation, opt_names)
            if opt_call is None and def_val is None:
                pos_out.append((arg_node.arg, None, True))
            continue
        call_has_default = bool(
            (arg_call.args and not (isinstance(arg_call.args[0], ast.Constant) and arg_call.args[0].value is Ellipsis))
            or any(
                (kw.arg == "default" and not (isinstance(kw.value, ast.Constant) and kw.value.value is Ellipsis))
                or (kw.arg == "default_factory" and not (isinstance(kw.value, ast.Constant) and kw.value.value is None))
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
                if kw.arg == "metavar" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str)
            ),
            None,
        )
        pos_out.append((arg_node.arg, metavar_val, is_req))
    return pos_out
