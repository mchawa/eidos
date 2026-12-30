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
from eidos.core.workspace.project_paths import normalize_repo_rel_path

_HYP_SETTINGS = settings(max_examples=100, deadline=None, derandomize=True)

_SAFE_SEG = st.from_regex(r"[a-z][a-z0-9_-]{0,10}", fullmatch=True)
_NON_SHARED_SEG = _SAFE_SEG.filter(lambda s: s != "shared")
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
_DOT_SEG = st.from_regex(r"\.[a-z][a-z0-9_-]{1,8}", fullmatch=True)


@_HYP_SETTINGS
@given(
    parts=_REL_PATH_PARTS,
    lead_slashes=st.integers(min_value=0, max_value=3),
    trail_slashes=st.integers(min_value=0, max_value=3),
    dot_prefixes=st.integers(min_value=0, max_value=2),
    use_backslash=st.booleans(),
    interior_noise=st.sampled_from(("clean", "double_slash", "dot_seg")),
)
def _prop_normalize_rel_path_idempotent_and_canonical(
    parts: list[str],
    lead_slashes: int,
    trail_slashes: int,
    dot_prefixes: int,
    use_backslash: bool,
    interior_noise: str,
) -> None:
    sep = "\\" if use_backslash else "/"
    if interior_noise == "double_slash":
        inner = (sep * 2).join(parts)
    elif interior_noise == "dot_seg":
        inner = f"{sep}.{sep}".join(parts)
    else:
        inner = sep.join(parts)
    raw = ("./" * dot_prefixes) + (sep * lead_slashes) + inner + (sep * trail_slashes)
    norm = normalize_rel_path(raw)
    assert norm == normalize_rel_path(norm)
    assert "\\" not in norm
    assert not norm.startswith("/")
    assert not norm.endswith("/")
    assert not norm.startswith("./")
    if interior_noise == "clean":
        assert norm == "/".join(parts)

    # Repo-relative canonicalizer also collapses interior '//' and '/./' cleanly
    rel_raw = ("./" * dot_prefixes) + inner + (sep * trail_slashes)
    repo_norm, escaped = normalize_repo_rel_path(rel_raw)
    assert escaped is False
    assert repo_norm == "/".join(parts)
    assert normalize_repo_rel_path(repo_norm) == (repo_norm, False)


@_HYP_SETTINGS
@given(dot_a=_DOT_SEG, dot_b=_DOT_SEG, parent=_SAFE_SEG, tail=_SAFE_SEG)
def _prop_normalize_rel_path_preserves_dotfiles(dot_a: str, dot_b: str, parent: str, tail: str) -> None:
    assert normalize_rel_path(f"./{dot_a}/{tail}") == f"{dot_a}/{tail}"
    assert normalize_rel_path(f"/{dot_a}") == dot_a
    # Nested dotfiles at any depth must be preserved verbatim
    assert normalize_rel_path(f"./{dot_a}/{dot_b}/{tail}") == f"{dot_a}/{dot_b}/{tail}"
    assert normalize_rel_path(f"/{parent}/{dot_a}/{dot_b}") == f"{parent}/{dot_a}/{dot_b}"


@_HYP_SETTINGS
@given(parts=_ROUTE_PATH_PARTS)
def _prop_match_path_pattern_exact_self_match_including_bracket_routes(parts: list[str]) -> None:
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
    opt_c=_SAFE_SEG,
    leaf=_SAFE_SEG,
    target_branch=_SAFE_SEG,
    nested=st.booleans(),
)
def _prop_brace_glob_distributes_over_match_path_pattern(
    prefix: str,
    opt_a: str,
    opt_b: str,
    opt_c: str,
    leaf: str,
    target_branch: str,
    nested: bool,
) -> None:
    file_path = f"{prefix}/{target_branch}/{leaf}.py"
    if nested:
        brace_pat = f"{prefix}/{{{opt_a},{{{opt_b},{opt_c}}}}}/*.py"
        branches = (opt_a, opt_b, opt_c)
    else:
        brace_pat = f"{prefix}/{{{opt_a},{opt_b}}}/*.py"
        branches = (opt_a, opt_b)
    expected = max(match_path_pattern(file_path, f"{prefix}/{opt}/*.py") for opt in branches)
    assert match_path_pattern(file_path, brace_pat) == expected
    expanded = expand_brace_globs(brace_pat)
    for opt in branches:
        assert f"{prefix}/{opt}/*.py" in expanded


