"""Deterministic Hypothesis property-based fuzzing for boundary parsers and symlink containment."""

from __future__ import annotations

import os
import tempfile
import warnings
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from eidos.core.workspace.project_globs import (
    match_path_pattern,
    match_pattern_with_literal_brackets,
    normalize_rel_path,
)
from eidos.core.workspace.project_paths import normalize_repo_rel_path
from eidos.core.workspace.workspace_context import validate_contained_path

_HYP_SETTINGS = settings(max_examples=150, derandomize=True, deadline=None)

# Declarative fixture graph specification for containment testing (zero production-code mirroring):
# Every path tuple below is a symlink placed inside the fixture repo root.
_FIXTURE_SYMLINK_NODES: frozenset[tuple[str, ...]] = frozenset(
    {
        ("link_in",),
        ("link_out",),
        ("dir_a", "link_parent"),
        ("link_loop",),
        ("link_dangling",),
    }
)


def _declarative_fixture_containment_oracle(
    *,
    starts_in_repo: bool,
    steps: list[str],
    symlink_nodes: frozenset[tuple[str, ...]] = _FIXTURE_SYMLINK_NODES,
) -> bool:
    """Declarative graph oracle over the known fixture topology: pure stack semantics with zero filesystem calls.

    In the fixture, any candidate starting outside root cannot enter root through fixture step names,
    popping '..' at root depth escapes containment, and stepping onto or through any declared symlink
    node below root is rejected even if a subsequent '..' pops back out.
    """
    if not starts_in_repo:
        return False
    stack: list[str] = []
    for seg in steps:
        if seg in ("", "."):
            continue
        if seg == "..":
            if not stack:
                return False
            stack.pop()
            continue
        stack.append(seg)
        if tuple(stack) in symlink_nodes:
            return False
    return True


def _fuzz_containment_oracle() -> None:
    if os.name == "nt":
        return

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        real_mount = base / "real_mount"
        repo = real_mount / "service"
        outside = base / "outside"
        (repo / "dir_a" / "dir_b").mkdir(parents=True)
        (repo / "dir_c").mkdir(parents=True)
        (outside / "secret").mkdir(parents=True)

        # Benign mount parent symlink strictly above repo
        mnt_link = base / "mnt_link"
        mnt_link.symlink_to(real_mount)
        mnt_repo = mnt_link / "service"

        # In-repo symlinks matching _FIXTURE_SYMLINK_NODES (contained, escaping, nested escaping, loop, dangling)
        (repo / "link_in").symlink_to(repo / "dir_c")
        (repo / "link_out").symlink_to(outside)
        (repo / "dir_a" / "link_parent").symlink_to(outside)
        (repo / "link_loop").symlink_to(repo / "link_loop")
        (repo / "link_dangling").symlink_to(outside / "does_not_exist")

        step_choices = st.sampled_from(
            [
                "service",
                "dir_a",
                "dir_b",
                "dir_c",
                "link_in",
                "link_out",
                "link_parent",
                "link_loop",
                "link_dangling",
                "..",
                "new_file.txt",
                "fresh_dir",
                ".",
            ]
        )

        @_HYP_SETTINGS
        @given(
            use_mount=st.booleans(),
            start_mode=st.sampled_from(("active_root", "other_mount_root", "outside")),
            steps=st.lists(step_choices, min_size=1, max_size=5),
        )
        def _check(use_mount: bool, start_mode: str, steps: list[str]) -> None:
            active_root = mnt_repo if use_mount else repo
            if start_mode == "active_root":
                target_base = active_root
            elif start_mode == "other_mount_root":
                target_base = repo if use_mount else mnt_repo
            else:
                target_base = outside
            candidate = target_base.joinpath(*steps)
            oracle_ok = _declarative_fixture_containment_oracle(
                starts_in_repo=(start_mode != "outside"),
                steps=steps,
            )
            try:
                validate_contained_path(candidate, root=active_root, require_contained=True, error_cls=ValueError)
                actual_ok = True
            except ValueError:
                actual_ok = False
            assert actual_ok == oracle_ok, (
                f"Containment mismatch for {candidate} under root {active_root}: actual={actual_ok}, oracle={oracle_ok}"
            )

        _check()


_CLEAN_SEG_ST = st.from_regex(r"[a-z][a-z0-9_-]{1,8}", fullmatch=True)
_BRACKET_ROUTE_SEG_ST = st.sampled_from(
    [
        "[id]",
        "[slug]",
        "[...slug]",
        "[[...catchall]]",
        "[locale]",
        "[de]",
    ]
)
_EXT_ST = st.sampled_from(("py", "ts", "tsx", "go"))


