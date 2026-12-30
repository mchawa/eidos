"""Deterministic Hypothesis property-based tests for Eidos Tier 2 (#9-#12).

Covers:
1. Config validation, YAML roundtrip & ``env > file > default`` precedence lattice
   (``eidos.core.workspace.config``, ``eidos.core.workspace.config_validation``).
2. ``tsconfig.json`` ``extends`` / ``paths`` / ``rootDirs`` pure in-memory graph resolver,
   ``TsConfigContext.for_file``, & JSONC parser (``eidos.core.index.sync.ts_config``).
3. AST public symbol diffing, signature normalization & TypeScript barrel re-export
   propagation (``eidos.core.index.ast_diff``, ``eidos.vcs.consumers_barrels``).
4. ``project_globs`` & ``RepoFileFilter`` / ``parse_test_binding`` path & glob algebra
   (``eidos.core.workspace.project_globs``, ``eidos.core.workspace.project_paths``).
"""

from __future__ import annotations

import copy
import fnmatch
import itertools
import json
import posixpath
import tempfile
from pathlib import Path
from typing import Any

from hypothesis import example, given, settings
from hypothesis import strategies as st

from eidos.core.index.ast.iac import IAC_CONFIG_SYMBOL_KINDS
from eidos.core.index.ast.preprocess import CodeSymbol
from eidos.core.index.ast_diff import (
    _build_overload_safe_symbol_map,
    _normalize_constant_signature_for_diff,
    _normalize_signature_for_diff,
    _signature_changed,
    diff_public_symbols,
    diff_symbol_maps,
)
from eidos.core.index.sync.ts_config import (
    TsConfig,
    TsConfigContext,
    _iter_ts_root_dirs_candidates,
    _match_ts_paths_rule,
    _normalize_ts_template,
    parse_jsonc,
    resolve_tsconfig_graph,
)
from eidos.core.spec.parser import safe_dump_yaml
from eidos.core.workspace.config import (
    _ALL_LEAF_KEYS,
    CHECK_SEVERITIES,
    CONFIG_SCHEMA_VERSION,
    CONTEXT_TIERS,
    DEFAULT_CONFIG,
    SEMANTIC_VARIANTS,
    CochangeConfig,
    ContextBudgetsConfig,
    ContextConfig,
    DoctorConfig,
    DriftChecksConfig,
    DriftConfig,
    EidosConfig,
    LifecycleArchiveConfig,
    LifecycleConfig,
    MemoryConfig,
    MemoryTierCapsConfig,
    PortalBuildConfig,
    PortalConfig,
    PortalServeConfig,
    SemanticConfig,
    WorkspaceConfig,
    WorkspaceTestsConfig,
    load_repo_config_with_errors,
    load_repo_config_with_sources,
    parse_config_yaml_text,
    validate_config_data,
)
from eidos.core.workspace.config_validation import (
    _brace_expansion_exceeds_limit,
    _normalize_portal_out_dir,
    expand_brace_globs,
    has_brace_glob,
)
from eidos.core.workspace.project_globs import (
    escape_bracket_glob,
    escape_literal_bracket_segments,
    match_path_pattern,
    normalize_glob_char_class_negation,
    split_brace_aware_csv,
)
from eidos.core.workspace.project_paths import (
    RepoFileFilter,
    _is_dir_excluded_by_patterns,
    is_excluded_by_config,
    normalize_repo_rel_path,
    parse_test_binding,
)
from eidos.vcs.consumers_barrels import (
    _clean_symbol_name,
    _expand_polyglot_wildcard_reexports,
    _resolve_barrel_propagated_symbols,
    _strip_overload_suffix,
)
from eidos.vcs.consumers_symbols import (
    _FileChangeSummary,
    _is_wildcard_reexport_key,
    _parse_js_ts_file_imports,
)
from eidos.vcs.structural import _SymbolMapCache

_PBT_SETTINGS = settings(max_examples=200, deadline=None, derandomize=True)

_MAX_SAFE_INT = 9_007_199_254_740_991
_ASCII_LOWER = "abcdefghijklmnopqrstuvwxyz"
_IDENT_BODY = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"
_SEG_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789_-"

# =============================================================================
# 1. Config Validation, YAML Roundtrip & env > file > default Precedence Lattice
# =============================================================================

_SAFE_SEGMENT_ST = st.builds(
    lambda head, tail: f"{head}{tail}",
    st.sampled_from(_ASCII_LOWER),
    st.text(alphabet=_SEG_CHARS, max_size=7),
)

_SAFE_GLOB_PATTERN_ST = st.one_of(
    st.sampled_from(
        [
            "generated/**",
            "src/{a,b}/*.py",
            "dist/out-[0-9]/**",
            "packages/{api,web}/tests/**",
            "charts/**/values*.yaml",
            "app/[id]/page.tsx",
            "vendor/legacy/",
            "*.snap",
            "true",
            "false",
            "null",
            "123",
            "0123",
            "#hash",
            "*star",
            "a: b",
        ]
    ),
    st.builds(
        lambda segs, suffix: "/".join(segs) + suffix,
        st.lists(_SAFE_SEGMENT_ST, min_size=1, max_size=3),
        st.sampled_from(["", "/**", "/*.py", "/{a,b}/*.ts", "/"]),
    ),
)

_GLOB_LIST_ST = st.lists(_SAFE_GLOB_PATTERN_ST, max_size=4).map(tuple)

_VALID_GIT_REF_ST = st.one_of(
    st.sampled_from(["main", "origin/main", "HEAD~1", "refs/heads/release/v1.2", "v2.0.0-rc.1", "true", "null", "123"]),
    st.builds(
        lambda head, tail: f"{head}{tail}",
        st.sampled_from("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"),
        st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/_.-~^", max_size=14),
    ),
)

_VALID_HOST_ST = st.one_of(
    st.sampled_from(["127.0.0.1", "localhost", "0.0.0.0", "::1", "portal.internal", "true", "123"]),
    st.lists(
        st.builds(
            lambda h, t: f"{h}{t}",
            st.sampled_from(_ASCII_LOWER),
            st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-", max_size=6).map(lambda s: s.rstrip("-")),
        ),
        min_size=1,
        max_size=3,
    ).map(".".join),
)

_VALID_MIRROR_URL_ST = st.builds(
    lambda scheme, host, port, path_segs: (
        f"{scheme}://{host}{f':{port}' if port is not None else ''}{('/' + '/'.join(path_segs)) if path_segs else ''}"
    ),
    st.sampled_from(["http", "https"]),
    st.lists(
        st.builds(
            lambda h, t: f"{h}{t}",
            st.sampled_from(_ASCII_LOWER),
            st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", max_size=5),
        ),
        min_size=1,
        max_size=3,
    ).map(".".join),
    st.one_of(st.none(), st.integers(min_value=1, max_value=65535)),
    st.lists(_SAFE_SEGMENT_ST, max_size=3),
)

_VALID_OUT_DIR_ST = st.lists(_SAFE_SEGMENT_ST, min_size=1, max_size=3).map("/".join)

_POS_INT_ST = st.one_of(
    st.sampled_from([1, 2, 10, 50, 300, 1000, 65535, _MAX_SAFE_INT]),
    st.integers(min_value=1, max_value=100_000),
)

_NONNEG_INT_ST = st.one_of(
    st.sampled_from([0, 1, 2, 15, 100, _MAX_SAFE_INT]),
    st.integers(min_value=0, max_value=100_000),
)


@st.composite
def _valid_eidos_config_st(draw: st.DrawFn) -> EidosConfig:
    """Generate a fully valid, canonical ``EidosConfig`` covering every schema section and boundary."""
    return EidosConfig(
        version=CONFIG_SCHEMA_VERSION,
        workspace=WorkspaceConfig(
            exclude=draw(_GLOB_LIST_ST),
            tests=WorkspaceTestsConfig(
                include=draw(_GLOB_LIST_ST),
                exclude=draw(_GLOB_LIST_ST),
            ),
            subprojects_exclude=draw(_GLOB_LIST_ST),
        ),
        drift=DriftConfig(
            base_ref=draw(st.one_of(st.none(), _VALID_GIT_REF_ST)),
            strict=draw(st.booleans()),
            warn_only=draw(st.booleans()),
            fail_on_warnings=draw(st.booleans()),
            ignore_paths=draw(_GLOB_LIST_ST),
            structural_globs=draw(_GLOB_LIST_ST),
            checks=DriftChecksConfig(
                mermaid=draw(st.sampled_from(CHECK_SEVERITIES)),
                markdown_dialect=draw(st.sampled_from(CHECK_SEVERITIES)),
                import_boundaries=draw(st.sampled_from(CHECK_SEVERITIES)),
                public_surface=draw(st.sampled_from(CHECK_SEVERITIES)),
                contract_parity=draw(st.sampled_from(CHECK_SEVERITIES)),
                deprecated_references=draw(st.sampled_from(CHECK_SEVERITIES)),
                spec_coverage=draw(st.sampled_from(CHECK_SEVERITIES)),
            ),
        ),
        context=ContextConfig(
            default_tier=draw(st.sampled_from(CONTEXT_TIERS)),
            budgets=ContextBudgetsConfig(
                anchor=draw(_POS_INT_ST),
                guardrails=draw(_POS_INT_ST),
                deep=draw(_POS_INT_ST),
            ),
            repo_map_max_tokens=draw(_POS_INT_ST),
            semantic=SemanticConfig(
                enabled=draw(st.booleans()),
                variant=draw(st.sampled_from(SEMANTIC_VARIANTS)),
                model_mirror_url=draw(st.one_of(st.none(), _VALID_MIRROR_URL_ST)),
                max_inline_refresh=draw(_NONNEG_INT_ST),
            ),
            cochange=CochangeConfig(
                enabled=draw(st.booleans()),
                window_commits=draw(_POS_INT_ST),
                max_files_per_commit=draw(_POS_INT_ST),
                half_life_days=draw(_POS_INT_ST),
            ),
        ),
        memory=MemoryConfig(
            commit_drift_threshold=draw(_POS_INT_ST),
            tier_caps=MemoryTierCapsConfig(
                anchor=(draw(_NONNEG_INT_ST), draw(_NONNEG_INT_ST)),
                guardrails=(draw(_NONNEG_INT_ST), draw(_NONNEG_INT_ST)),
                deep=(draw(_NONNEG_INT_ST), draw(_NONNEG_INT_ST)),
            ),
            default_expiry_days=draw(
                st.one_of(st.none(), st.sampled_from([1, 30, 365, 36500]), st.integers(min_value=1, max_value=36500))
            ),
        ),
        lifecycle=LifecycleConfig(
            archive=LifecycleArchiveConfig(
                keep_recent=draw(_NONNEG_INT_ST),
                include_explorations=draw(st.booleans()),
            ),
        ),
        doctor=DoctorConfig(
            updates_check=draw(st.booleans()),
        ),
        portal=PortalConfig(
            serve=PortalServeConfig(
                host=draw(_VALID_HOST_ST),
                port=draw(st.integers(min_value=1, max_value=65535)),
                open_browser=draw(st.booleans()),
            ),
            build=PortalBuildConfig(
                out_dir=draw(_VALID_OUT_DIR_ST),
                single_file=draw(st.booleans()),
            ),
        ),
    )


def _get_nested(mapping: dict[str, Any], dotted_key: str) -> Any:
    cur: Any = mapping
    for part in dotted_key.split("."):
        cur = cur[part]
    return cur


def _set_nested(mapping: dict[str, Any], dotted_key: str, value: Any) -> None:
    cur = mapping
    parts = dotted_key.split(".")
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def _format_env_bool(draw: st.DrawFn, value: bool) -> str:
    token = draw(st.sampled_from(["1", "true", "yes", "on"] if value else ["0", "false", "no", "off"]))
    case_mode = draw(st.sampled_from(["lower", "upper", "title"]))
    if case_mode == "upper":
        token = token.upper()
    elif case_mode == "title":
        token = token.title()
    pad_l = draw(st.sampled_from(["", " ", "  "]))
    pad_r = draw(st.sampled_from(["", " ", "\t"]))
    return f"{pad_l}{token}{pad_r}"


