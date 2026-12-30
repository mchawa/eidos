"""Deterministic Hypothesis property-based tests for Eidos Tier 2 pure core algebras (#5-#8).

Covers:
1. SemVer 2.0.0 & PEP 440 ordering axioms (``eidos.plugin.version``).
2. FTS5 query builder injection immunity, recall monotonicity & identifier splitting
   (``eidos.core.index.graph.fts_query``).
3. Declarative ``expect:`` post-condition evaluator & strict equality algebra
   (``eidos.core.lifecycle.delta_expectations``).
4. Spec frontmatter parser roundtrip, Markdown strippers & YAML inline-comment splitting
   (``eidos.core.spec.parser``).
"""

from __future__ import annotations

import copy
import re
import sqlite3
from collections.abc import Generator
from itertools import permutations
from typing import Any

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from eidos.core.index.graph.fts_query import (
    _ARCHITECTURAL_SYNONYM_MAP,
    build_fts_match_query,
    execute_fts_query,
    split_identifier,
)
from eidos.core.lifecycle.delta_expectations import (
    _PROSE_EXPECT_FIELDS,
    _evaluate_frontmatter_expectations,
    _resolve_frontmatter_path,
    _strip_spec_comments,
    _values_equal,
)
from eidos.core.spec.parser import (
    dump_spec_document,
    extract_frontmatter,
    split_yaml_inline_comment,
    strip_markdown_comments,
    strip_markdown_fenced_blocks,
)
from eidos.plugin.version import (
    _to_comparable_semver,
    compare_semver,
    is_valid_semver,
    normalize_to_semver,
    parse_semver,
)

_PBT_SETTINGS = settings(max_examples=200, deadline=None, derandomize=True)

# =============================================================================
# 1. SemVer 2.0.0 & PEP 440 Ordering Axioms (src/eidos/plugin/version.py)
# =============================================================================

_ASCII_LOWER = "abcdefghijklmnopqrstuvwxyz"
_ASCII_ALNUM = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
_SEMVER_ALPHA_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-"
_SEMVER_IDENT_CHARS = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-"

_SEMVER_NUM_IDENT_ST = st.one_of(
    st.just("0"),
    st.integers(min_value=1, max_value=200).map(str),
)
_SEMVER_ALPHA_IDENT_ST = st.one_of(
    st.sampled_from(["alpha", "beta", "rc", "dev", "01a", "00-x", "a-1", "-"]),
    st.builds(
        lambda prefix_digits, req_alpha, tail: f"{prefix_digits}{req_alpha}{tail}",
        st.text(alphabet="0123456789", max_size=2),
        st.sampled_from(_SEMVER_ALPHA_CHARS),
        st.text(alphabet=_SEMVER_IDENT_CHARS, max_size=5),
    ),
)
_SEMVER_PRE_IDENT_ST = st.one_of(_SEMVER_NUM_IDENT_ST, _SEMVER_ALPHA_IDENT_ST)
_SEMVER_PRERELEASE_ST = st.lists(_SEMVER_PRE_IDENT_ST, min_size=1, max_size=4).map(".".join)
_SEMVER_BUILD_IDENT_ST = st.text(alphabet=_SEMVER_IDENT_CHARS, min_size=1, max_size=8)
_SEMVER_BUILD_ST = st.lists(_SEMVER_BUILD_IDENT_ST, min_size=1, max_size=3).map(".".join)
_PEP440_LOCAL_ST = st.builds(
    lambda head, tail: f"{head}{tail}",
    st.sampled_from(_ASCII_ALNUM),
    st.text(alphabet=f"{_SEMVER_IDENT_CHARS}._", max_size=10),
)


def _format_semver(parts: tuple[int, int, int, str | None, str | None]) -> str:
    """Format a parsed SemVer 2.0.0 tuple back into canonical string form."""
    maj, minor, pat, pre, build = parts
    out = f"{maj}.{minor}.{pat}"
    if pre is not None:
        out = f"{out}-{pre}"
    if build is not None:
        out = f"{out}+{build}"
    return out


@st.composite
def _semver_components_st(
    draw: st.DrawFn,
    *,
    small_core: bool = False,
    require_prerelease: bool = False,
    require_build: bool = False,
    allow_build: bool = True,
) -> tuple[int, int, int, str | None, str | None]:
    """Generate valid SemVer 2.0.0 component tuples ``(major, minor, patch, prerelease, build)``."""
    core_st = (
        st.integers(min_value=0, max_value=2)
        if small_core
        else st.one_of(st.integers(min_value=0, max_value=5), st.integers(min_value=0, max_value=100_000))
    )
    maj = draw(core_st)
    minor = draw(core_st)
    pat = draw(core_st)
    if require_prerelease:
        pre: str | None = draw(_SEMVER_PRERELEASE_ST)
    elif small_core:
        # Bias toward prereleases when testing ordering on small cores so prerelease branches are heavily covered.
        pre = draw(st.one_of(st.none(), _SEMVER_PRERELEASE_ST, _SEMVER_PRERELEASE_ST))
    else:
        pre = draw(st.one_of(st.none(), _SEMVER_PRERELEASE_ST))
    if not allow_build:
        build: str | None = None
    elif require_build:
        build = draw(_SEMVER_BUILD_ST)
    else:
        build = draw(st.one_of(st.none(), _SEMVER_BUILD_ST))
    return (maj, minor, pat, pre, build)


@st.composite
def _semver_str_st(
    draw: st.DrawFn,
    *,
    small_core: bool = False,
    require_prerelease: bool = False,
    require_build: bool = False,
    allow_build: bool = True,
) -> str:
    """Generate valid SemVer 2.0.0 strings."""
    return _format_semver(
        draw(
            _semver_components_st(
                small_core=small_core,
                require_prerelease=require_prerelease,
                require_build=require_build,
                allow_build=allow_build,
            )
        )
    )


@st.composite
def _same_core_semver_triple_st(draw: st.DrawFn) -> tuple[str, str, str]:
    """Generate three SemVer 2.0.0 strings sharing ``(major, minor, patch)`` to stress prerelease ordering."""
    maj = draw(st.integers(min_value=0, max_value=20))
    minor = draw(st.integers(min_value=0, max_value=20))
    pat = draw(st.integers(min_value=0, max_value=20))
    # Shared identifier pool increases collisions and exercises multi-part prefix & type comparisons.
    ident_pool = st.one_of(
        st.sampled_from(["0", "1", "2", "10", "alpha", "beta", "rc", "01a"]),
        _SEMVER_PRE_IDENT_ST,
    )
    pre_st = st.one_of(st.none(), st.lists(ident_pool, min_size=1, max_size=4).map(".".join))
    build_st = st.one_of(st.none(), _SEMVER_BUILD_ST)
    versions = tuple(_format_semver((maj, minor, pat, draw(pre_st), draw(build_st))) for _ in range(3))
    return versions[0], versions[1], versions[2]


@st.composite
def _pep440_stage_chain_st(draw: st.DrawFn) -> tuple[tuple[int, int, int], list[str]]:
    """Generate a strictly ordered PEP 440 stage chain: ``dev < a < b < rc < final < post < next_patch.dev``."""
    maj = draw(st.integers(min_value=0, max_value=500))
    minor = draw(st.integers(min_value=0, max_value=500))
    pat = draw(st.integers(min_value=0, max_value=500))
    base = f"{maj}.{minor}.{pat}"
    next_base = f"{maj}.{minor}.{pat + 1}"

    dev_n = draw(st.integers(min_value=0, max_value=200))
    a_n = draw(st.integers(min_value=0, max_value=200))
    b_n = draw(st.integers(min_value=0, max_value=200))
    rc_n = draw(st.integers(min_value=0, max_value=200))
    post_n = draw(st.integers(min_value=0, max_value=200))
    next_dev_n = draw(st.integers(min_value=0, max_value=200))

    a_alias = draw(st.sampled_from(["a", "alpha"]))
    b_alias = draw(st.sampled_from(["b", "beta"]))
    rc_alias = draw(st.sampled_from(["c", "rc", "pre", "preview"]))
    post_alias = draw(st.sampled_from(["post", "rev", "r"]))
    sep = draw(st.sampled_from(["", ".", "_", "-"]))
    v_prefix = draw(st.sampled_from(["", "v", "V"]))
    local_meta = draw(st.one_of(st.just(""), _PEP440_LOCAL_ST.map(lambda m: f"+{m}")))

    chain = [
        f"{v_prefix}{base}.dev{dev_n}{local_meta}",
        f"{v_prefix}{base}{sep}{a_alias}{a_n}{local_meta}",
        f"{v_prefix}{base}{sep}{b_alias}{b_n}{local_meta}",
        f"{v_prefix}{base}{sep}{rc_alias}{rc_n}{local_meta}",
        f"{v_prefix}{base}{local_meta}",
        f"{v_prefix}{base}.{post_alias}{post_n}{local_meta}",
        f"{v_prefix}{next_base}.dev{next_dev_n}{local_meta}",
    ]
    return (maj, minor, pat), chain


@st.composite
def _pep440_version_str_st(draw: st.DrawFn) -> str:
    """Generate valid PEP 440 version strings accepted by ``normalize_to_semver``."""
    _core, chain = draw(_pep440_stage_chain_st())
    chosen = draw(st.sampled_from(chain))
    pad_left = draw(st.sampled_from(["", " ", "\t"]))
    pad_right = draw(st.sampled_from(["", " ", "\t"]))
    return f"{pad_left}{chosen}{pad_right}"


