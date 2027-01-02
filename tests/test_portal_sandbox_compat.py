"""Portal sandbox and strict asset-segment compatibility tests.

Covers:
1. ``_spec_chunk_filename`` option-safe leading-alphanumeric guarantee (stripping leading/trailing ``-``,
   ``.``, and ``_``), Windows reserved stems, mixed Unicode, long IDs, and deterministic collision suffixing.
2. End-to-end ``compact_portal_payload`` and ``build_static_portal`` output parity with strict
   ``[A-Za-z0-9][A-Za-z0-9._-]{0,199}`` portal asset segment validation.
3. Property-based fuzzing over arbitrary Unicode/dash/punctuation spec IDs.
"""

from __future__ import annotations

import gzip
import re
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from eidos.portal.builder import (
    _MAX_SPEC_CHUNK_BASE_LEN,
    _WINDOWS_RESERVED_STEMS,
    _spec_chunk_filename,
    build_static_portal,
    compact_portal_payload,
)
from eidos.portal.frontend.scripts.build_assets import validate_bundle

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_TSX = REPO_ROOT / "src" / "eidos" / "portal" / "frontend" / "src" / "App.tsx"
BUNDLE_GZ = REPO_ROOT / "assets" / "portal" / "bundle.html.gz"

# Matches eidos-factory's strict portal asset path segment validator.
_SAFE_PORTAL_SEGMENT_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,199}\Z")


@pytest.mark.parametrize(
    ("spec_id", "expected"),
    [
        ("-foo", "foo.json"),
        ("---foo", "foo.json"),
        ("---foo---", "foo.json"),
        ("foo-", "foo.json"),
        ("CMP-ALPHA-", "CMP-ALPHA.json"),
        ("---", "spec.json"),
        ("-._", "spec.json"),
        (".-_-.", "spec.json"),
        ("   -   ", "spec.json"),
        ("", "spec.json"),
        ("-123", "123.json"),
        ("..---foo..--", "foo.json"),
        ("../evil", "evil.json"),
        ("..", "spec.json"),
        ("-héllo-世界-", "h_llo.json"),
        ("日本語", "spec.json"),
        ("🚀---alpha---🚀", "alpha.json"),
        ("-CON", "spec_CON.json"),
        ("---CON.v1", "spec_CON.v1.json"),
        (".-NUL---", "spec_NUL.json"),
        ("--PRN.md-", "spec_PRN.md.json"),
        ("---COM1", "spec_COM1.json"),
        ("LPT9---", "spec_LPT9.json"),
        ("aux.tar.gz-", "spec_aux.tar.gz.json"),
    ],
)
def test_spec_chunk_filename_strips_leading_and_trailing_dashes_and_reserved_names(
    spec_id: str,
    expected: str,
) -> None:
    """Every generated chunk filename starts with an ASCII alphanumeric char and obeys Windows reserved guards."""
    result = _spec_chunk_filename(spec_id, set())
    assert result == expected
    assert _SAFE_PORTAL_SEGMENT_RE.fullmatch(result), f"Invalid portal segment: {result!r}"
    assert not result.startswith(("-", ".", "_"))
    stem_before_ext = result.removesuffix(".json")
    assert stem_before_ext.split(".", 1)[0].upper() not in _WINDOWS_RESERVED_STEMS