@st.composite
def _precedence_lattice_case_st(
    draw: st.DrawFn,
) -> tuple[dict[str, Any], dict[str, str], dict[str, Any], dict[str, str]]:
    """Generate partial YAML overrides + ``EIDOS_*`` env overrides and the exact oracle values & provenance."""
    defaults = DEFAULT_CONFIG.to_dict()
    file_dict: dict[str, Any] = {}
    env_map: dict[str, str] = {}
    expected_vals: dict[str, Any] = {k: _get_nested(defaults, k) for k in _ALL_LEAF_KEYS}
    expected_sources: dict[str, str] = dict.fromkeys(_ALL_LEAF_KEYS, "default")

    # 1. File-only keys (verify file > default without env interference).
    file_only_candidates: list[tuple[str, st.SearchStrategy[Any]]] = [
        ("workspace.exclude", st.lists(_SAFE_GLOB_PATTERN_ST, max_size=3)),
        ("drift.checks.mermaid", st.sampled_from(CHECK_SEVERITIES)),
        ("context.budgets.anchor", _POS_INT_ST),
        ("memory.commit_drift_threshold", _POS_INT_ST),
        ("portal.serve.port", st.integers(min_value=1, max_value=65535)),
        ("portal.build.out_dir", _VALID_OUT_DIR_ST),
    ]
    for dotted_key, val_st in file_only_candidates:
        if draw(st.booleans()):
            val = draw(val_st)
            _set_nested(file_dict, dotted_key, val)
            expected_vals[dotted_key] = val
            expected_sources[dotted_key] = "file"

    # 2. Direct 1:1 env-overridable keys: exercise all (in_file, in_env) combinations + blank env fallback.
    direct_env_specs: list[tuple[str, str, st.SearchStrategy[Any], str]] = [
        ("drift.base_ref", "EIDOS_DRIFT_BASE_REF", _VALID_GIT_REF_ST, "str"),
        ("drift.strict", "EIDOS_DRIFT_STRICT", st.booleans(), "bool"),
        ("drift.warn_only", "EIDOS_DRIFT_WARN_ONLY", st.booleans(), "bool"),
        ("drift.fail_on_warnings", "EIDOS_DRIFT_FAIL_ON_WARNINGS", st.booleans(), "bool"),
        ("context.default_tier", "EIDOS_CONTEXT_TIER", st.sampled_from(CONTEXT_TIERS), "enum"),
        ("context.semantic.enabled", "EIDOS_SEMANTIC_ENABLED", st.booleans(), "bool"),
        ("context.semantic.variant", "EIDOS_SEMANTIC_VARIANT", st.sampled_from(SEMANTIC_VARIANTS), "enum"),
        ("context.semantic.model_mirror_url", "EIDOS_SEMANTIC_MIRROR_URL", _VALID_MIRROR_URL_ST, "str"),
        ("context.semantic.max_inline_refresh", "EIDOS_SEMANTIC_MAX_INLINE_REFRESH", _NONNEG_INT_ST, "int"),
        ("context.cochange.enabled", "EIDOS_COCHANGE_ENABLED", st.booleans(), "bool"),
    ]
    for dotted_key, env_name, val_st, kind in direct_env_specs:
        if draw(st.booleans()):
            file_val = draw(val_st)
            _set_nested(file_dict, dotted_key, file_val)
            expected_vals[dotted_key] = file_val
            expected_sources[dotted_key] = "file"

        env_mode = draw(st.sampled_from(["unset", "blank", "set"]))
        if env_mode == "blank":
            env_map[env_name] = draw(st.sampled_from(["", "   ", "\t"]))
        elif env_mode == "set":
            env_val = draw(val_st)
            if kind == "bool":
                env_map[env_name] = _format_env_bool(draw, bool(env_val))
            elif kind == "enum":
                raw_s = str(env_val)
                env_map[env_name] = raw_s.upper() if draw(st.booleans()) else f" {raw_s} "
            elif kind == "int":
                leading_zeros = "0" * draw(st.integers(min_value=0, max_value=3))
                env_map[env_name] = f" {leading_zeros}{env_val} "
            else:
                env_map[env_name] = f" {env_val} "
            expected_vals[dotted_key] = env_val
            expected_sources[dotted_key] = "env"

    # 3. Coupled doctor.updates_check lattice: EIDOS_NO_UPDATE_CHECK > EIDOS_FORCE_UPDATE_CHECK > file > default.
    if draw(st.booleans()):
        doc_file_val = draw(st.booleans())
        _set_nested(file_dict, "doctor.updates_check", doc_file_val)
        expected_vals["doctor.updates_check"] = doc_file_val
        expected_sources["doctor.updates_check"] = "file"

    no_upd_state = draw(st.sampled_from(["unset", "false", "true"]))
    force_upd_state = draw(st.sampled_from(["unset", "false", "true"]))
    if no_upd_state == "true":
        env_map["EIDOS_NO_UPDATE_CHECK"] = _format_env_bool(draw, True)
    elif no_upd_state == "false":
        env_map["EIDOS_NO_UPDATE_CHECK"] = _format_env_bool(draw, False)
    if force_upd_state == "true":
        env_map["EIDOS_FORCE_UPDATE_CHECK"] = _format_env_bool(draw, True)
    elif force_upd_state == "false":
        env_map["EIDOS_FORCE_UPDATE_CHECK"] = _format_env_bool(draw, False)

    if no_upd_state == "true":
        expected_vals["doctor.updates_check"] = False
        expected_sources["doctor.updates_check"] = "env"
    elif force_upd_state == "true":
        expected_vals["doctor.updates_check"] = True
        expected_sources["doctor.updates_check"] = "env"

    return file_dict, env_map, expected_vals, expected_sources


@_PBT_SETTINGS
@given(cfg=_valid_eidos_config_st())
@example(cfg=DEFAULT_CONFIG)
def test_config_yaml_roundtrip_is_exact(cfg: EidosConfig) -> None:
    """Every valid ``EidosConfig`` survives ``to_dict -> safe_dump_yaml -> parse_config_yaml_text`` identically."""
    as_dict = cfg.to_dict()
    assert validate_config_data(as_dict) == []

    yaml_text = safe_dump_yaml(as_dict)
    parsed, errors, sources = parse_config_yaml_text(yaml_text, env={})
    assert errors == []
    assert parsed == cfg
    assert set(sources.keys()) == set(_ALL_LEAF_KEYS)
    assert all(src == "file" for src in sources.values())

    # Second roundtrip idempotence.
    parsed_again, errors_again, _ = parse_config_yaml_text(safe_dump_yaml(parsed.to_dict()), env={})
    assert errors_again == []
    assert parsed_again == cfg


@_PBT_SETTINGS
@given(case=_precedence_lattice_case_st())
def test_config_precedence_lattice_env_gt_file_gt_default(
    case: tuple[dict[str, Any], dict[str, str], dict[str, Any], dict[str, str]],
) -> None:
    """Verify exact ``env > file > default`` values and per-key ``sources`` attribution."""
    file_dict, env_map, expected_vals, expected_sources = case
    yaml_text = safe_dump_yaml(file_dict) if file_dict else ""

    cfg, errors, sources = parse_config_yaml_text(yaml_text, env=env_map)
    assert errors == []
    assert sources == expected_sources
    actual_dict = cfg.to_dict()
    for dotted_key in _ALL_LEAF_KEYS:
        assert _get_nested(actual_dict, dotted_key) == expected_vals[dotted_key], dotted_key


@_PBT_SETTINGS
@given(case=_precedence_lattice_case_st())
def test_load_repo_config_on_disk_agrees_with_in_memory_parser(
    case: tuple[dict[str, Any], dict[str, str], dict[str, Any], dict[str, str]],
) -> None:
    """Disk-backed ``load_repo_config_with_errors`` / ``load_repo_config_with_sources`` match ``parse_config_yaml_text``."""
    file_dict, env_map, _expected_vals, expected_sources = case
    yaml_text = safe_dump_yaml(file_dict) if file_dict else ""
    mem_cfg, mem_errs, mem_sources = parse_config_yaml_text(yaml_text, env=env_map)
    assert mem_errs == []

    with tempfile.TemporaryDirectory(prefix="eidos_pbt_cfg_") as td:
        root = Path(td)
        eidos_dir = root / "eidos"
        eidos_dir.mkdir()
        if file_dict:
            (eidos_dir / "eidos.yaml").write_text(yaml_text, encoding="utf-8")

        disk_cfg, disk_errs = load_repo_config_with_errors(eidos_dir=eidos_dir, repo_root=root, env=env_map)
        src_cfg, cfg_path, disk_sources = load_repo_config_with_sources(
            eidos_dir=eidos_dir, repo_root=root, env=env_map
        )
        assert disk_errs == []
        assert disk_cfg == mem_cfg
        assert src_cfg == mem_cfg
        assert disk_sources == mem_sources == expected_sources
        assert (cfg_path is not None) == bool(file_dict)


_INT_LEAF_KEYS: tuple[str, ...] = (
    "version",
    "context.budgets.anchor",
    "context.budgets.guardrails",
    "context.budgets.deep",
    "context.repo_map_max_tokens",
    "context.semantic.max_inline_refresh",
    "context.cochange.window_commits",
    "context.cochange.max_files_per_commit",
    "context.cochange.half_life_days",
    "memory.commit_drift_threshold",
    "memory.default_expiry_days",
    "lifecycle.archive.keep_recent",
    "portal.serve.port",
)

_GLOB_FIELD_KEYS: tuple[str, ...] = (
    "workspace.exclude",
    "workspace.subprojects_exclude",
    "workspace.tests.include",
    "workspace.tests.exclude",
    "drift.ignore_paths",
    "drift.structural_globs",
)


@st.composite
def _invalid_config_dict_st(draw: st.DrawFn) -> tuple[str, dict[str, Any]]:
    """Generate schema- or security-violating config dicts across all fail-closed rejection classes."""
    category = draw(
        st.sampled_from(
            [
                "non_finite_float",
                "non_finite_float_in_list",
                "bool_as_int",
                "bool_in_tier_cap",
                "out_of_range_int",
                "unsafe_git_ref",
                "portal_out_dir_escape",
                "unsafe_mirror_url",
                "brace_bomb",
                "unknown_key",
                "bad_version",
            ]
        )
    )
    data: dict[str, Any] = {}

    if category == "non_finite_float":
        bad_float = draw(st.sampled_from([float("nan"), float("inf"), float("-inf")]))
        target = draw(st.sampled_from(_INT_LEAF_KEYS))
        _set_nested(data, target, bad_float)
    elif category == "non_finite_float_in_list":
        bad_float = draw(st.sampled_from([float("nan"), float("inf"), float("-inf")]))
        _set_nested(data, "memory.tier_caps.anchor", [bad_float, 1])
    elif category == "bool_as_int":
        target = draw(st.sampled_from(_INT_LEAF_KEYS))
        _set_nested(data, target, draw(st.booleans()))
    elif category == "bool_in_tier_cap":
        tier = draw(st.sampled_from(["anchor", "guardrails", "deep"]))
        idx = draw(st.sampled_from([0, 1]))
        pair: list[Any] = [1, 1]
        pair[idx] = draw(st.booleans())
        _set_nested(data, f"memory.tier_caps.{tier}", pair)
    elif category == "out_of_range_int":
        sub = draw(st.sampled_from(["neg_budget", "zero_budget", "port_zero", "port_hi", "expiry_hi", "safe_int_hi"]))
        if sub == "neg_budget":
            _set_nested(data, "context.budgets.anchor", draw(st.integers(min_value=-1000, max_value=-1)))
        elif sub == "zero_budget":
            _set_nested(data, "context.budgets.guardrails", 0)
        elif sub == "port_zero":
            _set_nested(data, "portal.serve.port", draw(st.integers(min_value=-100, max_value=0)))
        elif sub == "port_hi":
            _set_nested(data, "portal.serve.port", draw(st.integers(min_value=65536, max_value=999_999)))
        elif sub == "expiry_hi":
            _set_nested(data, "memory.default_expiry_days", draw(st.integers(min_value=36501, max_value=100_000)))
        else:
            _set_nested(
                data,
                "context.semantic.max_inline_refresh",
                draw(st.integers(min_value=_MAX_SAFE_INT + 1, max_value=_MAX_SAFE_INT + 10_000)),
            )
    elif category == "unsafe_git_ref":
        bad_ref = draw(
            st.one_of(
                st.builds(lambda s: f"-{s}", st.text(alphabet="abcdefghijklmnopqrstuvwxyz-", min_size=1, max_size=10)),
                st.builds(
                    lambda a, sp, b: f"{a}{sp}{b}", _SAFE_SEGMENT_ST, st.sampled_from([" ", "\t"]), _SAFE_SEGMENT_ST
                ),
                st.builds(
                    lambda a, c: f"{a}{c}ref", _SAFE_SEGMENT_ST, st.sampled_from(["\x00", "\n", "\r", "\x1b", "\x7f"])
                ),
                st.sampled_from(["", "   ", "\t"]),
            )
        )
        _set_nested(data, "drift.base_ref", bad_ref)
    elif category == "portal_out_dir_escape":
        seg = draw(_SAFE_SEGMENT_ST)
        bad_out = draw(
            st.sampled_from(
                [
                    "..",
                    f"../{seg}",
                    f"{seg}/../escape",
                    f"{seg}/..",
                    f"/{seg}",
                    f"/{seg}/sub",
                    f"\\\\server\\{seg}",
                    f"C:/{seg}",
                    f"D:\\{seg}",
                    ".",
                    "./",
                    "././.",
                    "",
                    "   ",
                    f"{seg}\x00evil",
                    f"{seg}\nnext",
                ]
            )
        )
        _set_nested(data, "portal.build.out_dir", bad_out)
    elif category == "unsafe_mirror_url":
        seg = draw(_SAFE_SEGMENT_ST)
        bad_url = draw(
            st.sampled_from(
                [
                    f"file:///etc/{seg}",
                    f"ftp://mirror.example.com/{seg}",
                    f"javascript:alert({seg})",
                    f"https://user:pass@mirror.example.com/{seg}",
                    f"https://mirror.example.com/{seg}?token=1",
                    f"https://mirror.example.com/{seg}#frag",
                    f"https://mirror.example.com/{seg};p=1",
                    f"https://mirror.example.com\\{seg}",
                    f"https://mirror.example.com/ {seg}",
                    "https://mirror.example.com:",
                    "https://mirror.example.com:0/m",
                    "https://mirror.example.com:70000/m",
                    "https://",
                    f"https://mirror.example.com/{seg}\n",
                ]
            )
        )
        _set_nested(data, "context.semantic.model_mirror_url", bad_url)
    elif category == "brace_bomb":
        field = draw(st.sampled_from(_GLOB_FIELD_KEYS))
        groups = draw(st.integers(min_value=9, max_value=14))
        bomb = "".join("{a,b}" for _ in range(groups))
        _set_nested(data, field, [f"src/{bomb}.py"])
    elif category == "unknown_key":
        section = draw(st.sampled_from(["", "workspace", "drift", "context", "memory", "portal"]))
        bad_key = f"unknown_field_{draw(_SAFE_SEGMENT_ST)}"
        full = f"{section}.{bad_key}" if section else bad_key
        _set_nested(data, full, "x")
    else:
        bad_ver = draw(
            st.one_of(
                st.integers(min_value=-10, max_value=0),
                st.integers(min_value=2, max_value=999),
            )
        )
        data["version"] = bad_ver

    return category, data