@_PBT_SETTINGS
@given(parts=_semver_components_st())
@example((0, 0, 0, None, None))
@example((1, 2, 3, "0.alpha-1.01a", "001.sha-deadbeef"))
def test_semver_parse_format_roundtrip(parts: tuple[int, int, int, str | None, str | None]) -> None:
    """``parse_semver`` and canonical formatting form an exact bijection on SemVer 2.0.0 tuples."""
    rendered = _format_semver(parts)
    assert is_valid_semver(rendered)
    parsed = parse_semver(rendered)
    assert parsed == parts
    assert _format_semver(parsed) == rendered
    # Surrounding whitespace is trimmed by both is_valid_semver and parse_semver.
    assert is_valid_semver(f"  {rendered}\t")
    assert parse_semver(f"  {rendered}\t") == parts


@_PBT_SETTINGS
@given(
    a=_semver_str_st(small_core=True),
    b=_semver_str_st(small_core=True),
    c=_semver_str_st(small_core=True),
)
@example("1.0.0-2", "1.0.0-10", "1.0.0-alpha")
@example("1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-alpha.beta")
@example("1.0.0-rc.1+build.1", "1.0.0-rc.1+build.2", "1.0.0")
def test_semver_compare_total_preorder_axioms(a: str, b: str, c: str) -> None:
    """``compare_semver`` satisfies reflexivity, antisymmetry, and transitivity across all triples."""
    for v in (a, b, c):
        assert compare_semver(v, v) == 0

    for x, y in ((a, b), (b, c), (a, c)):
        cxy = compare_semver(x, y)
        cyx = compare_semver(y, x)
        assert cxy in (-1, 0, 1)
        assert cxy == -cyx

    for x, y, z in permutations((a, b, c)):
        cxy = compare_semver(x, y)
        cyz = compare_semver(y, z)
        cxz = compare_semver(x, z)
        if cxy <= 0 and cyz <= 0:
            assert cxz <= 0
            if cxy < 0 or cyz < 0:
                assert cxz < 0


@_PBT_SETTINGS
@given(triple=_same_core_semver_triple_st())
def test_semver_same_core_prerelease_total_preorder(triple: tuple[str, str, str]) -> None:
    """Same-core triples strictly exercise prerelease ordering (numeric, lexical, length, release) axioms."""
    a, b, c = triple
    for v in (a, b, c):
        assert compare_semver(v, v) == 0
    for x, y, z in permutations((a, b, c)):
        cxy = compare_semver(x, y)
        cyz = compare_semver(y, z)
        cxz = compare_semver(x, z)
        assert cxy == -compare_semver(y, x)
        if cxy <= 0 and cyz <= 0:
            assert cxz <= 0
            if cxy < 0 or cyz < 0:
                assert cxz < 0


@_PBT_SETTINGS
@given(
    maj=st.integers(min_value=0, max_value=50),
    minor=st.integers(min_value=0, max_value=50),
    pat=st.integers(min_value=0, max_value=50),
    n1=st.integers(min_value=0, max_value=500),
    n2=st.integers(min_value=0, max_value=500),
    alpha_id=_SEMVER_ALPHA_IDENT_ST,
    extra_id=_SEMVER_PRE_IDENT_ST,
)
def test_semver_prerelease_spec_precedence_rules(
    maj: int,
    minor: int,
    pat: int,
    n1: int,
    n2: int,
    alpha_id: str,
    extra_id: str,
) -> None:
    """SemVer 2.0.0 §11.4: numeric < alphanumeric, numeric compares numerically, longer prefix wins."""
    core = f"{maj}.{minor}.{pat}"
    # Numeric identifiers always have lower precedence than non-numeric identifiers.
    assert compare_semver(f"{core}-{n1}", f"{core}-{alpha_id}") == -1
    assert compare_semver(f"{core}-{alpha_id}", f"{core}-{n1}") == 1
    # Numeric identifiers compare as integers (e.g. 2 < 10, not "10" < "2").
    expected_num_cmp = (n1 > n2) - (n1 < n2)
    assert compare_semver(f"{core}-{n1}", f"{core}-{n2}") == expected_num_cmp
    # Larger set of prerelease fields has higher precedence when all preceding identifiers match.
    assert compare_semver(f"{core}-{alpha_id}", f"{core}-{alpha_id}.{extra_id}") == -1
    assert compare_semver(f"{core}-{alpha_id}.{extra_id}", f"{core}-{alpha_id}") == 1


@_PBT_SETTINGS
@given(
    base=_semver_str_st(allow_build=False),
    build1=_SEMVER_BUILD_ST,
    build2=_SEMVER_BUILD_ST,
)
def test_semver_build_metadata_invariance(base: str, build1: str, build2: str) -> None:
    """SemVer 2.0.0 §10: build metadata never affects version precedence."""
    v1 = f"{base}+{build1}"
    v2 = f"{base}+{build2}"
    assert compare_semver(v1, v2) == 0
    assert compare_semver(base, v1) == 0
    assert compare_semver(v2, base) == 0


@_PBT_SETTINGS
@given(
    parts=_semver_components_st(require_prerelease=True, allow_build=False),
    pre_build=st.one_of(st.none(), _SEMVER_BUILD_ST),
    rel_build=st.one_of(st.none(), _SEMVER_BUILD_ST),
)
def test_semver_prerelease_strictly_precedes_release(
    parts: tuple[int, int, int, str | None, str | None],
    pre_build: str | None,
    rel_build: str | None,
) -> None:
    """SemVer 2.0.0 §11.3: any prerelease version strictly precedes its corresponding release."""
    maj, minor, pat, pre, _ = parts
    assert pre is not None
    pre_ver = _format_semver((maj, minor, pat, pre, pre_build))
    rel_ver = _format_semver((maj, minor, pat, None, rel_build))
    assert compare_semver(pre_ver, rel_ver) == -1
    assert compare_semver(rel_ver, pre_ver) == 1


@_PBT_SETTINGS
@given(
    raw=st.one_of(
        _semver_str_st(),
        _semver_str_st().map(lambda v: f"v{v}"),
        _semver_str_st().map(lambda v: f"V{v}"),
        _semver_str_st().map(lambda v: f"  {v}  "),
        _pep440_version_str_st(),
    )
)
def test_normalize_to_semver_idempotence_and_validity(raw: str) -> None:
    """``normalize_to_semver`` maps SemVer/PEP 440 inputs to valid canonical SemVer and is idempotent."""
    normalized = normalize_to_semver(raw)
    assert normalized is not None
    assert normalized == normalized.strip()
    assert is_valid_semver(normalized)
    assert normalize_to_semver(normalized) == normalized


@_PBT_SETTINGS
@given(stage_data=_pep440_stage_chain_st())
def test_pep440_stage_monotonicity(stage_data: tuple[tuple[int, int, int], list[str]]) -> None:
    """PEP 440 ordering ``dev < a < b < rc < final < post < next_patch.dev`` is strictly preserved."""
    (maj, minor, pat), chain = stage_data
    expected_base = f"{maj}.{minor}.{pat}"

    comparable_chain: list[str] = []
    for idx, ver in enumerate(chain):
        norm = normalize_to_semver(ver)
        assert norm is not None and is_valid_semver(norm)
        assert normalize_to_semver(norm) == norm
        if idx < 6:
            # dev, a, b, rc, final, post all belong to (maj, minor, pat) base core.
            parsed_norm = parse_semver(norm)
            assert parsed_norm is not None
            assert f"{parsed_norm[0]}.{parsed_norm[1]}.{parsed_norm[2]}" == expected_base
        comp = _to_comparable_semver(ver)
        assert comp is not None and is_valid_semver(comp)
        comparable_chain.append(comp)

    for i in range(len(comparable_chain)):
        for j in range(i + 1, len(comparable_chain)):
            assert compare_semver(comparable_chain[i], comparable_chain[j]) == -1, (
                f"Expected {chain[i]!r} ({comparable_chain[i]!r}) < {chain[j]!r} ({comparable_chain[j]!r})"
            )


@_PBT_SETTINGS
@given(
    maj=st.integers(min_value=0, max_value=100),
    minor=st.integers(min_value=0, max_value=100),
    pat=st.integers(min_value=0, max_value=100),
    n=st.integers(min_value=0, max_value=50),
    dev_n=st.integers(min_value=0, max_value=50),
)
def test_pep440_substage_monotonicity_and_alias_equivalence(
    maj: int,
    minor: int,
    pat: int,
    n: int,
    dev_n: int,
) -> None:
    """Fine-grained PEP 440 pre/post/dev combinations and aliases preserve exact PEP 440 precedence."""
    base = f"{maj}.{minor}.{pat}"
    next_base = f"{maj}.{minor}.{pat + 1}"
    ordered = [
        f"{base}.dev{dev_n}",
        f"{base}a0.dev{dev_n}",
        f"{base}a0",
        f"{base}a0.post0.dev{dev_n}",
        f"{base}a0.post0",
        f"{base}a1.dev{dev_n}",
        f"{base}a1",
        f"{base}b0.dev{dev_n}",
        f"{base}b0",
        f"{base}rc0.dev{dev_n}",
        f"{base}rc0",
        f"{base}",
        f"{base}.post0.dev{dev_n}",
        f"{base}.post0",
        f"{base}.post1.dev{dev_n}",
        f"{base}.post1",
        f"{next_base}.dev0",
    ]
    comps = [_to_comparable_semver(v) for v in ordered]
    assert all(c is not None and is_valid_semver(c) for c in comps)
    for i in range(len(comps) - 1):
        c_left, c_right = comps[i], comps[i + 1]
        assert c_left is not None and c_right is not None
        assert compare_semver(c_left, c_right) == -1

    # PEP 440 stage aliases compare equal under _to_comparable_semver.
    alias_groups = [
        (f"{base}a{n}", f"{base}alpha{n}", f"{base}.alpha.{n}"),
        (f"{base}b{n}", f"{base}beta{n}", f"{base}_beta_{n}"),
        (f"{base}c{n}", f"{base}rc{n}", f"{base}pre{n}", f"{base}preview{n}"),
        (f"{base}.post{n}", f"{base}.rev{n}", f"{base}.r{n}"),
    ]
    for group in alias_groups:
        ref = _to_comparable_semver(group[0])
        assert ref is not None
        for alias in group[1:]:
            cur = _to_comparable_semver(alias)
            assert cur is not None
            assert compare_semver(ref, cur) == 0