def test_spec_chunk_filename_long_ids_strip_trailing_dashes_and_stay_bounded() -> None:
    """Long spec IDs truncate cleanly with trailing '._-' stripped before the SHA-256 suffix."""
    used: set[str] = set()

    dash_padded = "A" + ("-" * (_MAX_SPEC_CHUNK_BASE_LEN + 20)) + "B"
    dash_padded_name = _spec_chunk_filename(dash_padded, used)
    assert _SAFE_PORTAL_SEGMENT_RE.fullmatch(dash_padded_name)
    assert dash_padded_name.startswith("A-")
    assert "--" not in dash_padded_name
    assert len(dash_padded_name) <= _MAX_SPEC_CHUNK_BASE_LEN + 30

    leading_dash_long = "---" + ("X" * (_MAX_SPEC_CHUNK_BASE_LEN + 35)) + "---"
    leading_dash_long_name = _spec_chunk_filename(leading_dash_long, used)
    assert _SAFE_PORTAL_SEGMENT_RE.fullmatch(leading_dash_long_name)
    assert leading_dash_long_name.startswith("X")
    assert len(leading_dash_long_name) <= _MAX_SPEC_CHUNK_BASE_LEN + 30

    reserved_long = "--CON." + ("a" * (_MAX_SPEC_CHUNK_BASE_LEN + 10))
    reserved_long_name = _spec_chunk_filename(reserved_long, used)
    assert _SAFE_PORTAL_SEGMENT_RE.fullmatch(reserved_long_name)
    assert reserved_long_name.startswith("spec_CON.")
    assert len(reserved_long_name) <= _MAX_SPEC_CHUNK_BASE_LEN + 30

    unicode_long = ("---" + "é-" * 80) + "tail"
    unicode_long_name = _spec_chunk_filename(unicode_long, used)
    assert _SAFE_PORTAL_SEGMENT_RE.fullmatch(unicode_long_name)
    assert len(unicode_long_name) <= _MAX_SPEC_CHUNK_BASE_LEN + 30


def test_spec_chunk_filename_collision_suffixing_preserves_leading_alphanumeric() -> None:
    """Stripping leading/trailing dashes stays collision-free across colliding, case-variant, and fallback IDs."""
    used: set[str] = set()
    inputs = [
        "---foo",
        "-foo",
        "foo",
        "FOO-",
        "foo",
        "---",
        "-._",
        "日本語",
        "中文",
        "",
        "-CON",
        "con---",
        "CON",
    ]
    outputs = [_spec_chunk_filename(spec_id, used) for spec_id in inputs]

    assert len({name.lower() for name in outputs}) == len(inputs)
    for name in outputs:
        assert _SAFE_PORTAL_SEGMENT_RE.fullmatch(name), f"Invalid portal segment: {name!r}"
        assert name.endswith(".json")
        assert name.removesuffix(".json").split(".", 1)[0].upper() not in _WINDOWS_RESERVED_STEMS


@settings(max_examples=150, deadline=None)
@given(
    spec_ids=st.lists(
        st.one_of(
            st.text(alphabet="-._", min_size=0, max_size=20),
            st.text(alphabet="-._aA09é日🚀/\\", min_size=0, max_size=160),
            st.text(min_size=0, max_size=200),
        ),
        min_size=1,
        max_size=20,
    )
)
def test_spec_chunk_filename_property_always_safe_unique_and_bounded(spec_ids: list[str]) -> None:
    """For any sequence of spec IDs, every generated chunk filename is strict-segment safe, bounded, and unique."""
    used: set[str] = set()
    seen_lower: set[str] = set()
    for spec_id in spec_ids:
        name = _spec_chunk_filename(spec_id, used)
        assert _SAFE_PORTAL_SEGMENT_RE.fullmatch(name), f"Invalid chunk filename {name!r} for spec_id {spec_id!r}"
        assert name.endswith(".json")
        assert len(name) <= 200
        assert name.removesuffix(".json").split(".", 1)[0].upper() not in _WINDOWS_RESERVED_STEMS
        assert name.lower() not in seen_lower
        seen_lower.add(name.lower())