@_HYP_SETTINGS
@given(
    items=st.lists(
        st.one_of(
            _SAFE_SEG.map(lambda s: f"src/{s}/*.py"),
            st.tuples(_SAFE_SEG, _SAFE_SEG, _SAFE_SEG).map(lambda t: f"src/{{{t[0]},{t[1]}}}/{t[2]}.py"),
            st.tuples(_SAFE_SEG, _SAFE_SEG, _SAFE_SEG, _SAFE_SEG).map(
                lambda t: f"src/{{{t[0]},{{{t[1]},{t[2]}}}}}/{t[3]}.py"
            ),
        ),
        min_size=1,
        max_size=5,
    )
)
def _prop_split_brace_aware_csv_roundtrips_balanced_braces(items: list[str]) -> None:
    joined = ", ".join(items)
    assert split_brace_aware_csv(joined) == items


@_HYP_SETTINGS
@given(chars=st.from_regex(r"[a-z0-9_]{1,6}", fullmatch=True), prefix=_SAFE_SEG)
def _prop_normalize_glob_char_class_negation_idempotent(chars: str, prefix: str) -> None:
    pat = f"{prefix}/[^{chars}]*.py"
    norm = _normalize_glob_char_class_negation(pat)
    assert norm == f"{prefix}/[!{chars}]*.py"
    assert _normalize_glob_char_class_negation(norm) == norm


@_HYP_SETTINGS
@given(
    route_name=st.one_of(
        st.from_regex(r"[a-z]{3,8}", fullmatch=True),
        st.sampled_from(("de", "hi", "no")),
    ),
    char_class_pair=st.sampled_from(("ab", "cd", "ef", "pq", "xy")),
    leaf=_SAFE_SEG,
)
def _prop_literal_bracket_route_never_matches_single_char_as_char_class(
    route_name: str,
    char_class_pair: str,
    leaf: str,
) -> None:
    # Multi-char routes and 2-char contiguous locale routes ([de], [hi], [no]) remain literal segments
    pat = f"app/[{route_name}]/{leaf}.tsx"
    assert _match_pattern_with_literal_brackets(pat, pat) is True
    single_char_path = f"app/{route_name[0]}/{leaf}.tsx"
    assert _match_pattern_with_literal_brackets(single_char_path, pat) is False

    # Non-locale contiguous 2-char bracket pairs ([ab], [cd], ...) act as glob character classes
    cc_pat = f"app/[{char_class_pair}]/{leaf}.tsx"
    assert _match_pattern_with_literal_brackets(f"app/{char_class_pair[0]}/{leaf}.tsx", cc_pat) is True
    assert _match_pattern_with_literal_brackets(f"app/{char_class_pair[1]}/{leaf}.tsx", cc_pat) is True
    assert _match_pattern_with_literal_brackets(f"app/z/{leaf}.tsx", cc_pat) is False


@st.composite
def _dirs_leaf_and_symlink_depth(draw: st.DrawFn) -> tuple[list[str], str, int]:
    """Draw a directory chain, leaf name, and uniform symlink depth in [0, len(dirs)] with zero clamping skew."""
    dirs = draw(st.lists(_SAFE_SEG, min_size=1, max_size=3))
    leaf = draw(_SAFE_SEG)
    depth = draw(st.integers(min_value=0, max_value=len(dirs)))
    return dirs, leaf, depth