_WHITESPACE_PREFIX_ST = st.text(alphabet=" \t\n", max_size=3)
_NON_ASCII_DIGIT_ST = st.sampled_from(["\u0660", "\u0661", "\u06f2", "\u0966", "\u0967", "\uff10", "\uff19"])


@_PBT_SETTINGS
@given(
    raw=st.one_of(
        st.builds(
            lambda lead, prefix, gap, core, trail: f"{lead}{prefix}{gap}{core}{trail}",
            _WHITESPACE_PREFIX_ST,
            st.sampled_from(["", "v", "V"]),
            _WHITESPACE_PREFIX_ST,
            st.one_of(
                _semver_components_st().map(_format_semver),
                _pep440_stage_chain_st().flatmap(lambda pair: st.sampled_from(pair[1])),
            ),
            _WHITESPACE_PREFIX_ST,
        ),
        st.text(max_size=40),
    )
)
@example("v 0.0.0")
def test_normalize_to_semver_arbitrary_text_idempotence_bug(raw: str) -> None:
    """Any input (including prefixed/whitespace-padded SemVer/PEP440 or noise) that normalizes must be trimmed and idempotent."""
    norm = normalize_to_semver(raw)
    if norm is not None:
        assert norm == norm.strip()
        assert normalize_to_semver(norm) == norm


@_PBT_SETTINGS
@given(
    major=st.integers(min_value=0, max_value=20),
    minor=st.integers(min_value=0, max_value=20),
    patch=st.integers(min_value=0, max_value=20),
    ascii_digit=st.sampled_from(list("123456789")),
    non_ascii_digit=_NON_ASCII_DIGIT_ST,
    slot=st.sampled_from(["major", "minor", "patch", "prerelease"]),
)
@example(major=1, minor=0, patch=0, ascii_digit="1", non_ascii_digit="\u0660", slot="prerelease")
def test_semver_non_ascii_digit_antisymmetry_bug(
    major: int,
    minor: int,
    patch: int,
    ascii_digit: str,
    non_ascii_digit: str,
    slot: str,
) -> None:
    """Non-ASCII Unicode decimal digits must be rejected by ``is_valid_semver`` across all SemVer segments."""
    if slot == "major":
        candidate = f"{non_ascii_digit}.{minor}.{patch}"
    elif slot == "minor":
        candidate = f"{major}.{non_ascii_digit}.{patch}"
    elif slot == "patch":
        candidate = f"{major}.{minor}.{non_ascii_digit}"
    else:
        candidate = f"{major}.{minor}.{patch}-{ascii_digit}{non_ascii_digit}"
    assert not is_valid_semver(candidate)
    assert parse_semver(candidate) is None
    assert normalize_to_semver(candidate) is None


# =============================================================================
# 2. FTS5 Query Builder Injection Immunity & Recall Monotonicity
#    (src/eidos/core/index/graph/fts_query.py)
# =============================================================================

_SEEDED_FTS_DOCS: tuple[tuple[str, str, str, str, str, str, str, str], ...] = (
    # (id, type, title, domain, jtbd_or_rule, body_text, keywords, symbols)
    (
        "CMP-AUTH-CACHE",
        "tech/component",
        "Auth Token Cache",
        "DOM-SECURITY",
        "Cache validated OAuth tokens in memory with TTL eviction",
        "Manages bearer token rotation, auth token cache expiry, and session refresh.",
        "CMP-AUTH-CACHE auth token cache ttl refresh",
        "authTokenCache refresh_bearer_token AuthTokenCache",
    ),
    (
        "CMP-CONTEXT-SLICER",
        "tech/component",
        "Context Slicer",
        "DOM-INDEX",
        "Assemble tiered context budget guardrails with deterministic trim and evict rules",
        "Builds anchor guardrails and deep slices via get_tiered_context_slice.",
        "CMP-CONTEXT-SLICER budget token guardrails trim evict slice",
        "get_tiered_context_slice ContextSlicer",
    ),
    (
        "CMP-GRAPH-INDEX",
        "tech/component",
        "Architectural Index Engine",
        "DOM-INDEX",
        "Maintain SQLite FTS5 graph index with mtime sha256 dirty cache sync",
        "Detects outdated dirty specs via mtime sha256 hashing and syncs entities.",
        "CMP-GRAPH-INDEX outdated dirty mtime sha256 sync cache sqlite",
        "ArchitecturalIndex sync_index",
    ),
    (
        "CMP-DELTA-ENGINE",
        "tech/component",
        "SpecDelta Lifecycle Engine",
        "DOM-LIFECYCLE",
        "Verify mutations, unmapped untracked deletion, and drift checks",
        "Tracks unmapped untracked files, drift reports, deletion audit, and broken reference checks.",
        "CMP-DELTA-ENGINE unmapped untracked drift deletion broken reference",
        "SpecDelta verify_delta DriftDetector",
    ),
    (
        "POL-002",
        "product/policy",
        "Zero Standalone Architecture Decision Records",
        "DOM-GOVERNANCE",
        "Record every decision inside owning spec decisions block under POL-002",
        "Forbids separate decision documents; keep decisions co-located in living specs.",
        "POL-002 decision decisions pol 002 governance",
        "DecisionRecord",
    ),
    (
        "POL-004",
        "product/policy",
        "Local Zero AI Dependency Execution",
        "DOM-GOVERNANCE",
        "CLI commands operate local offline with zero ai call dependency under POL-004",
        "Guaranteed local deterministic execution with zero network or external call dependency.",
        "POL-004 local zero ai call dependency pol 004 offline",
        "LocalExecutionPolicy",
    ),
    (
        "CMP-SEMANTIC-SEARCH",
        "tech/component",
        "Semantic Embedding Search",
        "DOM-INDEX",
        "Optional ONNX Harrier semantic embedding cosine similarity ranking",
        "Computes semantic embedding scores with onnx harrier and cosine hybrid fusion.",
        "CMP-SEMANTIC-SEARCH semantic embedding onnx harrier cosine",
        "query_semantic_embeddings fuse_hybrid_rrf",
    ),
    (
        "CMP-DAG-VALIDATOR",
        "tech/component",
        "Dependency Graph Acyclic Validator",
        "DOM-VALIDATION",
        "Enforce acyclic DAG ordering and detect circular cycle edges",
        "Validates that container dependencies form a strict acyclic dag without circular cycle paths.",
        "CMP-DAG-VALIDATOR circular cycle dag acyclic dependency",
        "validate_dependency_dag",
    ),
    (
        "CTR-API-COMPAT",
        "tech/contract",
        "Contract Interface Compatibility",
        "DOM-CONTRACTS",
        "Enforce contract compatibility and version interface stability",
        "Tracks contract compatibility, public interface signatures, and version upgrades.",
        "CTR-API-COMPAT contract compatibility version interface",
        "HTTPServer validate_schema",
    ),
    (
        "CMP-STOPWORD-SAMPLE",
        "tech/component",
        "Alpha Beta Sample",
        "DOM-SAMPLE",
        "Verify that path is on and in order for alpha beta gamma fixtures",
        "Document containing is on the path and alpha beta gamma in order.",
        "CMP-STOPWORD-SAMPLE alpha beta gamma order path",
        "alphaBetaGamma",
    ),
)

_SEEDED_GUARANTEED_HIT_TERMS: tuple[str, ...] = (
    "auth",
    "token",
    "cache",
    "guardrails",
    "sqlite",
    "drift",
    "decision",
    "semantic",
    "cosine",
    "acyclic",
    "contract",
    "compatibility",
    "authTokenCache",
    "get_tiered_context_slice",
    "ArchitecturalIndex",
    "HTTPServer",
    "auth-token-cache",
)

# Synonym keys whose literal/stemmed text does NOT appear in _SEEDED_FTS_DOCS, while their mapped
# synonyms DO appear — guaranteeing strict recall gain when expand_synonyms=True.
_PURE_SYNONYM_GAIN_KEYS: tuple[str, ...] = (
    "adr",
    "airgapped",
    "llm",
    "neural",
    "vector",
    "cyclic",
    "orphan",
    "orphaned",
    "dangling",
    "tombstone",
    "stale",
    "invalidation",
    "truncation",
    "breaking",
    "semver",
)

_ALL_SYNONYM_KEYS: tuple[str, ...] = tuple(sorted(_ARCHITECTURAL_SYNONYM_MAP.keys()))

_FTS_ADVERSARIAL_FRAGMENTS: tuple[str, ...] = (
    "AND",
    "OR",
    "NOT",
    "NEAR",
    "NEAR/3",
    '"',
    '""',
    '"""',
    "*",
    "***",
    "^",
    ":",
    "-",
    "+",
    "(",
    ")",
    "(((",
    ")))",
    "\x00",
    "\n",
    "\t",
    "title:auth",
    "entity_id:CMP-1",
    'NOT "auth"*',
    "NEAR(auth cache, 2)",
    "foo - bar",
    "^title:token*",
    "{title keywords} : cache",
    "___",
    "' OR 1=1 --",
    "auth; DROP TABLE specs_fts;",
)


