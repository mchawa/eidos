"""Property-based characterization and canonical primitive invariant tests (INV-CANONICAL-CROSS-CUTTING-PRIMITIVES)."""

from __future__ import annotations

import posixpath
import sqlite3
import tempfile
from pathlib import Path

from ast_grep_py import SgRoot
from hypothesis import given, settings
from hypothesis import strategies as st

from eidos.core.index.ast import preprocess as ast_preprocess
from eidos.core.index.ast import visibility as ast_visibility
from eidos.core.index.ast.visibility import (
    classify_rust_visibility,
    extract_ts_exported_bindings,
    is_rust_test_or_private_mod_item,
)
from eidos.core.index.context import globs as context_globs
from eidos.core.index.graph.storage import build_spec_path_resolver, ensure_cache_schema
from eidos.core.workspace import project, project_globs, project_paths, workspace_context
from eidos.core.workspace.project import (
    check_not_symlink,
    expand_brace_globs,
    match_path_pattern,
    normalize_rel_path,
    validate_contained_path,
)
from eidos.core.workspace.project_globs import (
    match_pattern_with_literal_brackets as _match_pattern_with_literal_brackets,
)
from eidos.core.workspace.project_globs import (
    normalize_glob_char_class_negation as _normalize_glob_char_class_negation,
)
from eidos.core.workspace.project_globs import (
    split_brace_aware_csv,
)

_HYP_SETTINGS = settings(max_examples=75, deadline=None, derandomize=True)

_SAFE_SEG = st.from_regex(r"[a-z][a-z0-9_-]{0,10}", fullmatch=True)
_SAFE_IDENT = st.from_regex(r"[a-z][a-z0-9_]{1,12}", fullmatch=True).filter(
    lambda s: (
        s
        not in {
            "as",
            "async",
            "await",
            "break",
            "case",
            "catch",
            "class",
            "const",
            "continue",
            "crate",
            "debugger",
            "default",
            "delete",
            "do",
            "dyn",
            "else",
            "enum",
            "export",
            "extends",
            "extern",
            "false",
            "finally",
            "fn",
            "for",
            "from",
            "function",
            "if",
            "impl",
            "import",
            "in",
            "instanceof",
            "let",
            "loop",
            "match",
            "mod",
            "move",
            "mut",
            "new",
            "null",
            "pub",
            "ref",
            "return",
            "self",
            "static",
            "struct",
            "super",
            "switch",
            "this",
            "throw",
            "trait",
            "true",
            "try",
            "type",
            "typeof",
            "unsafe",
            "use",
            "var",
            "void",
            "where",
            "while",
            "with",
            "yield",
        }
    )
)
_ROUTE_SEG = st.one_of(
    st.from_regex(r"\[[a-z][a-z0-9_]{2,8}\]", fullmatch=True),
    st.from_regex(r"\[\.\.\.[a-z][a-z0-9_]{2,8}\]", fullmatch=True),
    st.from_regex(r"\[\[\.\.\.[a-z][a-z0-9_]{2,8}\]\]", fullmatch=True),
)
_PATH_SEG = st.one_of(_SAFE_SEG, _ROUTE_SEG)
_REL_PATH_PARTS = st.lists(_SAFE_SEG, min_size=1, max_size=4)
_ROUTE_PATH_PARTS = st.lists(_PATH_SEG, min_size=1, max_size=4)


@_HYP_SETTINGS
@given(
    parts=_REL_PATH_PARTS,
    lead_slashes=st.integers(min_value=0, max_value=3),
    trail_slashes=st.integers(min_value=0, max_value=3),
    dot_prefixes=st.integers(min_value=0, max_value=2),
    use_backslash=st.booleans(),
)
def test_prop_normalize_rel_path_idempotent_and_canonical(
    parts: list[str],
    lead_slashes: int,
    trail_slashes: int,
    dot_prefixes: int,
    use_backslash: bool,
) -> None:
    sep = "\\" if use_backslash else "/"
    raw = ("./" * dot_prefixes) + (sep * lead_slashes) + sep.join(parts) + (sep * trail_slashes)
    norm = normalize_rel_path(raw)
    assert norm == normalize_rel_path(norm)
    assert "\\" not in norm
    assert not norm.startswith("/")
    assert not norm.endswith("/")
    assert not norm.startswith("./")
    assert norm == "/".join(parts)


@_HYP_SETTINGS
@given(dot_name=st.from_regex(r"\.[a-z][a-z0-9_-]{1,8}", fullmatch=True), tail=_SAFE_SEG)
def test_prop_normalize_rel_path_preserves_dotfiles(dot_name: str, tail: str) -> None:
    assert normalize_rel_path(f"./{dot_name}/{tail}") == f"{dot_name}/{tail}"
    assert normalize_rel_path(f"/{dot_name}") == dot_name


