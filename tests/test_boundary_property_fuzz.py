"""Deterministic Hypothesis property-based fuzzing for boundary parsers and symlink containment."""

from __future__ import annotations

import os
import re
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
from eidos.plugin.installer import _scan_yaml_flow_sequence, _split_yaml_flow_items
from eidos.portal.mermaid import _sanitize_mermaid_block

_HYP_SETTINGS = settings(max_examples=40, derandomize=True, deadline=None)


def _independent_lstat_contained_oracle(target: Path, *, root: Path) -> bool:
    """Independent step-by-step os.lstat containment oracle verifying zero symlinks below root and zero escape."""
    raw_root = root if root.is_absolute() else (Path.cwd() / root)
    norm_root = Path(os.path.normpath(str(raw_root)))
    try:
        root_res = raw_root.resolve(strict=False)
    except OSError:
        return False
    if os.path.islink(str(raw_root)) or os.path.islink(str(norm_root)):
        return False

    uncollapsed = target if target.is_absolute() else (Path.cwd() / target)
    # Strip root prefix before stepping so benign mount symlinks strictly ABOVE root are ignored.
    matched_prefix: Path | None = None
    for cand_root in (raw_root, norm_root, root_res):
        cand_parts = cand_root.parts
        if uncollapsed.parts[: len(cand_parts)] == cand_parts:
            matched_prefix = cand_root
            break
    if matched_prefix is None:
        # Also recognize an equivalent benign mount-aliased prefix that resolves to root_res before any '..'.
        anchor = uncollapsed.anchor
        scan = Path(anchor) if anchor else Path(".")
        start_i = 1 if anchor else 0
        for part in uncollapsed.parts[start_i:]:
            if part == "..":
                break
            if part in ("", "."):
                continue
            scan = scan / part
            try:
                if not os.path.islink(str(scan)) and scan.resolve(strict=False) == root_res:
                    matched_prefix = scan
                    break
            except OSError:
                return False
    if matched_prefix is None:
        return False

    rel_parts = uncollapsed.parts[len(matched_prefix.parts) :]
    cur = matched_prefix
    depth = 0
    for seg in rel_parts:
        if seg in ("", "."):
            continue
        if seg == "..":
            if depth == 0:
                return False
            depth -= 1
            cur = cur.parent
            continue
        cur = cur / seg
        depth += 1
        try:
            st_info = os.lstat(str(cur))
            if os.path.stat.S_ISLNK(st_info.st_mode):
                return False
        except FileNotFoundError:
            # Non-existent segment cannot be a symlink
            pass
        except OSError:
            return False

    try:
        res_target = uncollapsed.resolve(strict=False)
    except OSError:
        return False
    return res_target == root_res or res_target.is_relative_to(root_res)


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

        # In-repo symlinks (internal, external, escape-and-reenter, loop, dangling)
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
            mix_mount_root=st.booleans(),
            steps=st.lists(step_choices, min_size=1, max_size=5),
        )
        def _check(use_mount: bool, mix_mount_root: bool, steps: list[str]) -> None:
            active_root = mnt_repo if use_mount else repo
            target_base = (repo if use_mount else mnt_repo) if mix_mount_root else active_root
            candidate = target_base.joinpath(*steps)
            oracle_ok = _independent_lstat_contained_oracle(candidate, root=active_root)
            try:
                validate_contained_path(candidate, root=active_root, require_contained=True, error_cls=ValueError)
                actual_ok = True
            except ValueError:
                actual_ok = False
            assert actual_ok == oracle_ok, (
                f"Containment mismatch for {candidate} under root {active_root}: actual={actual_ok}, oracle={oracle_ok}"
            )

        _check()