@pytest.fixture(scope="module")
def seeded_fts_conn() -> Generator[sqlite3.Connection, None, None]:
    """Build a module-scoped in-memory SQLite FTS5 database matching Eidos's real ``specs_fts`` schema."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE entities (
            id TEXT PRIMARY KEY,
            type TEXT NOT NULL,
            title TEXT NOT NULL,
            status TEXT,
            domain TEXT,
            file_path TEXT NOT NULL,
            data_json TEXT NOT NULL,
            embed_sha256 TEXT NOT NULL DEFAULT ''
        );
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE specs_fts USING fts5(
            entity_id UNINDEXED,
            title,
            jtbd_or_rule,
            body_text,
            keywords,
            symbols,
            tokenize='porter unicode61'
        );
        """
    )
    for eid, etype, title, domain, jtbd, body, keywords, symbols in _SEEDED_FTS_DOCS:
        conn.execute(
            """
            INSERT INTO entities (id, type, title, status, domain, file_path, data_json)
            VALUES (?, ?, ?, 'active', ?, ?, '{}');
            """,
            (eid, etype, title, domain, f"eidos/{eid.lower()}.md"),
        )
        conn.execute(
            """
            INSERT INTO specs_fts (entity_id, title, jtbd_or_rule, body_text, keywords, symbols)
            VALUES (?, ?, ?, ?, ?, ?);
            """,
            (eid, title, jtbd, body, keywords, symbols),
        )
    conn.commit()
    try:
        yield conn
    finally:
        conn.close()


def _fts_hit_ids(conn: sqlite3.Connection, match_expr: str) -> set[str]:
    """Execute an FTS5 MATCH query directly without LIMIT or OperationalError suppression."""
    if not match_expr:
        return set()
    rows = conn.execute("SELECT entity_id FROM specs_fts WHERE specs_fts MATCH ?;", (match_expr,)).fetchall()
    return {str(row["entity_id"]) for row in rows}


@st.composite
def _adversarial_fts_input_st(draw: st.DrawFn) -> str:
    """Compose adversarial FTS5 operator, punctuation, null-byte, and arbitrary UTF-8 strings."""
    parts = draw(
        st.lists(
            st.one_of(
                st.sampled_from(_FTS_ADVERSARIAL_FRAGMENTS),
                st.sampled_from(_SEEDED_GUARANTEED_HIT_TERMS),
                st.text(alphabet=st.characters(exclude_categories=("Cs",)), max_size=20),
            ),
            min_size=1,
            max_size=8,
        )
    )
    sep = draw(st.sampled_from(["", " ", "\t", "\n", ":", "-", '"', "*"]))
    return sep.join(parts)


@st.composite
def _non_vacuous_corpus_query_st(draw: st.DrawFn) -> str:
    """Generate multi-term queries guaranteed to hit at least one seeded FTS5 document in OR mode."""
    anchor = draw(st.sampled_from(_SEEDED_GUARANTEED_HIT_TERMS))
    extras = draw(
        st.lists(
            st.one_of(
                st.sampled_from(_SEEDED_GUARANTEED_HIT_TERMS),
                st.sampled_from(["nonexistentxyz", "unmatchedterm", "guardrails", "sqlite", "token", "cycle"]),
            ),
            min_size=0,
            max_size=3,
        )
    )
    tokens = [anchor, *extras]
    sep = draw(st.sampled_from([" ", "  ", "-", "/"]))
    return sep.join(tokens)


@st.composite
def _synonym_query_st(draw: st.DrawFn) -> str:
    """Generate queries containing at least one architectural synonym key (optionally mixed with other terms)."""
    primary = draw(st.sampled_from(_ALL_SYNONYM_KEYS))
    # Exercise case and compound-identifier variations around synonym keys.
    style = draw(st.sampled_from(["plain", "upper", "snake", "camel"]))
    if style == "upper":
        rendered = primary.upper()
    elif style == "snake":
        rendered = f"check_{primary}_policy"
    elif style == "camel":
        rendered = f"check{primary.capitalize()}Policy"
    else:
        rendered = primary
    extra = draw(
        st.one_of(
            st.just(""),
            st.sampled_from(_SEEDED_GUARANTEED_HIT_TERMS).map(lambda t: f" {t}"),
            st.just(" nonexistentxyz"),
        )
    )
    return rendered + extra


@st.composite
def _identifier_words_st(draw: st.DrawFn) -> list[str]:
    """Generate 1-5 lowercase alphabetic identifier words (len >= 2) with unambiguous case boundaries."""
    return draw(
        st.lists(
            st.text(alphabet=_ASCII_LOWER, min_size=2, max_size=8),
            min_size=1,
            max_size=5,
        )
    )


_FTS_CLAUSE_RE = re.compile(r'^"[^"]+"\*$')


@_PBT_SETTINGS
@given(
    raw=st.text(alphabet=st.characters(exclude_categories=("Cs",)), max_size=120),
    operator=st.sampled_from(["OR", "AND", "or", "and", "NOT", "NEAR", ""]),
    expand_synonyms=st.booleans(),
)
@example("", "OR", False)
@example("\x00\x01\x02", "AND", True)
@example('title:"auth"* AND NOT NEAR(a b)', "OR", True)
def test_fts_build_query_arbitrary_text_injection_immunity(
    seeded_fts_conn: sqlite3.Connection,
    raw: str,
    operator: str,
    expand_synonyms: bool,
) -> None:
    """``build_fts_match_query`` never produces an FTS5 query that raises ``sqlite3.OperationalError``."""
    match_expr = build_fts_match_query(raw, operator=operator, expand_synonyms=expand_synonyms)
    expected_op = operator.strip().upper()
    if expected_op not in ("OR", "AND"):
        expected_op = "OR"

    if match_expr:
        clauses = match_expr.split(f" {expected_op} ")
        assert all(_FTS_CLAUSE_RE.match(clause) for clause in clauses), f"Unsafe FTS5 clause in {match_expr!r}"
        # Execute directly against real in-memory SQLite FTS5 without catching OperationalError.
        hits = _fts_hit_ids(seeded_fts_conn, match_expr)
        assert isinstance(hits, set)


@_PBT_SETTINGS
@given(raw=_adversarial_fts_input_st())
@example("AND")
@example("OR")
@example("NOT")
@example("NEAR")
@example('" * ^ : - ( ) \x00')
@example('NOT * OR title:"auth" NEAR/2 (cache - token)')
def test_fts_adversarial_operators_injection_immunity(
    seeded_fts_conn: sqlite3.Connection,
    raw: str,
) -> None:
    """Adversarial FTS5 operators and delimiters never break SQLite FTS5 execution or ``execute_fts_query``."""
    for op, syn in (("OR", False), ("AND", False), ("OR", True)):
        match_expr = build_fts_match_query(raw, operator=op, expand_synonyms=syn)
        if match_expr:
            _fts_hit_ids(seeded_fts_conn, match_expr)

    rows = execute_fts_query(seeded_fts_conn, raw, limit=10, use_semantic=False)
    assert isinstance(rows, list)
    assert len(rows) <= 10
    assert all(isinstance(row["id"], str) and row["provenance"] == "fts_bm25" for row in rows)


@_PBT_SETTINGS
@given(query=_non_vacuous_corpus_query_st())
@example("auth token")
@example("auth nonexistentxyz")
@example("authTokenCache guardrails")
def test_fts_recall_monotonicity_or_superset_of_and(
    seeded_fts_conn: sqlite3.Connection,
    query: str,
) -> None:
    """On a seeded FTS5 corpus, OR-mode recall is always a non-vacuous superset of AND-mode recall."""
    q_and = build_fts_match_query(query, operator="AND", expand_synonyms=False)
    q_or = build_fts_match_query(query, operator="OR", expand_synonyms=False)
    assert q_and and q_or
    and_hits = _fts_hit_ids(seeded_fts_conn, q_and)
    or_hits = _fts_hit_ids(seeded_fts_conn, q_or)
    # Non-vacuity: every generated query matches at least one real document in OR mode.
    assert len(or_hits) > 0
    assert or_hits >= and_hits


@_PBT_SETTINGS
@given(
    shared_pair=st.sampled_from(
        [
            ("auth", "cache"),
            ("budget", "guardrails"),
            ("mtime", "sha256"),
            ("semantic", "cosine"),
            ("circular", "acyclic"),
            ("contract", "compatibility"),
        ]
    ),
    disjoint_term=st.sampled_from(["nonexistentxyz", "harrier", "drift"]),
)
def test_fts_and_hits_non_empty_and_or_strictly_expands_on_disjoint_terms(
    seeded_fts_conn: sqlite3.Connection,
    shared_pair: tuple[str, str],
    disjoint_term: str,
) -> None:
    """Verify empirically that AND queries achieve non-empty hits and OR strictly expands recall on disjoint terms."""
    t1, t2 = shared_pair
    and_shared = _fts_hit_ids(seeded_fts_conn, build_fts_match_query(f"{t1} {t2}", operator="AND"))
    or_shared = _fts_hit_ids(seeded_fts_conn, build_fts_match_query(f"{t1} {t2}", operator="OR"))
    assert len(and_shared) > 0
    assert or_shared >= and_shared

    if disjoint_term == "nonexistentxyz":
        and_disjoint = _fts_hit_ids(seeded_fts_conn, build_fts_match_query(f"{t1} {disjoint_term}", operator="AND"))
        or_disjoint = _fts_hit_ids(seeded_fts_conn, build_fts_match_query(f"{t1} {disjoint_term}", operator="OR"))
        assert and_disjoint == set()
        assert len(or_disjoint) > 0
        assert or_disjoint > and_disjoint