def _check_constant_containment_escapes() -> None:
    """Deterministic once-only containment escape verification for constant parent-traversal path."""
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        root = base / "repo"
        outside = base / "outside"
        root.mkdir()
        outside.mkdir()
        (outside / "secret.txt").write_text("x", encoding="utf-8")
        escape_raised = False
        try:
            validate_contained_path(root / ".." / "outside" / "secret.txt", root=root)
        except ValueError:
            escape_raised = True
        assert escape_raised


@_HYP_SETTINGS
@given(sample=_dirs_leaf_and_symlink_depth())
def _prop_check_not_symlink_rejects_any_symlink_along_path(
    sample: tuple[list[str], str, int],
) -> None:
    dirs, leaf, depth = sample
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
        clean_file = clean_dir / f"{leaf}.md"
        clean_file.write_text("ok", encoding="utf-8")
        check_not_symlink(clean_file, root=root)

        # 2. Replacing the segment at exact drawn depth in [0, len(dirs)] with a symlink must fail closed
        sym_root = base / "repo_sym"
        sym_root.mkdir()
        cur = sym_root
        for idx in range(depth):
            cur = cur / dirs[idx]
            cur.mkdir(exist_ok=True)
        if depth == len(dirs):
            sym_target = cur / f"{leaf}.md"
            sym_target.symlink_to(outside / "secret.txt")
            check_target = sym_target
        else:
            sym_dir = cur / dirs[depth]
            sym_dir.symlink_to(outside)
            check_target = sym_dir.joinpath(*dirs[depth + 1 :], f"{leaf}.md")

        raised = False
        try:
            check_not_symlink(check_target, root=sym_root)
        except ValueError:
            raised = True
        assert raised, f"Expected symlink rejection for {check_target}"

        # 3. Canonical validate_contained_path accepts clean paths and rejects depth-dependent '..' escapes
        resolved_clean = validate_contained_path(clean_file, root=root)
        assert resolved_clean == clean_file.resolve()
        escaped_path = root.joinpath(*dirs, *([".."] * (len(dirs) + 1)), "outside", f"{leaf}.txt")
        escape_raised = False
        try:
            validate_contained_path(escaped_path, root=root)
        except ValueError:
            escape_raised = True
        assert escape_raised, f"Expected containment rejection for {escaped_path}"


def _check_rust_visibility_truth_table() -> None:
    """Deterministic once-only truth-table assertions for constant classify_rust_visibility inputs."""
    assert classify_rust_visibility("pub") == "pub"
    assert classify_rust_visibility("pub(crate)") == "restricted"
    assert classify_rust_visibility("pub(super)") == "restricted"
    assert classify_rust_visibility("pub(self)") == "private"
    assert classify_rust_visibility("pub(in self)") == "private"
    assert classify_rust_visibility("") == "none"


_RUST_NON_PRIV_MOD_VIS_ST = st.sampled_from(("pub", "pub(crate)", "pub(super)"))
_RUST_PRIV_MOD_VIS_ST = st.sampled_from(("", "pub(self)", "pub(in self)"))
_RUST_ALL_MOD_VIS_ST = st.one_of(_RUST_NON_PRIV_MOD_VIS_ST, _RUST_PRIV_MOD_VIS_ST)
_RUST_NON_TEST_CFG_ST = st.sampled_from(
    (
        ("", False),
        ("#[cfg(not(test))]", False),
        ("#[cfg(any(test, unix))]", False),
        ('#[cfg(feature = "extra")]', False),
    )
)
_RUST_TEST_CFG_ST = st.sampled_from(
    (
        ("#[cfg(test)]", True),
        ("#[cfg(all(test, unix))]", True),
        ('#[cfg(any(test, all(test, feature = "x")))]', True),
    )
)
_RUST_ALL_CFG_ST = st.one_of(_RUST_NON_TEST_CFG_ST, _RUST_TEST_CFG_ST)