def _fuzz_mermaid_xss_and_entity_invariance() -> None:
    js_scheme = "jav" + "ascript:"
    vb_scheme = "vb" + "script:"
    unsafe_snippets = st.sampled_from(
        [
            f'click A "{js_scheme}alert(1)"',
            f'click A "{js_scheme}&#x61;lert(1)"',
            'click A "&#106;av&#97;script:alert(1)"',
            'click A "data:text/html,<svg onload=alert(1)>"',
            f'click A "{vb_scheme}msgbox(1)"',
            "click A call evilCallback()",
            "click A callbackFn",
            "%%{init: {'securityLevel': 'loose'}}%%",
            "---\nconfig:\n  securityLevel: loose\n---",
        ]
    )
    safe_snippets = st.sampled_from(
        [
            'A["B&amp;C; &lt;ok&gt;"] --> B["#35;tag &amp; item"]',
            'A[Safe Node] -->|"label; B&C;"| B[Target]',
            'click A "https://example.com/callback?call=1" "View call logs"',
            'click B href "https://docs.example.com/api/call" _blank',
        ]
    )
    noise_text = st.text(
        alphabet=st.sampled_from(list("ABCabc0123 [](){};'\"&#x/:-_\n\t%")),
        min_size=0,
        max_size=40,
    )

    @_HYP_SETTINGS
    @given(
        prefix_ws=st.sampled_from(["", "  ", "\ufeff", "\n\t"]),
        bad_parts=st.lists(unsafe_snippets, min_size=0, max_size=3),
        good_parts=st.lists(safe_snippets, min_size=1, max_size=3),
        sep=st.sampled_from(["\n", "; "]),
        noise=noise_text,
    )
    def _check(
        prefix_ws: str,
        bad_parts: list[str],
        good_parts: list[str],
        sep: str,
        noise: str,
    ) -> None:
        raw = prefix_ws + sep.join(bad_parts) + "\nflowchart TD\n" + sep.join(good_parts) + "\n" + noise
        once = _sanitize_mermaid_block(raw)
        twice = _sanitize_mermaid_block(once)

        # Idempotent and crash-free
        assert twice == once

        # Zero surviving directive blocks, YAML securityLevel overrides, or dangerous click schemes/callbacks
        assert "%%{" not in once
        assert not re.search(r"(?im)^\s*click\s+\S+\s+call\b", once)
        assert not re.search(r"(?im)^\s*click\s+\S+\s+callbackFn\b", once)
        assert js_scheme not in once.lower()
        assert vb_scheme not in once.lower()
        assert "data:text/html" not in once.lower()
        assert "&#106;av&#97;script" not in once.lower()
        assert "securitylevel" not in once.lower()

        # Safe https:// click URLs and safe HTML entities survive sanitization
        if 'click A "https://example.com/callback?call=1" "View call logs"' in good_parts and sep == "\n":
            assert "https://example.com/callback?call=1" in once
        if 'A["B&amp;C; &lt;ok&gt;"] --> B["#35;tag &amp; item"]' in good_parts and sep == "\n":
            assert "&amp;" in once and "&lt;ok&gt;" in once and "#35;tag" in once

    _check()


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
            "..",
            ".",
            "",
        ]
    )
    prefix_strategy = st.sampled_from(["", "./", "././", "/", "C:\\", "\\\\server\\share\\", "a\x00"])
    glob_strategy = st.sampled_from(
        [
            "src/**/*.py",
            "src/**/[id]/page.tsx",
            "app/{a,b}/[a--z]*.ts",
            "app/[--z]/*.py",
            "src///app//*.{py,tsx}",
            "./src/app/",
            "src/[id]/page.tsx",
        ]
    )

    with tempfile.TemporaryDirectory() as td:
        repo_root = Path(td) / "repo"
        (repo_root / "src").mkdir(parents=True)

        @_HYP_SETTINGS
        @given(
            prefix=prefix_strategy,
            segs=st.lists(seg_strategy, min_size=1, max_size=5),
            use_backslash=st.booleans(),
            extra_slashes=st.booleans(),
            trailing_slash=st.booleans(),
            with_repo_root=st.booleans(),
            pattern=glob_strategy,
        )
        def _check(
            prefix: str,
            segs: list[str],
            use_backslash: bool,
            extra_slashes: bool,
            trailing_slash: bool,
            with_repo_root: bool,
            pattern: str,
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
                score = match_path_pattern(norm_repo or "a.py", pattern)
                lit_ok = match_pattern_with_literal_brackets(norm_repo or "a.py", pattern)

            future_warnings = [w for w in caught if issubclass(w.category, FutureWarning)]
            assert not future_warnings, (
                f"Unexpected FutureWarning for raw={raw!r}, pattern={pattern!r}: {future_warnings}"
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
                    if not prefix and not extra_slashes and all(s not in ("", ".", "..") for s in segs):
                        assert norm_repo == norm_lex
            assert isinstance(score, int) and score >= 0
            assert isinstance(lit_ok, bool)
            if norm_repo == "src/[id]/page.tsx" and pattern == "src/[id]/page.tsx":
                assert score > 0 and lit_ok is True

        _check()


def _fuzz_yaml_flow_sequence_invariance() -> None:
    quoted_item = st.one_of(
        st.text(
            alphabet=st.sampled_from(list("abcABC0123 ,._-/[]'")),
            min_size=1,
            max_size=14,
        ).map(lambda s: f"'{s.replace(chr(39), chr(39) * 2)}'"),
        st.text(
            alphabet=st.sampled_from(list("abcABC0123 ,._-/[]'")),
            min_size=1,
            max_size=14,
        ).map(lambda s: f'"{s}"'),
        st.sampled_from(["AGENTS.md", "docs/don't-edit.md", "a/b/c.md", "[nested, 'x,y']"]),
    )

    @_HYP_SETTINGS
    @given(
        items=st.lists(quoted_item, min_size=1, max_size=5),
        multiline=st.booleans(),
        inline_comment=st.sampled_from(["", " # trailing note"]),
    )
    def _check(items: list[str], multiline: bool, inline_comment: str) -> None:
        inner_str = ", ".join(items)
        split_items = _split_yaml_flow_items(inner_str)
        assert len(split_items) == len(items), f"Lost/split items: input={items!r}, parsed={split_items!r}"
        for expected, got in zip(items, split_items, strict=True):
            assert got == expected.strip()

        if multiline:
            lines = ["read: [", *[f"  {it}," for it in items[:-1]], f"  {items[-1]}", f"]{inline_comment}"]
        else:
            lines = [f"read: [{inner_str}]{inline_comment}"]

        col_start = lines[0].index("[")
        scanned = _scan_yaml_flow_sequence(lines, 0, col_start)
        assert scanned is not None, f"Failed to scan valid YAML flow sequence: {lines!r}"
        end_idx, parsed_items, _open_c, _int_c, _close_c = scanned
        assert end_idx == len(lines) - 1
        assert len(parsed_items) == len(items)
        for expected, got in zip(items, parsed_items, strict=True):
            assert got == expected.strip()

    _check()


def test_inv_boundary_parser_property_fuzzing() -> None:
    """INV-BOUNDARY-PARSER-PROPERTY-FUZZING: Run all deterministic Hypothesis boundary parser and containment fuzz suites."""
    _fuzz_containment_oracle()
    _fuzz_mermaid_xss_and_entity_invariance()
    _fuzz_path_and_glob_invariance()
    _fuzz_yaml_flow_sequence_invariance()