@_PBT_SETTINGS
@given(query=_synonym_query_st())
@example("airgapped")
@example("neural")
@example("cyclic")
def test_fts_recall_monotonicity_synonym_expansion(
    seeded_fts_conn: sqlite3.Connection,
    query: str,
) -> None:
    """``expand_synonyms=True`` hits are always a non-vacuous superset of ``expand_synonyms=False`` hits."""
    q_base = build_fts_match_query(query, operator="OR", expand_synonyms=False)
    q_syn = build_fts_match_query(query, operator="OR", expand_synonyms=True)
    assert q_base and q_syn
    base_hits = _fts_hit_ids(seeded_fts_conn, q_base)
    syn_hits = _fts_hit_ids(seeded_fts_conn, q_syn)
    # Non-vacuity: every synonym-expanded query hits at least one seeded document.
    assert len(syn_hits) > 0
    assert syn_hits >= base_hits


@_PBT_SETTINGS
@given(syn_key=st.sampled_from(_PURE_SYNONYM_GAIN_KEYS))
def test_fts_synonym_expansion_strictly_improves_zero_overlap_recall(
    seeded_fts_conn: sqlite3.Connection,
    syn_key: str,
) -> None:
    """Zero-keyword-overlap conceptual terms produce strictly more hits with ``expand_synonyms=True``."""
    base_hits = _fts_hit_ids(seeded_fts_conn, build_fts_match_query(syn_key, operator="OR", expand_synonyms=False))
    syn_hits = _fts_hit_ids(seeded_fts_conn, build_fts_match_query(syn_key, operator="OR", expand_synonyms=True))
    assert base_hits == set()
    assert len(syn_hits) > 0
    assert syn_hits > base_hits


@_PBT_SETTINGS
@given(token=st.text(alphabet=st.characters(exclude_categories=("Cs",)), max_size=80))
@example("")
@example("___")
@example("HTTPServer")
@example("get_tiered_context_slice")
@example("XML2JSONParser_v2")
def test_split_identifier_part_idempotence(token: str) -> None:
    """Splitting each output part of ``split_identifier`` again always returns ``[part]``."""
    parts = split_identifier(token)
    for part in parts:
        assert part != ""
        assert "_" not in part
        assert part == part.lower()
        assert split_identifier(part) == [part]


@_PBT_SETTINGS
@given(words=_identifier_words_st())
@example(["auth", "token", "cache"])
@example(["get", "tiered", "context", "slice"])
@example(["http", "server"])
def test_split_identifier_and_fts_case_separator_invariance(words: list[str]) -> None:
    """CamelCase, PascalCase, snake_case, SCREAMING_SNAKE_CASE, and kebab-case normalize identically."""
    camel = words[0] + "".join(w.capitalize() for w in words[1:])
    pascal = "".join(w.capitalize() for w in words)
    snake = "_".join(words)
    screaming = "_".join(w.upper() for w in words)
    kebab = "-".join(words)

    # split_identifier invariance across camelCase / PascalCase / snake_case / SCREAMING_SNAKE_CASE.
    assert split_identifier(camel) == words
    assert split_identifier(pascal) == words
    assert split_identifier(snake) == words
    assert split_identifier(screaming) == words

    # Full tokenizer pipeline (re.findall(r"\w+") + split_identifier) & AND FTS5 query invariance incl. kebab-case.
    for variant in (camel, pascal, snake, screaming, kebab):
        tokenized = [part for tok in re.findall(r"\w+", variant) for part in split_identifier(tok)]
        assert tokenized == words

    and_queries = {build_fts_match_query(v, operator="AND") for v in (camel, pascal, snake, screaming, kebab)}
    assert len(and_queries) == 1


@pytest.mark.parametrize("text", ["isOn", "inOr", "aB"])
def test_fts_recall_monotonicity_stopword_camelcase_bug(
    seeded_fts_conn: sqlite3.Connection,
    text: str,
) -> None:
    """OR-mode hits must remain a superset of AND-mode hits even for all-stopword camelCase tokens."""
    and_hits = _fts_hit_ids(seeded_fts_conn, build_fts_match_query(text, operator="AND"))
    or_hits = _fts_hit_ids(seeded_fts_conn, build_fts_match_query(text, operator="OR"))
    assert len(and_hits) > 0
    assert or_hits >= and_hits


# =============================================================================
# 3. Declarative expect: Post-Condition Evaluator
#    (src/eidos/core/lifecycle/delta_expectations.py)
# =============================================================================

_SMALL_FM_ATOM_ST = st.sampled_from(
    [
        None,
        True,
        False,
        0,
        1,
        2,
        0.0,
        1.0,
        "0",
        "1",
        "true",
        "a",
        "",
    ]
)

_SMALL_FM_VALUE_ST = st.recursive(
    _SMALL_FM_ATOM_ST,
    lambda children: st.one_of(
        st.lists(children, max_size=3),
        st.dictionaries(st.sampled_from(["a", "b", "k"]), children, max_size=3),
    ),
    max_leaves=8,
)

_FM_KEY_TAIL_CHARS = f"{_ASCII_LOWER}0123456789_-"
_SAFE_FM_KEY_ST = st.builds(
    lambda head, tail: f"{head}{tail}",
    st.sampled_from(_ASCII_LOWER),
    st.text(alphabet=_FM_KEY_TAIL_CHARS, max_size=7),
)
# Prefixing non-prose keys with "k_" guarantees disjointness from _PROSE_EXPECT_FIELDS without filtering.
_NON_PROSE_FM_KEY_ST = st.builds(
    lambda head, tail: f"k_{head}{tail}",
    st.sampled_from(_ASCII_LOWER),
    st.text(alphabet=_FM_KEY_TAIL_CHARS, max_size=6),
)
_PROSE_FM_KEY_ST = st.sampled_from(sorted(_PROSE_EXPECT_FIELDS))
_CLEAN_STR_ST = st.builds(
    lambda left, mid, right: f"{left}{mid}{right}",
    st.sampled_from(_ASCII_ALNUM),
    st.text(alphabet=f"{_ASCII_ALNUM} _-", max_size=14),
    st.sampled_from(_ASCII_ALNUM),
)


@st.composite
def _nested_bool_and_numeric_twin_st(draw: st.DrawFn) -> tuple[Any, Any]:
    """Generate arbitrary-depth nested dict/list twins differing ONLY by a ``bool`` leaf vs ``int``/``float``."""
    b_val = draw(st.booleans())
    use_float = draw(st.booleans())
    num_val: int | float = float(b_val) if use_float else int(b_val)

    left: Any = b_val
    right: Any = num_val
    depth = draw(st.integers(min_value=0, max_value=4))
    for _ in range(depth):
        container_kind = draw(st.sampled_from(["list", "dict"]))
        if container_kind == "list":
            prefix = draw(st.lists(_SMALL_FM_ATOM_ST, max_size=2))
            suffix = draw(st.lists(_SMALL_FM_ATOM_ST, max_size=2))
            left = [*copy.deepcopy(prefix), left, *copy.deepcopy(suffix)]
            right = [*copy.deepcopy(prefix), right, *copy.deepcopy(suffix)]
        else:
            # Disjoint key sets avoid any filter collisions while preserving arbitrary sibling structures.
            target_key = draw(st.sampled_from(["flag", "enabled", "active", "strict"]))
            siblings = draw(
                st.dictionaries(
                    st.sampled_from(["meta", "note", "count", "extra"]),
                    _SMALL_FM_ATOM_ST,
                    max_size=2,
                )
            )
            left = {**copy.deepcopy(siblings), target_key: left}
            right = {**copy.deepcopy(siblings), target_key: right}
    return left, right


@st.composite
def _nested_frontmatter_with_leaves_st(
    draw: st.DrawFn,
) -> tuple[dict[str, Any], list[tuple[str, Any]]]:
    """Generate a nested frontmatter mapping (depth 1-3) alongside all concrete ``(dot_path, leaf_val)`` pairs."""
    scalar_st = st.one_of(
        st.none(),
        st.booleans(),
        st.integers(min_value=-500, max_value=500),
        _CLEAN_STR_ST,
        st.just(""),
    )
    list_leaf_st = st.lists(
        st.one_of(st.booleans(), st.integers(min_value=-50, max_value=50), _CLEAN_STR_ST),
        max_size=4,
    )
    leaf_st = st.one_of(scalar_st, list_leaf_st)

    leaves: list[tuple[str, Any]] = []

    def _build_mapping(prefix: str, depth: int) -> dict[str, Any]:
        num_keys = draw(st.integers(min_value=1, max_value=3))
        raw_keys: list[str] = []
        seen: set[str] = set()
        for idx in range(num_keys):
            base_k = draw(st.one_of(_NON_PROSE_FM_KEY_ST, _PROSE_FM_KEY_ST))
            key = base_k if base_k not in seen else f"k_{idx}_{base_k}"
            seen.add(key)
            raw_keys.append(key)
        mapping: dict[str, Any] = {}
        for k in raw_keys:
            full_path = f"{prefix}.{k}" if prefix else k
            make_nested = depth < 2 and draw(st.booleans())
            if make_nested:
                mapping[k] = _build_mapping(full_path, depth + 1)
            else:
                val = draw(leaf_st)
                mapping[k] = val
                leaves.append((full_path, val))
        return mapping

    doc = _build_mapping("", 0)
    return doc, leaves


