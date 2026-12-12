"""Python AST CLI command extractor across Typer, Click, and argparse entrypoints."""

from __future__ import annotations

import ast
import contextlib
from pathlib import Path

from eidos.core.index.ast.preprocess import _parse_python_ast
from eidos.core.spec.contracts.cli_lazy import (
    _extract_add_command_explicit_name,
    _extract_click_sibling_details,
    _extract_click_sibling_model,
    _extract_dotted_module_attr,
    _extract_lazy_cli_registry_entries,
    _is_typer_registrar_function,
)
from eidos.core.workspace.project import resolve_spec_and_repo_roots

_PythonCliModel = tuple[
    set[str],
    dict[str, set[str]],
    dict[tuple[str, str], set[str]],
    dict[str, list[tuple[str, str | None, bool]]],
    dict[tuple[str, ...], list[tuple[str, str | None, bool]]],
    set[Path],
    set[str],
]


def _extract_command_name_from_call(cmd_call: ast.Call, fallback_func_name: str | None) -> str | None:
    """Resolve an explicit command name or normalized fallback from a Typer/Click decorator call."""
    hidden = any(
        kw.arg == "hidden" and isinstance(kw.value, ast.Constant) and kw.value.value is True for kw in cmd_call.keywords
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


def _scan_module_imports(
    mod_ast: ast.AST,
) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """Return ``(module_aliases, imported_symbol_modules)`` from all import statements in ``mod_ast``."""
    mod_aliases: dict[str, str] = {}
    sym_imports: dict[str, tuple[str, str]] = {}
    for n_i in ast.walk(mod_ast):
        if isinstance(n_i, ast.ImportFrom):
            prefix = "." * n_i.level if n_i.level > 0 else ""
            full_mod = (n_i.module or "").strip(".")
            qualified_mod = f"{prefix}{full_mod}"
            for al in n_i.names:
                local_name = al.asname or al.name
                cand_submod = f"{qualified_mod}.{al.name}" if full_mod else f"{prefix}{al.name}"
                mod_aliases[local_name] = cand_submod
                if full_mod:
                    sym_imports[local_name] = (qualified_mod, al.name)
                elif prefix:
                    sym_imports[local_name] = (cand_submod, al.name)
        elif isinstance(n_i, ast.Import):
            for al in n_i.names:
                if al.asname:
                    mod_aliases[al.asname] = al.name
                else:
                    top_name = al.name.split(".", 1)[0]
                    mod_aliases[top_name] = top_name
    return mod_aliases, sym_imports


def _find_typer_param_call(node: ast.AST | None, attr_name: str = "Argument") -> ast.Call | None:
    """Locate a ``typer.Argument(...)`` or ``typer.Option(...)`` call inside a default or annotation AST."""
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
    """Return True if a parameter annotation references ``typer.Context`` / ``Context``."""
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
    """Extract ``(param_name, metavar, is_required)`` positional argument specs for a Typer command handler."""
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
            (arg_call.args and not (isinstance(arg_call.args[0], ast.Constant) and arg_call.args[0].value is Ellipsis))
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
                if kw.arg == "metavar" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str)
            ),
            None,
        )
        pos_out.append((arg_node.arg, metavar_val, is_req))
    return pos_out