@st.composite
def _rust_nested_mod_case(
    draw: st.DrawFn,
) -> tuple[list[tuple[str, str, str, bool]], str, str, str, bool]:
    """Generate balanced 1..3 level nested Rust module chains exercising both excluded and kept outcomes."""
    n_mods = draw(st.sampled_from((1, 2, 3)))
    mod_names = draw(st.lists(_SAFE_IDENT, min_size=n_mods, max_size=n_mods, unique=True))
    fn_name = draw(_SAFE_IDENT)
    want_kept_prod = draw(st.booleans())
    mods: list[tuple[str, str, str, bool]] = []
    if want_kept_prod:
        for mname in mod_names:
            mvis = draw(_RUST_NON_PRIV_MOD_VIS_ST)
            mcfg, mcfg_is_test = draw(_RUST_NON_TEST_CFG_ST)
            mods.append((mname, mvis, mcfg, mcfg_is_test))
        fn_vis = draw(st.sampled_from(("pub", "pub(crate)", "pub(super)", "")))
        fn_cfg, fn_cfg_is_test = draw(_RUST_NON_TEST_CFG_ST)
    else:
        for mname in mod_names:
            mvis = draw(_RUST_ALL_MOD_VIS_ST)
            mcfg, mcfg_is_test = draw(_RUST_ALL_CFG_ST)
            mods.append((mname, mvis, mcfg, mcfg_is_test))
        fn_vis = draw(_RUST_ALL_MOD_VIS_ST)
        fn_cfg, fn_cfg_is_test = draw(_RUST_ALL_CFG_ST)
    return mods, fn_name, fn_vis, fn_cfg, fn_cfg_is_test


@_HYP_SETTINGS
@given(case=_rust_nested_mod_case(), scope_ident=_SAFE_IDENT)
def _prop_rust_visibility_excludes_cfg_test_and_private_mod_keeps_pub_not_test(
    case: tuple[list[tuple[str, str, str, bool]], str, str, str, bool],
    scope_ident: str,
) -> None:
    # Dynamic visibility classification across scoped paths and comment-interleaved modifiers
    assert classify_rust_visibility(f"pub(in crate::{scope_ident})") == "restricted"
    assert classify_rust_visibility(f"pub(in super::{scope_ident})") == "restricted"
    assert classify_rust_visibility(f"pub /* {scope_ident} */ (crate)") == "restricted"
    assert classify_rust_visibility(f"pub /* {scope_ident} */ (self)") == "private"
    assert classify_rust_visibility(f"pub /* {scope_ident} */") == "pub"

    mods, fn_name, fn_vis, fn_cfg, fn_cfg_is_test = case
    lines: list[str] = []
    for depth_i, (mname, mvis, mcfg, _is_test) in enumerate(mods):
        indent = "    " * depth_i
        if mcfg:
            lines.append(f"{indent}{mcfg}")
        vis_prefix = f"{mvis} " if mvis else ""
        lines.append(f"{indent}{vis_prefix}mod {mname} {{")

    fn_indent = "    " * len(mods)
    if fn_cfg:
        lines.append(f"{fn_indent}{fn_cfg}")
    fn_vis_prefix = f"{fn_vis} " if fn_vis else ""
    lines.append(f"{fn_indent}{fn_vis_prefix}fn {fn_name}() {{}}")

    for depth_i in range(len(mods) - 1, -1, -1):
        lines.append(f"{'    ' * depth_i}}}")

    src = "\n".join(lines) + "\n"
    root = SgRoot(src, "rust").root()
    fn_node = root.find(kind="function_item")
    assert fn_node is not None

    expected_excluded = (
        fn_cfg_is_test
        or fn_vis in ("pub(self)", "pub(in self)")
        or any(mcfg_is_test or mvis in ("", "pub(self)", "pub(in self)") for _nm, mvis, _mcfg, mcfg_is_test in mods)
    )
    assert is_rust_test_or_private_mod_item(fn_node) is expected_excluded, (
        f"Unexpected Rust visibility exclusion for:\n{src}\nexpected={expected_excluded}"
    )


_TS_DECL_KIND_ST = st.sampled_from(("const", "function", "class", "type", "interface"))