def _mutate_leaf_value(val: Any) -> list[Any]:
    """Return one or more genuinely distinct mutated values that MUST fail frontmatter expectation matching."""
    if val is None:
        return ["unexpected_present", 0, False]
    if isinstance(val, bool):
        # Test both boolean negation and bool-vs-int coercion rejection!
        return [not val, int(val)]
    if isinstance(val, int):
        muts: list[Any] = [val + 1]
        if val in (0, 1):
            muts.append(bool(val))
        return muts
    if isinstance(val, str):
        return [f"{val}_MUTATED_UNMATCHED_SENTINEL"]
    if isinstance(val, list):
        if not val:
            return [["unexpected_item"]]
        return [[], ["__MUTATED_UNMATCHED_LIST_ITEM__"]]
    return ["__UNMATCHED__"]


def _draw_unique_ints(draw: st.DrawFn, *, count: int, start: int) -> list[int]:
    """Construct ``count`` pairwise-distinct integers without filter retries via positive gaps + permutation."""
    gaps = draw(st.lists(st.integers(min_value=1, max_value=40), min_size=count, max_size=count))
    acc = start
    ordered: list[int] = []
    for g in gaps:
        acc += g
        ordered.append(acc)
    return draw(st.permutations(ordered))


@st.composite
def _correlated_list_of_dicts_st(
    draw: st.DrawFn,
) -> tuple[dict[str, Any], str, str, str, list[dict[str, Any]]]:
    """Generate a frontmatter doc with a list of 2-5 dicts whose ``(k1, k2)`` columns are pairwise distinct."""
    nested = draw(st.booleans())
    list_key = draw(_NON_PROSE_FM_KEY_ST)
    parent_key = draw(_NON_PROSE_FM_KEY_ST)
    prefix = f"{parent_key}.{list_key}" if nested else list_key

    # Constructively distinct non-prose column names (never collide with each other or "seq").
    k1 = f"col1_{draw(st.text(alphabet=_ASCII_LOWER, min_size=1, max_size=5))}"
    k2 = f"col2_{draw(st.text(alphabet=_ASCII_LOWER, min_size=1, max_size=5))}"
    count = draw(st.integers(min_value=2, max_value=5))

    k1_is_int = draw(st.booleans())
    k2_is_int = draw(st.booleans())
    vals1: list[Any] = (
        _draw_unique_ints(draw, count=count, start=0)
        if k1_is_int
        else [f"A{idx}_{draw(st.text(alphabet=_ASCII_LOWER, min_size=2, max_size=5))}" for idx in range(count)]
    )
    vals2: list[Any] = (
        _draw_unique_ints(draw, count=count, start=1000)
        if k2_is_int
        else [f"B{idx}_{draw(st.text(alphabet=_ASCII_LOWER, min_size=2, max_size=5))}" for idx in range(count)]
    )

    items = [{k1: vals1[i], k2: vals2[i], "seq": i} for i in range(count)]
    doc: dict[str, Any] = {parent_key: {list_key: items}} if nested else {list_key: items}
    return doc, prefix, k1, k2, items


@st.composite
def _spec_doc_with_comments_st(draw: st.DrawFn) -> tuple[str, list[str], list[str]]:
    """Generate a spec doc with YAML ``#`` comments and Markdown ``<!-- -->`` comments plus preserved content."""
    has_fm = draw(st.booleans())
    use_bom = draw(st.booleans())
    preserved: list[str] = []
    removed: list[str] = []

    parts: list[str] = []
    if has_fm:
        fm_lines: list[str] = ["---"]
        num_entries = draw(st.integers(min_value=1, max_value=4))
        for idx in range(num_entries):
            if draw(st.booleans()):
                cmt_tok = f"YAML_CMT_{idx}_{draw(st.integers(100, 999))}"
                indent = draw(st.sampled_from(["", "  "]))
                fm_lines.append(f"{indent}# {cmt_tok}")
                removed.append(cmt_tok)
            val_tok = f"FM_VAL_{idx}_{draw(st.integers(100, 999))}"
            fm_lines.append(f"field_{idx}: {val_tok}")
            preserved.append(val_tok)
        fm_lines.append("---")
        parts.append("\n".join(fm_lines))

    body_lines: list[str] = []
    num_blocks = draw(st.integers(min_value=1, max_value=4))
    for idx in range(num_blocks):
        block_kind = draw(st.sampled_from(["prose", "html_cmt", "inline_code", "fenced_code", "multiline_cmt"]))
        tok = f"BODY_TOK_{idx}_{draw(st.integers(1000, 9999))}"
        if block_kind == "prose":
            body_lines.append(f"Visible prose {tok}.")
            preserved.append(tok)
        elif block_kind == "html_cmt":
            body_lines.append(f"<!-- {tok} -->")
            removed.append(tok)
        elif block_kind == "multiline_cmt":
            body_lines.append(f"<!--\n{tok}\n-->")
            removed.append(tok)
        elif block_kind == "inline_code":
            body_lines.append(f"Keep inline `<!-- {tok} -->` here.")
            preserved.append(tok)
        else:
            fence = draw(st.sampled_from(["```", "~~~"]))
            body_lines.append(f"{fence}markdown\n<!-- {tok} -->\n{fence}")
            preserved.append(tok)

    parts.append("\n".join(body_lines))
    doc = ("\ufeff" if use_bom else "") + "\n".join(parts) + "\n"
    return doc, preserved, removed


@_PBT_SETTINGS
@given(a=_SMALL_FM_VALUE_ST, b=_SMALL_FM_VALUE_ST, c=_SMALL_FM_VALUE_ST)
@example(True, 1, 1.0)
@example(False, 0, 0.0)
@example([1, {"k": False}], [1.0, {"k": 0}], [1, {"k": False}])
def test_values_equal_equivalence_relation(a: Any, b: Any, c: Any) -> None:
    """``_values_equal`` forms a genuine equivalence relation (reflexive, symmetric, transitive)."""
    # Reflexivity (identical object and deep copy).
    assert _values_equal(a, a)
    assert _values_equal(a, copy.deepcopy(a))
    # Symmetry.
    assert _values_equal(a, b) == _values_equal(b, a)
    assert _values_equal(b, c) == _values_equal(c, b)
    assert _values_equal(a, c) == _values_equal(c, a)
    # Transitivity over all permutations.
    for x, y, z in permutations((a, b, c)):
        if _values_equal(x, y) and _values_equal(y, z):
            assert _values_equal(x, z)


@_PBT_SETTINGS
@given(val=_SMALL_FM_VALUE_ST)
def test_values_equal_transitivity_constructed_non_vacuous(val: Any) -> None:
    """Constructive transitivity check where ``_values_equal(a, b)`` and ``_values_equal(b, c)`` hold on every run."""

    def _swap_int_float(obj: Any) -> Any:
        if isinstance(obj, bool):
            return obj
        if isinstance(obj, int):
            return float(obj)
        if isinstance(obj, float):
            return int(obj)
        if isinstance(obj, list):
            return [_swap_int_float(x) for x in obj]
        if isinstance(obj, dict):
            return {k: _swap_int_float(v) for k, v in obj.items()}
        return obj

    b = _swap_int_float(val)
    c = copy.deepcopy(val)
    assert _values_equal(val, b)
    assert _values_equal(b, c)
    assert _values_equal(val, c)


@_PBT_SETTINGS
@given(pair=_nested_bool_and_numeric_twin_st())
@example((True, 1))
@example((False, 0))
@example(({"nested": [True]}, {"nested": [1]}))
@example(([{"flag": False}], [{"flag": 0.0}]))
def test_values_equal_strict_bool_not_equal_int_recursively(pair: tuple[Any, Any]) -> None:
    """``_values_equal`` strictly distinguishes ``bool`` from ``int``/``float`` at every nesting depth."""
    with_bool, with_num = pair
    # Non-vacuity proof: naive Python equality conflates the two structures!
    assert with_bool == with_num
    assert not _values_equal(with_bool, with_num)
    assert not _values_equal(with_num, with_bool)
    assert _values_equal(with_bool, copy.deepcopy(with_bool))
    assert _values_equal(with_num, copy.deepcopy(with_num))


@_PBT_SETTINGS
@given(data=_nested_frontmatter_with_leaves_st())
def test_frontmatter_expectations_reflexive_and_mutation_sensitive(
    data: tuple[dict[str, Any], list[tuple[str, Any]]],
) -> None:
    """Every generated leaf path satisfies ``_evaluate_frontmatter_expectations`` on itself and fails when mutated."""
    doc, leaves = data
    assert len(leaves) >= 1

    # Full conjunction of all leaves must succeed with empty diagnostics.
    all_diags: list[str] = []
    all_expectations = {path: copy.deepcopy(val) for path, val in leaves}
    assert _evaluate_frontmatter_expectations(doc, all_expectations, diagnostics=all_diags)
    assert all_diags == []

    for path, val in leaves:
        found, resolved = _resolve_frontmatter_path(doc, path)
        assert found is True
        assert _values_equal(resolved, val)

        ok_diags: list[str] = []
        assert _evaluate_frontmatter_expectations(doc, {path: copy.deepcopy(val)}, diagnostics=ok_diags)
        assert ok_diags == []

        for mutated in _mutate_leaf_value(val):
            fail_diags: list[str] = []
            assert not _evaluate_frontmatter_expectations(doc, {path: mutated}, diagnostics=fail_diags), (
                f"Expected mutated value {mutated!r} for path {path!r} (actual {val!r}) to fail"
            )
            assert len(fail_diags) >= 1

    # Malformed dotted paths are always rejected with diagnostics.
    for bad_path in (".a", "a.", "a..b"):
        bad_diags: list[str] = []
        assert not _evaluate_frontmatter_expectations(doc, {bad_path: "x"}, diagnostics=bad_diags)
        assert len(bad_diags) >= 1


