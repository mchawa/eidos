"""Declarative expect: post-condition and modify-digest verification for SpecDeltas (CMP-DELTA-ENGINE)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from eidos.core.lifecycle.delta_baseline import (
    _git_rel_path,
    _inspect_delta_git_creation,
    _is_shallow_git_repo,
    _resolve_git_baseline_sha,
    _resolve_git_repo_root,
)
from eidos.core.spec.parser import extract_frontmatter, split_frontmatter_and_body, strip_markdown_comments

_PROSE_EXPECT_FIELDS: frozenset[str] = frozenset(
    {
        "rule",
        "description",
        "motivation",
        "summary",
        "title",
        "details",
        "decision",
        "rationale",
    }
)


def _resolve_frontmatter_path(target_dict: dict[str, Any], key_path: str) -> tuple[bool, Any]:
    """Resolve an exact or dot-separated key path across nested dicts and lists of dicts."""
    if not isinstance(target_dict, dict):
        return False, None
    if key_path in target_dict:
        return True, target_dict[key_path]
    if "." not in key_path:
        return False, None
    segments = key_path.split(".")
    if len(segments) < 2 or any(not seg for seg in segments):
        return False, None
    current: Any = target_dict
    for seg in segments:
        if isinstance(current, dict):
            if seg not in current:
                return False, None
            current = current[seg]
        elif isinstance(current, list):
            if not current:
                return False, []
            projected: list[Any] = []
            found_any = False
            for elem in current:
                if isinstance(elem, dict) and seg in elem:
                    found_any = True
                    val = elem[seg]
                    if isinstance(val, list):
                        projected.extend(val)
                    else:
                        projected.append(val)
            if not found_any:
                return False, None
            current = projected
        else:
            return False, None
    return True, current


def _strip_spec_comments(raw_text: str) -> str:
    """Strip YAML frontmatter '#' comment lines and Markdown HTML comment lines/blocks."""
    raw_yaml, body = split_frontmatter_and_body(raw_text)
    if raw_yaml is not None:
        fm_lines = [ln for ln in raw_yaml.splitlines() if not ln.strip().startswith("#")]
        fm_out = ["---", *fm_lines, "---"]
        body_clean = strip_markdown_comments(body)
        if body_clean:
            return "\n".join(fm_out) + "\n" + body_clean
        return "\n".join(fm_out)
    cleaned_no_bom = raw_text.lstrip("\ufeff")
    lines = cleaned_no_bom.splitlines()
    if lines and lines[0].strip() == "---":
        fm_unclosed = [lines[0], *[ln for ln in lines[1:] if not ln.strip().startswith("#")]]
        return "\n".join(fm_unclosed)
    return strip_markdown_comments(raw_text)


def _normalize_expect_spec(
    expect: dict[str, Any] | None,
) -> tuple[list[str], list[str], dict[str, Any]]:
    """Normalize structured (body/frontmatter) expect assertions into (contains, not_contains, frontmatter)."""
    contains_items: list[str] = []
    not_contains_items: list[str] = []
    fm_expectations: dict[str, Any] = {}
    if not isinstance(expect, dict) or not expect:
        return contains_items, not_contains_items, fm_expectations

    def _extend_str_list(dest: list[str], raw_val: Any) -> None:
        if isinstance(raw_val, list):
            for item in raw_val:
                if item is not None:
                    dest.append(str(item))
        elif raw_val is not None:
            dest.append(str(raw_val))

    body_block = expect.get("body")
    if isinstance(body_block, dict):
        if "contains" in body_block:
            _extend_str_list(contains_items, body_block["contains"])
        if "not_contains" in body_block:
            _extend_str_list(not_contains_items, body_block["not_contains"])

    fm_block = expect.get("frontmatter")
    if isinstance(fm_block, dict):
        for fk, fv in fm_block.items():
            if fk == "custom" and isinstance(fv, dict):
                fm_expectations.update(fv)
            else:
                fm_expectations[fk] = fv

    return contains_items, not_contains_items, fm_expectations


def _evaluate_declarative_postcondition(
    m: dict[str, Any],
    target: str,
    specs_by_id: dict[str, tuple[Path, str, dict[str, Any]]],
    invariant_map: dict[str, tuple[Path, dict[str, Any]]],
    target_file: Path | None = None,
    diagnostics: list[str] | None = None,
) -> bool | None:
    """Evaluate declarative expect block if present on a mutation.

    Returns True if satisfied, False if unsatisfied, or None if no declarative post-condition is specified.
    """
    expect = m.get("expect")
    if isinstance(expect, dict) and expect:
        unsupported_top = [k for k in expect if k not in ("body", "frontmatter")]
        if unsupported_top:
            if diagnostics is not None:
                diagnostics.append(
                    f"expect contains unsupported top-level keys {unsupported_top} (expected 'body' and/or 'frontmatter')"
                )
            return False

        body_block = expect.get("body")
        if body_block is not None:
            if not isinstance(body_block, dict):
                if diagnostics is not None:
                    diagnostics.append("expect.body must be a mapping")
                return False
            unsupported_body = [k for k in body_block if k not in ("contains", "not_contains")]
            if unsupported_body:
                if diagnostics is not None:
                    diagnostics.append(
                        f"expect.body contains unsupported keys {unsupported_body} (expected 'contains' and/or 'not_contains')"
                    )
                return False

        fm_block = expect.get("frontmatter")
        if fm_block is not None and not isinstance(fm_block, dict):
            if diagnostics is not None:
                diagnostics.append("expect.frontmatter must be a mapping")
            return False

        contains_items, not_contains_items, fm_expectations = _normalize_expect_spec(expect)
        contains_items = [item for item in contains_items if item]
        not_contains_items = [item for item in not_contains_items if item]
        if not contains_items and not not_contains_items and not fm_expectations:
            return None

        target_dict: dict[str, Any] = {}
        raw_text = ""
        if target in invariant_map:
            inv_path, inv_data = invariant_map[target]
            target_dict = inv_data
            if inv_path.exists():
                raw_text = inv_path.read_text(encoding="utf-8")
        elif target in specs_by_id:
            spec_path, _, spec_fm = specs_by_id[target]
            target_dict = spec_fm or {}
            if spec_path.exists():
                raw_text = spec_path.read_text(encoding="utf-8")
        elif target_file is not None and target_file.exists():
            raw_text = target_file.read_text(encoding="utf-8")
            parsed_fm, _, _ = extract_frontmatter(raw_text)
            if isinstance(parsed_fm, dict):
                target_dict = parsed_fm

        uncommented_body = ""
        if raw_text:
            fm_dict, extracted_body, fm_err = extract_frontmatter(raw_text)
            if fm_dict is not None and fm_err is None:
                uncommented_body = strip_markdown_comments(extracted_body) if extracted_body else ""
            else:
                uncommented_body = _strip_spec_comments(raw_text)

        for needle in contains_items:
            if needle not in uncommented_body:
                if diagnostics is not None:
                    diagnostics.append(f"body.contains missing '{needle}'")
                return False

        for forbidden in not_contains_items:
            if forbidden and forbidden in uncommented_body:
                if diagnostics is not None:
                    diagnostics.append(f"body.not_contains matched forbidden '{forbidden}'")
                return False

        for k, exp_v in fm_expectations.items():
            if "." in k:
                segs = k.split(".")
                if len(segs) < 2 or any(not seg for seg in segs):
                    if diagnostics is not None:
                        diagnostics.append(f"frontmatter.{k} has malformed dotted key path")
                    return False
            found_key, actual = _resolve_frontmatter_path(target_dict, k)
            leaf_key = k.rsplit(".", 1)[-1]
            is_prose = leaf_key in _PROSE_EXPECT_FIELDS
            if exp_v is None:
                if found_key and actual is not None:
                    if diagnostics is not None:
                        diagnostics.append(f"frontmatter.{k} expected None (absent/deleted), got {actual!r}")
                    return False
                continue
            if not found_key:
                if isinstance(actual, list) and isinstance(exp_v, list) and not exp_v:
                    continue
                if diagnostics is not None:
                    diagnostics.append(f"frontmatter.{k} expected {exp_v!r}, got None")
                return False
            if isinstance(exp_v, str) and isinstance(actual, str):
                if is_prose:
                    matched_prose = (
                        (actual.strip() == "") if not exp_v.strip() else (exp_v in actual or actual == exp_v)
                    )
                    if not matched_prose:
                        if diagnostics is not None:
                            diagnostics.append(f"frontmatter.{k} expected '{exp_v}', got '{actual}'")
                        return False
                elif actual.strip() != exp_v.strip():
                    if diagnostics is not None:
                        diagnostics.append(f"frontmatter.{k} expected '{exp_v}', got '{actual}'")
                    return False
            elif isinstance(actual, list) and isinstance(exp_v, list):
                if not exp_v:
                    if actual:
                        if diagnostics is not None:
                            diagnostics.append(f"frontmatter.{k} expected empty list [], got {actual}")
                        return False
                    continue
                missing_items = [
                    item
                    for item in exp_v
                    if item not in actual
                    and not (
                        is_prose
                        and isinstance(item, str)
                        and bool(item.strip())
                        and any(isinstance(a, str) and item in a for a in actual)
                    )
                ]
                if missing_items:
                    if diagnostics is not None:
                        diagnostics.append(f"frontmatter.{k} missing expected list items {missing_items} in {actual}")
                    return False
            elif isinstance(actual, list) and not isinstance(exp_v, list):
                matched_in_list = exp_v in actual or (
                    is_prose
                    and isinstance(exp_v, str)
                    and bool(exp_v.strip())
                    and any(isinstance(a, str) and exp_v in a for a in actual)
                )
                if not matched_in_list:
                    if diagnostics is not None:
                        diagnostics.append(f"frontmatter.{k} missing '{exp_v}' in {actual}")
                    return False
            elif isinstance(actual, str) and isinstance(exp_v, list) and exp_v:
                missing_items = [
                    item
                    for item in exp_v
                    if not (
                        isinstance(item, str)
                        and (
                            ((actual.strip() == "") if not item.strip() else (item in actual or actual == item))
                            if is_prose
                            else actual.strip() == item.strip()
                        )
                    )
                ]
                if missing_items:
                    if diagnostics is not None:
                        diagnostics.append(f"frontmatter.{k} missing expected list items {missing_items} in {actual!r}")
                    return False
            elif actual != exp_v:
                if diagnostics is not None:
                    diagnostics.append(f"frontmatter.{k} expected {exp_v!r}, got {actual!r}")
                return False
        return True

    return None


def _is_shallow_committed_delta(
    eidos_dir: Path,
    delta_file: Path,
    *,
    creation_cache: dict[tuple[Path, str, bool, str], tuple[bool, str | None, bool]] | None = None,
    git_repo_root: Path | None = None,
    snapshot_root: Path | None = None,
    git_sub_prefix: str = "",
    head_ref: str = "HEAD",
) -> bool:
    """Return True if delta_file is committed in a shallow Git clone whose pre-delta parent commit is grafted away."""
    repo_root = git_repo_root.resolve() if git_repo_root is not None else _resolve_git_repo_root(eidos_dir)
    if repo_root is None or not _is_shallow_git_repo(repo_root):
        return False
    rel_delta = _git_rel_path(delta_file, repo_root, snapshot_root=snapshot_root, git_sub_prefix=git_sub_prefix)
    if rel_delta is None:
        return False
    delta_in_head, _earliest, has_parent = _inspect_delta_git_creation(
        repo_root,
        rel_delta,
        check_in_head=True,
        head_ref=head_ref,
        creation_cache=creation_cache,
    )
    return bool(delta_in_head and not has_parent)


def _extract_decision_ids(raw_decisions: Any) -> set[str]:
    """Extract non-empty DEC-* identifiers from a frontmatter decisions list."""
    ids: set[str] = set()
    if isinstance(raw_decisions, list):
        for entry in raw_decisions:
            if isinstance(entry, dict):
                dec_id = str(entry.get("id") or "").strip()
                if dec_id:
                    ids.add(dec_id)
    return ids


def _extract_expected_decision_ids(mutation: dict[str, Any]) -> set[str]:
    """Extract expected DEC-* IDs declared under mutation.expect.frontmatter (including custom)."""
    expect = mutation.get("expect")
    if not isinstance(expect, dict):
        return set()
    exp_fm = expect.get("frontmatter")
    if not isinstance(exp_fm, dict):
        return set()
    ids: set[str] = set()
    mappings: list[dict[str, Any]] = [exp_fm]
    custom_fm = exp_fm.get("custom")
    if isinstance(custom_fm, dict):
        mappings.append(custom_fm)
    for mapping in mappings:
        raw_dec_ids = mapping.get("decisions.id")
        if isinstance(raw_dec_ids, str) and raw_dec_ids.strip():
            ids.add(raw_dec_ids.strip())
        elif isinstance(raw_dec_ids, list):
            for item in raw_dec_ids:
                if isinstance(item, str) and item.strip():
                    ids.add(item.strip())
        ids.update(_extract_decision_ids(mapping.get("decisions")))
    return ids


def _verify_modify_target_digest(
    *,
    cur_sha: str,
    decl_ok: bool | None,
    diag: list[str],
    delta_status: str,
    shallow_committed: bool,
    target_label: str,
    lookup_target: str,
    eidos_dir: Path,
    delta_file: Path,
    target_file: Path,
    rev_cache: dict[Path, list[str]],
    blob_cache: dict[tuple[str, str], tuple[bytes | None, dict[str, Any] | None]],
    creation_cache: dict[tuple[Path, str, bool, str], tuple[bool, str | None, bool]],
    git_repo_root: Path | None,
    snapshot_root: Path | None,
    git_sub_prefix: str,
    head_ref: str = "HEAD",
    base_ref: str | None = None,
) -> tuple[bool, str, str | None]:
    """Evaluate post-condition + pre-delta Git baseline digest comparison for ``op == 'modify'``."""
    unchanged_msg = f"{target_label} '{lookup_target}' digest matches pre-delta baseline (no modification detected)."
    if decl_ok is not None:
        if not decl_ok:
            return False, "UNMODIFIED", ("; ".join(diag) if diag else "Declarative expect post-condition failed.")
        if delta_status == "applied":
            return True, "FOUND", None
        base_sha = _resolve_git_baseline_sha(
            eidos_dir,
            delta_file,
            lookup_target,
            target_file,
            rev_cache=rev_cache,
            blob_cache=blob_cache,
            creation_cache=creation_cache,
            git_repo_root=git_repo_root,
            snapshot_root=snapshot_root,
            git_sub_prefix=git_sub_prefix,
            head_ref=head_ref,
            base_ref=base_ref,
        )
        if base_sha is not None and cur_sha == base_sha:
            return False, "UNMODIFIED", unchanged_msg
        return True, "MODIFIED", None

    base_sha = _resolve_git_baseline_sha(
        eidos_dir,
        delta_file,
        lookup_target,
        target_file,
        rev_cache=rev_cache,
        blob_cache=blob_cache,
        creation_cache=creation_cache,
        git_repo_root=git_repo_root,
        snapshot_root=snapshot_root,
        git_sub_prefix=git_sub_prefix,
        head_ref=head_ref,
        base_ref=base_ref,
    )
    mod_ok = (cur_sha != base_sha) if base_sha is not None else (delta_status == "applied" or shallow_committed)
    status = ("FOUND" if delta_status == "applied" else "MODIFIED") if mod_ok else "UNMODIFIED"
    return mod_ok, status, (None if mod_ok else unchanged_msg)