@st.composite
def _ts_export_decls(draw: st.DrawFn) -> tuple[list[tuple[str, str]], str]:
    """Generate unique exported TS declarations across const/function/class/type/interface plus a private name."""
    names = draw(st.lists(_SAFE_IDENT, min_size=1, max_size=5, unique=True))
    decls = [(draw(_TS_DECL_KIND_ST), name) for name in names]
    private_name = draw(_SAFE_IDENT)
    return decls, private_name


@_HYP_SETTINGS
@given(sample=_ts_export_decls())
def _prop_ts_exported_names_sound_and_excludes_private(
    sample: tuple[list[tuple[str, str]], str],
) -> None:
    decls, private_name = sample
    priv_const = f"priv_c_{private_name}"
    priv_fn = f"priv_f_{private_name}"
    priv_iface = f"priv_i_{private_name}"

    lines: list[str] = []
    exported_names: list[str] = []
    for kind, name in decls:
        exported_names.append(name)
        if kind == "const":
            lines.append(f"export const {name} = 1;")
        elif kind == "function":
            lines.append(f"export function {name}() {{ return 1; }}")
        elif kind == "class":
            lines.append(f"export class {name} {{}}")
        elif kind == "type":
            lines.append(f"export type {name} = string;")
        else:
            lines.append(f"export interface {name} {{ id: number; }}")
    lines.append(f"const {priv_const} = 2;")
    lines.append(f"function {priv_fn}() {{ return 2; }}")
    lines.append(f"interface {priv_iface} {{ secret: boolean; }}")
    src = "\n".join(lines) + "\n"
    root = SgRoot(src, "typescript").root()
    exports = extract_ts_exported_bindings(src, root, "typescript")
    assert exports == set(exported_names)


@_HYP_SETTINGS
@given(
    dir_a=_SAFE_SEG,
    dir_b=_SAFE_SEG,
    stem_a=_NON_SHARED_SEG,
    stem_b=_NON_SHARED_SEG,
)
def _prop_build_spec_path_resolver_unambiguous_and_rejects_ambiguous_bare(
    dir_a: str,
    dir_b: str,
    stem_a: str,
    stem_b: str,
) -> None:
    conn = sqlite3.connect(":memory:")
    ensure_cache_schema(conn)
    folder_a = f"a_{dir_a}"
    folder_b = f"b_{dir_b}"
    path_a = f"eidos/domains/{folder_a}/{stem_a}.md"
    path_b = f"eidos/domains/{folder_b}/{stem_b}.md"
    # Also insert two colliding basenames in different folders
    dup_1 = f"eidos/domains/{folder_a}/shared.md"
    dup_2 = f"eidos/domains/{folder_b}/shared.md"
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
    assert resolve("shared.md") == "shared.md"
    # 4. Source-relative reference from dup_1 to ./shared.md disambiguates cleanly
    assert resolve("./shared.md", source_file_path=dup_1) == "CAP-DUP-ONE"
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

    # 2. Deterministic once-only checks (truth tables and constant escape paths)
    _check_rust_visibility_truth_table()
    _check_constant_containment_escapes()

    # 3. Execute deterministic Hypothesis property checks exactly once as invariant proof
    _prop_normalize_rel_path_idempotent_and_canonical()
    _prop_normalize_rel_path_preserves_dotfiles()
    _prop_match_path_pattern_exact_self_match_including_bracket_routes()
    _prop_brace_glob_distributes_over_match_path_pattern()
    _prop_split_brace_aware_csv_roundtrips_balanced_braces()
    _prop_normalize_glob_char_class_negation_idempotent()
    _prop_literal_bracket_route_never_matches_single_char_as_char_class()
    _prop_check_not_symlink_rejects_any_symlink_along_path()
    _prop_rust_visibility_excludes_cfg_test_and_private_mod_keeps_pub_not_test()
    _prop_ts_exported_names_sound_and_excludes_private()
    _prop_build_spec_path_resolver_unambiguous_and_rejects_ambiguous_bare()