@_PBT_SETTINGS
@given(case=_correlated_list_of_dicts_st())
@example(({"entries": [{"a": 1, "b": 2}, {"a": 3, "b": 4}]}, "entries", "a", "b", [{"a": 1, "b": 2}, {"a": 3, "b": 4}]))
def test_correlated_list_of_dicts_soundness(
    case: tuple[dict[str, Any], str, str, str, list[dict[str, Any]]],
) -> None:
    """List-of-dicts expectations correlate fields per element and NEVER match cross-element combinations."""
    doc, prefix, k1, k2, items = case
    p1 = f"{prefix}.{k1}"
    p2 = f"{prefix}.{k2}"

    # Positive soundness: every genuine element satisfies its own correlated pair.
    for elem in items:
        ok_diags: list[str] = []
        assert _evaluate_frontmatter_expectations(doc, {p1: elem[k1], p2: elem[k2]}, diagnostics=ok_diags)
        assert ok_diags == []

    # Negative soundness: NO cross-element pair (i != j) may falsely satisfy the expectation.
    for i, elem_i in enumerate(items):
        for j, elem_j in enumerate(items):
            if i == j:
                continue
            fail_diags: list[str] = []
            assert not _evaluate_frontmatter_expectations(
                doc,
                {p1: elem_i[k1], p2: elem_j[k2]},
                diagnostics=fail_diags,
            ), f"False cross-element match on {prefix}: ({elem_i[k1]!r}, {elem_j[k2]!r}) in {items!r}"
            assert len(fail_diags) >= 1


@_PBT_SETTINGS
@given(
    ids=st.lists(st.from_regex(r"DEC-[0-9]{3}", fullmatch=True), min_size=3, max_size=5, unique=True),
    good_status=st.sampled_from(["accepted", "active", "verified"]),
    bad_status=st.sampled_from(["rejected", "deprecated", "superseded"]),
)
def test_correlated_scalar_list_selector_and_none_absence_soundness(
    ids: list[str],
    good_status: str,
    bad_status: str,
) -> None:
    """Multi-value scalar-list selectors require EVERY selected element to satisfy sibling correlated constraints."""
    doc: dict[str, Any] = {
        "decisions": [
            {"id": ids[0], "status": good_status},
            {"id": ids[1], "status": good_status},
            {"id": ids[2], "status": bad_status, "legacy": "present"},
        ]
    }
    # Both ids[0] and ids[1] have good_status -> MUST pass.
    assert _evaluate_frontmatter_expectations(doc, {"decisions.id": [ids[0], ids[1]], "decisions.status": good_status})
    # ids[2] has bad_status -> correlated scalar-list selector MUST fail.
    diags: list[str] = []
    assert not _evaluate_frontmatter_expectations(
        doc,
        {"decisions.id": [ids[0], ids[2]], "decisions.status": good_status},
        diagnostics=diags,
    )
    assert len(diags) >= 1
    # Single-key None absence check across list-of-dicts fails if ANY element sets the field.
    assert not _evaluate_frontmatter_expectations(doc, {"decisions.legacy": None})
    assert _evaluate_frontmatter_expectations(doc, {"decisions.nonexistent": None})


@_PBT_SETTINGS
@given(case=_spec_doc_with_comments_st())
def test_strip_spec_comments_idempotence_and_preservation(case: tuple[str, list[str], list[str]]) -> None:
    """``_strip_spec_comments`` is idempotent, strips YAML/HTML comments, and preserves non-comment content."""
    raw_doc, preserved, removed = case
    stripped = _strip_spec_comments(raw_doc)
    assert _strip_spec_comments(stripped) == stripped

    for keep_tok in preserved:
        assert keep_tok in stripped, f"Lost preserved token {keep_tok!r} in {stripped!r}"
    for drop_tok in removed:
        assert drop_tok not in stripped, f"Failed to strip comment token {drop_tok!r} in {stripped!r}"


@pytest.mark.parametrize(
    "doc",
    [
        "---\na: 1\n\n# cmt\n---\nbody",
        "---\n\n# yaml cmt",
    ],
)
def test_strip_spec_comments_trailing_blank_line_idempotence_bug(doc: str) -> None:
    """``_strip_spec_comments`` should be idempotent even when a comment follows a blank frontmatter line."""
    once = _strip_spec_comments(doc)
    twice = _strip_spec_comments(once)
    assert twice == once


# =============================================================================
# 4. Spec Frontmatter Parser & Markdown Strippers (src/eidos/core/spec/parser.py)
# =============================================================================

_FM_TRICKY_STRINGS: tuple[str, ...] = (
    "",
    "true",
    "false",
    "null",
    "yes",
    "no",
    "123",
    "0.1",
    "---",
    "a: b",
    "# not a comment",
    "line1\n---\nline2",
    "  padded  ",
)

_FM_LEAF_ST = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-10_000, max_value=10_000),
    st.sampled_from(_FM_TRICKY_STRINGS),
    st.text(alphabet=st.characters(exclude_categories=("Cs", "Cc")), max_size=24),
)

_FM_VALUE_ST = st.recursive(
    _FM_LEAF_ST,
    lambda children: st.one_of(
        st.lists(children, max_size=3),
        st.dictionaries(_SAFE_FM_KEY_ST, children, max_size=3),
    ),
    max_leaves=12,
)


@st.composite
def _spec_frontmatter_and_body_st(draw: st.DrawFn) -> tuple[dict[str, Any], str, bool, bool]:
    """Generate frontmatter mappings + Markdown bodies with ``---`` breaks, fenced YAML blocks, CRLF, and BOM."""
    fm = draw(st.dictionaries(_SAFE_FM_KEY_ST, _FM_VALUE_ST, min_size=0, max_size=5))
    body_blocks = draw(
        st.lists(
            st.one_of(
                st.just("---"),
                st.just("## Architecture Overview\n\nSome prose with `---` inline."),
                st.just("```yaml\n---\nid: FAKE-INNER\nstatus: fake\n---\n```"),
                st.just("~~~markdown\n---\nkey: fake\n---\n~~~"),
                st.text(
                    alphabet=st.characters(exclude_categories=("Cs", "Cc"), include_characters="\n\t"),
                    min_size=1,
                    max_size=30,
                ),
            ),
            min_size=0,
            max_size=5,
        )
    )
    leading_nl = draw(st.sampled_from(["", "\n", "\r\n", "\n\n"]))
    body = leading_nl + "\n\n".join(body_blocks)
    use_crlf = draw(st.booleans())
    use_bom = draw(st.booleans())
    return fm, body, use_crlf, use_bom


@st.composite
def _markdown_with_comments_and_code_st(draw: st.DrawFn) -> tuple[str, list[str], list[str]]:
    """Generate Markdown docs with HTML comments outside code (stripped) and inside inline/fenced code (kept)."""
    preserved: list[str] = []
    removed: list[str] = []
    lines: list[str] = []
    count = draw(st.integers(min_value=1, max_value=6))
    for idx in range(count):
        kind = draw(
            st.sampled_from(
                ["prose", "inline_comment", "standalone_comment", "multiline_comment", "inline_code", "fenced_code"]
            )
        )
        tok = f"TOK_{idx}_{draw(st.integers(1000, 9999))}"
        if kind == "prose":
            lines.append(f"Paragraph {tok} stays intact.")
            preserved.append(tok)
        elif kind == "inline_comment":
            keep_tok = f"KEEP_{idx}_{draw(st.integers(1000, 9999))}"
            lines.append(f"Before {keep_tok} <!-- {tok} --> after.")
            preserved.append(keep_tok)
            removed.append(tok)
        elif kind == "standalone_comment":
            lines.append(f"<!-- {tok} -->")
            removed.append(tok)
        elif kind == "multiline_comment":
            lines.append(f"<!--\nfirst {tok}\nsecond\n-->")
            removed.append(tok)
        elif kind == "inline_code":
            ticks = draw(st.sampled_from(["`", "``"]))
            lines.append(f"Code span {ticks} <!-- {tok} --> {ticks} preserved.")
            preserved.append(tok)
        else:
            fence = draw(st.sampled_from(["```", "````", "~~~", "~~~~"]))
            lang = draw(st.sampled_from(["", "html", "markdown", "yaml"]))
            lines.append(f"{fence}{lang}\n<!-- {tok} -->\n{fence}")
            preserved.append(tok)

    sep = draw(st.sampled_from(["\n", "\r\n"]))
    return sep.join(lines) + sep, preserved, removed


@st.composite
def _markdown_with_fences_st(draw: st.DrawFn) -> tuple[str, list[str], list[str]]:
    """Generate Markdown docs with closed backtick/tilde fences (top-level/blockquote/list) + preserved prose."""
    preserved: list[str] = []
    removed: list[str] = []
    blocks: list[str] = []
    count = draw(st.integers(min_value=1, max_value=5))
    for idx in range(count):
        kind = draw(st.sampled_from(["prose", "top_fence", "blockquote_fence", "list_fence", "inline_tilde"]))
        tok = f"FTOK_{idx}_{draw(st.integers(1000, 9999))}"
        if kind == "prose":
            blocks.append(f"Prose line {tok}")
            preserved.append(tok)
        elif kind == "inline_tilde":
            blocks.append(f"~~~{tok}~~~")
            preserved.append(tok)
        elif kind == "top_fence":
            f_char = draw(st.sampled_from(["`", "~"]))
            f_len = draw(st.integers(min_value=3, max_value=5))
            fence = f_char * f_len
            lang = draw(st.sampled_from(["", "python", "yaml"]))
            blocks.append(f"{fence}{lang}\ncode_inside_{tok}\n{fence}")
            removed.append(tok)
        elif kind == "blockquote_fence":
            fence = draw(st.sampled_from(["```", "~~~"]))
            blocks.append(f"> {fence}text\n> quoted_{tok}\n> {fence}")
            removed.append(tok)
        else:
            fence = draw(st.sampled_from(["```", "~~~"]))
            blocks.append(f"- {fence}text\n  listed_{tok}\n  {fence}")
            removed.append(tok)

    # Optionally append a trailing unclosed fence at EOF: strip_markdown_fenced_blocks must NOT swallow to EOF.
    if draw(st.booleans()):
        eof_tok = f"EOF_KEEP_{draw(st.integers(1000, 9999))}"
        blocks.append(f"```\nunclosed_tail_{eof_tok}")
        preserved.append(eof_tok)

    sep = draw(st.sampled_from(["\n", "\r\n"]))
    return (sep + sep).join(blocks) + sep, preserved, removed