@_PBT_SETTINGS
@given(case=_invalid_config_dict_st())
def test_config_validation_rejects_invalid_scalars_and_bombs_fail_closed(
    case: tuple[str, dict[str, Any]],
) -> None:
    """NaN/Inf floats, bool-as-int, bad refs, path escapes, bad URLs & brace bombs always fail closed."""
    category, bad_data = case
    errs = validate_config_data(bad_data)
    assert errs, f"Expected non-empty validation errors for category={category!r}, data={bad_data!r}"


@_PBT_SETTINGS
@given(
    bad_root=st.one_of(
        st.lists(st.integers(), max_size=3),
        st.integers(),
        st.booleans(),
        st.text(min_size=1, max_size=20),
    )
)
def test_config_validation_rejects_non_mapping_root(bad_root: Any) -> None:
    """Non-dict YAML roots always fail closed with a validation error."""
    errs = validate_config_data(bad_root)
    assert errs


@_PBT_SETTINGS
@given(
    env_var=st.sampled_from(
        [
            "EIDOS_DRIFT_BASE_REF",
            "EIDOS_DRIFT_STRICT",
            "EIDOS_CONTEXT_TIER",
            "EIDOS_SEMANTIC_VARIANT",
            "EIDOS_SEMANTIC_MIRROR_URL",
            "EIDOS_SEMANTIC_MAX_INLINE_REFRESH",
            "EIDOS_NO_UPDATE_CHECK",
            "EIDOS_FORCE_UPDATE_CHECK",
        ]
    ),
    suffix=st.text(alphabet=_SEG_CHARS, min_size=1, max_size=8),
    bad_inline_kind=st.sampled_from(["negative", "unicode_digits", "overflow", "huge_digits"]),
)
def test_config_invalid_env_overrides_fail_closed(env_var: str, suffix: str, bad_inline_kind: str) -> None:
    """Invalid ``EIDOS_*`` values always emit errors; bad ``EIDOS_NO_UPDATE_CHECK`` fails closed to False."""
    bad_inline_map = {
        "negative": f"-{suffix}",
        "unicode_digits": "\u0661\u0662",
        "overflow": str(_MAX_SAFE_INT + 1),
        "huge_digits": "9" * 24,
    }
    bad_by_var: dict[str, str] = {
        "EIDOS_DRIFT_BASE_REF": f"--evil-{suffix}",
        "EIDOS_DRIFT_STRICT": f"maybe_{suffix}",
        "EIDOS_CONTEXT_TIER": f"tier_{suffix}",
        "EIDOS_SEMANTIC_VARIANT": f"fp8_{suffix}",
        "EIDOS_SEMANTIC_MIRROR_URL": f"file:///{suffix}",
        "EIDOS_SEMANTIC_MAX_INLINE_REFRESH": bad_inline_map[bad_inline_kind],
        "EIDOS_NO_UPDATE_CHECK": f"bogus_{suffix}",
        "EIDOS_FORCE_UPDATE_CHECK": f"bogus_{suffix}",
    }
    env = {env_var: bad_by_var[env_var]}
    if env_var == "EIDOS_NO_UPDATE_CHECK":
        env["EIDOS_FORCE_UPDATE_CHECK"] = "true"
    cfg, errors, sources = parse_config_yaml_text("", env=env)
    assert errors
    if env_var == "EIDOS_NO_UPDATE_CHECK":
        assert cfg.doctor.updates_check is False
        assert sources["doctor.updates_check"] == "env"


@_PBT_SETTINGS
@given(
    segs=st.lists(_SAFE_SEGMENT_ST, min_size=1, max_size=4),
    use_backslash=st.booleans(),
    leading_dot=st.booleans(),
    trailing_slash=st.booleans(),
)
def test_portal_out_dir_normalization_is_idempotent(
    segs: list[str],
    use_backslash: bool,
    leading_dot: bool,
    trailing_slash: bool,
) -> None:
    """Valid relative ``portal.build.out_dir`` forms normalize idempotently to canonical POSIX."""
    sep = "\\" if use_backslash else "/"
    raw = sep.join(segs)
    if leading_dot:
        raw = f".{sep}{raw}"
    if trailing_slash:
        raw = f"{raw}{sep}"
    norm = _normalize_portal_out_dir(raw)
    assert norm == "/".join(segs)
    assert _normalize_portal_out_dir(norm) == norm
    cfg, errs, _ = parse_config_yaml_text(safe_dump_yaml({"portal": {"build": {"out_dir": raw}}}), env={})
    assert errs == []
    assert cfg.portal.build.out_dir == norm


# =============================================================================
# 2. tsconfig.json extends / paths / rootDirs Pure In-Memory Graph Resolver
# =============================================================================

_TS_DIR_ST = st.sampled_from(["", "packages/app", "packages/core", "shared/ts", "apps/web/sub"])
_TS_ALIAS_KEY_ST = st.sampled_from(["@app/*", "@core/*", "@ui/*", "@shared/*", "exact/mod", "exact/util", "~/*-lib"])
_TS_TARGET_REL_ST = st.sampled_from(["src/*", "lib/*", "dist/*", "core/*", "src/index.ts", "lib/mod.ts"])


def _rel_spec(from_dir: str, to_rel: str) -> str:
    rel = posixpath.relpath(to_rel, from_dir or ".")
    if not rel.startswith(("./", "../")):
        rel = f"./{rel}"
    return rel


@st.composite
def _arbitrary_tsconfig_graph_st(
    draw: st.DrawFn,
) -> tuple[str, dict[str, dict[str, Any]]]:
    """Generate arbitrary directed tsconfig graphs including self-cycles, 2/3-cycles, diamonds & TS 5.0 arrays."""
    num_nodes = draw(st.integers(min_value=1, max_value=8))
    dirs = [draw(_TS_DIR_ST) for _ in range(num_nodes)]
    node_paths = [f"{d}/tsconfig.{i}.json" if d else f"tsconfig.{i}.json" for i, d in enumerate(dirs)]
    files: dict[str, dict[str, Any]] = {}

    for path in node_paths:
        cur_dir = posixpath.dirname(path)
        node: dict[str, Any] = {}
        # Outgoing extends edges (allow self-loops, back-edges, diamonds, and dangling specs).
        edge_count = draw(st.integers(min_value=0, max_value=3))
        ext_specs: list[str] = []
        for _ in range(edge_count):
            if draw(st.integers(min_value=0, max_value=5)) == 0:
                ext_specs.append(f"./missing_{draw(st.integers(min_value=0, max_value=3))}.json")
            else:
                tgt_idx = draw(st.integers(min_value=0, max_value=num_nodes - 1))
                ext_specs.append(_rel_spec(cur_dir, node_paths[tgt_idx]))
        if len(ext_specs) == 1 and draw(st.booleans()):
            node["extends"] = ext_specs[0]
        elif ext_specs:
            node["extends"] = ext_specs

        # Optional solution-style references (also allowed to cycle!).
        if draw(st.integers(min_value=0, max_value=4)) == 0:
            ref_idx = draw(st.integers(min_value=0, max_value=num_nodes - 1))
            node["files"] = []
            node["references"] = [{"path": _rel_spec(cur_dir, node_paths[ref_idx])}]

        opts: dict[str, Any] = {}
        if draw(st.booleans()):
            opts["baseUrl"] = draw(st.sampled_from([".", "./src", "./lib", "src"]))
        if draw(st.booleans()):
            opts["rootDirs"] = draw(
                st.lists(st.sampled_from(["src", "gen", "./generated", "types"]), min_size=1, max_size=3)
            )
        if draw(st.booleans()):
            paths_map: dict[str, list[str]] = {}
            for _ in range(draw(st.integers(min_value=1, max_value=3))):
                key = draw(_TS_ALIAS_KEY_ST)
                tgt = draw(_TS_TARGET_REL_ST)
                paths_map[key] = [tgt]
            opts["paths"] = paths_map
        if opts:
            node["compilerOptions"] = opts
        files[path] = node

    return node_paths[0], files


@_PBT_SETTINGS
@given(graph=_arbitrary_tsconfig_graph_st())
@example(
    graph=(
        "tsconfig.0.json",
        {"tsconfig.0.json": {"extends": "./tsconfig.0.json", "compilerOptions": {"baseUrl": "."}}},
    )
)
@example(
    graph=(
        "tsconfig.0.json",
        {
            "tsconfig.0.json": {"extends": "./tsconfig.1.json", "compilerOptions": {"paths": {"@a/*": ["a/*"]}}},
            "tsconfig.1.json": {"extends": "./tsconfig.0.json", "compilerOptions": {"paths": {"@b/*": ["b/*"]}}},
        },
    )
)
@example(
    graph=(
        "tsconfig.0.json",
        {
            "tsconfig.0.json": {"extends": ["./tsconfig.1.json", "./tsconfig.2.json"]},
            "tsconfig.1.json": {"extends": "./tsconfig.2.json"},
            "tsconfig.2.json": {"extends": "./tsconfig.0.json"},
        },
    )
)
def test_tsconfig_graph_terminates_and_obeys_structural_invariants_on_cycles(
    graph: tuple[str, dict[str, dict[str, Any]]],
) -> None:
    """Arbitrary cyclic/diamond/array-extends tsconfig graphs terminate deterministically with clean invariants."""
    entry_path, files = graph
    cfg = resolve_tsconfig_graph(entry_path, files.get)
    assert isinstance(cfg, TsConfig)
    assert cfg.config_path == entry_path
    assert cfg.config_path not in cfg.extends_files

    # Sorted & deduplicated extends_files, all real virtual files.
    assert list(cfg.extends_files) == sorted(set(cfg.extends_files))
    assert all(ext in files for ext in cfg.extends_files)

    # Deduplicated missing_extends.
    assert len(cfg.missing_extends) == len(set(cfg.missing_extends))

    # Wildcard rules strictly ordered by (-len(prefix), -len(suffix), pattern) with unique patterns.
    wc_keys = [(-len(r.prefix), -len(r.suffix), r.pattern) for r in cfg.wildcard_paths]
    assert wc_keys == sorted(wc_keys)
    assert len({r.pattern for r in cfg.wildcard_paths}) == len(cfg.wildcard_paths)

    # Containment: no resolved base_url, root_dir, or paths target may escape repo root.
    if cfg.base_url is not None:
        assert not cfg.base_url.startswith(("/", ".."))
    for rd in cfg.root_dirs:
        assert not rd.startswith(("/", ".."))
    for targets in cfg.exact_paths.values():
        assert all(not t.startswith(("/", "..")) for t in targets)
    for rule in cfg.wildcard_paths:
        assert all(not t.startswith(("/", "..")) for t in rule.targets)

    # Determinism under dict key permutation of the virtual filesystem.
    reversed_files = dict(reversed(list(files.items())))
    assert resolve_tsconfig_graph(entry_path, reversed_files.get) == cfg


@st.composite
def _tsconfig_dag_precedence_st(
    draw: st.DrawFn,
) -> tuple[str, dict[str, dict[str, Any]], dict[str, list[str]]]:
    """Generate a bounded tsconfig DAG (indices i -> j with i < j) supporting single & TS 5.0 array extends."""
    num_nodes = draw(st.integers(min_value=2, max_value=5))
    node_paths = [f"cfg/tsconfig.{i}.json" for i in range(num_nodes)]
    files: dict[str, dict[str, Any]] = {}
    edges: dict[str, list[str]] = {}

    for i in range(num_nodes):
        parents_idx = [j for j in range(i + 1, num_nodes) if draw(st.booleans())]
        if i == 0 and not parents_idx:
            parents_idx = [1]
        if len(parents_idx) > 1 and draw(st.booleans()):
            parents_idx.reverse()
        parent_paths = [node_paths[j] for j in parents_idx]
        edges[node_paths[i]] = parent_paths

        node: dict[str, Any] = {}
        if len(parent_paths) == 1 and draw(st.booleans()):
            node["extends"] = _rel_spec("cfg", parent_paths[0])
        elif parent_paths:
            node["extends"] = [_rel_spec("cfg", p) for p in parent_paths]

        opts: dict[str, Any] = {}
        if draw(st.booleans()):
            opts["baseUrl"] = f"base_{i}"
        if draw(st.booleans()):
            opts["rootDirs"] = [f"root_{i}_a", f"root_{i}_b"]
        paths_map: dict[str, list[str]] = {}
        for alias in ("@a/*", "@b/*", "exact/k"):
            if draw(st.booleans()):
                paths_map[alias] = [f"p_{i}/{alias.replace('@', '').replace('/', '_')}"]
        if paths_map:
            opts["paths"] = paths_map
        if opts:
            node["compilerOptions"] = opts
        files[node_paths[i]] = node

    return node_paths[0], files, edges