@st.composite
def _matching_and_disjoint_glob_cases(
    draw: st.DrawFn,
) -> tuple[str, list[str], list[str], str, str, str]:
    """Generate a concrete repo-relative path (often with Next.js/SvelteKit bracket routes),
    matching patterns, disjoint non-matching patterns, and a specificity ladder (exact, dir_prefix, root_wildcard)."""
    root_dir = draw(st.sampled_from(("src", "app", "packages")))
    disjoint_root = "other_root"
    use_bracket = draw(st.booleans())
    mid_segs: list[str] = []
    bracket_seg: str | None = None
    if use_bracket:
        bracket_seg = draw(_BRACKET_ROUTE_SEG_ST)
        mid_segs.append(bracket_seg)
    if draw(st.booleans()):
        mid_segs.append(draw(_CLEAN_SEG_ST))
    leaf_stem = draw(st.sampled_from(("page", "route", "index", "mod", "handler")))
    ext = draw(_EXT_ST)
    disjoint_ext = "rs"

    rel_path = "/".join([root_dir, *mid_segs, f"{leaf_stem}.{ext}"])
    parent_dir = "/".join([root_dir, *mid_segs])
    root_wildcard = f"**/*.{ext}"

    matching_patterns = [
        rel_path,
        parent_dir,
        f"{root_dir}/**/*.{ext}",
        root_wildcard,
        f"{root_dir}/**/*.{{{ext},{disjoint_ext}}}",
    ]
    if bracket_seg is not None:
        matching_patterns.append(
            f"{root_dir}/**/{bracket_seg}/**/*.{ext}"
            if len(mid_segs) > 1
            else f"{root_dir}/**/{bracket_seg}/{leaf_stem}.{ext}"
        )

    disjoint_patterns = [
        f"{disjoint_root}/**/*.{ext}",
        f"{root_dir}/**/*.{disjoint_ext}",
        f"{disjoint_root}/{leaf_stem}.{ext}",
        f"{root_dir}/nonexistent_sub/{leaf_stem}.{ext}",
    ]
    return rel_path, matching_patterns, disjoint_patterns, rel_path, parent_dir, root_wildcard