class _PythonCliExtractor:
    """Stateful AST extractor for Typer, Click, and argparse Python CLI command hierarchies."""

    def __init__(self, cli_file: Path, tree: ast.Module, cli_repo_root: Path, has_argparse: bool) -> None:
        self.cli_file = cli_file
        self.tree = tree
        self.cli_repo_root = cli_repo_root
        self.has_argparse = has_argparse

        self.typer_module_aliases: set[str] = set()
        self.typer_class_aliases: set[str] = set()
        self.click_module_aliases: set[str] = set()
        self.click_group_decorators: set[str] = set()
        self.click_cmd_decorators: set[str] = set()
        self.click_group_classes: set[str] = set()
        self.click_cmd_classes: set[str] = set()

        self.sibling_module_aliases: dict[str, str] = {}
        self.imported_symbol_modules: dict[str, tuple[str, str]] = {}
        self.sibling_trees: dict[tuple[Path, str], ast.Module] = {}
        self.tree_paths: dict[int, Path] = {id(tree): cli_file.resolve()}
        self.consumed_siblings: set[Path] = set()
        self.root_app_vars: set[str] = set()

        self.commands: set[str] = set()
        self.subcommands_by_group: dict[str, set[str]] = {}
        self.nested_subcommands_by_group: dict[tuple[str, str], set[str]] = {}
        self.cmd_pos_args: dict[str, list[tuple[str, str | None, bool]]] = {}
        self.sub_pos_args: dict[tuple[str, ...], list[tuple[str, str | None, bool]]] = {}

    def _register_typer_aliases(self, mod_ast: ast.AST) -> None:
        for n_imp in ast.walk(mod_ast):
            if isinstance(n_imp, ast.Import):
                for al in n_imp.names:
                    if al.name == "typer" or al.name.startswith("typer."):
                        self.typer_module_aliases.add(al.asname or al.name.split(".")[0])
            elif (
                isinstance(n_imp, ast.ImportFrom)
                and n_imp.module
                and (n_imp.module == "typer" or n_imp.module.startswith("typer."))
            ):
                for al in n_imp.names:
                    if al.name == "Typer":
                        self.typer_class_aliases.add(al.asname or al.name)
                    elif al.name == "typer":
                        self.typer_module_aliases.add(al.asname or al.name)

    def _scan_click_aliases(self) -> None:
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "click" or alias.name.startswith("click."):
                        self.click_module_aliases.add(alias.asname or alias.name.split(".")[0])
            elif (
                isinstance(node, ast.ImportFrom)
                and node.module
                and (node.module == "click" or node.module.startswith("click."))
            ):
                for alias in node.names:
                    if alias.name == "group":
                        self.click_group_decorators.add(alias.asname or alias.name)
                    elif alias.name == "command":
                        self.click_cmd_decorators.add(alias.asname or alias.name)
                    elif alias.name in ("Group", "MultiCommand"):
                        self.click_group_classes.add(alias.asname or alias.name)
                    elif alias.name == "Command":
                        self.click_cmd_classes.add(alias.asname or alias.name)

        for node in self.tree.body:
            if isinstance(node, ast.ClassDef):
                for base in node.bases:
                    if (
                        isinstance(base, ast.Attribute)
                        and isinstance(base.value, ast.Name)
                        and base.value.id in self.click_module_aliases
                        and base.attr in ("Group", "MultiCommand")
                    ) or (isinstance(base, ast.Name) and base.id in self.click_group_classes):
                        self.click_group_classes.add(node.name)
                        break
                    if (
                        isinstance(base, ast.Attribute)
                        and isinstance(base.value, ast.Name)
                        and base.value.id in self.click_module_aliases
                        and base.attr == "Command"
                    ) or (isinstance(base, ast.Name) and base.id in self.click_cmd_classes):
                        self.click_cmd_classes.add(node.name)
                        break

    def _is_typer_ctor(self, call_node: ast.AST | None) -> bool:
        if not isinstance(call_node, ast.Call):
            return False
        func = call_node.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            return func.value.id in self.typer_module_aliases and func.attr == "Typer"
        if isinstance(func, ast.Name):
            return func.id in self.typer_class_aliases
        return False

    @staticmethod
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

    @staticmethod
    def _is_hidden_call(call_node: ast.AST | None) -> bool:
        return isinstance(call_node, ast.Call) and any(
            kw.arg == "hidden" and isinstance(kw.value, ast.Constant) and kw.value.value is True
            for kw in call_node.keywords
        )

    def _collect_typer_vars(self, scope_node: ast.AST) -> tuple[set[str], dict[str, str], set[str]]:
        vars_found: set[str] = set()
        ctor_names: dict[str, str] = {}
        hidden_vars: set[str] = set()
        for n in ast.walk(scope_node):
            if isinstance(n, ast.Assign) and self._is_typer_ctor(n.value):
                c_name = self._extract_typer_ctor_name(n.value)
                is_hid = self._is_hidden_call(n.value)
                for target in n.targets:
                    if isinstance(target, ast.Name):
                        vars_found.add(target.id)
                        if c_name:
                            ctor_names[target.id] = c_name
                        if is_hid:
                            hidden_vars.add(target.id)
            elif isinstance(n, ast.AnnAssign) and self._is_typer_ctor(n.value) and isinstance(n.target, ast.Name):
                vars_found.add(n.target.id)
                c_name = self._extract_typer_ctor_name(n.value)
                if c_name:
                    ctor_names[n.target.id] = c_name
                if self._is_hidden_call(n.value):
                    hidden_vars.add(n.target.id)
        return vars_found, ctor_names, hidden_vars

    def _get_sibling_tree(self, mod_ref: str, *, from_tree: ast.AST | None = None) -> ast.Module | None:
        if not mod_ref:
            return None
        origin_file = self.tree_paths.get(id(from_tree)) if from_tree is not None else self.cli_file.resolve()
        origin_dir = origin_file.parent if origin_file is not None else self.cli_file.resolve().parent
        cache_key = (origin_dir, mod_ref)
        if cache_key in self.sibling_trees:
            return self.sibling_trees[cache_key]
        rel_dots = len(mod_ref) - len(mod_ref.lstrip("."))
        mod_clean = mod_ref.lstrip(".")
        mod_parts = [p for p in mod_clean.split(".") if p]
        if not mod_parts:
            return None
        repo_res = self.cli_repo_root.resolve()
        candidates: list[Path] = []
        if rel_dots > 0:
            rel_base = origin_dir
            for _ in range(rel_dots - 1):
                rel_base = rel_base.parent
            rel_sub = Path(*mod_parts)
            candidates.append(rel_base / rel_sub.with_suffix(".py"))
            candidates.append(rel_base / rel_sub / "__init__.py")
        else:
            search_bases: list[Path] = []
            for cand_b in (origin_dir, self.cli_file.parent, self.cli_file.parent.parent, repo_res / "src", repo_res):
                if cand_b not in search_bases and (
                    cand_b in (repo_res, repo_res / "src") or cand_b.resolve().is_relative_to(repo_res)
                ):
                    search_bases.append(cand_b)
            for i in range(len(mod_parts)):
                rel_sub = Path(*mod_parts[i:])
                for search_base in search_bases:
                    candidates.append(search_base / rel_sub.with_suffix(".py"))
                    candidates.append(search_base / rel_sub / "__init__.py")
        seen_cands: set[Path] = set()
        cli_file_res = self.cli_file.resolve()
        for cand_py in candidates:
            if cand_py in seen_cands:
                continue
            seen_cands.add(cand_py)
            if not cand_py.is_file():
                continue
            try:
                cand_res = cand_py.resolve()
            except OSError:
                continue
            if cand_res == cli_file_res or not cand_res.is_relative_to(repo_res):
                continue
            with contextlib.suppress(OSError, SyntaxError, ValueError):
                parsed = _parse_python_ast(cand_res.read_text(encoding="utf-8"))
                self._register_typer_aliases(parsed)
                self.consumed_siblings.add(cand_res)
                self.tree_paths[id(parsed)] = cand_res
                self.sibling_trees[cache_key] = parsed
                return parsed
        return None

    def _resolve_reexported_typer_target(
        self, sib_ast: ast.AST, var_name: str
    ) -> tuple[ast.AST, str, dict[str, tuple[str, str]], dict[str, str]]:
        cur_ast, cur_var = sib_ast, var_name
        seen_hops: set[tuple[int, str]] = set()
        for _ in range(4):
            cur_mods, cur_imp = _scan_module_imports(cur_ast)
            if (id(cur_ast), cur_var) in seen_hops or cur_var not in cur_imp:
                return cur_ast, cur_var, cur_imp, cur_mods
            seen_hops.add((id(cur_ast), cur_var))
            next_mod, next_var = cur_imp[cur_var]
            next_ast = self._get_sibling_tree(next_mod, from_tree=cur_ast)
            if next_ast is None:
                return cur_ast, cur_var, cur_imp, cur_mods
            cur_ast, cur_var = next_ast, next_var
        cur_mods, cur_imp = _scan_module_imports(cur_ast)
        return cur_ast, cur_var, cur_imp, cur_mods

    def _resolve_sub_typer_name(
        self,
        call_node: ast.Call,
        sub_var: str | None,
        ctor_names_map: dict[str, str],
        imp_map: dict[str, tuple[str, str]],
        attr_target: tuple[str, str] | None = None,
        from_tree: ast.AST | None = None,
    ) -> tuple[str | None, bool]:
        is_hidden = self._is_hidden_call(call_node)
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
        sib_ref = attr_target or (imp_map.get(sub_var) if sub_var else None)
        if sub_var and not sub_name:
            sub_name = ctor_names_map.get(sub_var)
        if sib_ref is not None:
            sib_ast = self._get_sibling_tree(sib_ref[0], from_tree=from_tree)
            if sib_ast is not None:
                res_ast, res_var, _, _ = self._resolve_reexported_typer_target(sib_ast, sib_ref[1])
                _, sib_ctors, sib_hidden = self._collect_typer_vars(res_ast)
                if res_var in sib_hidden:
                    is_hidden = True
                if not sub_name:
                    sub_name = sib_ctors.get(res_var)
        return sub_name, is_hidden

    def _collect_commands_from_ast(
        self,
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
        imp_map = local_imports if local_imports is not None else self.imported_symbol_modules
        mod_alias_map = local_mod_aliases if local_mod_aliases is not None else self.sibling_module_aliases
        visited = set(_visited) if _visited is not None else set()
        for tv in target_vars:
            visited.add((id(search_root), tv))
        _, scope_ctor_names, scope_hidden_vars = self._collect_typer_vars(search_root)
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
                if isinstance(arg0, ast.Attribute):
                    attr_target = _extract_dotted_module_attr(arg0, mod_alias_map)
                sub_name, sub_is_hidden = self._resolve_sub_typer_name(
                    node,
                    child_var,
                    scope_ctor_names,
                    imp_map,
                    attr_target=attr_target,
                    from_tree=search_root,
                )
                if sub_is_hidden or (child_var is not None and child_var in scope_hidden_vars):
                    continue
                child_cmds: set[str] = set()
                grandchild_map: dict[str, set[str]] = {}
                child_pos: dict[str, list[tuple[str, str | None, bool]]] = {}
                grandchild_pos: dict[tuple[str, ...], list[tuple[str, str | None, bool]]] = {}
                child_nested: dict[tuple[str, str], set[str]] = {}

                for sub_tree, sub_var_name, sub_imp, sub_mods in [
                    *([(search_root, child_var, imp_map, mod_alias_map)] if child_var else []),
                    *(
                        [self._resolve_reexported_typer_target(sib_ast, sib_ref[1])]
                        if (sib_ref := (imp_map.get(child_var) if child_var else attr_target)) is not None
                        and (sib_ast := self._get_sibling_tree(sib_ref[0], from_tree=search_root)) is not None
                        else []
                    ),
                ]:
                    if (id(sub_tree), sub_var_name) in visited:
                        continue
                    c_cmds, gc_map, c_pos, gc_pos, c_nest = self._collect_commands_from_ast(
                        sub_tree, {sub_var_name}, sub_tree, sub_imp, sub_mods, _visited=visited
                    )
                    child_cmds.update(c_cmds)
                    child_pos.update(c_pos)
                    grandchild_pos.update(gc_pos)
                    for gk, gv in gc_map.items():
                        grandchild_map.setdefault(gk, set()).update(gv)
                    for nk, nv in c_nest.items():
                        child_nested.setdefault(nk, set()).update(nv)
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
                    found.update(child_cmds)
                    found_pos.update(child_pos)
                    for gk, gv in grandchild_map.items():
                        sub_found.setdefault(gk, set()).update(gv)
                    for nk, nv in child_nested.items():
                        nested_sub_found.setdefault(nk, set()).update(nv)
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

    def _extract_typer_commands(
        self,
        typer_app_vars: set[str],
        root_ctor_names: dict[str, str],
        hidden_typer_vars: set[str] | None = None,
    ) -> None:
        mounted_sub_apps: dict[str, str | None] = {}
        for node in ast.walk(self.tree):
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
                    sub_name, _ = self._resolve_sub_typer_name(
                        node, sub_var, root_ctor_names, self.imported_symbol_modules, from_tree=self.tree
                    )
                    mounted_sub_apps[sub_var] = sub_name
                elif isinstance(arg0, ast.Attribute):
                    dotted = _extract_dotted_module_attr(arg0, self.sibling_module_aliases)
                    if dotted is not None:
                        mod_ref, attr_name = dotted
                        sub_name, _ = self._resolve_sub_typer_name(
                            node,
                            None,
                            root_ctor_names,
                            self.imported_symbol_modules,
                            attr_target=(mod_ref, attr_name),
                            from_tree=self.tree,
                        )
                        mounted_sub_apps[f"{mod_ref}.{attr_name}"] = sub_name

        non_root = set(mounted_sub_apps) | (hidden_typer_vars or set())
        self.root_app_vars = (typer_app_vars - non_root) or ({"app"} if "app" in typer_app_vars else typer_app_vars)
        (
            self.commands,
            self.subcommands_by_group,
            self.cmd_pos_args,
            self.sub_pos_args,
            self.nested_subcommands_by_group,
        ) = self._collect_commands_from_ast(self.tree, self.root_app_vars, self.tree)

        for node in ast.walk(self.tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "register"
                and node.args
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id in self.root_app_vars
            ):
                dotted_reg = _extract_dotted_module_attr(node.func, self.sibling_module_aliases)
                if dotted_reg is None:
                    continue
                mod_name = dotted_reg[0]
                sib_tree = self._get_sibling_tree(mod_name, from_tree=self.tree)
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
                            sib_cmds, sib_subs, sib_c_pos, sib_s_pos, sib_nested = self._collect_commands_from_ast(
                                sib_node, {app_param}, sib_tree, sib_imp_map, sib_mods_map
                            )
                            self.commands.update(sib_cmds)
                            self.cmd_pos_args.update(sib_c_pos)
                            self.sub_pos_args.update(sib_s_pos)
                            for g_name, g_cmds in sib_subs.items():
                                self.subcommands_by_group.setdefault(g_name, set()).update(g_cmds)
                            for nk, nv in sib_nested.items():
                                self.nested_subcommands_by_group.setdefault(nk, set()).update(nv)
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
                                        extra_c, extra_sub, extra_c_pos, extra_s_pos, _ = (
                                            self._collect_commands_from_ast(
                                                sib_node, {parent_var}, sib_tree, sib_imp_map, sib_mods_map
                                            )
                                        )
                                        grp_s = self.subcommands_by_group.setdefault(parent_group, set())
                                        grp_s.update(extra_c)
                                        for ec_name, ec_pos in extra_c_pos.items():
                                            self.sub_pos_args[(parent_group, ec_name)] = ec_pos
                                        for es_key, es_pos in extra_s_pos.items():
                                            self.sub_pos_args[(parent_group, *es_key)] = es_pos
                                            if (parent_group, es_key[-1]) not in self.sub_pos_args:
                                                self.sub_pos_args[(parent_group, es_key[-1])] = es_pos
                                        for gc_grp, gc_s in extra_sub.items():
                                            grp_s.update(gc_s)
                                            self.nested_subcommands_by_group.setdefault(
                                                (parent_group, gc_grp), set()
                                            ).update(gc_s)

        lazy_entries = _extract_lazy_cli_registry_entries(
            self.tree,
            self.typer_module_aliases,
            self.typer_class_aliases,
            self.click_module_aliases,
            self.click_group_decorators,
            self.click_group_classes,
        )
        for lazy_cmd, lazy_mod, lazy_attr in lazy_entries:
            sib_tree = self._get_sibling_tree(lazy_mod)
            if sib_tree is None:
                continue
            sib_mods_map, sib_imp_map = _scan_module_imports(sib_tree)
            sib_typer_vars, _, sib_hidden_vars = self._collect_typer_vars(sib_tree)
            if lazy_attr in sib_hidden_vars:
                continue
            sib_fn_defs = {n.name: n for n in sib_tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
            if lazy_attr in sib_typer_vars:
                child_cmds, gc_map, child_pos, gc_pos, _ = self._collect_commands_from_ast(
                    sib_tree, {lazy_attr}, sib_tree, sib_imp_map, sib_mods_map
                )
                self.commands.add(lazy_cmd)
                grp_set = self.subcommands_by_group.setdefault(lazy_cmd, set())
                grp_set.update(child_cmds)
                for c_name, p_list in child_pos.items():
                    self.sub_pos_args[(lazy_cmd, c_name)] = p_list
                for gc_grp, gc_set in gc_map.items():
                    grp_set.update(gc_set)
                    self.nested_subcommands_by_group.setdefault((lazy_cmd, gc_grp), set()).update(gc_set)
                for gc_key, p_list in gc_pos.items():
                    self.sub_pos_args[(lazy_cmd, *gc_key)] = p_list
                    if (lazy_cmd, gc_key[-1]) not in self.sub_pos_args:
                        self.sub_pos_args[(lazy_cmd, gc_key[-1])] = p_list
            elif lazy_attr in sib_fn_defs:
                fn_node = sib_fn_defs[lazy_attr]
                app_param = _is_typer_registrar_function(fn_node)
                if app_param is not None:
                    sib_cmds, sib_subs, sib_c_pos, sib_s_pos, sib_nested = self._collect_commands_from_ast(
                        fn_node, {app_param}, sib_tree, sib_imp_map, sib_mods_map
                    )
                    if lazy_cmd in sib_cmds:
                        self.commands.add(lazy_cmd)
                        if lazy_cmd in sib_c_pos:
                            self.cmd_pos_args[lazy_cmd] = sib_c_pos[lazy_cmd]
                        if lazy_cmd in sib_subs:
                            self.subcommands_by_group.setdefault(lazy_cmd, set()).update(sib_subs[lazy_cmd])
                    else:
                        self.commands.update(sib_cmds)
                        self.cmd_pos_args.update(sib_c_pos)
                        for g_name, g_cmds in sib_subs.items():
                            self.subcommands_by_group.setdefault(g_name, set()).update(g_cmds)
                    for sk, sv in sib_s_pos.items():
                        if lazy_cmd not in sib_cmds or sk[0] == lazy_cmd:
                            self.sub_pos_args[sk] = sv
                    for nk, nv in sib_nested.items():
                        if lazy_cmd not in sib_cmds or nk[0] == lazy_cmd:
                            self.nested_subcommands_by_group.setdefault(nk, set()).update(nv)
                else:
                    self.commands.add(lazy_cmd)
                    self.cmd_pos_args[lazy_cmd] = _extract_typer_positional_args(fn_node)

    def _is_click_group_ctor(self, call_node: ast.AST | None) -> bool:
        if not isinstance(call_node, ast.Call):
            return False
        fn = call_node.func
        if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
            return fn.value.id in self.click_module_aliases and fn.attr in ("Group", "MultiCommand")
        if isinstance(fn, ast.Name):
            return fn.id in self.click_group_classes
        return False

    def _is_click_cmd_ctor(self, call_node: ast.AST | None) -> bool:
        if not isinstance(call_node, ast.Call):
            return False
        fn = call_node.func
        if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
            return fn.value.id in self.click_module_aliases and fn.attr == "Command"
        if isinstance(fn, ast.Name):
            return fn.id in self.click_cmd_classes
        return False

    def _resolve_click_sibling_arg(
        self,
        first_arg: ast.expr,
    ) -> tuple[bool, bool, str | None, bool, set[str], dict[str, set[str]], str | None]:
        sib_target: tuple[str, str] | None = None
        if isinstance(first_arg, ast.Name) and first_arg.id in self.imported_symbol_modules:
            sib_target = self.imported_symbol_modules[first_arg.id]
        elif isinstance(first_arg, ast.Attribute):
            sib_target = _extract_dotted_module_attr(first_arg, self.sibling_module_aliases)
        if sib_target is None:
            return False, False, None, False, set(), {}, None
        sib_mod, orig_attr = sib_target
        sib_ast = self._get_sibling_tree(sib_mod)
        if sib_ast is None:
            return False, False, None, False, set(), {}, orig_attr
        is_valid, is_grp, decl_name, is_hidden, direct_subs, nested_subs = _extract_click_sibling_details(
            sib_ast,
            orig_attr,
            _extract_command_name_from_call,
            get_sibling_tree_fn=self._get_sibling_tree,
            scan_imports_fn=_scan_module_imports,
        )
        return is_valid, is_grp, decl_name, is_hidden, direct_subs, nested_subs, orig_attr

    def _mount_click_group_subcommands(
        self,
        sub_click_groups: dict[str, str],
        parent_grp: str,
        grp_cmd: str,
        direct_subs: set[str],
        nested_subs: dict[str, set[str]],
        group_parent: dict[str, str] | None = None,
    ) -> None:
        if parent_grp in sub_click_groups:
            chain: list[str] = []
            cur_v, seen_v = parent_grp, set()
            while cur_v in sub_click_groups and cur_v not in seen_v:
                seen_v.add(cur_v)
                chain.append(sub_click_groups[cur_v])
                cur_v = (group_parent or {}).get(cur_v, "")
            chain.reverse()
            top_g = chain[0]
            sub_g = chain[1] if len(chain) >= 2 else grp_cmd
            self.subcommands_by_group.setdefault(top_g, set()).add(grp_cmd)
            if len(chain) >= 2:
                self.nested_subcommands_by_group.setdefault((top_g, chain[1]), set()).add(grp_cmd)
            all_subs = set(direct_subs).union(*nested_subs.values()) if nested_subs else set(direct_subs)
            if all_subs:
                self.subcommands_by_group.setdefault(top_g, set()).update(all_subs)
                self.nested_subcommands_by_group.setdefault((top_g, sub_g), set()).update(all_subs)
        else:
            self.commands.add(grp_cmd)
            if direct_subs:
                self.subcommands_by_group.setdefault(grp_cmd, set()).update(direct_subs)
            for gc_grp, gc_set in nested_subs.items():
                self.nested_subcommands_by_group.setdefault((grp_cmd, gc_grp), set()).update(gc_set)
                self.subcommands_by_group.setdefault(grp_cmd, set()).update(gc_set)

    def _extract_click_commands(self) -> None:
        root_click_groups: set[str] = set()
        sub_click_groups: dict[str, str] = {}
        standalone_click_funcs: dict[str, str] = {}
        hidden_click_funcs: set[str] = set()

        for node in ast.walk(self.tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    dec_call = dec if isinstance(dec, ast.Call) else None
                    dec_target = dec_call.func if dec_call else dec
                    is_root_grp = (
                        isinstance(dec_target, ast.Attribute)
                        and isinstance(dec_target.value, ast.Name)
                        and dec_target.value.id in self.click_module_aliases
                        and dec_target.attr == "group"
                    ) or (isinstance(dec_target, ast.Name) and dec_target.id in self.click_group_decorators)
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
                if self._is_click_group_ctor(node.value):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            grp_cmd = _extract_command_name_from_call(node.value, target.id)
                            if grp_cmd:
                                root_click_groups.add(target.id)
                                standalone_click_funcs[target.id] = grp_cmd
                            else:
                                hidden_click_funcs.add(target.id)
                elif self._is_click_cmd_ctor(node.value):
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
                if self._is_click_group_ctor(node.value):
                    grp_cmd = _extract_command_name_from_call(node.value, node.target.id)
                    if grp_cmd:
                        root_click_groups.add(node.target.id)
                        standalone_click_funcs[node.target.id] = grp_cmd
                    else:
                        hidden_click_funcs.add(node.target.id)
                elif self._is_click_cmd_ctor(node.value):
                    cmd_lbl = _extract_command_name_from_call(node.value, node.target.id)
                    if cmd_lbl:
                        standalone_click_funcs[node.target.id] = cmd_lbl
                    else:
                        hidden_click_funcs.add(node.target.id)

        resolved_sibling_add_cmds: set[int] = set()
        group_parent: dict[str, str] = {}
        sibling_group_mounts: list[tuple[str, str, set[str], dict[str, set[str]]]] = []
        changed = True
        while changed:
            changed = False
            known_groups = root_click_groups | set(sub_click_groups)
            for node in ast.walk(self.tree):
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
                                group_parent[node.name] = dec_target.value.id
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
                        group_parent[target_var] = parent_grp
                        resolved_sibling_add_cmds.add(id(node))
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
                            self._resolve_click_sibling_arg(first_arg)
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
                                    group_parent[first_arg.id] = parent_grp
                                    changed = True
                                sibling_group_mounts.append((parent_grp, grp_cmd, direct_subs, nested_subs))

        def _record_under_parent(parent_var: str, cmd_lbl: str) -> None:
            if parent_var not in sub_click_groups:
                self.commands.add(cmd_lbl)
                return
            chain: list[str] = []
            cur_v = parent_var
            seen_v: set[str] = set()
            while cur_v in sub_click_groups and cur_v not in seen_v:
                seen_v.add(cur_v)
                chain.append(sub_click_groups[cur_v])
                cur_v = group_parent.get(cur_v, "")
            chain.reverse()
            top_grp = chain[0]
            self.subcommands_by_group.setdefault(top_grp, set()).add(cmd_lbl)
            if len(chain) >= 2:
                self.nested_subcommands_by_group.setdefault((top_grp, chain[1]), set()).add(cmd_lbl)

        for child_var, grp_cmd in sub_click_groups.items():
            if child_var in group_parent:
                _record_under_parent(group_parent[child_var], grp_cmd)
        for parent_grp, grp_cmd, direct_subs, nested_subs in sibling_group_mounts:
            self._mount_click_group_subcommands(
                sub_click_groups, parent_grp, grp_cmd, direct_subs, nested_subs, group_parent=group_parent
            )

        all_click_groups = root_click_groups | set(sub_click_groups)

        decorated_group_cmds: set[str] = set()
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    dec_call = dec if isinstance(dec, ast.Call) else None
                    dec_target = dec_call.func if dec_call else dec
                    is_group_cmd = (
                        isinstance(dec_target, ast.Attribute)
                        and isinstance(dec_target.value, ast.Name)
                        and dec_target.value.id in all_click_groups
                        and dec_target.attr == "command"
                    )
                    is_standalone_cmd = (
                        isinstance(dec_target, ast.Attribute)
                        and isinstance(dec_target.value, ast.Name)
                        and dec_target.value.id in self.click_module_aliases
                        and dec_target.attr == "command"
                    ) or (isinstance(dec_target, ast.Name) and dec_target.id in self.click_cmd_decorators)
                    if is_group_cmd or (is_standalone_cmd and node.name not in all_click_groups):
                        cmd_name = (
                            _extract_command_name_from_call(dec_call, node.name)
                            if dec_call
                            else node.name.replace("_", "-")
                        )
                        if cmd_name:
                            standalone_click_funcs[node.name] = cmd_name
                            if is_group_cmd:
                                decorated_group_cmds.add(node.name)
                                _record_under_parent(dec_target.value.id, cmd_name)  # type: ignore[union-attr]
                        else:
                            hidden_click_funcs.add(node.name)

        mounted_via_add_cmd: set[str] = set()
        for node in ast.walk(self.tree):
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
                        self._resolve_click_sibling_arg(first_arg)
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
                                self._mount_click_group_subcommands(
                                    sub_click_groups,
                                    parent_grp,
                                    resolved_name,
                                    direct_subs,
                                    nested_subs,
                                    group_parent=group_parent,
                                )
                            else:
                                _record_under_parent(parent_grp, resolved_name)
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
                            group_parent[target_var] = parent_grp
                        _record_under_parent(parent_grp, resolved_name)
                elif explicit_name:
                    _record_under_parent(parent_grp, explicit_name)

        for fn_name, cmd_name in standalone_click_funcs.items():
            if (
                fn_name not in all_click_groups
                and fn_name not in decorated_group_cmds
                and fn_name not in mounted_via_add_cmd
            ):
                self.commands.add(cmd_name)

        click_lazy_entries = _extract_lazy_cli_registry_entries(
            self.tree,
            self.typer_module_aliases,
            self.typer_class_aliases,
            self.click_module_aliases,
            self.click_group_decorators,
            self.click_group_classes,
        )
        for lazy_cmd, lazy_mod, lazy_attr in click_lazy_entries:
            sib_tree = self._get_sibling_tree(lazy_mod, from_tree=self.tree)
            if sib_tree is None:
                continue
            is_valid_click, direct_subs, nested_subs = _extract_click_sibling_model(
                sib_tree,
                lazy_attr,
                _extract_command_name_from_call,
                get_sibling_tree_fn=self._get_sibling_tree,
                scan_imports_fn=_scan_module_imports,
            )
            if not is_valid_click:
                continue
            self.commands.add(lazy_cmd)
            if direct_subs:
                self.subcommands_by_group.setdefault(lazy_cmd, set()).update(direct_subs)
            for gc_grp, gc_set in nested_subs.items():
                self.nested_subcommands_by_group.setdefault((lazy_cmd, gc_grp), set()).update(gc_set)

    def _extract_argparse_commands(self) -> None:
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_parser":
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    self.commands.add(node.args[0].value)
                else:
                    for kw in node.keywords:
                        if kw.arg == "name" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                            self.commands.add(kw.value.value)
                            break

    def extract(self, body: str) -> _PythonCliModel:
        """Run Typer -> Click -> argparse extraction and return the normalized CLI model tuple."""
        self._register_typer_aliases(self.tree)
        self._scan_click_aliases()
        typer_app_vars, root_ctor_names, hidden_typer_vars = (
            self._collect_typer_vars(self.tree)
            if (self.typer_module_aliases or self.typer_class_aliases)
            else (set(), {}, set())
        )
        if not typer_app_vars and not any(tok in body for tok in ("===", "|===", "`")):
            return set(), {}, {}, {}, {}, set(), set()

        self.sibling_module_aliases, self.imported_symbol_modules = _scan_module_imports(self.tree)
        if typer_app_vars:
            self._extract_typer_commands(typer_app_vars, root_ctor_names, hidden_typer_vars)
        if not self.commands and (
            self.click_module_aliases
            or self.click_group_decorators
            or self.click_cmd_decorators
            or self.click_group_classes
            or self.click_cmd_classes
        ):
            self._extract_click_commands()
        if not self.commands and self.has_argparse:
            self._extract_argparse_commands()

        return (
            self.commands,
            self.subcommands_by_group,
            self.nested_subcommands_by_group,
            self.cmd_pos_args,
            self.sub_pos_args,
            self.consumed_siblings,
            self.root_app_vars,
        )


def _extract_python_cli_model(cli_file: Path, body: str) -> _PythonCliModel:
    """Extract (commands, subcommands_by_group, nested_subcommands_by_group, cmd_pos_args, sub_pos_args, consumed_siblings, root_app_vars)."""
    empty_res: _PythonCliModel = (set(), {}, {}, {}, {}, set(), set())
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
    return _PythonCliExtractor(cli_file, tree, cli_repo_root, has_argparse=has_argparse).extract(body)