def _oracle_tsconfig_postorder(
    node: str,
    files: dict[str, dict[str, Any]],
    edges: dict[str, list[str]],
) -> tuple[str | None, tuple[str, ...], dict[str, tuple[str, str | None]]]:
    """Independent TS 5.0 post-order merge oracle returning (base_url, root_dirs, {pat: (raw_target, own_base)})."""
    eff_base: str | None = None
    eff_roots: tuple[str, ...] = ()
    eff_paths: dict[str, tuple[str, str | None]] = {}

    def _visit(cur: str) -> None:
        nonlocal eff_base, eff_roots
        for parent in edges.get(cur, ()):
            _visit(parent)
        opts = files[cur].get("compilerOptions") or {}
        own_base: str | None = None
        if isinstance(raw_b := opts.get("baseUrl"), str):
            own_base = eff_base = f"cfg/{raw_b}"
        if isinstance(raw_r := opts.get("rootDirs"), list) and raw_r:
            eff_roots = tuple(f"cfg/{r}" for r in raw_r)
        if isinstance(raw_p := opts.get("paths"), dict):
            for pat, vals in raw_p.items():
                eff_paths[pat] = (vals[0], own_base)

    _visit(node)
    return eff_base, eff_roots, eff_paths


@_PBT_SETTINGS
@given(dag=_tsconfig_dag_precedence_st())
def test_tsconfig_dag_child_over_parent_and_array_extends_precedence(
    dag: tuple[str, dict[str, dict[str, Any]], dict[str, list[str]]],
) -> None:
    """Child overrides parent and later TS 5.0 ``extends`` array entries override earlier ones; unoverridden keys inherit."""
    entry_path, files, edges = dag
    cfg = resolve_tsconfig_graph(entry_path, files.get)
    assert cfg is not None

    exp_base, exp_roots, exp_paths = _oracle_tsconfig_postorder(entry_path, files, edges)
    assert cfg.base_url == exp_base
    assert cfg.root_dirs == exp_roots

    actual_primary_targets: dict[str, str] = {pat: targets[0] for pat, targets in cfg.exact_paths.items()}
    for rule in cfg.wildcard_paths:
        actual_primary_targets[rule.pattern] = rule.targets[0]

    assert set(actual_primary_targets.keys()) == set(exp_paths.keys())
    for pat, (raw_t, own_base) in exp_paths.items():
        primary_anchor = own_base if own_base is not None else (exp_base if exp_base is not None else "cfg")
        expected_target = _normalize_ts_template(raw_t, anchor_dir=primary_anchor, leaf_dir="cfg")
        assert actual_primary_targets[pat] == expected_target


@_PBT_SETTINGS
@given(
    leaf_dir=st.sampled_from(["apps/web", "packages/cli", "services/api"]),
    parent_dir=st.sampled_from(["", "shared", "configs/base"]),
    alias_seg=_SAFE_SEGMENT_ST,
)
def test_tsconfig_config_dir_placeholder_binds_to_leaf_not_parent(
    leaf_dir: str,
    parent_dir: str,
    alias_seg: str,
) -> None:
    """TS 5.5 ``${configDir}`` declared in a parent config always resolves relative to the leaf config directory."""
    parent_path = f"{parent_dir}/tsconfig.base.json" if parent_dir else "tsconfig.base.json"
    leaf_path = f"{leaf_dir}/tsconfig.json"
    files = {
        parent_path: {
            "compilerOptions": {
                "baseUrl": "${configDir}/src",
                "paths": {f"@{alias_seg}/*": [f"${{configDir}}/{alias_seg}/*"]},
                "rootDirs": ["${configDir}/src", "${configDir}/gen"],
            }
        },
        leaf_path: {"extends": _rel_spec(leaf_dir, parent_path)},
    }
    cfg = resolve_tsconfig_graph(leaf_path, files.get)
    assert cfg is not None
    assert cfg.base_url == f"{leaf_dir}/src"
    assert cfg.root_dirs == (f"{leaf_dir}/src", f"{leaf_dir}/gen")
    assert len(cfg.wildcard_paths) == 1
    assert cfg.wildcard_paths[0].targets == (f"{leaf_dir}/{alias_seg}/*",)


@st.composite
def _node_modules_extends_case_st(
    draw: st.DrawFn,
) -> tuple[str, list[str], str, list[int], str]:
    """Generate an ancestor-nesting ``node_modules`` package ``extends`` scenario."""
    is_scoped = draw(st.booleans())
    pkg_name = f"@{draw(_SAFE_SEGMENT_ST)}/{draw(_SAFE_SEGMENT_ST)}" if is_scoped else draw(_SAFE_SEGMENT_ST)
    dir_segs = draw(st.lists(_SAFE_SEGMENT_ST, min_size=1, max_size=3))
    subpath = draw(st.sampled_from(["", "base", "strict", "configs/node"]))
    # Choose which ancestor depths (0 = repo root, ..., len(dir_segs) = leaf dir) have the package installed.
    depths = list(range(len(dir_segs) + 1))
    installed_depths = [d for d in depths if draw(st.booleans())]
    if not installed_depths:
        installed_depths = [draw(st.sampled_from(depths))]
    export_mode = draw(st.sampled_from(["exports_cond", "exports_str", "main"] if not subpath else ["exports_cond"]))
    return pkg_name, dir_segs, subpath, installed_depths, export_mode


@_PBT_SETTINGS
@given(case=_node_modules_extends_case_st())
def test_tsconfig_node_modules_extends_nearest_ancestor_wins(
    case: tuple[str, list[str], str, list[int], str],
) -> None:
    """Bare package ``extends`` walks ancestor ``node_modules`` with nearest-ancestor precedence and ``exports``/``main``."""
    pkg_name, dir_segs, subpath, installed_depths, export_mode = case
    leaf_dir = "/".join(dir_segs)
    if subpath:
        pkg_json: dict[str, Any] = {"exports": {f"./{subpath}": {"import": {"default": "./configs/base.json"}}}}
        ext_spec = f"{pkg_name}/{subpath}"
    elif export_mode == "exports_cond":
        pkg_json = {"exports": {".": {"import": {"default": "./configs/base.json"}}}}
        ext_spec = pkg_name
    elif export_mode == "exports_str":
        pkg_json = {"exports": "./configs/base.json"}
        ext_spec = pkg_name
    else:
        pkg_json = {"main": "./configs/base.json"}
        ext_spec = pkg_name

    files: dict[str, dict[str, Any]] = {f"{leaf_dir}/tsconfig.json": {"extends": ext_spec}}
    for depth in installed_depths:
        anc_dir = "/".join(dir_segs[:depth])
        nm_prefix = f"{anc_dir}/node_modules/{pkg_name}" if anc_dir else f"node_modules/{pkg_name}"
        files[f"{nm_prefix}/package.json"] = pkg_json
        files[f"{nm_prefix}/configs/base.json"] = {"compilerOptions": {"baseUrl": f"${{configDir}}/depth_{depth}"}}

    cfg = resolve_tsconfig_graph(f"{leaf_dir}/tsconfig.json", files.get)
    assert cfg is not None
    nearest_depth = max(installed_depths)
    assert cfg.base_url == f"{leaf_dir}/depth_{nearest_depth}"
    assert cfg.missing_extends == ()


@_PBT_SETTINGS
@given(
    escape_depth=st.integers(min_value=2, max_value=5),
    seg=_SAFE_SEGMENT_ST,
)
def test_tsconfig_escape_targets_fail_closed(escape_depth: int, seg: str) -> None:
    """``extends``, ``baseUrl``, ``rootDirs``, and ``paths`` escaping above repo root are dropped/fail-closed."""
    ups = "../" * escape_depth
    files = {
        "pkg/tsconfig.json": {
            "extends": f"{ups}{seg}/tsconfig.json",
            "compilerOptions": {
                "baseUrl": f"{ups}{seg}",
                "rootDirs": [f"{ups}{seg}", f"/{seg}"],
                "paths": {f"@{seg}/*": [f"{ups}{seg}/*", f"/{seg}/*"]},
            },
        }
    }
    cfg = resolve_tsconfig_graph("pkg/tsconfig.json", files.get)
    assert cfg is not None
    assert cfg.base_url is None
    assert cfg.root_dirs == ()
    assert cfg.exact_paths == {}
    assert cfg.wildcard_paths == ()
    assert f"{ups}{seg}/tsconfig.json" in cfg.missing_extends


@st.composite
def _ts_paths_oracle_case_st(draw: st.DrawFn) -> tuple[TsConfig, str, bool]:
    """Generate a ``TsConfig`` with overlapping exact/wildcard ``paths`` rules + a concrete import specifier."""
    candidate_rules: list[tuple[str, list[str]]] = [
        ("@/*", ["src/root/*"]),
        ("@app/*", ["src/app/*"]),
        ("@app/ui/*", ["src/app/ui/*"]),
        ("@app/*-view", ["src/views/*"]),
        ("@app/ui/*-btn", ["src/btns/*"]),
        ("*", ["src/catchall/*"]),
        ("@app/exact", ["src/exact_app.ts"]),
        ("@app/ui/exact-btn", ["src/exact_btn.ts"]),
    ]
    chosen = draw(
        st.lists(st.sampled_from(candidate_rules), min_size=1, max_size=len(candidate_rules), unique_by=lambda x: x[0])
    )
    paths_dict = dict(chosen)
    cfg = resolve_tsconfig_graph("tsconfig.json", {"tsconfig.json": {"compilerOptions": {"paths": paths_dict}}}.get)
    assert cfg is not None

    spec = draw(
        st.one_of(
            st.sampled_from(
                [
                    "@app/exact",
                    "@app/ui/exact-btn",
                    "@app/ui/button-btn",
                    "@app/ui/card",
                    "@app/home-view",
                    "@app/home",
                    "@/util",
                    "@app/-view",
                    "@app/ui/-btn",
                    "bare-pkg",
                ]
            ),
            st.builds(
                lambda pfx, mid, sfx: f"{pfx}{mid}{sfx}",
                st.sampled_from(["", "@/", "@app/", "@app/ui/", "other/"]),
                st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_-", max_size=8),
                st.sampled_from(["", "-view", "-btn", "/x"]),
            ),
        )
    )
    allow_catch_all = draw(st.booleans())
    return cfg, spec, allow_catch_all


@_PBT_SETTINGS
@given(case=_ts_paths_oracle_case_st())
def test_tsconfig_wildcard_paths_matching_agrees_with_specificity_oracle(
    case: tuple[TsConfig, str, bool],
) -> None:
    """``_match_ts_paths_rule`` matches exact first, then longest ``(prefix, suffix)`` wildcard with exact capture."""
    cfg, spec, allow_catch_all = case
    actual = _match_ts_paths_rule(cfg, spec, allow_catch_all=allow_catch_all)

    if spec in cfg.exact_paths:
        expected: tuple[tuple[str, ...], str] | None = (cfg.exact_paths[spec], "")
    else:
        matches: list[tuple[tuple[int, int, str], tuple[str, ...], str]] = []
        for rule in cfg.wildcard_paths:
            if not allow_catch_all and rule.pattern == "*":
                continue
            if (
                len(spec) >= len(rule.prefix) + len(rule.suffix)
                and spec.startswith(rule.prefix)
                and (not rule.suffix or spec.endswith(rule.suffix))
            ):
                end_i = len(spec) - len(rule.suffix) if rule.suffix else len(spec)
                captured = spec[len(rule.prefix) : end_i]
                assert rule.prefix + captured + rule.suffix == spec
                matches.append(((-len(rule.prefix), -len(rule.suffix), rule.pattern), rule.targets, captured))
        if matches:
            matches.sort(key=lambda m: m[0])
            expected = (matches[0][1], matches[0][2])
        else:
            expected = None

    assert actual == expected


@st.composite
def _root_dirs_case_st(draw: st.DrawFn) -> tuple[list[str], str, str]:
    """Generate distinct ``rootDirs`` (including nested prefixes), a source file, and a relative import spec."""
    pool = ["", "src", "src/generated", "gen", "types/auto", "packages/gen"]
    root_dirs = draw(st.lists(st.sampled_from(pool), min_size=1, max_size=5, unique=True))
    chosen_root = draw(st.sampled_from(root_dirs))
    sub_dirs = draw(st.lists(_SAFE_SEGMENT_ST, min_size=0, max_size=2))
    src_name = f"{draw(_SAFE_SEGMENT_ST)}.ts"
    rel_inside = "/".join([*sub_dirs, src_name])
    norm_src = f"{chosen_root}/{rel_inside}" if chosen_root else rel_inside

    target_name = draw(_SAFE_SEGMENT_ST)
    spec = draw(
        st.sampled_from(
            [
                f"./{target_name}",
                f"./sub/{target_name}",
                f"../{target_name}",
                f"../../{target_name}",
                f"../../../{target_name}",
            ]
        )
    )
    return root_dirs, norm_src, spec


@_PBT_SETTINGS
@given(case=_root_dirs_case_st())
def test_tsconfig_root_dirs_candidates_are_deterministic_and_escape_safe(
    case: tuple[list[str], str, str],
) -> None:
    """``_iter_ts_root_dirs_candidates`` selects longest matching root, never escapes, and is permutation-equivariant."""
    root_dirs, norm_src, spec = case
    cfg = TsConfig(
        config_path="tsconfig.json",
        config_dir="",
        kind="tsconfig",
        base_url=None,
        exact_paths={},
        wildcard_paths=(),
        root_dirs=tuple(root_dirs),
    )
    cands = _iter_ts_root_dirs_candidates(norm_src, spec, cfg)
    assert cands == _iter_ts_root_dirs_candidates(norm_src, spec, cfg)
    assert len(cands) == len(set(cands))
    assert all(not c.startswith(("/", "..")) for c in cands)

    if len(root_dirs) < 2:
        assert cands == []
        return

    matching_roots = [r for r in root_dirs if not r or norm_src.startswith(f"{r}/")]
    src_root = max(matching_roots, key=len)
    rel_in_root = norm_src[len(src_root) + 1 :] if src_root else norm_src
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(rel_in_root), spec))
    if joined == ".." or joined.startswith("../"):
        assert cands == []
    else:
        rel_target = "" if joined == "." else joined.lstrip("/")
        expected = [
            posixpath.join(r, rel_target) if (r and rel_target) else (r or rel_target)
            for r in root_dirs
            if r != src_root
        ]
        assert cands == expected

    rev_cfg = TsConfig(
        config_path="tsconfig.json",
        config_dir="",
        kind="tsconfig",
        base_url=None,
        exact_paths={},
        wildcard_paths=(),
        root_dirs=tuple(reversed(root_dirs)),
    )
    rev_cands = _iter_ts_root_dirs_candidates(norm_src, spec, rev_cfg)
    assert rev_cands == list(reversed(cands))