@_HYP_SETTINGS
@given(parts=_ROUTE_PATH_PARTS)
def test_prop_match_path_pattern_exact_self_match_including_bracket_routes(parts: list[str]) -> None:
    path = "/".join(parts) + ".ts"
    exact_score = match_path_pattern(path, path)
    assert exact_score >= 2000
    if len(parts) >= 2:
        dir_prefix = "/".join(parts[:-1])
        prefix_score = match_path_pattern(path, dir_prefix)
        wildcard_score = match_path_pattern(path, "**/*.ts")
        assert exact_score > prefix_score > wildcard_score > 0


@_HYP_SETTINGS
@given(
    prefix=_SAFE_SEG,
    opt_a=_SAFE_SEG,
    opt_b=_SAFE_SEG,
    leaf=_SAFE_SEG,
    target_branch=_SAFE_SEG,
)
def test_prop_brace_glob_distributes_over_match_path_pattern(
    prefix: str,
    opt_a: str,
    opt_b: str,
    leaf: str,
    target_branch: str,
) -> None:
    file_path = f"{prefix}/{target_branch}/{leaf}.py"
    brace_pat = f"{prefix}/{{{opt_a},{opt_b}}}/*.py"
    expected = max(
        match_path_pattern(file_path, f"{prefix}/{opt_a}/*.py"),
        match_path_pattern(file_path, f"{prefix}/{opt_b}/*.py"),
    )
    assert match_path_pattern(file_path, brace_pat) == expected
    expanded = expand_brace_globs(brace_pat)
    assert f"{prefix}/{opt_a}/*.py" in expanded
    assert f"{prefix}/{opt_b}/*.py" in expanded


@_HYP_SETTINGS
@given(
    items=st.lists(
        st.one_of(
            _SAFE_SEG.map(lambda s: f"src/{s}/*.py"),
            st.tuples(_SAFE_SEG, _SAFE_SEG, _SAFE_SEG).map(lambda t: f"src/{{{t[0]},{t[1]}}}/{t[2]}.py"),
        ),
        min_size=1,
        max_size=5,
    )
)
def test_prop_split_brace_aware_csv_roundtrips_balanced_braces(items: list[str]) -> None:
    joined = ", ".join(items)
    assert split_brace_aware_csv(joined) == items


@_HYP_SETTINGS
@given(chars=st.from_regex(r"[a-z0-9_]{1,6}", fullmatch=True), prefix=_SAFE_SEG)
def test_prop_normalize_glob_char_class_negation_idempotent(chars: str, prefix: str) -> None:
    pat = f"{prefix}/[^{chars}]*.py"
    norm = _normalize_glob_char_class_negation(pat)
    assert norm == f"{prefix}/[!{chars}]*.py"
    assert _normalize_glob_char_class_negation(norm) == norm


@_HYP_SETTINGS
@given(
    route_name=st.from_regex(r"[a-z]{3,8}", fullmatch=True),
    leaf=_SAFE_SEG,
)
def test_prop_literal_bracket_route_never_matches_single_char_as_char_class(
    route_name: str,
    leaf: str,
) -> None:
    pat = f"app/[{route_name}]/{leaf}.tsx"
    assert _match_pattern_with_literal_brackets(pat, pat) is True
    # Single character from inside route_name must NEVER match as a glob char class!
    single_char_path = f"app/{route_name[0]}/{leaf}.tsx"
    assert _match_pattern_with_literal_brackets(single_char_path, pat) is False