def test_compact_and_build_static_portal_emit_option_safe_chunk_paths(tmp_path: Path) -> None:
    """Both in-memory compaction and on-disk build_static_portal emit strict option-safe specs/*.json filenames."""
    payload = {
        "specs": [
            {"id": "---leading-dash", "body": "# Dash Spec\n", "frontmatter": {"status": "active"}},
            {"id": "---", "body": "# Only Dashes\n", "frontmatter": {"status": "active"}},
            {"id": "-._", "body": "# Punctuation\n", "frontmatter": {"status": "active"}},
            {"id": "-CON.v1", "body": "# Reserved\n", "frontmatter": {"status": "active"}},
            {"id": "-héllo-世界-", "body": "# Unicode\n", "frontmatter": {"status": "active"}},
        ]
    }
    bootstrap, chunks = compact_portal_payload(payload)
    assert len(chunks) == 5
    for chunk_rel in chunks:
        assert chunk_rel.startswith("specs/")
        chunk_name = chunk_rel.removeprefix("specs/")
        assert _SAFE_PORTAL_SEGMENT_RE.fullmatch(chunk_name), f"Unsafe chunk filename: {chunk_name!r}"
    assert [s["body_chunk"] for s in bootstrap["specs"]] == list(chunks.keys())

    # End-to-end static build on disk
    eidos_dir = tmp_path / "eidos"
    caps_dir = eidos_dir / "domains" / "demo" / "capabilities"
    caps_dir.mkdir(parents=True)
    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-DEMO\ntitle: Demo\n---\n# Demo\n",
        encoding="utf-8",
    )
    (caps_dir / "dash.md").write_text(
        "---\ntype: product/capability\nid: ---dash-cap\ntitle: Dash Cap\ndomain: DOM-DEMO\nstatus: active\n---\n# Dash Cap\nBody.\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "dist"
    built = build_static_portal(eidos_dir, out_dir, single_file=False)
    chunk_files = list((built / "specs").glob("*.json"))
    assert len(chunk_files) >= 2
    for fpath in chunk_files:
        assert _SAFE_PORTAL_SEGMENT_RE.fullmatch(fpath.name), f"Unsafe emitted chunk file: {fpath.name!r}"


@pytest.mark.invariant("INV-PORTAL-SANDBOX-AND-CHUNK-FILENAME-SAFETY")
def test_inv_portal_sandbox_and_chunk_filename_safety(tmp_path: Path) -> None:
    """INV-PORTAL-SANDBOX-AND-CHUNK-FILENAME-SAFETY: verify opaque-origin replaceState guards, bundle parity, and option-safe chunk filenames."""
    # 1. All window.history.replaceState calls in App.tsx are funneled through try/catch-guarded safeReplaceHash
    app_src = APP_TSX.read_text(encoding="utf-8")
    assert "function safeReplaceHash(" in app_src
    assert app_src.count("window.history.replaceState") == 1
    assert "safeReplaceHash(nextHash)" in app_src
    assert "safeReplaceHash(`#/${tab}`)" in app_src

    # 2. Compiled assets/portal/bundle.html.gz stays valid, air-gapped, try/catch-guarded, and within size budgets
    assert BUNDLE_GZ.is_file()
    gz_bytes = BUNDLE_GZ.read_bytes()
    assert len(gz_bytes) <= 2 * 1024 * 1024
    raw_html = gzip.decompress(gz_bytes).decode("utf-8")
    assert validate_bundle(raw_html) == []
    replace_state_calls = re.findall(r"window\.history\.replaceState\(", raw_html)
    guarded_replace_state_calls = re.findall(
        r"try\s*\{[^{}]*window\.history\.replaceState\([^)]*\)[^{}]*\}\s*catch",
        raw_html,
    )
    assert len(replace_state_calls) >= 1, "Expected compiled bundle to contain window.history.replaceState calls"
    assert len(guarded_replace_state_calls) == len(replace_state_calls), (
        f"Unguarded window.history.replaceState call in compiled bundle: "
        f"{len(guarded_replace_state_calls)}/{len(replace_state_calls)} guarded"
    )

    # 3. _spec_chunk_filename and build_static_portal emit strictly leading-alphanumeric option-safe filenames
    test_spec_chunk_filename_long_ids_strip_trailing_dashes_and_stay_bounded()
    test_spec_chunk_filename_collision_suffixing_preserves_leading_alphanumeric()
    test_compact_and_build_static_portal_emit_option_safe_chunk_paths(tmp_path / "static")