@_PBT_SETTINGS
@given(
    cfg_dirs=st.lists(
        st.sampled_from(["", "packages", "packages/app", "packages/app/src", "apps/web"]),
        min_size=0,
        max_size=5,
        unique=True,
    ),
    file_dir=st.sampled_from(["", "packages", "packages/app", "packages/app/src/ui", "apps/web/routes", "other/dir"]),
    fname=_SAFE_SEGMENT_ST,
)
def test_tsconfig_context_for_file_selects_longest_ancestor_dir(
    cfg_dirs: list[str],
    file_dir: str,
    fname: str,
) -> None:
    """``TsConfigContext.for_file`` always selects the deepest (longest-path) ancestor ``TsConfig``."""
    configs = {
        d: TsConfig(
            config_path=f"{d}/tsconfig.json" if d else "tsconfig.json",
            config_dir=d,
            kind="tsconfig",
            base_url=None,
            exact_paths={},
            wildcard_paths=(),
        )
        for d in cfg_dirs
    }
    ctx = TsConfigContext(repo_root=None, configs_by_dir=configs)
    rel_file = f"{file_dir}/{fname}.ts" if file_dir else f"{fname}.ts"
    hit = ctx.for_file(rel_file)

    ancestors = [d for d in cfg_dirs if d == "" or file_dir == d or file_dir.startswith(f"{d}/")]
    if not ancestors:
        assert hit is None
    else:
        deepest = max(ancestors, key=len)
        assert hit == configs[deepest]