@_HYP_SETTINGS
@given(
    dirs=st.lists(_SAFE_SEG, min_size=1, max_size=3),
    leaf=_SAFE_SEG,
    symlink_depth=st.integers(min_value=0, max_value=3),
)
def test_prop_check_not_symlink_rejects_any_symlink_along_path(
    dirs: list[str],
    leaf: str,
    symlink_depth: int,
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        root = base / "repo"
        outside = base / "outside"
        root.mkdir()
        outside.mkdir()
        (outside / "secret.txt").write_text("x", encoding="utf-8")

        # 1. Clean nested path under root must succeed
        clean_dir = root.joinpath(*dirs)
        clean_dir.mkdir(parents=True, exist_ok=True)
        clean_file = clean_dir / f"{leaf}.adoc"
        clean_file.write_text("ok", encoding="utf-8")
        check_not_symlink(clean_file, root=root)

        # 2. Replacing any segment at depth <= len(dirs) with a symlink must fail closed
        depth = min(symlink_depth, len(dirs))
        sym_root = base / "repo_sym"
        sym_root.mkdir()
        cur = sym_root
        for idx in range(depth):
            cur = cur / dirs[idx]
            cur.mkdir(exist_ok=True)
        if depth == len(dirs):
            sym_target = cur / f"{leaf}.adoc"
            sym_target.symlink_to(outside / "secret.txt")
            check_target = sym_target
        else:
            sym_dir = cur / dirs[depth]
            sym_dir.symlink_to(outside)
            check_target = sym_dir.joinpath(*dirs[depth + 1 :], f"{leaf}.adoc")

        raised = False
        try:
            check_not_symlink(check_target, root=sym_root)
        except ValueError:
            raised = True
        assert raised, f"Expected symlink rejection for {check_target}"

        # 3. Canonical validate_contained_path accepts clean paths and rejects symlinks & traversal
        resolved_clean = validate_contained_path(clean_file, root=root)
        assert resolved_clean == clean_file.resolve()
        escape_raised = False
        try:
            validate_contained_path(root / ".." / "outside" / "secret.txt", root=root)
        except ValueError:
            escape_raised = True
        assert escape_raised


@_HYP_SETTINGS
@given(fn_name=_SAFE_IDENT, mod_name=_SAFE_IDENT)
def test_prop_rust_visibility_excludes_cfg_test_and_private_mod_keeps_pub_not_test(
    fn_name: str,
    mod_name: str,
) -> None:
    assert classify_rust_visibility("pub") == "pub"
    assert classify_rust_visibility("pub(crate)") == "restricted"
    assert classify_rust_visibility("pub(super)") == "restricted"
    assert classify_rust_visibility(f"pub(in crate::{mod_name})") == "restricted"
    assert classify_rust_visibility("pub(self)") == "private"
    assert classify_rust_visibility("pub(in self)") == "private"
    assert classify_rust_visibility("") == "none"

    src_cfg_test = f"#[cfg(test)]\nmod {mod_name} {{\n    pub fn {fn_name}() {{}}\n}}\n"
    root_cfg = SgRoot(src_cfg_test, "rust").root()
    fn_cfg = root_cfg.find(kind="function_item")
    assert fn_cfg is not None
    assert is_rust_test_or_private_mod_item(fn_cfg) is True

    src_priv_mod = f"mod {mod_name} {{\n    pub fn {fn_name}() {{}}\n}}\n"
    root_priv = SgRoot(src_priv_mod, "rust").root()
    fn_priv = root_priv.find(kind="function_item")
    assert fn_priv is not None
    assert is_rust_test_or_private_mod_item(fn_priv) is True

    src_pub_prod = f"#[cfg(not(test))]\npub mod {mod_name} {{\n    pub fn {fn_name}() {{}}\n}}\n"
    root_pub = SgRoot(src_pub_prod, "rust").root()
    fn_pub = root_pub.find(kind="function_item")
    assert fn_pub is not None
    assert is_rust_test_or_private_mod_item(fn_pub) is False


@_HYP_SETTINGS
@given(
    exported_names=st.lists(_SAFE_IDENT, min_size=1, max_size=4, unique=True),
    private_name=_SAFE_IDENT,
)
def test_prop_ts_exported_names_sound_and_excludes_private(
    exported_names: list[str],
    private_name: str,
) -> None:
    priv = f"priv_{private_name}"
    lines = [f"export const {name} = 1;" for name in exported_names]
    lines.append(f"const {priv} = 2;")
    src = "\n".join(lines) + "\n"
    root = SgRoot(src, "typescript").root()
    exports = extract_ts_exported_bindings(src, root, "typescript")
    for name in exported_names:
        assert name in exports
    assert priv not in exports


@_HYP_SETTINGS
@given(
    dir_a=_SAFE_SEG,
    dir_b=_SAFE_SEG,
    stem_a=_SAFE_SEG,
    stem_b=_SAFE_SEG,
)
def test_prop_build_spec_path_resolver_unambiguous_and_rejects_ambiguous_bare(
    dir_a: str,
    dir_b: str,
    stem_a: str,
    stem_b: str,
) -> None:
    conn = sqlite3.connect(":memory:")
    ensure_cache_schema(conn)
    folder_a = f"a_{dir_a}"
    folder_b = f"b_{dir_b}"
    path_a = f"eidos/domains/{folder_a}/{stem_a}.adoc"
    path_b = f"eidos/domains/{folder_b}/{stem_b}.adoc"
    # Also insert two colliding basenames in different folders
    dup_1 = f"eidos/domains/{folder_a}/shared.adoc"
    dup_2 = f"eidos/domains/{folder_b}/shared.adoc"
    for eid, fp in (
        ("CAP-ALPHA", path_a),
        ("CAP-BETA", path_b),
        ("CAP-DUP-ONE", dup_1),
        ("CAP-DUP-TWO", dup_2),
    ):
        conn.execute(
            "INSERT INTO entities (id, type, title, status, file_path, data_json) VALUES (?, 'domain/capability', ?, 'active', ?, '{}');",
            (eid, eid, fp),
        )
    conn.commit()
    resolve = build_spec_path_resolver(conn)
    # 1. Exact path with or without eidos/ resolves cleanly
    assert resolve(path_a) == "CAP-ALPHA"
    assert resolve(path_a[6:]) == "CAP-ALPHA"
    # 2. Source-relative traversal from path_a -> path_b resolves cleanly
    rel = posixpath.relpath(path_b, posixpath.dirname(path_a))
    assert resolve(rel, source_file_path=path_a) == "CAP-BETA"
    # 3. Bare ambiguous basename NEVER fabricates an arbitrary ID
    assert resolve("shared.adoc") == "shared.adoc"
    # 4. Source-relative reference from dup_1 to ./shared.adoc disambiguates cleanly
    assert resolve("./shared.adoc", source_file_path=dup_1) == "CAP-DUP-ONE"
    conn.close()


def test_inv_canonical_cross_cutting_primitives_and_properties() -> None:
    """Verify INV-CANONICAL-CROSS-CUTTING-PRIMITIVES across canonical single-source modules and Hypothesis properties."""
    # 1. Exact re-export identity across project_globs, workspace_context, context_globs, and ast_visibility
    assert project.normalize_rel_path is project_globs.normalize_rel_path
    assert project.match_path_pattern is project_globs.match_path_pattern
    assert project.split_brace_aware_csv is project_globs.split_brace_aware_csv
    assert project.match_pattern_with_literal_brackets is project_globs.match_pattern_with_literal_brackets
    assert project.glob_with_literal_brackets is project_globs.glob_with_literal_brackets
    assert project_paths.normalize_rel_path is project_globs.normalize_rel_path
    assert project_paths.match_path_pattern is project_globs.match_path_pattern
    assert context_globs.split_brace_aware_csv is project_globs.split_brace_aware_csv
    assert context_globs._match_pattern_with_literal_brackets is project_globs.match_pattern_with_literal_brackets
    assert context_globs._normalize_glob_char_class_negation is project_globs.normalize_glob_char_class_negation
    assert context_globs._glob_with_literal_brackets is project_globs.glob_with_literal_brackets

    assert project.validate_contained_path is workspace_context.validate_contained_path
    assert project.find_symlink_ancestor is workspace_context.find_symlink_ancestor
    assert project.check_not_symlink is workspace_context.check_not_symlink
    assert project.resolve_workspace_context is workspace_context.resolve_workspace_context

    assert ast_preprocess.classify_rust_visibility is ast_visibility.classify_rust_visibility
    assert ast_preprocess.is_rust_test_or_private_mod_item is ast_visibility.is_rust_test_or_private_mod_item
    assert ast_preprocess.extract_ts_exported_bindings is ast_visibility.extract_ts_exported_bindings
    assert ast_preprocess._is_public_symbol is ast_visibility._is_public_symbol
    assert ast_preprocess._is_component_surface_symbol is ast_visibility._is_component_surface_symbol
    assert ast_preprocess._is_boundary_export_symbol is ast_visibility._is_boundary_export_symbol

    # 2. Execute deterministic Hypothesis property checks directly as invariant proof
    test_prop_normalize_rel_path_idempotent_and_canonical()
    test_prop_normalize_rel_path_preserves_dotfiles()
    test_prop_match_path_pattern_exact_self_match_including_bracket_routes()
    test_prop_brace_glob_distributes_over_match_path_pattern()
    test_prop_split_brace_aware_csv_roundtrips_balanced_braces()
    test_prop_normalize_glob_char_class_negation_idempotent()
    test_prop_literal_bracket_route_never_matches_single_char_as_char_class()
    test_prop_check_not_symlink_rejects_any_symlink_along_path()
    test_prop_rust_visibility_excludes_cfg_test_and_private_mod_keeps_pub_not_test()
    test_prop_ts_exported_names_sound_and_excludes_private()
    test_prop_build_spec_path_resolver_unambiguous_and_rejects_ambiguous_bare()
