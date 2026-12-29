"""Wave 2 Portal Hardening tests covering PORTAL-2, PORTAL-3, PORTAL-5, PORTAL-6, PORTAL-7, PORTAL-9, and Hypothesis fuzzing."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from jsonschema.protocols import Validator

from eidos.core.index.graph import graph_index as _graph_index_mod
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.spec.mermaid_syntax import split_mermaid_statements
from eidos.core.spec.parser import safe_dump_yaml, safe_load_yaml
from eidos.portal.builder import _spec_chunk_filename
from eidos.portal.generator import get_portal_data
from eidos.portal.mermaid_sanitize import _sanitize_mermaid_block
from eidos.portal.server import EidosPortalHandler, PortalThreadingHTTPServer

REPO_ROOT = Path(__file__).resolve().parent.parent
PORTAL_SCHEMA_PATH = REPO_ROOT / "assets" / "schemas" / "portal" / "portal-data.v1.schema.yaml"


def _load_root_validator() -> Validator:
    schema = safe_load_yaml(PORTAL_SCHEMA_PATH.read_text(encoding="utf-8"))
    assert isinstance(schema, dict)
    return jsonschema.Draft202012Validator(schema)


def _assert_schema_valid(validator: Validator, instance: dict[str, Any], *, label: str) -> None:
    errors = sorted(validator.iter_errors(instance), key=lambda err: list(err.absolute_path))
    if errors:
        formatted = "\n".join(
            f"  - {'.'.join(str(p) for p in err.absolute_path) or '<root>'}: {err.message}" for err in errors[:10]
        )
        pytest.fail(f"{label} failed portal-data.v1.schema.yaml validation ({len(errors)} error(s)):\n{formatted}")


def _close_cached_index(eidos_dir: Path) -> None:
    key = eidos_dir.resolve()
    with _graph_index_mod._INDEX_LOCK:
        inst = _graph_index_mod._INDEX_INSTANCES.pop(key, None)
        if _graph_index_mod._INDEX_INSTANCE is inst:
            _graph_index_mod._INDEX_INSTANCE = None
    if inst is not None:
        inst.close()


def _write_md(path: Path, fm: dict[str, Any], body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    dumped = safe_dump_yaml(fm)
    path.write_text(f"---\n{dumped}---\n\n{body}\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# PORTAL-2: Fixed-point %%}%% directive reassembly stripping
# ---------------------------------------------------------------------------


def test_portal2_strips_reassembled_directives_and_preserves_safe_comments() -> None:
    reassembled = (
        'graph TD\n  A["%%%}%%\n'
        "%{init: {'themeCSS': '.node { background-image: url(https://example.invalid/exfil.png) !important; } "
        "@keyframes pulse { from { opacity: 0; } to { opacity: 0; } }'}}%%\"] --> B[World]"
    )
    cleaned = _sanitize_mermaid_block(reassembled)
    assert "themeCSS" not in cleaned
    assert "exfil.png" not in cleaned
    assert "@keyframes" not in cleaned
    assert "--> B[World]" in cleaned

    double_reassembled = (
        "%%}%%\n---\nconfig:\n  themeCSS: '.x{background:url(https://example.invalid/a.png)}'\n---\n"
        "graph TD\n  A[\"%%%%}%%\n%%}%%\n{init: {'themeCSS': '.y{background:url(https://example.invalid/b.png)}'}}%%\"] --> B"
    )
    cleaned_double = _sanitize_mermaid_block(double_reassembled)
    assert "themeCSS" not in cleaned_double
    assert "example.invalid" not in cleaned_double

    with_comment = "flowchart TD\n  %% safe comment\n  A --> B"
    assert "%% safe comment" in _sanitize_mermaid_block(with_comment)


# ---------------------------------------------------------------------------
# PORTAL-3: Strip Mermaid v12 @{ ... img ... } image shapes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_diagram",
    [
        'flowchart TD\n  A@{ img: "https://example.invalid/tracker.png", label: "External", pos: "t", w: 60, h: 60 } --> B[Safe]',
        'flowchart TD\n  A@{\n    img: "https://example.invalid/multi.png"\n    label: "Multi"\n  } --> B',
        'flowchart TD\n  A@{ "img": "https://example.invalid/quoted.png" } --> B',
        'flowchart TD\n  A@{ "\\u0069mg": "https://example.invalid/escaped.png" } --> B',
        'flowchart TD\n  A@{ ? img\n    : "https://example.invalid/explicit.png" } --> B',
        'flowchart TD\n  A@{ k: &a img, *a: "https://example.invalid/anchor.png" } --> B',
        'flowchart TD\n  A@{ shape: imageSquare, label: "Pic" } --> B',
        'flowchart TD\n  A@%%{init: {}}%%{ img: "https://example.invalid/reassembled.png" } --> B',
        'flowchart TD\n  A@{ img: "https://example.invalid/unclosed.png"',
        'flowchart TD\n  A@{\n    # \'\n    ? "i\\u006dg" # bypass\n    : "https://example.invalid/exfil_sq_cmt.png"\n    # \'\n  } --> B',
        'flowchart TD\n  A@{\n    label: don\'t\n    x: &k "i\\u006dg"\n    *k : "https://example.invalid/exfil_apos.png"\n    note: can\'t\n  } --> B',
        'flowchart TD\n  A@{\n    # }\n    img: "https://example.invalid/cmt_brace.png"\n  } --> B',
        'flowchart TD\n  A@{\n    shape: |-\n      image\n    label: "https://example.invalid/block.png"\n  } --> B',
        'flowchart TD\n  A@{ "img\\t" # cmt\n    : "https://example.invalid/tab_img.png" } --> B',
        "flowchart TD\n  A@{ 'img' # cmt\n    : 'https://example.invalid/sq_img.png' } --> B",
        'flowchart TD\n  A@{ label: "a\\"b", img: "https://example.invalid/dq_esc.png" } --> B',
        "flowchart TD\n  A@{ label: 'it''s } ok', img: 'https://example.invalid/sq_brace.png' } --> B",
        'flowchart TD\n  A@{ label: "unclosed \\',
        "flowchart TD\n  A@{ label: 'unclosed",
        'flowchart TD\n  A@{ label: "a\u2028b", x: "https://example.invalid/ls.png" } --> B',
        'flowchart TD\n  A@{ nested: { img: "https://example.invalid/nested.png" } } --> B',
        'flowchart TD\n  A@{\n    label: a"}\n    "\n    img: "https://example.invalid/exfil_plain_dq.png"\n  } --> B',
    ],
)
def test_portal3_strips_mermaid_v12_image_shapes(raw_diagram: str) -> None:
    cleaned = _sanitize_mermaid_block(raw_diagram)
    assert "example.invalid" not in cleaned
    assert "img" not in cleaned
    assert "imageSquare" not in cleaned


def test_portal3_preserves_benign_mermaid_v12_shape_metadata() -> None:
    benign = (
        'flowchart TD\n  A@{ shape: cyl, label: "Database #1 — Don\'t drop\\nLine 2" # trailing cmt\n  } --> B[API]'
    )
    cleaned = _sanitize_mermaid_block(benign)
    assert "shape: cyl" in cleaned
    benign_sq = "flowchart TD\n  A@{ shape: rounded, label: 'It''s a box' # eof_cmt} --> B[API]"
    assert "shape: rounded" in _sanitize_mermaid_block(benign_sq)
    benign_plain = "flowchart TD\n  A@{ shape: rounded, label: don't break } --> B[API]"
    assert "A@{ shape: rounded, label: don't break }" in _sanitize_mermaid_block(benign_plain)


# ---------------------------------------------------------------------------
# PORTAL-7: split_mermaid_statements quote-state parity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_diagram",
    [
        'graph TD\n  A[Hello]\n  style A font-family:\'"\'; click A "javascript:void(0)"',
        "graph TD\n  A[Hello]\n  style A font-family:'\"'; click A call fn()",
        'graph TD\n  A[Hello]\n  style A font-family:\'a;"\'; click A "javascript:void(0)"',
        'sequenceDiagram\n  Alice->>Bob: say "hi; link Alice: Evil @ javascript:void(0)',
        'sequenceDiagram\n  Alice->>Bob: say "hi; links Alice: {"Evil": "javascript:void(0)"}',
        'sequenceDiagram\n  participant A as "Alice; links A: {"Evil": "javascript:void(0)"}',
        'sequenceDiagram\n  Note right of Alice: say "hi; links Alice: {"Evil": "javascript:void(0)"}',
        'sequenceDiagram\n  Alice->>Bob: ("hi; links Alice: {"Evil)": "javascript:alert(1)"}',
        'sequenceDiagram\n  Alice->>Bob: ("hi; link Alice: Evil) @ javascript:alert(1) "',
        'sequenceDiagram\n  Alice->>Bob: |"hi; links Alice: {"Evil|": "javascript:alert(1)"}',
        'graph TD\n  A[say "hi]; click A "javascript:void(0)"',
    ],
)
def test_portal7_strips_directives_hidden_behind_single_or_unmatched_quotes(raw_diagram: str) -> None:
    cleaned = _sanitize_mermaid_block(raw_diagram)
    assert "javascript:" not in cleaned.lower()
    assert "call fn()" not in cleaned
    assert "Evil" not in cleaned


def test_portal7_preserves_benign_apostrophes_and_quoted_semicolons() -> None:
    assert split_mermaid_statements('A["quoted;semi"] --> B; C --> D') == ['A["quoted;semi"] --> B', " C --> D"]
    assert split_mermaid_statements('A -->|foo: "bar;baz"| B; C --> D') == ['A -->|foo: "bar;baz"| B', " C --> D"]
    assert split_mermaid_statements("A[User's Profile]; B[Admin's Profile]") == [
        "A[User's Profile]",
        " B[Admin's Profile]",
    ]
    assert split_mermaid_statements("A[Café's Menu]; B[Next]") == ["A[Café's Menu]", " B[Next]"]
    benign = "graph TD\n  A[\"<div style='padding:8px;color:#fff;'>User's App</div>\"] --> B; click A call evil()"
    cleaned = _sanitize_mermaid_block(benign)
    assert "style='padding:8px;color:#fff;'" in cleaned
    assert "evil()" not in cleaned


# ---------------------------------------------------------------------------
# PORTAL-5 & PORTAL-6: Draft/malformed frontmatter coercion + Hypothesis fuzz
# ---------------------------------------------------------------------------


def test_portal5_and_portal6_exact_repros_conform_to_portal_schema(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    init_repository(repo, title="Wave 2 Repro", force=True)
    eidos_dir = repo / "eidos"

    _write_md(
        eidos_dir / "policies" / "pol-001.md",
        {
            "id": "POL-001",
            "title": "Security Policy",
            "type": "product/policy",
            "category": "security",
            "invariants": [{"id": "INV" + "-SYNTH-POL-1", "rule": "All inputs validated."}],
        },
        "# Security Policy\n",
    )
    _write_md(
        eidos_dir / "domains" / "dom-bad" / "domain.md",
        {
            "id": "DOM-BAD",
            "title": "Draft Domain",
            "type": "product/domain",
            "boundaries": None,
        },
        "# Draft Domain\n",
    )
    _write_md(
        eidos_dir / "domains" / "dom-bad" / "capabilities" / "cap-001.md",
        {
            "id": "CAP-001",
            "title": "Draft Capability",
            "type": "product/capability",
            "domain": "DOM-BAD",
            "business": {"policies": "POL-001", "personas": "PER-001", "jtbd": None},
            "technical": None,
        },
        "# Draft Capability\n",
    )
    _write_md(
        eidos_dir / "explorations" / "exp-bad.md",
        {
            "id": "EXP-BAD",
            "title": "Draft Exploration",
            "type": "product/exploration",
            "status": "proposed",
            "decision": {"resulting_deltas": None, "outcome": None},
        },
        "# Draft Exploration\n",
    )
    _write_md(
        eidos_dir / "design" / "flows" / "flow-bad.md",
        {
            "id": "FLOW-BAD",
            "title": "Draft Flow",
            "type": "design/flow",
            "steps": [
                {"step": {"nested": 1}, "title": "Pay", "action": "click"},
                {"step": True, "screen": None, "client": [], "target_screen": 456},
            ],
        },
        "# Draft Flow\n",
    )

    try:
        payload = get_portal_data(eidos_dir)
    finally:
        _close_cached_index(eidos_dir)

    validator = _load_root_validator()
    _assert_schema_valid(validator, payload, label="PORTAL-5 & PORTAL-6 exact repro payload")

    dom_bad = next(d for d in payload["domains"] if d["id"] == "DOM-BAD")
    assert dom_bad["boundaries"] == {}

    cap_001 = next(c for c in payload["capabilities"] if c["id"] == "CAP-001")
    assert cap_001["business"]["policies"] == ["POL-001"]
    assert cap_001["business"]["personas"] == ["PER-001"]
    assert cap_001["business"]["jtbd"] == ""
    assert cap_001["technical"] == {}

    exp_bad = next(e for e in payload["explorations"] if e["id"] == "EXP-BAD")
    assert exp_bad["decision"]["resulting_deltas"] == []

    flow_bad = next(f for f in payload["flows"] if f["id"] == "FLOW-BAD")
    assert flow_bad["steps"][0]["step"] == "1"
    assert flow_bad["steps"][1]["step"] == "true"
    assert flow_bad["steps"][1]["screen"] == ""
    assert flow_bad["steps"][1]["client"] == ""
    assert flow_bad["steps"][1]["target_screen"] == "456"


_MALFORMED_VALUE_ST = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-5, max_value=999),
    st.floats(min_value=0.5, max_value=99.5, allow_nan=False, allow_infinity=False).map(lambda x: round(x, 2)),
    st.sampled_from(["", "   ", "POL-001", "PER-001", "DLT-2026-001", "SCR-HOME"]),
    st.lists(st.one_of(st.none(), st.booleans(), st.integers(1, 9), st.just({"k": 1}), st.just("POL-001")), max_size=3),
    st.fixed_dictionaries({"nested": st.one_of(st.none(), st.integers(1, 5), st.just("v"))}),
)

_ROOT_VALIDATOR = _load_root_validator()


@settings(max_examples=20, deadline=None, derandomize=True)
@given(
    dom_boundaries=_MALFORMED_VALUE_ST,
    cap_business=_MALFORMED_VALUE_ST,
    cap_policies=_MALFORMED_VALUE_ST,
    cap_personas=_MALFORMED_VALUE_ST,
    cap_technical=_MALFORMED_VALUE_ST,
    exp_res_deltas=_MALFORMED_VALUE_ST,
    exp_decision=_MALFORMED_VALUE_ST,
    step_num=_MALFORMED_VALUE_ST,
    step_screen=_MALFORMED_VALUE_ST,
    step_client=_MALFORMED_VALUE_ST,
    step_target_screen=_MALFORMED_VALUE_ST,
    persona_goals=_MALFORMED_VALUE_ST,
    policy_invs=_MALFORMED_VALUE_ST,
)
def test_hypothesis_malformed_draft_frontmatter_always_validates_against_portal_schema(
    dom_boundaries: Any,
    cap_business: Any,
    cap_policies: Any,
    cap_personas: Any,
    cap_technical: Any,
    exp_res_deltas: Any,
    exp_decision: Any,
    step_num: Any,
    step_screen: Any,
    step_client: Any,
    step_target_screen: Any,
    persona_goals: Any,
    policy_invs: Any,
) -> None:
    """INV-PORTAL-DRAFT-FRONTMATTER-FUZZ-SCHEMA: arbitrary malformed draft frontmatter ALWAYS produces a schema-valid portal payload."""
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td)
        init_repository(repo, title="Fuzz Portal System", force=True)
        eidos_dir = repo / "eidos"

        _write_md(
            eidos_dir / "domains" / "dom-fuzz" / "domain.md",
            {
                "id": "DOM-FUZZ",
                "title": "Fuzz Domain",
                "type": "product/domain",
                "boundaries": dom_boundaries,
            },
            "# Fuzz Domain\n",
        )
        _write_md(
            eidos_dir / "domains" / "dom-fuzz" / "capabilities" / "cap-fuzz-a.md",
            {
                "id": "CAP-FUZZ-A",
                "title": "Fuzz Cap A",
                "type": "product/capability",
                "domain": "DOM-FUZZ",
                "business": cap_business,
                "technical": cap_technical,
            },
            "# Fuzz Cap A\n",
        )
        _write_md(
            eidos_dir / "domains" / "dom-fuzz" / "capabilities" / "cap-fuzz-b.md",
            {
                "id": "CAP-FUZZ-B",
                "title": "Fuzz Cap B",
                "type": "product/capability",
                "domain": "DOM-FUZZ",
                "business": {
                    "jtbd": cap_business,
                    "policies": cap_policies,
                    "personas": cap_personas,
                },
                "technical": {
                    "containers": cap_technical,
                    "components": cap_policies,
                    "contracts": cap_personas,
                    "invariants": policy_invs,
                },
            },
            "# Fuzz Cap B\n",
        )
        _write_md(
            eidos_dir / "personas" / "per-fuzz.md",
            {
                "id": "PER-FUZZ",
                "title": "Fuzz Persona",
                "type": "product/persona",
                "role_type": step_num,
                "goals": persona_goals,
                "pain_points": cap_policies,
                "interaction_modes": cap_personas,
            },
            "# Fuzz Persona\n",
        )
        _write_md(
            eidos_dir / "policies" / "pol-fuzz.md",
            {
                "id": "POL-FUZZ",
                "title": "Fuzz Policy",
                "type": "product/policy",
                "category": step_screen,
                "severity": step_client,
                "invariants": policy_invs,
            },
            "# Fuzz Policy\n",
        )
        _write_md(
            eidos_dir / "explorations" / "exp-fuzz-a.md",
            {
                "id": "EXP-FUZZ-A",
                "title": "Fuzz Exp A",
                "type": "product/exploration",
                "status": "proposed",
                "decision": exp_decision,
            },
            "# Fuzz Exp A\n",
        )
        _write_md(
            eidos_dir / "explorations" / "exp-fuzz-b.md",
            {
                "id": "EXP-FUZZ-B",
                "title": "Fuzz Exp B",
                "type": "product/exploration",
                "status": "proposed",
                "decision": {
                    "outcome": step_screen,
                    "findings": step_client,
                    "recommendation": step_target_screen,
                    "resulting_deltas": exp_res_deltas,
                },
            },
            "# Fuzz Exp B\n",
        )
        _write_md(
            eidos_dir / "design" / "flows" / "flow-fuzz.md",
            {
                "id": "FLOW-FUZZ",
                "title": "Fuzz Flow",
                "type": "design/flow",
                "steps": [
                    {
                        "step": step_num,
                        "title": step_screen,
                        "action": step_client,
                        "outcome": step_target_screen,
                        "screen": step_screen,
                        "client": step_client,
                        "target_screen": step_target_screen,
                    },
                    "non-dict-ignored",
                ],
            },
            "# Fuzz Flow\n",
        )

        try:
            payload = get_portal_data(eidos_dir)
        finally:
            _close_cached_index(eidos_dir)

        _assert_schema_valid(_ROOT_VALIDATOR, payload, label="Hypothesis malformed draft payload")


# ---------------------------------------------------------------------------
# PORTAL-9: SSE ?once=1&max_events=0 & Windows reserved chunk stem with dot
# ---------------------------------------------------------------------------


def test_portal9_sse_once_preserves_max_events_1_even_with_max_events_0(tmp_path: Path) -> None:
    repo = tmp_path / "sse_repo"
    repo.mkdir()
    init_repository(repo, title="SSE Once Test", force=True)
    eidos_dir = repo / "eidos"

    class _BoundHandler(EidosPortalHandler):
        pass

    _BoundHandler.eidos_dir = eidos_dir
    _BoundHandler._sse_poll_interval = 0.05

    server = PortalThreadingHTTPServer(("127.0.0.1", 0), _BoundHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        is_inst = sys.gettrace() is not None or (
            hasattr(sys, "monitoring") and sys.monitoring.get_tool(sys.monitoring.COVERAGE_ID) is not None
        )
        req_timeout = 10.0 if is_inst else 5.0
        max_elapsed = 8.0 if is_inst else 4.0
        for qs in ("once=1&max_events=0", "once=1&max_events=5"):
            t0 = time.monotonic()
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/events?{qs}", timeout=req_timeout) as resp:
                body = resp.read().decode("utf-8")
                elapsed = time.monotonic() - t0
                assert resp.status == 200
                assert elapsed < max_elapsed, f"SSE ?{qs} hung for {elapsed:.2f}s"
                assert body.count("event: status") == 1
                data_line = next(line for line in body.splitlines() if line.startswith("data: "))
                parsed = json.loads(data_line.removeprefix("data: "))
                assert "version" in parsed and "drift" in parsed
    finally:
        server._portal_shutting_down = True
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        _close_cached_index(eidos_dir)


@pytest.mark.parametrize(
    ("spec_id", "expected"),
    [
        ("CON", "spec_CON.json"),
        ("CON.v1", "spec_CON.v1.json"),
        ("PRN.md", "spec_PRN.md.json"),
        ("aux.tar.gz", "spec_aux.tar.gz.json"),
        ("LPT1.spec", "spec_LPT1.spec.json"),
        ("COM9.1", "spec_COM9.1.json"),
        ("NUL.0", "spec_NUL.0.json"),
        ("CONTAINERS", "CONTAINERS.json"),
        ("CNT-CORE", "CNT-CORE.json"),
    ],
)
def test_portal9_spec_chunk_filename_prefixes_windows_reserved_stems_with_dot_suffix(
    spec_id: str,
    expected: str,
) -> None:
    assert _spec_chunk_filename(spec_id, set()) == expected