def _fuzz_path_and_glob_invariance() -> None:
    seg_strategy = st.sampled_from(
        [
            "src",
            "app",
            "[id]",
            "[...slug]",
            "a.py",
            "page.tsx",
            "sub",
            "link_in",
            "link_out",
            "..",
            ".",
            "",
        ]
    )
    prefix_strategy = st.sampled_from(["", "./", "././", "/", "C:\\", "\\\\server\\share\\", "a\x00"])
    tricky_char_class_patterns = st.sampled_from(
        [
            "app/{a,b}/[a--z]*.ts",
            "app/[--z]/*.py",
            "src///app//*.{py,tsx}",
            "src/**/[id]/page.tsx",
            "src/[...slug]/route.ts",
        ]
    )

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        repo_root = base / "repo"
        outside = base / "outside"
        (repo_root / "src" / "real_dir").mkdir(parents=True)
        (repo_root / "src" / "[id]").mkdir(parents=True)
        (repo_root / "src" / "[...slug]").mkdir(parents=True)
        outside.mkdir(parents=True)
        if os.name != "nt":
            (repo_root / "src" / "link_in").symlink_to(repo_root / "src" / "real_dir")
            (repo_root / "src" / "link_out").symlink_to(outside)

        @_HYP_SETTINGS
        @given(
            prefix=prefix_strategy,
            segs=st.lists(seg_strategy, min_size=1, max_size=5),
            use_backslash=st.booleans(),
            extra_slashes=st.booleans(),
            trailing_slash=st.booleans(),
            with_repo_root=st.booleans(),
            tricky_pat=tricky_char_class_patterns,
        )
        def _check_normalization(
            prefix: str,
            segs: list[str],
            use_backslash: bool,
            extra_slashes: bool,
            trailing_slash: bool,
            with_repo_root: bool,
            tricky_pat: str,
        ) -> None:
            joiner = "//" if extra_slashes else "/"
            raw = prefix + joiner.join(segs) + ("/" if trailing_slash else "")
            if use_backslash:
                raw = raw.replace("/", "\\")

            eff_root = repo_root if with_repo_root else None
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                norm_repo, escaped = normalize_repo_rel_path(
                    raw,
                    repo_root=eff_root,
                    reject_escaping_symlinks=True,
                )
                norm_again, escaped_again = normalize_repo_rel_path(
                    norm_repo,
                    repo_root=eff_root,
                    reject_escaping_symlinks=True,
                )
                norm_lex = normalize_rel_path(raw)
                # Exercise tricky regex char-class patterns for zero FutureWarnings
                _ = match_path_pattern(norm_repo or "a.py", tricky_pat)

            future_warnings = [w for w in caught if issubclass(w.category, FutureWarning)]
            assert not future_warnings, (
                f"Unexpected FutureWarning for raw={raw!r}, pattern={tricky_pat!r}: {future_warnings}"
            )
            if "\x00" in raw:
                assert (norm_repo, escaped) == ("", True)
            else:
                assert norm_again == norm_repo, (
                    f"Non-idempotent normalize_repo_rel_path({raw!r}): {norm_repo!r} -> {norm_again!r}"
                )
                assert escaped_again is escaped
                assert "//" not in norm_repo
                assert "\\" not in norm_repo
                if prefix in ("/", "C:\\", "\\\\server\\share\\") and os.name != "nt":
                    assert escaped is True
                if not escaped:
                    assert normalize_rel_path(norm_repo) == norm_repo
                    if (
                        not prefix
                        and not extra_slashes
                        and all(s not in ("", ".", "..", "link_in", "link_out") for s in segs)
                    ):
                        assert norm_repo == norm_lex

        # Real symlink checks inside the fixture repo (escaping rejected; contained dereferenced or preserved)
        if os.name != "nt":

            @_HYP_SETTINGS
            @given(leaf=_CLEAN_SEG_ST, ext=_EXT_ST)
            def _check_repo_symlinks(leaf: str, ext: str) -> None:
                _, esc_out = normalize_repo_rel_path(
                    f"src/link_out/{leaf}.{ext}",
                    repo_root=repo_root,
                    reject_escaping_symlinks=True,
                )
                assert esc_out is True

                deref_in, esc_in = normalize_repo_rel_path(
                    f"src/link_in/{leaf}.{ext}",
                    repo_root=repo_root,
                    reject_escaping_symlinks=True,
                )
                assert esc_in is False
                assert deref_in == f"src/real_dir/{leaf}.{ext}"

                pres_in, esc_pres = normalize_repo_rel_path(
                    f"src/link_in/{leaf}.{ext}",
                    repo_root=repo_root,
                    reject_escaping_symlinks=True,
                    preserve_contained_symlinks=True,
                )
                assert esc_pres is False
                assert pres_in == f"src/link_in/{leaf}.{ext}"

            _check_repo_symlinks()

        @_HYP_SETTINGS
        @given(case=_matching_and_disjoint_glob_cases())
        def _check_globs(case: tuple[str, list[str], list[str], str, str, str]) -> None:
            rel_path, matching_patterns, disjoint_patterns, exact_pat, dir_prefix, root_wildcard = case
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                for pat in matching_patterns:
                    score = match_path_pattern(rel_path, pat)
                    assert score > 0, f"Expected match_path_pattern({rel_path!r}, {pat!r}) > 0, got {score}"
                    assert match_pattern_with_literal_brackets(rel_path, pat) is True, (
                        f"Expected literal-bracket match for ({rel_path!r}, {pat!r})"
                    )
                for pat in disjoint_patterns:
                    score = match_path_pattern(rel_path, pat)
                    assert score == 0, f"Expected disjoint score 0 for ({rel_path!r}, {pat!r}), got {score}"
                    assert match_pattern_with_literal_brackets(rel_path, pat) is False, (
                        f"Expected disjoint literal-bracket False for ({rel_path!r}, {pat!r})"
                    )

                exact_score = match_path_pattern(rel_path, exact_pat)
                prefix_score = match_path_pattern(rel_path, dir_prefix)
                wildcard_score = match_path_pattern(rel_path, root_wildcard)
                assert exact_score > prefix_score > wildcard_score > 0, (
                    f"Broken specificity ladder for {rel_path!r}: exact={exact_score}, prefix={prefix_score}, wildcard={wildcard_score}"
                )

                # Literal bracket routes must NEVER be treated as single-char glob character classes
                if "[id]" in rel_path:
                    char_spoof = rel_path.replace("[id]", "i")
                    assert match_path_pattern(char_spoof, rel_path) == 0
                    assert match_pattern_with_literal_brackets(char_spoof, rel_path) is False

            future_warnings = [w for w in caught if issubclass(w.category, FutureWarning)]
            assert not future_warnings, f"Unexpected FutureWarning on {rel_path!r}: {future_warnings}"

        _check_normalization()
        _check_globs()


def test_inv_boundary_parser_property_fuzzing() -> None:
    """INV-BOUNDARY-PARSER-PROPERTY-FUZZING: Run all deterministic Hypothesis boundary parser and containment fuzz suites."""
    _fuzz_containment_oracle()
    _fuzz_path_and_glob_invariance()