@st.composite
def _yaml_inline_comment_case_st(draw: st.DrawFn) -> tuple[str, str, str]:
    """Generate ``(value_expr, separator_ws, comment_body)`` exercising YAML quotes, escapes, flow, and tags."""
    safe_inner_chars = st.text(
        alphabet="abcdefghijklmnopqrstuvwxyz0123456789 _-:/.,#[]{}!@",
        min_size=0,
        max_size=18,
    )
    kind = draw(
        st.sampled_from(
            [
                "single_quoted",
                "double_quoted",
                "double_quoted_escaped",
                "unquoted_embedded_hash",
                "flow_list",
                "flow_dict",
                "tagged_quoted",
            ]
        )
    )
    inner = draw(safe_inner_chars)
    if kind == "single_quoted":
        # Include both '#' and YAML '' escaped single quote inside '...'.
        escaped = inner.replace("'", "''")
        expr = f"'{escaped} # kept ''inside'' single'"
    elif kind == "double_quoted":
        expr = f'"{inner} # kept inside double"'
    elif kind == "double_quoted_escaped":
        expr = f'"{inner} \\" # kept \\\\ inside escaped"'
    elif kind == "unquoted_embedded_hash":
        left_head = draw(st.sampled_from(_ASCII_ALNUM))
        left_tail = draw(st.text(alphabet=f"{_ASCII_ALNUM}._:/-", max_size=10))
        right = draw(st.text(alphabet=f"{_ASCII_ALNUM}._-", min_size=1, max_size=10))
        expr = f"{left_head}{left_tail}#{right}"
    elif kind == "flow_list":
        expr = f"[\"{inner} # one\", '{inner} # two', plain#three]"
    elif kind == "flow_dict":
        key1 = draw(_SAFE_FM_KEY_ST)
        key2 = draw(_SAFE_FM_KEY_ST)
        expr = f"{{{key1}: \"{inner} # v1\", {key2}: '{inner} # v2'}}"
    else:
        prefix = draw(st.sampled_from(["!str", "&anchor", "!custom/tag"]))
        expr = f'{prefix} "{inner} # tagged"'

    ws = draw(st.sampled_from([" ", "  ", "\t", " \t"]))
    cmt_body = draw(st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 _-:#'\"", max_size=24))
    return expr, ws, cmt_body


@_PBT_SETTINGS
@given(case=_spec_frontmatter_and_body_st())
@example(
    (
        {"id": "CMP-1", "enabled": True, "count": 1, "note": "a\n---\nb"},
        "---\n## Body\n```yaml\n---\nid: FAKE\n---\n```\n",
        True,
        True,
    )
)
def test_dump_and_extract_frontmatter_roundtrip(case: tuple[dict[str, Any], str, bool, bool]) -> None:
    """``dump_spec_document`` <-> ``extract_frontmatter`` preserves frontmatter and body across CRLF, BOM, and ``---``."""
    fm, body, use_crlf, use_bom = case
    dumped = dump_spec_document(fm, body)
    expected_body = body.lstrip("\r\n")
    if use_crlf:
        dumped = dumped.replace("\r\n", "\n").replace("\n", "\r\n")
        expected_body = expected_body.replace("\r\n", "\n").replace("\n", "\r\n")
    if use_bom:
        dumped = "\ufeff" + dumped

    parsed_fm, parsed_body, err = extract_frontmatter(dumped)
    assert err is None, f"Unexpected parse error {err!r} on:\n{dumped!r}"
    assert parsed_fm is not None
    assert _values_equal(parsed_fm, fm), f"Frontmatter mismatch:\nexpected={fm!r}\nactual={parsed_fm!r}"
    assert parsed_body == expected_body


@_PBT_SETTINGS
@given(case=_markdown_with_comments_and_code_st())
def test_strip_markdown_comments_idempotence_and_preservation(case: tuple[str, list[str], list[str]]) -> None:
    """``strip_markdown_comments`` is idempotent, removes outside HTML comments, and preserves code-embedded comments."""
    doc, preserved, removed = case
    once = strip_markdown_comments(doc)
    twice = strip_markdown_comments(once)
    assert twice == once

    for keep_tok in preserved:
        assert keep_tok in once, f"Preserved token {keep_tok!r} disappeared from:\n{once!r}"
    for drop_tok in removed:
        assert drop_tok not in once, f"Comment token {drop_tok!r} leaked into:\n{once!r}"


@_PBT_SETTINGS
@given(case=_markdown_with_fences_st())
def test_strip_markdown_fenced_blocks_idempotence_and_preservation(case: tuple[str, list[str], list[str]]) -> None:
    """``strip_markdown_fenced_blocks`` is idempotent, removes closed fences, and preserves prose/inline tildes/EOF tail."""
    doc, preserved, removed = case
    once = strip_markdown_fenced_blocks(doc)
    twice = strip_markdown_fenced_blocks(once)
    assert twice == once

    for keep_tok in preserved:
        assert keep_tok in once, f"Preserved token {keep_tok!r} disappeared from:\n{once!r}"
    for drop_tok in removed:
        assert drop_tok not in once, f"Closed fence token {drop_tok!r} leaked into:\n{once!r}"


@_PBT_SETTINGS
@given(case=_yaml_inline_comment_case_st())
@example(("'hello # world'", " ", "real comment"))
@example(('"hello \\" # world"', "  ", "trailing #2"))
@example(("{a: \"1 # x\", b: '2 # y'}", "\t", "flow comment"))
def test_split_yaml_inline_comment_quote_and_flow_preservation(case: tuple[str, str, str]) -> None:
    """``#`` inside single/double quotes, flow collections, or unspaced tokens is never stripped; unquoted `` #`` is."""
    expr, ws, cmt_body = case

    # Without trailing comment, the expression must remain completely intact.
    val_only, cmt_only = split_yaml_inline_comment(expr)
    assert val_only == expr
    assert cmt_only == ""

    # With trailing unquoted comment, value and comment must partition cleanly and losslessly.
    raw = f"{expr}{ws}#{cmt_body}"
    val_split, cmt_split = split_yaml_inline_comment(raw)
    assert val_split == expr
    assert cmt_split == f"{ws}#{cmt_body}"
    assert val_split + cmt_split == raw
    assert split_yaml_inline_comment(val_split) == (val_split, "")


@_PBT_SETTINGS
@given(
    line=st.text(
        alphabet=st.characters(exclude_characters="\r\n", exclude_categories=("Cs",)),
        max_size=80,
    )
)
@example("# full line comment")
@example("   # indented comment")
@example("value   ")
@example('key: "a # b"  # c')
def test_split_yaml_inline_comment_general_laws(line: str) -> None:
    """Arbitrary single-line inputs satisfy lossless reconstruction, comment-prefix, and value-idempotence laws."""
    val, cmt = split_yaml_inline_comment(line)
    if cmt:
        assert val + cmt == line
        assert cmt.lstrip(" \t").startswith("#")
    else:
        assert val == line.rstrip(" \t")
    # Re-splitting the extracted value is strictly idempotent with empty comment.
    assert split_yaml_inline_comment(val) == (val, "")


@_PBT_SETTINGS
@given(inner=st.from_regex(r"[a-z]{1,8}", fullmatch=True))
@example("x")
def test_strip_markdown_comments_nested_reassembly_idempotence_bug(inner: str) -> None:
    """Nested comment fragments should not reassemble into a new HTML comment across passes."""
    adversarial = f"<!-<!-- {inner} -->- trailing -->"
    once = strip_markdown_comments(adversarial)
    twice = strip_markdown_comments(once)
    assert twice == once


@_PBT_SETTINGS
@given(label=st.from_regex(r"[a-z]{1,8}", fullmatch=True))
@example("text")
def test_strip_markdown_fenced_blocks_container_absorption_idempotence_bug(label: str) -> None:
    """Stripping a container-bounded unclosed fence must not change container ownership on a second pass."""
    adversarial = f"- {label}\n> ```\n  ```\n~~~"
    once = strip_markdown_fenced_blocks(adversarial)
    twice = strip_markdown_fenced_blocks(once)
    assert twice == once


@_PBT_SETTINGS
@given(tok=st.from_regex(r"[A-Z]{2,8}", fullmatch=True))
@example("KEEP")
def test_strip_markdown_comments_leading_bom_breaks_line0_fence_bug(tok: str) -> None:
    """A leading UTF-8 BOM before a line-0 fenced code block must still protect comments inside the fence."""
    doc = f"\ufeff```markdown\n<!-- {tok} -->\n```\n"
    assert tok in strip_markdown_comments(doc)
    assert tok in _strip_spec_comments(doc)