_JSON_STR_WITH_TRICKY_TOKENS_ST = st.one_of(
    st.sampled_from(["//not-a-comment", "/*not-block*/", "a, }", 'escaped\\"quote', "back\\\\slash", "http://a.b/c"]),
    st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 /*,_-\"'\\", max_size=18),
)

_JSON_LEAF_ST = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-10_000, max_value=10_000),
    _JSON_STR_WITH_TRICKY_TOKENS_ST,
)

_JSON_OBJ_ST: st.SearchStrategy[dict[str, Any]] = st.dictionaries(
    keys=_SAFE_SEGMENT_ST,
    values=st.one_of(
        _JSON_LEAF_ST,
        st.lists(_JSON_LEAF_ST, max_size=4),
        st.dictionaries(_SAFE_SEGMENT_ST, _JSON_LEAF_ST, max_size=3),
    ),
    max_size=5,
)


@_PBT_SETTINGS
@given(
    obj=_JSON_OBJ_ST,
    add_bom=st.booleans(),
    add_line_comment=st.booleans(),
    add_block_comment=st.booleans(),
    add_trailing_comma=st.booleans(),
)
def test_parse_jsonc_roundtrips_with_comments_bom_and_trailing_commas(
    obj: dict[str, Any],
    add_bom: bool,
    add_line_comment: bool,
    add_block_comment: bool,
    add_trailing_comma: bool,
) -> None:
    """``parse_jsonc`` preserves exact JSON values across BOM, ``//``, ``/* */``, trailing commas, and comment-like strings."""
    lines: list[str] = []
    if add_line_comment:
        lines.append('// leading comment with { [ "fake" ] }')
    if add_block_comment:
        lines.append("/* multi-line\n * block comment\n */")
    lines.append("{")
    items = list(obj.items())
    for idx, (k, v) in enumerate(items):
        val_json = json.dumps(v)
        comma = "," if (idx < len(items) - 1 or add_trailing_comma) else ""
        tail_cmt = " // inline comment" if add_line_comment else ""
        pre_cmt = "/* pre */ " if add_block_comment else ""
        lines.append(f"  {pre_cmt}{json.dumps(k)}: {val_json}{comma}{tail_cmt}")
    lines.append("}")
    raw = "\n".join(lines)
    if add_bom:
        raw = "\ufeff" + raw
    assert parse_jsonc(raw) == obj


# =============================================================================
# 3. AST Public Symbol Diffing & Barrel Re-Export Propagation
# =============================================================================

_SYM_IDENT_ST = st.builds(
    lambda head, tail: f"{head}{tail}",
    st.sampled_from("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"),
    st.text(alphabet=_IDENT_BODY, min_size=2, max_size=9),
)

_SYM_KIND_ST = st.sampled_from(
    [
        "function",
        "class",
        "method",
        "interface",
        "type",
        "constant",
        "variable",
        "http_endpoint",
        *sorted(IAC_CONFIG_SYMBOL_KINDS)[:3],
    ]
)


@st.composite
def _symbol_map_st(draw: st.DrawFn, *, shared_names: list[str] | None = None) -> dict[tuple[str, str, str], str]:
    """Generate realistic public/boundary symbol maps including overloaded, CLI-help, constant, and IaC entries."""
    names_pool = shared_names or ["alpha", "beta", "gamma", "parse", "Config", "MAX_ITEMS", "endpoint_v1"]
    size = draw(st.integers(min_value=0, max_value=10))
    out: dict[tuple[str, str, str], str] = {}
    for _ in range(size):
        kind = draw(_SYM_KIND_ST)
        parent = draw(st.sampled_from(["", "Service", "Client"])) if kind == "method" else ""
        base_name = draw(st.sampled_from(names_pool))
        if kind in ("function", "method"):
            variant = draw(st.sampled_from(["plain", "overload_int", "overload_str", "cli_help"]))
            if variant == "plain":
                key = (kind, parent, base_name)
                sig = f"def {base_name}(x: int) -> str"
            elif variant == "overload_int":
                key = (kind, parent, f"{base_name}(x: int)")
                sig = f"def {base_name}(x: int) -> int"
            elif variant == "overload_str":
                key = (kind, parent, f"{base_name}(x: str)")
                sig = f"def {base_name}(x: str) -> str"
            else:
                help_txt = draw(st.sampled_from(["Show output.", "Render json.", "Verbose flag."]))
                key = (kind, parent, base_name)
                sig = f"def {base_name}(x: int = Option(1, help={help_txt!r})) -> None:"
        elif kind in ("constant", "variable"):
            key = (kind, "", base_name)
            typ = draw(st.sampled_from(["int", "str", "float"]))
            val = draw(st.sampled_from(["1", "42", '"ok"']))
            sig = f"{base_name}: {typ} = {val}"
        elif kind in IAC_CONFIG_SYMBOL_KINDS:
            slot = draw(st.sampled_from(["", "#2"]))
            key = (kind, "", f"{base_name}{slot}")
            sig = draw(st.sampled_from([f"resource {base_name} v1", f"resource {base_name} v2"]))
        else:
            key = (kind, parent, base_name)
            sig = f"{kind} {base_name}({draw(st.sampled_from(['a', 'b', 'a, b']))})"
        out[key] = sig
    return out


@_PBT_SETTINGS
@given(sym_map=_symbol_map_st(), boundary_map=_symbol_map_st())
def test_diff_symbol_maps_is_empty_reflexive(
    sym_map: dict[tuple[str, str, str], str],
    boundary_map: dict[tuple[str, str, str], str],
) -> None:
    """``diff_symbol_maps(m, m)`` is strictly empty (reflexivity) with and without boundary maps."""
    diff = diff_symbol_maps(sym_map, copy.deepcopy(sym_map))
    assert diff.added == []
    assert diff.removed == []
    assert diff.changed == []
    assert diff.boundary_added == []
    assert diff.boundary_removed == []
    assert not diff
    assert diff.reasons() == []

    diff_b = diff_symbol_maps(
        sym_map,
        copy.deepcopy(sym_map),
        old_boundary_map=boundary_map,
        new_boundary_map=copy.deepcopy(boundary_map),
    )
    assert diff_b.added == []
    assert diff_b.removed == []
    assert diff_b.changed == []
    assert diff_b.boundary_added == []
    assert diff_b.boundary_removed == []
    assert not diff_b


@_PBT_SETTINGS
@given(
    map_a=_symbol_map_st(),
    map_b=_symbol_map_st(),
    bound_a=_symbol_map_st(),
    bound_b=_symbol_map_st(),
)
def test_diff_symbol_maps_add_remove_duality_and_changed_symmetry(
    map_a: dict[tuple[str, str, str], str],
    map_b: dict[tuple[str, str, str], str],
    bound_a: dict[tuple[str, str, str], str],
    bound_b: dict[tuple[str, str, str], str],
) -> None:
    """Swapping old/new maps swaps ``added``/``removed`` (and boundary pairs), preserves ``changed``, and keeps buckets disjoint."""
    d_ab = diff_symbol_maps(map_a, map_b, old_boundary_map=bound_a, new_boundary_map=bound_b)
    d_rev = diff_symbol_maps(map_b, map_a, old_boundary_map=bound_b, new_boundary_map=bound_a)

    assert d_ab.added == d_rev.removed
    assert d_ab.removed == d_rev.added
    assert d_ab.changed == d_rev.changed
    assert d_ab.boundary_added == d_rev.boundary_removed
    assert d_ab.boundary_removed == d_rev.boundary_added

    # Sorted and pairwise disjoint buckets.
    assert d_ab.added == sorted(set(d_ab.added))
    assert d_ab.removed == sorted(set(d_ab.removed))
    assert d_ab.changed == sorted(set(d_ab.changed))
    assert not (set(d_ab.added) & set(d_ab.removed))
    assert not (set(d_ab.added) & set(d_ab.changed))
    assert not (set(d_ab.removed) & set(d_ab.changed))
    assert bool(d_ab) == bool(d_ab.reasons())


@_PBT_SETTINGS
@given(
    param_types=st.lists(
        st.sampled_from(["int", "str", "float", "bytes", "bool", "list[int]"]),
        min_size=2,
        max_size=5,
        unique=True,
    ),
)
def test_diff_symbol_maps_overload_addition_has_no_key_shift_false_changes(
    param_types: list[str],
) -> None:
    """Inserting an overload that sorts before existing overloads reports 1 addition and zero spurious changes/removals."""
    extra_type, *base_types = param_types
    base_syms = [
        CodeSymbol(
            name="parse",
            kind="function",
            file_path="src/mod.py",
            line_start=i + 1,
            line_end=i + 1,
            signature=f"def parse(x: {t})",
        )
        for i, t in enumerate(base_types)
    ]
    with_extra = [
        CodeSymbol(
            name="parse",
            kind="function",
            file_path="src/mod.py",
            line_start=99,
            line_end=99,
            signature=f"def parse(x: {extra_type})",
        ),
        *base_syms,
    ]
    old_map = _build_overload_safe_symbol_map(base_syms)
    new_map = _build_overload_safe_symbol_map(with_extra)
    d = diff_symbol_maps(old_map, new_map)
    assert len(d.added) == 1
    assert d.removed == []
    assert d.changed == []

    # Removing it back is strictly dual.
    d_rev = diff_symbol_maps(new_map, old_map)
    assert d_rev.removed == d.added
    assert d_rev.added == []
    assert d_rev.changed == []


@_PBT_SETTINGS
@given(
    fn_names=st.lists(
        _SYM_IDENT_ST.map(lambda s: f"fn_{s}"),
        min_size=1,
        max_size=4,
        unique=True,
    ),
    body_val_a=st.integers(min_value=0, max_value=999),
    body_val_b=st.integers(min_value=0, max_value=999),
    extra_private=st.booleans(),
)
def test_diff_public_symbols_body_only_and_private_helper_invariance(
    fn_names: list[str],
    body_val_a: int,
    body_val_b: int,
    extra_private: bool,
) -> None:
    """Body-only edits and private ``_helper`` additions in Python modules yield an empty public symbol diff."""
    src_a = "\n\n".join(f"def {fn}(x: int) -> int:\n    return x + {body_val_a}" for fn in fn_names) + "\n"
    src_b = "\n\n".join(f"def {fn}(x: int) -> int:\n    # edited body\n    return x + {body_val_b}" for fn in fn_names)
    if extra_private:
        src_b += "\n\ndef _private_helper(z: str) -> str:\n    return z\n"
    src_b += "\n"

    d = diff_public_symbols(src_a, src_b, "src/sample.py")
    assert not d
    assert d.added == []
    assert d.removed == []
    assert d.changed == []


@st.composite
def _python_cli_signature_pair_st(draw: st.DrawFn) -> tuple[str, str, str]:
    """Generate two semantically identical Python CLI signatures differing in whitespace, comments & help prose, plus a structurally mutated one."""
    is_async = draw(st.booleans())
    kw = "async def" if is_async else "def"
    fn_name = draw(st.sampled_from(["run_cmd", "sync_index", "check_drift", "build_portal"]))
    cmd_help_1 = draw(st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 .,-_@()", min_size=1, max_size=24))
    cmd_help_2 = draw(st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 .,-_@()", min_size=1, max_size=24))
    opt_help_1 = draw(st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 .,-_@()", min_size=1, max_size=24))
    opt_help_2 = draw(st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 .,-_@()", min_size=1, max_size=24))
    panel_1 = draw(st.sampled_from(["Core", "Advanced", "Diagnostics"]))
    panel_2 = draw(st.sampled_from(["Output", "General", "Filtering"]))
    ret_t = draw(st.sampled_from(["None", "int", "str"]))
    mutated_ret_t = "bool"
    default_int = draw(st.integers(min_value=0, max_value=99))
    comment_1 = draw(st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 _-", max_size=18))
    comment_2 = draw(st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 _-", max_size=18))

    use_decorator = draw(st.booleans())
    dec_1 = f"@app.command(help={cmd_help_1!r}, epilog={panel_1!r}) " if use_decorator else ""
    dec_2 = f"@app.command(  help = {cmd_help_2!r} , epilog = {panel_2!r}  )\n" if use_decorator else ""

    compact = (
        f"{dec_1}{kw} {fn_name}("
        f"count: int = Option({default_int}, help={opt_help_1!r}, rich_help_panel={panel_1!r}), "
        f"target: str = Argument('eidos', short_help={opt_help_1!r})"
        f") -> {ret_t}:"
    )
    formatted = (
        f"  {dec_2}{kw}   {fn_name}(\n"
        f"      count : int = Option( {default_int} , help = {opt_help_2!r} , rich_help_panel = {panel_2!r} ) ,  # {comment_1}\n"
        f"      target : str = Argument( 'eidos' , short_help = {opt_help_2!r} ) ,  # {comment_2}\n"
        f"  )   ->   {ret_t} :  # trailing {comment_1}\n"
    )
    mutated = (
        f"{dec_1}{kw} {fn_name}("
        f"count: int = Option({default_int}, help={opt_help_1!r}, rich_help_panel={panel_1!r}), "
        f"target: str = Argument('eidos', short_help={opt_help_1!r})"
        f") -> {mutated_ret_t}:"
    )
    return compact, formatted, mutated


@_PBT_SETTINGS
@given(pair=_python_cli_signature_pair_st())
def test_normalize_signature_for_diff_idempotence_whitespace_comment_and_help_invariance(
    pair: tuple[str, str, str],
) -> None:
    """``_normalize_signature_for_diff`` is idempotent, invariant to whitespace/comments/CLI help prose, and sensitive to structural edits."""
    compact, formatted, mutated = pair
    n1 = _normalize_signature_for_diff(compact)
    n2 = _normalize_signature_for_diff(formatted)
    n_mut = _normalize_signature_for_diff(mutated)

    assert n1 == n2
    assert not _signature_changed(compact, formatted)

    assert _normalize_signature_for_diff(n1) == n1
    assert _normalize_signature_for_diff(n2) == n2

    assert n1 != n_mut
    assert _signature_changed(compact, mutated)


@_PBT_SETTINGS
@given(
    raw_sig=st.one_of(
        st.text(max_size=120),
        st.builds(
            lambda a, b: f"@dec({a}) def fn(x: int = Option(1, help={b!r})) -> None:",
            st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789='\" ", max_size=20),
            st.text(alphabet="abcdefghijklmnopqrstuvwxyz ", max_size=20),
        ),
    )
)
def test_normalize_signature_for_diff_idempotent_on_arbitrary_strings(raw_sig: str) -> None:
    """``_normalize_signature_for_diff`` and ``_normalize_constant_signature_for_diff`` are idempotent on any input string."""
    once = _normalize_signature_for_diff(raw_sig)
    assert _normalize_signature_for_diff(once) == once

    c_once = _normalize_constant_signature_for_diff(raw_sig)
    assert _normalize_constant_signature_for_diff(c_once) == c_once


@_PBT_SETTINGS
@given(
    const_name=_SYM_IDENT_ST,
    type_ann=st.sampled_from(["number", "string", "ReadonlyArray<string>", "Record<string, number>"]),
    rhs_a=st.sampled_from(["42", "'hello = world'", "compute(a = 1, b = 2)", "a == b ? 1 : 2", "(x) => x + 1"]),
    rhs_b=st.sampled_from(["999", '"changed"', "other(1 == 2)", "0", "foo(/* = */ 3)"]),
    ws=st.sampled_from([" ", "   ", "\t", " \n  "]),
)
def test_normalize_constant_signature_rhs_and_whitespace_invariance(
    const_name: str,
    type_ann: str,
    rhs_a: str,
    rhs_b: str,
    ws: str,
) -> None:
    """Constant signature normalization strips RHS initializers & collapses whitespace while preserving type/name."""
    sig_a = f"export const {const_name}: {type_ann} = {rhs_a}"
    sig_b = f"  export{ws}const{ws}{const_name}:{ws}{type_ann}{ws}={ws}{rhs_b}  "
    sig_diff_type = f"export const {const_name}: boolean = {rhs_a}"

    norm_a = _normalize_constant_signature_for_diff(sig_a)
    norm_b = _normalize_constant_signature_for_diff(sig_b)
    assert norm_a == norm_b
    assert _normalize_constant_signature_for_diff(norm_a) == norm_a
    assert not _signature_changed(sig_a, sig_b, kind="constant")
    assert _signature_changed(sig_a, sig_diff_type, kind="constant")


# --- Barrel Re-Export Propagation (src/eidos/vcs/consumers_barrels.py) ---


@st.composite
def _ts_barrel_graph_st(
    draw: st.DrawFn,
    *,
    acyclic: bool,
) -> tuple[dict[str, str], dict[str, set[str]], dict[str, list[str]], dict[str, dict[str, str]]]:
    """Generate in-memory TS barrel graphs (cyclic or acyclic DAG) with direct exports, ``export *``, and aliases.

    Uses anonymous ``export default function() {}`` so the 200-example cycle-termination and DAG-reachability
    suites exercise full graph topology independently of the named-default leak pinned separately below.
    """
    num_nodes = draw(st.integers(min_value=2, max_value=5))
    paths = [f"src/m{i}.ts" for i in range(num_nodes)]
    own_exports: dict[str, set[str]] = {}
    wildcard_edges: dict[str, list[str]] = {p: [] for p in paths}
    alias_edges: dict[str, dict[str, str]] = {p: {} for p in paths}
    files_src: dict[str, str] = {}

    for i, path in enumerate(paths):
        lines: list[str] = []
        n_syms = draw(st.integers(min_value=1, max_value=2))
        syms = {f"sym_{i}_{k}" for k in range(n_syms)}
        own_exports[path] = syms
        for sym in sorted(syms):
            lines.append(f"export function {sym}(): number {{ return {i}; }}")
        if draw(st.booleans()):
            lines.append(f"export default function(): number {{ return {i}; }}")

        candidates = list(range(i + 1, num_nodes)) if acyclic else list(range(num_nodes))

        for j in candidates:
            if draw(st.booleans()):
                target = paths[j]
                wildcard_edges[path].append(target)
                lines.append(f"export * from './m{j}';")

        if candidates and draw(st.booleans()):
            j = draw(st.sampled_from(candidates))
            if j != i:
                alias_name = f"aliased_{i}_from_{j}"
                alias_edges[path][alias_name] = paths[j]
                lines.append(f"export {{ sym_{j}_0 as {alias_name} }} from './m{j}';")

        files_src[path] = "\n".join(lines) + "\n"

    return files_src, own_exports, wildcard_edges, alias_edges


def _extract_raw_export_names(smap: _SymbolMapCache, path: str) -> set[str]:
    return {_clean_symbol_name(None, k) for k in smap.get_boundary(path, 1) if k and k[0] == "export"}


@_PBT_SETTINGS
@given(graph=_ts_barrel_graph_st(acyclic=False))
@example(
    graph=(
        {
            "src/m0.ts": "export function sym_0_0(): number { return 0; }\nexport * from './m0';\nexport * from './m1';\n",
            "src/m1.ts": "export function sym_1_0(): number { return 1; }\nexport * from './m0';\n",
        },
        {"src/m0.ts": {"sym_0_0"}, "src/m1.ts": {"sym_1_0"}},
        {"src/m0.ts": ["src/m0.ts", "src/m1.ts"], "src/m1.ts": ["src/m0.ts"]},
        {"src/m0.ts": {}, "src/m1.ts": {}},
    )
)
def test_ts_wildcard_barrel_expansion_terminates_on_arbitrary_cycles(
    graph: tuple[dict[str, str], dict[str, set[str]], dict[str, list[str]], dict[str, dict[str, str]]],
) -> None:
    """Cyclic TS ``export * from`` barrel graphs always terminate, exclude anonymous ``default``, and forward 1-hop exports."""
    files_src, own_exports, wildcard_edges, alias_edges = graph
    versions: dict[str, tuple[str | None, str | None]] = {p: (src, src) for p, src in files_src.items()}
    smap = _SymbolMapCache(versions)
    entry = "src/m0.ts"
    raw_reexports = _extract_raw_export_names(smap, entry)

    expanded = _expand_polyglot_wildcard_reexports(entry, raw_reexports, smap, 1, known_files=set(files_src))
    non_wc = {n for n in expanded if not _is_wildcard_reexport_key(n)}

    assert "default" not in non_wc

    universe = set().union(*own_exports.values(), *(set(a.keys()) for a in alias_edges.values()))
    assert non_wc <= universe

    for tgt in wildcard_edges[entry]:
        if tgt != entry:
            assert own_exports[tgt] <= non_wc


@_PBT_SETTINGS
@given(graph=_ts_barrel_graph_st(acyclic=True))
def test_ts_wildcard_barrel_expansion_completeness_and_soundness_on_dags(
    graph: tuple[dict[str, str], dict[str, set[str]], dict[str, list[str]], dict[str, dict[str, str]]],
) -> None:
    """On acyclic TS barrel DAGs (depth <= 4), wildcard expansion matches exact transitive graph reachability."""
    files_src, own_exports, wildcard_edges, alias_edges = graph
    versions: dict[str, tuple[str | None, str | None]] = {p: (src, src) for p, src in files_src.items()}
    smap = _SymbolMapCache(versions)
    entry = "src/m0.ts"
    raw_reexports = _extract_raw_export_names(smap, entry)
    by_key: dict[str, set[str]] = {}

    expanded = _expand_polyglot_wildcard_reexports(
        entry, raw_reexports, smap, 1, known_files=set(files_src), by_key=by_key
    )
    non_wc = {n for n in expanded if not _is_wildcard_reexport_key(n)}

    def _reachable_exports(start: str) -> set[str]:
        out: set[str] = set(own_exports[start]) | set(alias_edges[start].keys())
        for nxt in wildcard_edges[start]:
            out |= _reachable_exports(nxt)
        return out

    expected = set(alias_edges[entry].keys())
    for tgt in wildcard_edges[entry]:
        expected |= _reachable_exports(tgt)

    assert non_wc == expected
    assert "default" not in non_wc

    for tgt in wildcard_edges[entry]:
        spec_key = f"*:./{posixpath.basename(tgt)[:-3]}"
        assert by_key.get(spec_key, set()) == _reachable_exports(tgt)


@_PBT_SETTINGS
@given(
    named_sym=_SYM_IDENT_ST,
    default_fn_name=_SYM_IDENT_ST,
    form=st.sampled_from(["default_function", "default_const_ident"]),
)
def test_ts_wildcard_barrel_expansion_excludes_named_default_exports(
    named_sym: str,
    default_fn_name: str,
    form: str,
) -> None:
    """Per ECMAScript spec, ``export * from './leaf'`` MUST NOT re-export named default exports from ``./leaf``."""
    leaf_default_name = f"def_{default_fn_name}"
    leaf_named_name = f"pub_{named_sym}"
    if form == "default_function":
        default_decl = f"export default function {leaf_default_name}(): number {{ return 1; }}"
    else:
        default_decl = f"const {leaf_default_name} = 1;\nexport default {leaf_default_name};"

    files_src = {
        "src/index.ts": "export * from './leaf';\n",
        "src/leaf.ts": f"export function {leaf_named_name}(): number {{ return 0; }}\n{default_decl}\n",
    }
    versions: dict[str, tuple[str | None, str | None]] = {p: (src, src) for p, src in files_src.items()}
    smap = _SymbolMapCache(versions)
    raw_reexports = _extract_raw_export_names(smap, "src/index.ts")

    expanded = _expand_polyglot_wildcard_reexports("src/index.ts", raw_reexports, smap, 1, known_files=set(files_src))
    non_wc = {n for n in expanded if not _is_wildcard_reexport_key(n)}
    assert non_wc == {leaf_named_name}


@st.composite
def _ts_barrel_alias_propagation_case_st(
    draw: st.DrawFn,
) -> tuple[str, _FileChangeSummary, dict[str, set[str]], bool, str | None, str | None]:
    """Generate a leaf ``_FileChangeSummary`` + TS barrel source mixing aliased, 2-stmt, wildcard & namespace re-exports."""
    sym_names = ["alphaFn", "betaFn", "gammaFn", "DeltaCls"]
    chosen_syms = draw(st.lists(st.sampled_from(sym_names), min_size=1, max_size=4, unique=True))
    include_member = "DeltaCls" in chosen_syms and draw(st.booleans())
    include_default_removed = draw(st.booleans())

    summary = _FileChangeSummary()
    for s in chosen_syms:
        kind = draw(st.sampled_from(["symbol_removed", "signature_changed"]))
        summary.add_symbol(s, s, kind)
    if include_member:
        summary.add_symbol("DeltaCls.computeVal", "computeVal", "signature_changed")
    if include_default_removed:
        summary.default_export_removed = True
        summary.default_export_symbol = "defaultMain"
        summary.default_export_symbols.update({"default", "defaultMain"})

    lines: list[str] = []
    explicit_reexports: dict[str, set[str]] = {}
    for idx, orig in enumerate(sym_names):
        mode = draw(st.sampled_from(["none", "passthrough", "direct_alias", "two_stmt_alias"]))
        if mode == "passthrough":
            lines.append(f"export {{ {orig} }} from './leaf';")
            explicit_reexports.setdefault(orig, set()).add(orig)
        elif mode == "direct_alias":
            alias = f"Pub{idx}_{orig}"
            lines.append(f"export {{ {orig} as {alias} }} from './leaf';")
            explicit_reexports.setdefault(orig, set()).add(alias)
        elif mode == "two_stmt_alias":
            local_tmp = f"locTmp{idx}"
            alias = f"TwoStmt{idx}_{orig}"
            lines.append(f"import {{ {orig} as {local_tmp} }} from './leaf';")
            lines.append(f"export {{ {local_tmp} as {alias} }};")
            explicit_reexports.setdefault(orig, set()).add(alias)

    default_alias: str | None = None
    if draw(st.booleans()):
        default_alias = "RenamedDefault"
        lines.append(f"export {{ default as {default_alias} }} from './leaf';")

    has_wildcard = draw(st.booleans())
    if has_wildcard:
        lines.append("export * from './leaf';")

    ns_name: str | None = None
    if draw(st.booleans()):
        ns_name = "LeafNs"
        lines.append(f"export * as {ns_name} from './leaf';")

    if not lines:
        lines.append("export { alphaFn as ForcedAlpha } from './leaf';")
        explicit_reexports.setdefault("alphaFn", set()).add("ForcedAlpha")

    return "\n".join(lines) + "\n", summary, explicit_reexports, has_wildcard, ns_name, default_alias


@_PBT_SETTINGS
@given(case=_ts_barrel_alias_propagation_case_st())
def test_ts_barrel_propagation_alias_soundness_and_wildcard_completeness(
    case: tuple[str, _FileChangeSummary, dict[str, set[str]], bool, str | None, str | None],
) -> None:
    """``_resolve_barrel_propagated_symbols`` propagates exact aliases, member prefixes, wildcards & namespaces without leaks."""
    barrel_src, summary, explicit_reexports, has_wildcard, ns_name, default_alias = case
    parsed_imports = _parse_js_ts_file_imports(barrel_src, ".ts")
    assert parsed_imports is not None and "./leaf" in parsed_imports
    mid_binding = parsed_imports["./leaf"]

    propagated = _resolve_barrel_propagated_symbols(
        idx=None,
        idx_root=None,
        mid_file="src/index.ts",
        summary=summary,
        mid_binding=mid_binding,
        tokens_by_file={},
        excluded_diff_files=set(),
        smap=None,
        py_rs_alias_cache={},
    )

    pairs = [(orig_s, exp_s) for orig_s, exp_s, _, _, _ in propagated]
    assert len(pairs) == len(set(pairs))

    expected: dict[tuple[str, str], tuple[str, set[str]]] = {}
    for sym_name in summary.symbol_tokens:
        is_member = "." in sym_name
        root_name = sym_name.split(".", 1)[0] if is_member else sym_name
        suffix_part = sym_name[len(root_name) :] if is_member else ""
        sym_exact = summary.symbol_exact_tokens[sym_name]
        kinds = summary.symbol_kinds[sym_name]
        for exp_root in explicit_reexports.get(root_name, ()):
            exp_sym = f"{exp_root}{suffix_part}"
            exp_exact = exp_root if not is_member else sym_exact
            expected[(sym_name, exp_sym)] = (exp_exact, kinds)
        if ns_name is not None:
            expected[(sym_name, f"{ns_name}.{sym_name}")] = (sym_exact, kinds)
        if has_wildcard:
            expected[(sym_name, sym_name)] = (sym_exact, kinds)
    if summary.default_export_removed and default_alias is not None:
        expected[(summary.default_export_symbol, default_alias)] = (default_alias, {"symbol_removed"})

    actual = {(orig_s, exp_s): (exp_exact, orig_kinds) for orig_s, exp_s, _, exp_exact, orig_kinds in propagated}
    assert actual == expected
    for _orig_s, _exp_s, exp_tok, exp_exact, _kinds in propagated:
        assert exp_tok == exp_exact.lower()


@_PBT_SETTINGS
@given(
    raw_name=st.one_of(
        st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:<>()[]# ", max_size=40),
        st.sampled_from(
            [
                "Client.parse(x: int)",
                "ns::Vec<T>::push(v: T)",
                "Box::operator==(const Box&)",
                "fn#2",
                "Map<K, V>.get(k: K)",
            ]
        ),
    )
)
def test_strip_overload_suffix_is_idempotent(raw_name: str) -> None:
    """``_strip_overload_suffix`` is idempotent on arbitrary qualified, generic, and operator names."""
    once = _strip_overload_suffix(raw_name)
    assert _strip_overload_suffix(once) == once


# =============================================================================
# 4. project_globs.py & RepoFileFilter / parse_test_binding Algebra
# =============================================================================

_BRACKET_STR_ST = st.text(
    alphabet="ab019-!^[]*?/._{}",
    max_size=28,
)


@_PBT_SETTINGS
@given(pat=_BRACKET_STR_ST)
@example(pat="[id]")
@example(pat="[[...slug]]")
@example(pat="[[]")
@example(pat="[]]")
@example(pat="[]")
@example(pat="app/[id]/page-*.tsx")
def test_escape_bracket_glob_is_idempotent_and_preserves_wildcards(pat: str) -> None:
    """``escape_bracket_glob`` is strictly idempotent, identity without brackets, and preserves ``*``/``?``."""
    once = escape_bracket_glob(pat)
    twice = escape_bracket_glob(once)
    assert twice == once

    if "[" not in pat and "]" not in pat:
        assert once == pat

    assert once.count("*") == pat.count("*")
    assert once.count("?") == pat.count("?")


@_PBT_SETTINGS
@given(
    segs=st.lists(
        st.one_of(
            _SAFE_SEGMENT_ST,
            st.builds(lambda s: f"[{s}]", _SAFE_SEGMENT_ST),
            st.builds(lambda s: f"[[...{s}]]", _SAFE_SEGMENT_ST),
            st.sampled_from(["[a-z]", "[0-9]", "*", "**", "*.tsx", "[id]-*.ts"]),
        ),
        min_size=1,
        max_size=4,
    )
)
def test_escape_literal_bracket_segments_is_idempotent(segs: list[str]) -> None:
    """``escape_literal_bracket_segments`` is idempotent across mixed route brackets, char classes, and wildcards."""
    pat = "/".join(segs)
    once = escape_literal_bracket_segments(pat)
    assert escape_literal_bracket_segments(once) == once


@st.composite
def _literal_bracket_path_st(draw: st.DrawFn) -> tuple[str, str]:
    """Generate a literal path containing route brackets (no ``*``/``?``/``[[]``/``[]]``) and a distinct path."""
    route_seg = draw(
        st.one_of(
            st.builds(lambda name: f"[{name}]", _SAFE_SEGMENT_ST),
            st.builds(lambda name: f"[...{name}]", _SAFE_SEGMENT_ST),
            st.builds(lambda name: f"[[...{name}]]", _SAFE_SEGMENT_ST),
            st.sampled_from(["[a-z]", "[0-9]", "[!a]", "a[b]c", "unclosed[seg", "closing]seg"]),
        )
    )
    prefix = draw(st.sampled_from(["", "app/", "src/routes/"]))
    suffix = draw(st.sampled_from(["", "/page.tsx", "/+page.svelte"]))
    literal = f"{prefix}{route_seg}{suffix}"
    distractor = f"{prefix}a{suffix}"
    return literal, distractor


@_PBT_SETTINGS
@given(pair=_literal_bracket_path_st())
def test_escape_bracket_glob_literal_preservation_under_fnmatch(pair: tuple[str, str]) -> None:
    """Escaped literal bracket segments match themselves exactly under ``fnmatchcase`` and reject char-class distractors."""
    literal, distractor = pair
    escaped = escape_bracket_glob(literal)
    assert fnmatch.fnmatchcase(literal, escaped) is True
    assert distractor != literal
    assert fnmatch.fnmatchcase(distractor, escaped) is False


@_PBT_SETTINGS
@given(pat=_BRACKET_STR_ST)
def test_normalize_glob_char_class_negation_is_idempotent(pat: str) -> None:
    """Translating ``[^...]`` to ``[!...]`` is strictly idempotent."""
    once = normalize_glob_char_class_negation(pat)
    assert normalize_glob_char_class_negation(once) == once


@st.composite
def _brace_bomb_st(draw: st.DrawFn) -> tuple[str, int]:
    """Generate nested/cartesian brace patterns (including exponential bombs) and a cap."""
    mode = draw(st.sampled_from(["cartesian", "nested", "unbalanced_mix"]))
    if mode == "cartesian":
        num_groups = draw(st.integers(min_value=1, max_value=12))
        groups = [
            "{" + ",".join(draw(st.lists(_SAFE_SEGMENT_ST, min_size=2, max_size=4, unique=True))) + "}"
            for _ in range(num_groups)
        ]
        pat = "/".join(groups)
    elif mode == "nested":
        pat = "src/{a,{b,{c,d}}}/{e,{f,g}}/{h,i,j}/{k,l}/{m,n}"
    else:
        pat = draw(st.text(alphabet="ab,{}/", min_size=1, max_size=30))
    cap = draw(st.one_of(st.integers(min_value=1, max_value=40), st.sampled_from([1, 2, 16, 64, 256])))
    return pat, cap


@_PBT_SETTINGS
@given(case=_brace_bomb_st())
@example(case=("{a,b}" * 12, 256))
@example(case=("{a,b,c}" * 8, 1))
def test_expand_brace_globs_enforces_hard_cap_and_deduplication(case: tuple[str, int]) -> None:
    """``expand_brace_globs`` NEVER exceeds ``max_expansions`` even on exponential brace bombs, and deduplicates."""
    pat, cap = case
    expanded = expand_brace_globs(pat, max_expansions=cap)
    assert 1 <= len(expanded) <= cap
    assert len(expanded) == len(set(expanded))


@st.composite
def _balanced_cartesian_brace_st(draw: st.DrawFn) -> tuple[str, list[str]]:
    """Generate balanced brace patterns with known exact Cartesian expansion (size <= 64) and its oracle list."""
    num_groups = draw(st.integers(min_value=1, max_value=3))
    literals = [draw(st.sampled_from(["", "src/", "/sub/", ".py", ".ts"])) for _ in range(num_groups + 1)]
    option_lists: list[list[str]] = [
        draw(st.lists(_SAFE_SEGMENT_ST, min_size=2, max_size=4)) for _ in range(num_groups)
    ]
    pieces: list[str] = [literals[0]]
    for opts, lit in zip(option_lists, literals[1:], strict=True):
        pieces.append("{" + ",".join(opts) + "}")
        pieces.append(lit)
    pattern = "".join(pieces)

    dedup_lists = [list(dict.fromkeys(opts)) for opts in option_lists]
    oracle_raw = []
    for combo in itertools.product(*dedup_lists):
        out = [literals[0]]
        for chosen, lit in zip(combo, literals[1:], strict=True):
            out.append(chosen)
            out.append(lit)
        oracle_raw.append("".join(out))
    oracle = list(dict.fromkeys(oracle_raw))
    return pattern, oracle


@_PBT_SETTINGS
@given(case=_balanced_cartesian_brace_st())
def test_expand_brace_globs_balanced_inputs_yield_brace_free_cartesian_oracle(
    case: tuple[str, list[str]],
) -> None:
    """Valid balanced brace inputs expand to exact brace-free Cartesian leaves in deterministic declaration order."""
    pattern, expected = case
    expanded = expand_brace_globs(pattern, max_expansions=256)
    assert expanded == expected
    assert all(not has_brace_glob(leaf) for leaf in expanded)

    limit = len(expected)
    assert not _brace_expansion_exceeds_limit(pattern, limit=max(limit, 64))


@_PBT_SETTINGS
@given(
    items=st.lists(
        st.one_of(
            _SAFE_SEGMENT_ST,
            st.builds(lambda a, b: f"src/{{{a},{b}}}/*.py", _SAFE_SEGMENT_ST, _SAFE_SEGMENT_ST),
        ),
        min_size=1,
        max_size=5,
    )
)
def test_split_brace_aware_csv_roundtrips_brace_items(items: list[str]) -> None:
    """``split_brace_aware_csv`` splits only on top-level commas while preserving commas inside ``{a,b}`` groups."""
    joined = ", ".join(items)
    assert split_brace_aware_csv(joined) == items


@_PBT_SETTINGS
@given(
    dir_a=_SAFE_SEGMENT_ST,
    dir_b=_SAFE_SEGMENT_ST,
    stem=_SAFE_SEGMENT_ST,
    ext=st.sampled_from([".py", ".ts", ".rs", ".go"]),
)
def test_match_path_pattern_specificity_hierarchy(dir_a: str, dir_b: str, stem: str, ext: str) -> None:
    """Specificity strictly orders ``exact file > deep dir/** > shallow dir/** > wildcard-only **/*ext > 0``."""
    rel_file = f"{dir_a}/{dir_b}/{stem}{ext}"
    s_exact = match_path_pattern(rel_file, rel_file)
    s_deep = match_path_pattern(rel_file, f"{dir_a}/{dir_b}/**")
    s_shallow = match_path_pattern(rel_file, f"{dir_a}/**")
    s_wild = match_path_pattern(rel_file, f"**/*{ext}")
    assert s_exact > s_deep > s_shallow > s_wild > 0


_REL_DIR_ST = st.lists(_SAFE_SEGMENT_ST, min_size=1, max_size=3).map("/".join)
_REL_FILE_ST = st.builds(
    lambda dirs, stem, ext: "/".join([*dirs, f"{stem}{ext}"]),
    st.lists(_SAFE_SEGMENT_ST, min_size=0, max_size=3),
    _SAFE_SEGMENT_ST,
    st.sampled_from([".py", ".ts", ".rs", ".go", ".md"]),
)
_EXCLUDE_PAT_ST = st.one_of(
    _REL_DIR_ST.map(lambda d: f"{d}/**"),
    _REL_DIR_ST.map(lambda d: f"{d}/"),
    _REL_DIR_ST,
    st.builds(lambda ext: f"**/*{ext}", st.sampled_from([".py", ".ts", ".snap", ".log"])),
    st.builds(lambda d1, d2: f"{{{d1},{d2}}}/**", _SAFE_SEGMENT_ST, _SAFE_SEGMENT_ST),
    st.builds(lambda d: f"**/{d}/**", _SAFE_SEGMENT_ST),
    _REL_FILE_ST,
)


@_PBT_SETTINGS
@given(
    rel_path=_REL_FILE_ST,
    pats_a=st.lists(_EXCLUDE_PAT_ST, max_size=4),
    pats_b=st.lists(_EXCLUDE_PAT_ST, max_size=4),
)
def test_is_excluded_by_config_disjunction_homomorphism_and_monotonicity(
    rel_path: str,
    pats_a: list[str],
    pats_b: list[str],
) -> None:
    """``is_excluded_by_config`` is a Boolean join homomorphism (strictly monotonic, commutative, idempotent, empty=False)."""
    assert is_excluded_by_config(rel_path, []) is False
    ex_a = is_excluded_by_config(rel_path, pats_a)
    ex_b = is_excluded_by_config(rel_path, pats_b)
    ex_ab = is_excluded_by_config(rel_path, [*pats_a, *pats_b])
    ex_rev = is_excluded_by_config(rel_path, [*pats_b, *pats_a])

    assert ex_ab == (ex_a or ex_b)
    assert ex_ab == ex_rev
    if ex_a:
        assert ex_ab is True


@_PBT_SETTINGS
@given(
    dir_prefix=_REL_DIR_ST,
    child_suffix=_REL_FILE_ST,
)
def test_is_excluded_by_config_directory_to_descendant_closure_and_boundary(
    dir_prefix: str,
    child_suffix: str,
) -> None:
    """``dir/**``, ``dir/``, and ``dir`` exclude every descendant ``dir/<child>`` without leaking to sibling prefixes."""
    descendant = f"{dir_prefix}/{child_suffix}"
    sibling = f"{dir_prefix}sib/{child_suffix}"

    for pat in (f"{dir_prefix}/**", f"{dir_prefix}/", dir_prefix):
        assert is_excluded_by_config(descendant, [pat]) is True
        assert is_excluded_by_config(sibling, [pat]) is False


@_PBT_SETTINGS
@given(
    dir_path=_REL_DIR_ST,
    child_suffix=_REL_FILE_ST,
    patterns=st.lists(_EXCLUDE_PAT_ST, min_size=1, max_size=5),
)
def test_dir_pruning_soundness_implies_every_descendant_is_excluded(
    dir_path: str,
    child_suffix: str,
    patterns: list[str],
) -> None:
    """Whenever ``_is_dir_excluded_by_patterns(dir, pats)`` prunes a directory, EVERY descendant file MUST be excluded."""
    descendant = f"{dir_path}/{child_suffix}"
    if _is_dir_excluded_by_patterns(dir_path, patterns):
        assert is_excluded_by_config(descendant, patterns) is True

    cfg = EidosConfig(workspace=WorkspaceConfig(exclude=tuple(patterns)))
    flt = RepoFileFilter(repo_root=Path(Path.cwd().anchor) / "virtual_repo", repo_config=cfg)
    assert flt.is_excluded(descendant) == is_excluded_by_config(descendant, patterns)
    if flt.is_dir_excluded(dir_path):
        assert flt.is_excluded(descendant) is True


@_PBT_SETTINGS
@given(
    paths=st.lists(_REL_FILE_ST, min_size=1, max_size=8, unique=True),
    base_excl=st.lists(_EXCLUDE_PAT_ST, max_size=3),
    extra_excl=st.lists(_EXCLUDE_PAT_ST, max_size=3),
    nested_dir=_REL_DIR_ST,
)
def test_repo_file_filter_excluded_paths_monotonicity_and_prefix_identity(
    paths: list[str],
    base_excl: list[str],
    extra_excl: list[str],
    nested_dir: str,
) -> None:
    """``RepoFileFilter.excluded_paths`` is monotonic in exclude patterns and ``include_nested``; empty prefix is identity."""
    root = Path(Path.cwd().anchor) / "virtual_repo"
    flt_base = RepoFileFilter(
        repo_root=root,
        repo_config=EidosConfig(workspace=WorkspaceConfig(exclude=tuple(base_excl))),
        nested_prefixes=(f"{nested_dir}/",),
    )
    flt_more = RepoFileFilter(
        repo_root=root,
        repo_config=EidosConfig(workspace=WorkspaceConfig(exclude=tuple([*base_excl, *extra_excl]))),
        nested_prefixes=(f"{nested_dir}/",),
    )
    ex_base = flt_base.excluded_paths(paths, include_generated=False, include_nested=False)
    ex_more = flt_more.excluded_paths(paths, include_generated=False, include_nested=False)
    ex_nested = flt_base.excluded_paths(paths, include_generated=False, include_nested=True)

    assert ex_base <= ex_more
    assert ex_base <= ex_nested
    assert RepoFileFilter.prefix_pathspec(paths[0], "") == paths[0]


@_PBT_SETTINGS
@given(
    segs=st.lists(_SAFE_SEGMENT_ST, min_size=1, max_size=4),
    escape_kind=st.sampled_from(["leading_dotdot", "deep_dotdot", "glob_dotdot", "nul", "abs_posix", "win_drive"]),
)
def test_normalize_repo_rel_path_idempotence_and_escape_rejection(
    segs: list[str],
    escape_kind: str,
) -> None:
    """Valid relative paths normalize idempotently with ``escaped=False``; traversal/abs/NUL escapes return ``escaped=True``."""
    raw_valid = "./" + "//".join(segs)
    norm, escaped = normalize_repo_rel_path(raw_valid)
    assert escaped is False
    assert norm == "/".join(segs)
    assert normalize_repo_rel_path(norm) == (norm, False)

    if escape_kind == "leading_dotdot":
        bad = "../" + "/".join(segs)
    elif escape_kind == "deep_dotdot":
        bad = "/".join(segs) + "/" + "/".join([".."] * (len(segs) + 1)) + "/secret"
    elif escape_kind == "glob_dotdot":
        bad = f"{segs[0]}/*/../secret.py"
    elif escape_kind == "nul":
        bad = f"{segs[0]}\x00/a.py"
    elif escape_kind == "abs_posix":
        bad = "/" + "/".join(segs)
    else:
        bad = "C:/" + "/".join(segs)

    _out, bad_escaped = normalize_repo_rel_path(bad)
    assert bad_escaped is True


_BINDING_SEG_ST = st.one_of(
    _SAFE_SEGMENT_ST,
    st.builds(lambda s: f"[{s}]", _SAFE_SEGMENT_ST),
    st.builds(lambda s: f"[...{s}]", _SAFE_SEGMENT_ST),
)

_VALID_BINDING_FILE_ST = st.builds(
    lambda dirs, stem, ext: "/".join([*dirs, f"{stem}{ext}"]),
    st.lists(_BINDING_SEG_ST, min_size=1, max_size=3),
    _SAFE_SEGMENT_ST,
    st.sampled_from([".py", ".ts", ".test.ts", "_test.go", ".rs"]),
)

_VALID_BINDING_SYM_ST = st.one_of(
    st.lists(_SYM_IDENT_ST, min_size=1, max_size=3).map("::".join),
    st.builds(
        lambda suite, a, b: f"{suite}::handles {a} {b}",
        _SYM_IDENT_ST,
        _SAFE_SEGMENT_ST,
        _SAFE_SEGMENT_ST,
    ),
)


@_PBT_SETTINGS
@given(
    rel_file=_VALID_BINDING_FILE_ST,
    sym=_VALID_BINDING_SYM_ST,
    use_dot_slash=st.booleans(),
    use_backslash=st.booleans(),
    pad=st.sampled_from(["", " ", "\t"]),
)
def test_parse_test_binding_valid_roundtrip_and_normalization(
    rel_file: str,
    sym: str,
    use_dot_slash: bool,
    use_backslash: bool,
    pad: str,
) -> None:
    """Valid ``path::symbol`` bindings roundtrip cleanly across ``./``, ``\\``, and whitespace normalization."""
    raw_file = rel_file.replace("/", "\\") if use_backslash else rel_file
    if use_dot_slash:
        raw_file = f".\\{raw_file}" if use_backslash else f"./{raw_file}"

    parsed = parse_test_binding(f"{pad}{raw_file}::{sym}{pad}")
    assert parsed == (rel_file, sym)

    assert parse_test_binding(f"{parsed[0]}::{parsed[1]}") == parsed

    assert parse_test_binding(raw_file, allow_bare_file=False) is None
    assert parse_test_binding(raw_file, allow_bare_file=True) == (rel_file, "")


@st.composite
def _invalid_test_binding_st(draw: st.DrawFn) -> tuple[str, Any]:
    """Generate traversal, absolute/UNC/drive, NUL, placeholder, and malformed ``::`` test bindings."""
    kind = draw(
        st.sampled_from(
            [
                "dotdot_leading",
                "dotdot_middle",
                "dotdot_trailing",
                "dotdot_windows",
                "abs_posix",
                "unc_slash",
                "unc_backslash",
                "win_drive",
                "nul_in_path",
                "placeholder_all",
                "placeholder_sym",
                "empty_file",
                "dot_file",
                "empty_sym",
                "double_colon_empty_seg",
                "trailing_double_colon",
                "space_sym_leading_colon",
                "non_string",
            ]
        )
    )
    seg = draw(_SAFE_SEGMENT_ST)
    sym = draw(_SYM_IDENT_ST)
    if kind == "dotdot_leading":
        return kind, f"../{seg}/test_a.py::{sym}"
    if kind == "dotdot_middle":
        return kind, f"{seg}/../test_a.py::{sym}"
    if kind == "dotdot_trailing":
        return kind, f"{seg}/..::{sym}"
    if kind == "dotdot_windows":
        return kind, f"{seg}\\..\\test_a.py::{sym}"
    if kind == "abs_posix":
        return kind, f"/{seg}/test_a.py::{sym}"
    if kind == "unc_slash":
        return kind, f"//server/{seg}/test_a.py::{sym}"
    if kind == "unc_backslash":
        return kind, f"\\\\server\\{seg}\\test_a.py::{sym}"
    if kind == "win_drive":
        drive = draw(st.sampled_from(["C:", "D:", "z:"]))
        sep = draw(st.sampled_from(["/", "\\", ""]))
        return kind, f"{drive}{sep}{seg}/test_a.py::{sym}"
    if kind == "nul_in_path":
        return kind, f"{seg}/\x00test_a.py::{sym}"
    if kind == "placeholder_all":
        return kind, draw(st.sampled_from(["N/A", "tbd", "None", "TBD", "  n/a  "]))
    if kind == "placeholder_sym":
        ph = draw(st.sampled_from(["N/A", "TBD", "NONE", "tbd"]))
        return kind, f"tests/{seg}.py::{ph}"
    if kind == "empty_file":
        return kind, f"::{sym}"
    if kind == "dot_file":
        return kind, draw(st.sampled_from([f".::{sym}", f"./::{sym}"]))
    if kind == "empty_sym":
        return kind, draw(st.sampled_from([f"tests/{seg}.py::", f"tests/{seg}.py::   "]))
    if kind == "double_colon_empty_seg":
        return kind, draw(st.sampled_from([f"tests/{seg}.py::::{sym}", f"tests/{seg}.py::Suite::::{sym}"]))
    if kind == "trailing_double_colon":
        return kind, f"tests/{seg}.py::{sym}::"
    if kind == "space_sym_leading_colon":
        return kind, f"tests/{seg}.py:::handles {sym}"
    return kind, draw(st.sampled_from([None, 123, ["tests/a.py::f"], {"file": "a.py"}]))


@_PBT_SETTINGS
@given(case=_invalid_test_binding_st())
def test_parse_test_binding_rejects_traversal_absolute_and_malformed_fail_closed(
    case: tuple[str, Any],
) -> None:
    """``parse_test_binding`` rejects every traversal, absolute/UNC/drive, placeholder, and malformed ``::`` input."""
    kind, bad_binding = case
    assert parse_test_binding(bad_binding, allow_bare_file=False) is None, (kind, bad_binding)
    assert parse_test_binding(bad_binding, allow_bare_file=True) is None, (kind, bad_binding)


@_PBT_SETTINGS
@given(
    rel_file=_VALID_BINDING_FILE_ST,
    sym=_SYM_IDENT_ST,
    variant=st.sampled_from(["triple_colon_empty", "triple_colon_ident", "inner_triple_colon"]),
)
def test_parse_test_binding_rejects_triple_colon_and_colon_only_symbols(
    rel_file: str,
    sym: str,
    variant: str,
) -> None:
    """Triple-colon separators (``file:::``, ``file:::sym``, ``file::A:::B``) should be rejected consistently with space-containing symbols."""
    if variant == "triple_colon_empty":
        bad = f"{rel_file}:::"
    elif variant == "triple_colon_ident":
        bad = f"{rel_file}:::{sym}"
    else:
        bad = f"{rel_file}::Suite:::{sym}"
    assert parse_test_binding(bad) is None, bad
