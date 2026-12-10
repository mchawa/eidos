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
        self.sibling_trees: dict[str, ast.Module] = {}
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

    def _collect_typer_vars(self, scope_node: ast.AST) -> tuple[set[str], dict[str, str]]:
        vars_found: set[str] = set()
        ctor_names: dict[str, str] = {}
        for n in ast.walk(scope_node):
            if isinstance(n, ast.Assign) and self._is_typer_ctor(n.value):
                c_name = self._extract_typer_ctor_name(n.value)
                for target in n.targets:
                    if isinstance(target, ast.Name):
                        vars_found.add(target.id)
                        if c_name:
                            ctor_names[target.id] = c_name
            elif isinstance(n, ast.AnnAssign) and self._is_typer_ctor(n.value) and isinstance(n.target, ast.Name):
                vars_found.add(n.target.id)
                c_name = self._extract_typer_ctor_name(n.value)
                if c_name:
                    ctor_names[n.target.id] = c_name
        return vars_found, ctor_names

    def _get_sibling_tree(self, mod_ref: str) -> ast.Module | None:
        if not mod_ref:
            return None
        if mod_ref in self.sibling_trees:
            return self.sibling_trees[mod_ref]
        mod_clean = mod_ref.strip(".")
        mod_parts = [p for p in mod_clean.split(".") if p]
        if not mod_parts:
            return None
        candidates: list[Path] = []
        search_bases: list[Path] = [self.cli_file.parent]
        if self.cli_file.parent.parent != self.cli_file.parent and self.cli_file.parent.parent.is_relative_to(
            self.cli_repo_root
        ):
            search_bases.append(self.cli_file.parent.parent)
        search_bases.extend((self.cli_repo_root / "src", self.cli_repo_root))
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
            if cand_py.is_file() and cand_py.resolve() != self.cli_file.resolve():
                with contextlib.suppress(OSError, SyntaxError, ValueError):
                    parsed = _parse_python_ast(cand_py.read_text(encoding="utf-8"))
                    self._register_typer_aliases(parsed)
                    self.consumed_siblings.add(cand_py.resolve())
                    self.sibling_trees[mod_ref] = parsed
                    return parsed
        return None

    def _resolve_sub_typer_name(
        self,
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
            sib_ast = self._get_sibling_tree(sib_mod_ref)
            if sib_ast is not None:
                _, sib_ctors = self._collect_typer_vars(sib_ast)
                sub_name = sib_ctors.get(orig_attr)
        if not sub_name and sub_var:
            sub_name = ctor_names_map.get(sub_var)
            if not sub_name and sub_var in imp_map:
                sib_mod, orig_var = imp_map[sub_var]
                sib_ast = self._get_sibling_tree(sib_mod)
                if sib_ast is not None:
                    _, sib_ctors = self._collect_typer_vars(sib_ast)
                    sub_name = sib_ctors.get(orig_var)
        return sub_name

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
        _, scope_ctor_names = self._collect_typer_vars(search_root)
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
                sub_name = self._resolve_sub_typer_name(
                    node, child_var, scope_ctor_names, imp_map, attr_target=attr_target
                )
                child_cmds: set[str] = set()
                grandchild_map: dict[str, set[str]] = {}
                child_pos: dict[str, list[tuple[str, str | None, bool]]] = {}
                grandchild_pos: dict[tuple[str, ...], list[tuple[str, str | None, bool]]] = {}
                if child_var:
                    if (id(search_root), child_var) not in visited:
                        c_cmds, gc_map, c_pos, gc_pos, _ = self._collect_commands_from_ast(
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
                        sib_ast = self._get_sibling_tree(sib_mod)
                        if sib_ast is not None and (id(sib_ast), orig_var) not in visited:
                            sib_mods, sib_imp = _scan_module_imports(sib_ast)
                            ext_cmds, ext_gc, ext_pos, ext_gc_pos, _ = self._collect_commands_from_ast(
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
                    sib_ast = self._get_sibling_tree(sib_mod)
                    if sib_ast is not None and (id(sib_ast), orig_var) not in visited:
                        sib_mods, sib_imp = _scan_module_imports(sib_ast)
                        ext_cmds, ext_gc, ext_pos, ext_gc_pos, _ = self._collect_commands_from_ast(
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

    def _extract_typer_commands(self, typer_app_vars: set[str], root_ctor_names: dict[str, str]) -> None:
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
                    sub_name = self._resolve_sub_typer_name(
                        node, sub_var, root_ctor_names, self.imported_symbol_modules
                    )
                    mounted_sub_apps[sub_var] = sub_name
                elif isinstance(arg0, ast.Attribute) and isinstance(arg0.value, ast.Name):
                    mod_ref = self.sibling_module_aliases.get(arg0.value.id, arg0.value.id)
                    sub_name = self._resolve_sub_typer_name(
                        node,
                        None,
                        root_ctor_names,
                        self.imported_symbol_modules,
                        attr_target=(mod_ref, arg0.attr),
                    )
                    mounted_sub_apps[f"{arg0.value.id}.{arg0.attr}"] = sub_name

        self.root_app_vars = typer_app_vars - set(mounted_sub_apps) or (
            {"app"} if "app" in typer_app_vars else typer_app_vars
        )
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
                and isinstance(node.func.value, ast.Name)
                and node.args
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id in self.root_app_vars
            ):
                mod_name = self.sibling_module_aliases.get(node.func.value.id, node.func.value.id)
                sib_tree = self._get_sibling_tree(mod_name)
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
            sib_typer_vars, _ = self._collect_typer_vars(sib_tree)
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
    ) -> None:
        if parent_grp in sub_click_groups:
            parent_g_name = sub_click_groups[parent_grp]
            self.subcommands_by_group.setdefault(parent_g_name, set()).add(grp_cmd)
            if direct_subs:
                self.subcommands_by_group.setdefault(parent_g_name, set()).update(direct_subs)
                self.nested_subcommands_by_group.setdefault((parent_g_name, grp_cmd), set()).update(direct_subs)
            for gc_set in nested_subs.values():
                self.subcommands_by_group.setdefault(parent_g_name, set()).update(gc_set)
                self.nested_subcommands_by_group.setdefault((parent_g_name, grp_cmd), set()).update(gc_set)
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
                                parent_grp = dec_target.value.id
                                if parent_grp in sub_click_groups:
                                    self.subcommands_by_group.setdefault(sub_click_groups[parent_grp], set()).add(
                                        grp_cmd
                                    )
                                else:
                                    self.commands.add(grp_cmd)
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
                            self.subcommands_by_group.setdefault(sub_click_groups[parent_grp], set()).add(grp_cmd)
                        else:
                            self.commands.add(grp_cmd)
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
                                    changed = True
                                self._mount_click_group_subcommands(
                                    sub_click_groups, parent_grp, grp_cmd, direct_subs, nested_subs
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
                                parent_grp = dec_target.value.id  # type: ignore[union-attr]
                                if parent_grp in sub_click_groups:
                                    self.subcommands_by_group.setdefault(sub_click_groups[parent_grp], set()).add(
                                        cmd_name
                                    )
                                else:
                                    self.commands.add(cmd_name)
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
                                    sub_click_groups, parent_grp, resolved_name, direct_subs, nested_subs
                                )
                            elif parent_grp in sub_click_groups:
                                self.subcommands_by_group.setdefault(sub_click_groups[parent_grp], set()).add(
                                    resolved_name
                                )
                            else:
                                self.commands.add(resolved_name)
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
                            self.subcommands_by_group.setdefault(sub_click_groups[parent_grp], set()).add(resolved_name)
                        else:
                            self.commands.add(resolved_name)
                elif explicit_name:
                    if parent_grp in sub_click_groups:
                        self.subcommands_by_group.setdefault(sub_click_groups[parent_grp], set()).add(explicit_name)
                    else:
                        self.commands.add(explicit_name)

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
            sib_tree = self._get_sibling_tree(lazy_mod)
            if sib_tree is None:
                continue
            is_valid_click, direct_subs, nested_subs = _extract_click_sibling_model(
                sib_tree, lazy_attr, _extract_command_name_from_call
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
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_parser"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                self.commands.add(node.args[0].value)

    def extract(self, body: str) -> _PythonCliModel:
        """Run Typer -> Click -> argparse extraction and return the normalized CLI model tuple."""
        self._register_typer_aliases(self.tree)
        self._scan_click_aliases()
        typer_app_vars, root_ctor_names = (
            self._collect_typer_vars(self.tree)
            if (self.typer_module_aliases or self.typer_class_aliases)
            else (set(), {})
        )
        if not typer_app_vars and not any(tok in body for tok in ("===", "|===", "`")):
            return set(), {}, {}, {}, {}, set(), set()

        self.sibling_module_aliases, self.imported_symbol_modules = _scan_module_imports(self.tree)
        if typer_app_vars:
            self._extract_typer_commands(typer_app_vars, root_ctor_names)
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
