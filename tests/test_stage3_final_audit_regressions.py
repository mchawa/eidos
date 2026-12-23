"""Stage 3 final audit regression tests covering Scopes E, F, and G."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.ast.php import (
    extract_php_references,
    extract_php_symbols,
    extract_php_test_spans,
)
from eidos.core.index.ast.preprocess import (
    _collect_ast_non_comment_idents_optional,
    _extract_preceding_context,
)
from eidos.core.index.ast.test_spans import (
    _fixture_slice_blank_target,
    _has_function_level_fixture,
    extract_test_file_cache_payload,
    iter_test_function_spans,
    scan_and_strip_ts_calls,
)
from eidos.core.index.ast_diff import (
    boundary_symbol_map,
    classify_design_changes,
    has_structural_changes,
)
from eidos.core.index.http.ast_http import (
    _extract_polyglot_http_requests,
    extract_http_endpoints_with_metadata,
)
from eidos.core.index.http.expr import (
    _collect_intra_file_url_env,
    _skip_cs_verbatim_string,
    _unquote_str_token,
)
from eidos.core.index.http.linker import _HTTP_BACKTICK_ROUTE_RE, _route_segments_match
from eidos.core.spec.contracts.cli import (
    verify_cli_contract_commands,
    verify_cli_contract_commands_multi,
)
from eidos.core.spec.contracts.parity import ContractParityValidator
from eidos.core.spec.contracts.schema import (
    check_forward_and_reverse_symbols,
    collect_protocol_source_files,
    iter_markdown_section_rows,
    load_contract_mapping_file,
    strip_c_comments,
    verify_avro_contract,
    verify_wsdl_contract,
)
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.portal.generator import get_portal_data
from eidos.vcs.diff import _query_merge_base, get_git_diff_files
from eidos.vcs.invariants import (
    _collect_pre_apply_delta_invariant_ids,
    _verify_single_invariant,
    extract_invariants_and_verify,
)

# =============================================================================
# Scope E — Portal Generator, VCS Diff/Invariants, Devcontainer Feature
# =============================================================================


def test_portal_generator_extends_brand_name_non_list_fields_and_missing_ds_path(tmp_path: Path) -> None:
    """Scope E: generator.py resolves design extends, keeps brand_name, avoids CWD Path(), and survives non-list metadata."""
    eidos_dir = tmp_path / "eidos"
    (eidos_dir / "design" / "tokens").mkdir(parents=True)
    (eidos_dir / "deltas").mkdir(parents=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True)

    (eidos_dir / "design" / "tokens" / "base.json").write_text(
        '{"color": {"brand": {"value": "#112233"}}}\n', encoding="utf-8"
    )
    (eidos_dir / "design" / "ds-base.md").write_text(
        "---\n"
        "id: DS-BASE\n"
        "type: design/system\n"
        "title: Base DS\n"
        "brand_name: AcmeBrand\n"
        "tokens:\n"
        "  manifest: tokens/base.json\n"
        "---\n"
        "# Base DS\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "ds-child.md").write_text(
        "---\n"
        "id: DS-CHILD\n"
        "type: design/system\n"
        "title: Child DS\n"
        "brand_name: ChildBrand\n"
        "extends: ds-base.md\n"
        "---\n"
        "# Child DS\n",
        encoding="utf-8",
    )
    # Non-list decisions & mutations/states shouldn't crash portal generation
    (eidos_dir / "architecture" / "components" / "c1.md").write_text(
        "---\nid: CMP-C1\ntype: architecture/component\ntitle: C1\ndecisions: malformed-scalar\n---\n# C1\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-bad.md").write_text(
        "---\n"
        "id: DLT-2026-001\n"
        "type: delta/mutation\n"
        "title: Bad Delta\n"
        "status: proposed\n"
        "mutations: not-a-list\n"
        "---\n"
        "# Bad Delta\n",
        encoding="utf-8",
    )

    data = get_portal_data(eidos_dir)
    ds_by_id = {d["id"]: d for d in data["design_systems"]}
    assert ds_by_id["DS-BASE"]["brand_name"] == "AcmeBrand"
    assert ds_by_id["DS-CHILD"]["brand_name"] == "ChildBrand"
    assert ds_by_id["DS-CHILD"]["extends"] == "DS-BASE"
    assert any(d["id"] == "DLT-2026-001" for d in data["deltas"]["proposed"])


def test_vcs_diff_explicit_utf8_replace_on_subprocess(tmp_path: Path) -> None:
    """Scope E: vcs/diff.py always passes encoding='utf-8' and errors='replace' to git subprocesses."""
    calls: list[dict] = []

    class _FakeRes:
        returncode = 0
        stdout = "src/cafe\ufffd.py\n"

    def _fake_run(cmd, **kwargs):
        calls.append(kwargs)
        return _FakeRes()

    with patch("eidos.vcs.diff.subprocess.run", side_effect=_fake_run):
        assert _query_merge_base(tmp_path, "main") == "src/cafe\ufffd.py"
        files = get_git_diff_files(tmp_path, base_ref="main")
        assert files

    assert calls
    text_calls = [c for c in calls if c.get("text")]
    assert text_calls
    assert all(c.get("encoding") == "utf-8" and c.get("errors") == "replace" for c in text_calls)


def test_vcs_invariants_uncached_fixture_filtering_and_relative_eidos_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scope E: uncached _verify_single_invariant filters eidos:fixture/skipped tests, and relative eidos_dir anchors to repo_root."""
    inv_p = "INV" + "-"
    inv_fix = f"{inv_p}FIXTURE-ONLY"
    inv_real = f"{inv_p}REAL-RELATIVE"

    repo = tmp_path / "repo"
    eidos_dir = repo / "eidos"
    (eidos_dir / "domains").mkdir(parents=True)
    (eidos_dir / "deltas").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)

    (eidos_dir / "domains" / "cap.md").write_text(
        "---\n"
        "id: CAP-REL\n"
        "type: product/capability\n"
        "title: Rel Cap\n"
        "technical:\n"
        "  invariants:\n"
        f"    - id: {inv_real}\n"
        "      rule: Must resolve relative eidos_dir under repo_root.\n"
        "      test_binding: tests/test_rel.py::test_real\n"
        "---\n"
        "# Rel Cap\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-rel.md").write_text(
        "---\n"
        "id: DLT-2026-999\n"
        "type: delta/mutation\n"
        "title: Pending\n"
        "status: proposed\n"
        "mutations:\n"
        "  - action: add\n"
        f"    target: {inv_fix}\n"
        "---\n"
        "# Pending\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_rel.py").write_text(
        f"def test_real():\n    # {inv_real}\n    assert True\n\n"
        f"def test_fixture_fn():\n    # eidos:fixture\n    val = '{inv_fix}'\n    assert val\n\n"
        f"@pytest.mark.skip(reason='off')\ndef test_skipped():\n    # {inv_fix}\n    assert True\n",
        encoding="utf-8",
    )

    # Uncached _verify_single_invariant must reject fixture-only and skipped tests
    assert _verify_single_invariant(inv_fix, "tests/test_rel.py::test_fixture_fn", repo, {}, {}) == []
    assert _verify_single_invariant(inv_fix, "tests/test_rel.py::test_skipped", repo, {}, {}) == []
    assert _verify_single_invariant(inv_fix, "tests/test_rel.py", repo, {}, {}) == []
    assert bool(_verify_single_invariant(inv_real, "tests/test_rel.py::test_real", repo, {}, {})) is True

    # Run from a completely different CWD with a relative eidos_dir ("eidos")
    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)
    assert inv_fix in _collect_pre_apply_delta_invariant_ids(Path("eidos"), repo)
    results = extract_invariants_and_verify(Path("eidos"), repo)
    assert {r.invariant_id: r.has_test_coverage for r in results} == {inv_real: True}


def test_devcontainer_install_sh_posix_and_fail_fast(tmp_path: Path) -> None:
    """Scope E: install.sh is POSIX sh valid and aborts on failed uv download or failing eidos --version."""
    repo_root = Path(__file__).resolve().parent.parent
    install_sh = repo_root / "devcontainer-features" / "src" / "eidos" / "install.sh"
    text = install_sh.read_text(encoding="utf-8")
    assert text.startswith("#!/bin/sh\n")

    sh_check = subprocess.run(["sh", "-n", str(install_sh)], capture_output=True, text=True, check=False)
    assert sh_check.returncode == 0, sh_check.stderr

    # Simulate failing eidos --version — script must exit non-zero under set -e
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "id").write_text("#!/bin/sh\necho 0\n", encoding="utf-8")
    (fake_bin / "uv").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (fake_bin / "chmod").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    for stub in ("id", "uv", "chmod"):
        (fake_bin / stub).chmod(0o755)

    patched = tmp_path / "install_fail_ver.sh"
    patched.write_text(
        text.replace('export PATH="/usr/local/bin:$PATH"', 'export PATH="$PATH"')
        .replace('"/usr/local/bin"', f'"{tmp_path / "local_bin"}"')
        .replace('"/usr/local/share/uv/tools"', f'"{tmp_path / "uv_tools"}"')
        .replace('"/usr/local/share/uv/python"', f'"{tmp_path / "uv_python"}"')
        .replace("/usr/local/bin/eidos --version", "false")
        .replace("/usr/local/share/uv /usr/local/bin/eidos", str(tmp_path)),
        encoding="utf-8",
    )
    patched.chmod(stat.S_IRWXU)
    env = {**os.environ, "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"}
    res = subprocess.run(["sh", str(patched)], env=env, capture_output=True, text=True, check=False)
    assert res.returncode != 0


# =============================================================================
# Scope F — Contract Validators (cli, cli_lazy, cli_python, parity, schema)
# =============================================================================


def _make_doc(doc_id: str, body: str, **fm_extra) -> SpecDocument:
    fm = {"id": doc_id, "type": "contract", "title": doc_id, **fm_extra}
    return SpecDocument(
        file_path=Path(f"{doc_id.lower()}.md"),
        frontmatter=fm,
        body=body,
        doc_type="contract",
        doc_id=doc_id,
        title=doc_id,
    )


def test_cli_body_extraction_placeholders_shorthand_flags_dual_headings_and_hyphens(tmp_path: Path) -> None:
    """Scope F (cli.py): [<arg>...] stripping, shorthand flags/nested commands, dual heading reverse parity, hyphen boundaries."""
    src = tmp_path / "cli.py"
    src.write_text(
        "import typer\n"
        "app = typer.Typer()\n"
        "cache_app = typer.Typer()\n"
        "@app.command()\ndef push(paths: list[str] = typer.Argument(...)): pass\n"
        "@app.command()\ndef pull(path: str = typer.Argument(...)): pass\n"
        "@app.command()\ndef build(): pass\n"
        "@app.command('sub-cmd')\ndef sub_cmd(): pass\n"
        "@cache_app.command()\ndef clear(): pass\n"
        "app.add_typer(cache_app, name='cache')\n",
        encoding="utf-8",
    )
    ok_body = (
        "## Commands\n"
        "- `mycli push [<path>...]` — push paths\n"
        "- `mycli pull [<path>]` — pull path\n"
        "- `mycli cache --dir /tmp clear` — clear cache\n"
        "- `mycli build` — build\n"
        "- `mycli sub-cmd` — hyphenated\n"
    )
    r_ok = ValidationReport()
    verify_cli_contract_commands(_make_doc("CTR-OK", ok_body), src, r_ok)
    assert not r_ok.broken_references, r_ok.broken_references

    # Dual heading catches phantom-cmd on second slot, and `sub-cmd` does NOT satisfy missing command `sub`
    src_with_sub = tmp_path / "cli_sub.py"
    src_with_sub.write_text(
        "import typer\n"
        "app = typer.Typer()\n"
        "@app.command()\ndef build(): pass\n"
        "@app.command('sub')\ndef sub(): pass\n"
        "@app.command('sub-cmd')\ndef sub_cmd(): pass\n",
        encoding="utf-8",
    )
    bad_body = "## Commands\n### `mycli build` / `mycli phantom-cmd`\n- `mycli sub-cmd`\n"
    r_bad = ValidationReport()
    verify_cli_contract_commands(_make_doc("CTR-BAD", bad_body), src_with_sub, r_bad)
    joined = "\n".join(r_bad.broken_references)
    assert "phantom-cmd" in joined
    assert "'sub'" in joined


def test_cli_multi_side_effects_positional_args_and_imported_root(tmp_path: Path) -> None:
    """Scope F (cli.py): AST side-effect detection ignores comment 'Typer(', handles positional add_typer and imported root."""
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "root.py").write_text(
        "import typer\napp = typer.Typer()\n",
        encoding="utf-8",
    )
    (pkg / "sub.py").write_text(
        "import typer\n"
        "# Note: Typer() mentioned in comment only\n"
        "from pkg.root import app\n"
        "sub_app = typer.Typer()\n"
        "@sub_app.command()\ndef sync(): pass\n"
        "app.add_typer(sub_app, 'data')\n",
        encoding="utf-8",
    )
    doc = _make_doc("CTR-MULTI", "## Commands\n- `mycli data sync`\n")
    report = ValidationReport()
    verify_cli_contract_commands_multi(doc, [pkg / "root.py", pkg / "sub.py"], report)
    assert not report.broken_references, report.broken_references


def test_cli_lazy_reexported_barrel_and_init_lazy_group(tmp_path: Path) -> None:
    """Scope F (cli_lazy.py): Click lazy group resolves re-exported barrel siblings, direct LazyGroup(), and __init__ dicts."""
    pkg = tmp_path / "lpkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "impl.py").write_text(
        "import click\n@click.command('run')\ndef run_cmd(): pass\n",
        encoding="utf-8",
    )
    (pkg / "barrel.py").write_text(
        "from lpkg.impl import run_cmd\n",
        encoding="utf-8",
    )
    (pkg / "cli.py").write_text(
        "import click\n"
        "class LazyGroup(click.Group):\n"
        "    def __init__(self, *a, **kw):\n"
        "        super().__init__(*a, **kw)\n"
        "        self._lazy_subcommands = {'run': 'lpkg.barrel:run_cmd'}\n"
        "cli = LazyGroup(name='tool')\n",
        encoding="utf-8",
    )
    doc = _make_doc("CTR-LAZY", "## Commands\n- `tool run`\n")
    report = ValidationReport()
    verify_cli_contract_commands(doc, pkg / "cli.py", report)
    assert not report.broken_references, report.broken_references


def test_cli_python_click_order_symlinks_hidden_dotted_unnamed_and_argparse_kwarg(tmp_path: Path) -> None:
    """Scope F (cli_python.py): Click bottom-up add_command, symlink containment, relative subpackage, Typer hidden, dotted/unnamed, argparse kwarg."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    pkg = repo / "app" / "sub"
    pkg.mkdir(parents=True)
    (repo / "app" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")

    # Outside file pointed to by symlink (must NOT be traversed)
    outside = tmp_path / "secret.py"
    outside.write_text(
        "import typer\nsecret_app = typer.Typer()\n@secret_app.command()\ndef leak(): pass\n", encoding="utf-8"
    )
    (repo / "app" / "escape.py").symlink_to(outside)

    # 1. Click bottom-up 3-level nesting
    click_src = repo / "app" / "click_cli.py"
    click_src.write_text(
        "import click\n"
        "@click.group()\ndef root(): pass\n"
        "@click.group()\ndef db(): pass\n"
        "@click.group()\ndef schema(): pass\n"
        "@click.command('migrate')\ndef migrate_cmd(): pass\n"
        "schema.add_command(migrate_cmd)\n"
        "db.add_command(schema)\n"
        "root.add_command(db)\n",
        encoding="utf-8",
    )
    r_click = ValidationReport()
    verify_cli_contract_commands(_make_doc("CTR-CLK", "## Commands\n- `tool db schema migrate`\n"), click_src, r_click)
    assert not r_click.broken_references, r_click.broken_references

    # 2. Typer hidden=True + relative subpackage + dotted add_typer + unnamed flat nested_sub + symlink blocked
    (pkg / "leaf.py").write_text(
        "import typer\n"
        "leaf_app = typer.Typer()\n"
        "@leaf_app.command()\ndef ping(): pass\n"
        "hidden_ctor = typer.Typer(hidden=True)\n"
        "@hidden_ctor.command()\ndef secret_ctor(): pass\n",
        encoding="utf-8",
    )
    (pkg / "reexp.py").write_text("from .leaf import leaf_app, hidden_ctor\n", encoding="utf-8")
    (pkg / "flat.py").write_text(
        "import typer\n"
        "flat_app = typer.Typer()\n"
        "nested = typer.Typer()\n"
        "@nested.command()\ndef inner(): pass\n"
        "flat_app.add_typer(nested, name='grp')\n",
        encoding="utf-8",
    )
    typer_src = repo / "app" / "typer_cli.py"
    typer_src.write_text(
        "import typer\n"
        "import app.sub.reexp\n"
        "from app.sub.flat import flat_app\n"
        "from app import escape\n"
        "main_app = typer.Typer()\n"
        "main_app.add_typer(app.sub.reexp.leaf_app, name='net')\n"
        "main_app.add_typer(app.sub.reexp.hidden_ctor, name='hid1')\n"
        "main_app.add_typer(app.sub.reexp.leaf_app, name='hid2', hidden=True)\n"
        "main_app.add_typer(flat_app)\n"
        "main_app.add_typer(escape.secret_app)\n",
        encoding="utf-8",
    )
    r_typer = ValidationReport()
    verify_cli_contract_commands(
        _make_doc(
            "CTR-TYP",
            "## Commands\n"
            "### `tool net`\n"
            "* **Sub-commands**:\n"
            "- `tool net ping`\n"
            "### `tool grp`\n"
            "* **Sub-commands**:\n"
            "- `tool grp inner`\n",
        ),
        typer_src,
        r_typer,
    )
    assert not r_typer.broken_references, r_typer.broken_references

    # 3. argparse add_parser(name=...) keyword argument
    arg_src = repo / "app" / "arg_cli.py"
    arg_src.write_text(
        "import argparse\n"
        "p = argparse.ArgumentParser()\n"
        "sp = p.add_subparsers(dest='cmd')\n"
        "sp.add_parser(name='deploy')\n",
        encoding="utf-8",
    )
    r_arg = ValidationReport()
    verify_cli_contract_commands(_make_doc("CTR-ARG", "## Commands\n- `tool deploy`\n"), arg_src, r_arg)
    assert not r_arg.broken_references, r_arg.broken_references


def test_parity_routes_auth_negation_protocol_openapi_asyncapi_jsonrpc_and_jsonschema(tmp_path: Path) -> None:
    """Scope F (parity.py): Next.js/ASP.NET/Express wildcards, negated Auth, Protocol ABCMeta/dunders, multi-verb OpenAPI, JSON Schema 2020-12."""
    validator = ContractParityValidator()

    # 1. REST route wildcards + negated Auth column + per-cell contrast stripping
    rest_body = (
        "## Endpoints\n"
        "| Method | Path | Auth | Contrast |\n"
        "| --- | --- | --- | --- |\n"
        "| GET | `/files/[...slug]` | not required | vs `/old/path` |\n"
        "| GET | `/docs/{*filepath}` | no auth | - |\n"
        "| GET | `/users/{id:min(1)}` | none | - |\n"
        "| GET | `/items/:id(\\d+)?` | Bearer | - |\n"
    )
    routes = validator._extract_documented_rest_http_routes(rest_body)
    assert ("GET", "/files/{*}") in routes
    assert ("GET", "/docs/{*}") in routes
    assert ("GET", "/users/{*}") in routes
    assert ("GET", "/items/{*}") in routes
    assert ("GET", "/old/path") not in routes
    assert routes[("GET", "/files/{*}")][0] == "allow_anonymous"
    assert routes[("GET", "/docs/{*}")][0] == "allow_anonymous"
    assert routes[("GET", "/items/{*}")][0] == "authorize"

    # 2. Python Protocol ABCMeta + dunders + return annotation
    proto_py = tmp_path / "iface.py"
    proto_py.write_text(
        "from abc import ABCMeta, abstractmethod\n"
        "class Store(metaclass=ABCMeta):\n"
        "    @abstractmethod\n"
        "    def __getitem__(self, key: str) -> bytes: ...\n"
        "    @abstractmethod\n"
        "    def save(self, data: bytes) -> bool: ...\n",
        encoding="utf-8",
    )
    r_proto = ValidationReport()
    validator._verify_python_protocol_contract(
        _make_doc("CTR-PROTO", "## Interface\n- `Store.__getitem__(key) -> bytes`\n- `Store.save(data) -> bool`\n"),
        proto_py,
        r_proto,
    )
    assert not r_proto.broken_references, r_proto.broken_references

    # 3. Non-UTF-8 .proto and .graphql should not crash with UnicodeDecodeError
    bad_proto = tmp_path / "bad.proto"
    bad_proto.write_bytes(
        b'syntax = "proto3";\n// \xff\xfe\nservice PingSvc { rpc Ping (Req) returns (Resp); }\nmessage Req {}\nmessage Resp {}\n'
    )
    r_grpc = ValidationReport()
    validator._verify_grpc_proto_contract(
        _make_doc(
            "CTR-GRPC", "## Interface\n| Service | RPC |\n| --- | --- |\n| `PingSvc` | `Ping` |\n- `Req`\n- `Resp`\n"
        ),
        bad_proto,
        r_grpc,
    )
    assert not r_grpc.broken_references, r_grpc.broken_references

    bad_gql = tmp_path / "bad.graphql"
    bad_gql.write_bytes(b"# \xff\xfe\ntype Query { ping: String }\n")
    r_gql = ValidationReport()
    validator._verify_graphql_contract(_make_doc("CTR-GQL", "## Schema\n- `Query`\n- `ping`\n"), bad_gql, r_gql)
    assert not r_gql.broken_references, r_gql.broken_references

    # 4. Multi-verb OpenAPI row
    oa = tmp_path / "openapi.yaml"
    oa.write_text(
        "openapi: '3.1.0'\ninfo:\n  title: T\n  version: '1'\npaths:\n"
        "  /orders:\n    get:\n      responses: {'200': {description: ok}}\n"
        "    post:\n      responses: {'201': {description: ok}}\n",
        encoding="utf-8",
    )
    r_oa = ValidationReport()
    validator._verify_rest_openapi_contract(
        _make_doc("CTR-OA", "## Endpoints\n| Method | Path |\n| --- | --- |\n| `GET / POST` | `/orders` |\n"),
        oa,
        r_oa,
    )
    assert not r_oa.broken_references, r_oa.broken_references

    # 5. AsyncAPI colon channel & JSON-RPC (params)
    aa = tmp_path / "asyncapi.yaml"
    aa.write_text(
        "asyncapi: '2.6.0'\ninfo:\n  title: A\n  version: '1'\nchannels:\n"
        "  orders:created:\n    publish:\n      message:\n        name: OrderCreated\n",
        encoding="utf-8",
    )
    r_aa = ValidationReport()
    validator._verify_asyncapi_contract(
        _make_doc("CTR-AA", "## Channels\n| Channel | Event |\n| --- | --- |\n| `orders:created` | `OrderCreated` |\n"),
        aa,
        r_aa,
    )
    assert not r_aa.broken_references, r_aa.broken_references

    jrpc = tmp_path / "openrpc.json"
    jrpc.write_text('{"openrpc":"1.2.6","methods":[{"name":"math.add"}]}\n', encoding="utf-8")
    r_jrpc = ValidationReport()
    validator._verify_json_rpc_stdio_contract(
        _make_doc("CTR-JRPC", "## Methods\n| Op | Notes |\n| --- | --- |\n| `math.add(a, b)` | adds |\n"),
        jrpc,
        r_jrpc,
    )
    assert not r_jrpc.broken_references, r_jrpc.broken_references

    # 6. JSON Schema Draft 2020-12 keywords + allOf required fallback
    js = tmp_path / "schema.json"
    js.write_text(
        '{"type":"object","allOf":[{"required":["id"]}],"prefixItems":[{"properties":{"head":{"type":"string"}}}],'
        '"patternProperties":{"^x-":{"properties":{"meta":{"type":"string"}}}},"contains":{"properties":{"tag":{"type":"string"}}}}\n',
        encoding="utf-8",
    )
    r_js = ValidationReport()
    validator._verify_json_schema_contract(
        _make_doc("CTR-JS", "## Schema\n| Field |\n| --- |\n| `id` |\n| `head` |\n| `meta` |\n| `tag` |\n"),
        js,
        r_js,
    )
    assert not r_js.broken_references, r_js.broken_references


def test_schema_symlinks_colspan_non_utf8_parenthetical_and_nested_comments(tmp_path: Path) -> None:
    """Scope F (schema.py): symlink/broken-symlink containment, skip_tests on list, colspan, non-UTF-8 YAML/WSDL/Avro, nested comments."""
    repo = tmp_path / "repo"
    src_dir = repo / "src"
    src_dir.mkdir(parents=True)
    ok_file = src_dir / "service.py"
    ok_file.write_text("x = 1\n", encoding="utf-8")
    test_file = src_dir / "test_service.py"
    test_file.write_text("x = 2\n", encoding="utf-8")

    outside = tmp_path / "outside.py"
    outside.write_text("secret = 1\n", encoding="utf-8")
    (src_dir / "escape.py").symlink_to(outside)
    (src_dir / "broken.py").symlink_to(tmp_path / "missing.py")

    collected = collect_protocol_source_files(src_dir, frozenset({".py"}), skip_tests=True)
    assert [p.resolve() for p in collected] == [ok_file.resolve()]

    # skip_tests also works when given list[Path], plus symlink containment and deduplication
    collected_list = collect_protocol_source_files(
        [ok_file, ok_file, test_file, src_dir / "escape.py", src_dir / "broken.py"],
        frozenset({".py"}),
        skip_tests=True,
    )
    assert [p.resolve() for p in collected_list] == [ok_file.resolve()]

    # GFM pipe table rows preserve exact cell count including empty trailing cells
    rows = [
        cells
        for _, cells, in_delim, _ in iter_markdown_section_rows(
            "| A | B | C |\n| --- | --- | --- |\n| v1 | merged |  |\n| r2a | r2b | r2c |\n"
        )
        if in_delim and cells
    ]
    assert len(rows) == 3
    assert rows[1] == ["v1", "merged", ""]
    assert rows[2] == ["r2a", "r2b", "r2c"]

    # Non-UTF-8 YAML mapping file -> clean ValidationReport error (no crash)
    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_bytes(b"\xff\xfe: invalid")
    r_yaml = ValidationReport()
    assert load_contract_mapping_file(_make_doc("CTR-Y", ""), bad_yaml, "OpenAPI", r_yaml) is None
    assert r_yaml.broken_references

    # ISO-8859-1 WSDL parsed cleanly from XML bytes
    wsdl_file = tmp_path / "svc.wsdl"
    wsdl_file.write_bytes(
        b'<?xml version="1.0" encoding="ISO-8859-1"?>'
        b'<definitions xmlns="http://schemas.xmlsoap.org/wsdl/">'
        b'<portType name="Latin\xe9Port"><operation name="Ping"/></portType>'
        b"</definitions>"
    )
    r_wsdl = ValidationReport()
    verify_wsdl_contract(_make_doc("CTR-W", "## Operations\n- `Ping`\n"), wsdl_file, r_wsdl)
    assert not r_wsdl.broken_references and not r_wsdl.schema_errors

    # Non-UTF-8 Avro -> clean ValidationReport error
    bad_avsc = tmp_path / "bad.avsc"
    bad_avsc.write_bytes(b"\xff\xfe{}")
    r_avro = ValidationReport()
    verify_avro_contract(_make_doc("CTR-A", "- `Foo`\n"), bad_avsc, r_avro)
    assert r_avro.broken_references

    # check_forward_and_reverse_symbols: backticked (parenthetical) & fallback table
    r_sym = ValidationReport()
    check_forward_and_reverse_symbols(
        _make_doc("CTR-SYM", "## Operations\n| Item |\n| --- |\n| `GetOrder(id)` |\n"),
        "service.py",
        "## Operations\n| Item |\n| --- |\n| `GetOrder(id)` |\n",
        ["GetOrder"],
        entity_label="operation",
        table_header_re=r"\bmethod\b",
        fallback_table_header_re=r"\bitem\b",
        backtick_prefixes=("op",),
        report=r_sym,
    )
    assert not r_sym.broken_references, r_sym.broken_references

    # strip_c_comments: Rust nested block comments & nested JS/TS template literals
    rs_stripped = strip_c_comments("/* outer /* inner */ still comment */ pub fn ok() {}", is_rust=True)
    assert "still comment" not in rs_stripped
    assert "pub fn ok()" in rs_stripped

    ts_code = "const s = `outer ${`inner // keep`} // also keep`; // drop me"
    ts_stripped = strip_c_comments(ts_code)
    assert "inner // keep" in ts_stripped
    assert "also keep" in ts_stripped
    assert "drop me" not in ts_stripped


# =============================================================================
# Scope G — HTTP Extractors/Linker, AST Indexer Submodules, AST Diff
# =============================================================================


def test_http_expr_shorthand_binary_wildcard_cs_raw_and_py_triple_raw() -> None:
    """Scope G (http/expr.py): JS shorthand props, binary + leading {*}, C# 6-quote raw & empty raw, Python r'''...'''."""
    idx = AstGrepIndexer()

    # 1. JS/TS shorthand { baseURL, url } and binary + leading {*} stripping
    ts_src = (
        "const baseURL = '/api/v1';\n"
        "const url = '/orders';\n"
        "const client = axios.create({ baseURL });\n"
        "client.get(url);\n"
        "fetch(unknownHost + '/api/items');\n"
    )
    calls = _extract_polyglot_http_requests(idx, Path("client.ts"), ts_src)
    call_names = {c.name for c in calls}
    assert "GET /api/v1/orders" in call_names
    assert "GET /api/items" in call_names

    # 2. C# empty raw string vs real 6-quote raw string & Python raw triple quote
    assert _unquote_str_token('r"""hello""" + r"""world"""')[0] is None  # not merged into single literal
    assert _unquote_str_token('rf"""hello"""') == ("hello", True)
    assert _unquote_str_token('fr"""world"""') == ("world", True)

    cs_src = (
        "public class C {\n"
        '  const string Empty = """""" ?? "/fallback";\n'
        '  const string RealRaw = """"""/api/raw"""""";\n'
        "}\n"
    )
    cs_consts, _, _ = _collect_intra_file_url_env(cs_src, ".cs")
    assert cs_consts.get("RealRaw") == "/api/raw"
    raw_lit = '""""""/api/raw""""""'
    assert _skip_cs_verbatim_string(raw_lit, 0) == len(raw_lit)


def test_http_frameworks_nestjs_comment_fastapi_routers_cs_mapgroup_and_linker() -> None:
    """Scope G (frameworks.py & linker.py): NestJS comments, FastAPI router isolation, C# inline MapGroup + const + lowercase args, asymmetric linker."""
    idx = AstGrepIndexer()

    # 1. NestJS comment between decorators + namespaced @common.Controller
    nest_src = (
        "import * as common from '@nestjs/common';\n"
        "@common.Controller('orders')\n"
        "export class OrdersCtrl {\n"
        "  @UseGuards(JwtAuthGuard)\n"
        "  // important audit comment\n"
        "  @common.Get(':id')\n"
        "  getOne() {}\n"
        "}\n"
    )
    nest_eps = extract_http_endpoints_with_metadata(idx, Path("orders.controller.ts"), nest_src)
    assert len(nest_eps) == 1
    assert nest_eps[0].path == "/orders/{*}"
    assert nest_eps[0].auth_mode == "authorize"
    assert "JwtAuthGuard" in nest_eps[0].auth_policies

    # 2. FastAPI: unrelated sibling dotted routers MUST NOT cross-leak auth
    fa_src = (
        "from fastapi import APIRouter, Depends\n"
        "admin_ns.router = APIRouter(dependencies=[Depends(require_admin)])\n"
        "public_ns.router = APIRouter()\n"
        "@admin_ns.router.get('/admin')\n"
        "def admin_ep(): return {}\n"
        "@public_ns.router.get('/public')\n"
        "def public_ep(): return {}\n"
    )
    fa_eps = {(e.method, e.path): e for e in extract_http_endpoints_with_metadata(idx, Path("api.py"), fa_src)}
    assert fa_eps[("GET", "/admin")].auth_mode == "authorize"
    assert fa_eps[("GET", "/public")].auth_mode == "unannotated"

    # 3. C# Minimal API inline/chained MapGroup + const route + lowercase template:/policy:
    cs_src = (
        'const string ItemsRoute = "/items";\n'
        'app.MapGroup("/api").MapGroup("/v2").RequireAuthorization("AdminPolicy").MapGet(ItemsRoute, () => "ok");\n'
        "[ApiController]\n"
        '[Route(template: "api/ctrl")]\n'
        '[Authorize(policy: "CanRead")]\n'
        "public class MyController {\n"
        '  [HttpGet(template: "ping")]\n'
        '  public string Ping() => "ok";\n'
        "}\n"
    )
    cs_eps = {(e.method, e.path): e for e in extract_http_endpoints_with_metadata(idx, Path("Program.cs"), cs_src)}
    assert ("GET", "/api/v2/items") in cs_eps
    assert cs_eps[("GET", "/api/v2/items")].auth_mode == "authorize"
    assert "AdminPolicy" in cs_eps[("GET", "/api/v2/items")].auth_policies
    assert ("GET", "/api/ctrl/ping") in cs_eps
    assert cs_eps[("GET", "/api/ctrl/ping")].auth_mode == "authorize"
    assert "CanRead" in cs_eps[("GET", "/api/ctrl/ping")].auth_policies

    # 4. Linker: asymmetric wildcard match (client req_path vs server cand_path) & widened backtick route regex
    assert _route_segments_match("/api/items", "/api/{*}") is True
    assert _route_segments_match("/api/{*}", "/api/items") is False
    for sample in ("`GET /users/[id]`", "`GET /orders/<int:id>`", "`GET /items/{id?}`", "`GET /search?q=1`"):
        assert _HTTP_BACKTICK_ROUTE_RE.search(sample) is not None


def test_ast_constants_imports_php_preprocess_references_and_test_spans() -> None:
    """Scope G: AST constants, imports, PHP, preprocess, references, and test_spans fixes."""
    idx = AstGrepIndexer()

    # 1. constants.py: Python nested tuple unpacking, Ruby private_constant %i/delimited, Swift multi-binding
    py_consts = idx.extract_symbols(Path("a.py"), "(ALPHA, (BETA, GAMMA)) = (1, (2, 3))\n")
    assert {c.name for c in py_consts} >= {"ALPHA", "BETA", "GAMMA"}

    rb_consts = idx.extract_symbols(
        Path("m.rb"),
        'module M\n  PUB = 1\n  SECRET_A = 2\n  SECRET_B = 3\n  private_constant :"SECRET_A", %i[SECRET_B]\nend\n',
    )
    rb_names = {c.name for c in rb_consts}
    assert "PUB" in rb_names
    assert "SECRET_A" not in rb_names
    assert "SECRET_B" not in rb_names

    sw_v1 = "public let A: Int = 1, B: Int = 2\n"
    sw_v2 = 'public let A: Int = 1, B: String = "3"\n'
    sw_c1 = {c.name: c.signature for c in idx.extract_symbols(Path("s.swift"), sw_v1)}
    sw_c2 = {c.name: c.signature for c in idx.extract_symbols(Path("s.swift"), sw_v2)}
    assert sw_c1["A"] == sw_c2["A"]
    assert sw_c1["B"] != sw_c2["B"]

    # 2. imports.py: Rust #![cfg(test)] and nested #[cfg(test)], Kotlin comments/tab as, C# generic/global::, Ruby interpolated require
    rs_file_test = "#![cfg(test)]\nuse crate::only_tests;\n"
    assert idx.extract_imports("t.rs", rs_file_test) == []
    rs_nested_test = "use crate::prod;\nimpl Foo { #[cfg(test)] fn t() { use crate::test_helper; } }\n"
    rs_imps = idx.extract_imports("lib.rs", rs_nested_test)
    assert "crate::prod" in rs_imps and "crate::test_helper" not in rs_imps

    kt_imps = idx.extract_imports("App.kt", "import com.example.Foo\t/* alias */ as Bar\n")
    assert kt_imps == ["com.example.Foo"]

    cs_imps = idx.extract_imports("App.cs", "using MyList = global::System.Collections.Generic.List<string>;\n")
    assert any("System.Collections.Generic.List" in i for i in cs_imps)

    rb_imps = idx.extract_imports(
        "app.rb", 'require "real_lib"\nrequire "#{dynamic_mod}"\nrequire_relative File.join("a", "b")\n'
    )
    assert rb_imps == ["real_lib"]

    # 3. php.py: private promoted property in anon class, Pest chained line_end, namespace\ relative_name
    php_src = (
        "<?php\n"
        "namespace App;\n"
        "class Outer {\n"
        "  public function make() {\n"
        "    return new class {\n"
        "      public function __construct(private string $secret) {}\n"
        "    };\n"
        "  }\n"
        "}\n"
        "function run() { return new namespace\\Helper(); }\n"
        "class Sub extends namespace\\Base {}\n"
    )
    php_syms = extract_php_symbols("Outer.php", php_src)
    assert not any(s.name == "$secret" for s in php_syms)
    php_refs = extract_php_references("Outer.php", php_src)
    php_ref_names = {r.referenced_symbol for r in php_refs}
    assert "Helper" in php_ref_names
    assert "Base" in php_ref_names

    pest_src = "<?php\nit('chains', function () {\n  expect(1)->toBe(1);\n})->group('smoke');\n"
    pest_spans = extract_php_test_spans(pest_src)
    assert len(pest_spans) == 1
    assert pest_spans[0][2] == 4

    # 4. preprocess.py: interpolated identifiers across languages & multi-line /* ... */ context
    assert "SecretToken" in _collect_ast_non_comment_idents_optional("const s = `${SecretToken}`;", ".ts")
    assert "SecretToken" in _collect_ast_non_comment_idents_optional('s = f"{SecretToken}"', ".py")
    assert "SecretToken" in _collect_ast_non_comment_idents_optional('var s = $"{SecretToken}";', ".cs")
    ctx = _extract_preceding_context(["/*", "leading doc without stars", "*/", "function foo() {}"], 4)
    assert "leading doc without stars" in ctx

    # 5. references.py: JS field_definition, C# global::, Rust &'a T / &mut T
    js_refs = idx.extract_references("a.js", "class Box { prop = () => Helper(); }\n")
    assert any(r.caller_symbol == "Box.prop" and r.referenced_symbol == "Helper" for r in js_refs)
    cs_refs = idx.extract_references("a.cs", "class C { void M() { global::MyNs.Target.Run(); } }\n")
    assert any(r.referenced_symbol == "Run" for r in cs_refs)
    rs_refs = idx.extract_references("a.rs", "impl<'a> Trait for &'a mut Widget { fn go(&self) { helper(); } }\n")
    assert any(r.caller_symbol == "Widget.go" and r.referenced_symbol == "helper" for r in rs_refs)

    # 6. test_spans.py: class-level skip, suite/context, Kotlin = / C# => header termination, fixture blanking
    inv_p = "INV" + "-"
    inv_cls = f"{inv_p}CLASS-SKIP"
    inv_kt = f"{inv_p}KOTLIN-FIX"
    py_cls_skip = f"@pytest.mark.skip(reason='off')\nclass TestSkipped:\n    def test_one(self):\n        # {inv_cls}\n        assert True\n"
    assert iter_test_function_spans("tests/test_cls.py", py_cls_skip) == []
    fns_cls, file_toks_cls, _, _ = extract_test_file_cache_payload("tests/test_cls.py", py_cls_skip, ast_idx=idx)
    assert fns_cls == {}
    assert inv_cls not in file_toks_cls

    ts_suite = "suite('s', () => { it.skip('dead', () => {}); it('live', () => {}); });\n"
    _, active_t, all_t = scan_and_strip_ts_calls(ts_suite)
    assert "live" in active_t and "dead" not in active_t and "dead" in all_t

    assert (
        _has_function_level_fixture(f'fun testOne() =\n    // eidos:fixture\n    "{inv_kt}"\n', rel_path="T.kt") is True
    )
    assert (
        _has_function_level_fixture(f'void TestOne() =>\n    // eidos:fixture\n    "{inv_kt}";\n', rel_path="T.cs")
        is True
    )
    assert _fixture_slice_blank_target(
        "# top\ndef test_x():\n    # eidos:fixture\n    pass\n", is_rust=False
    ).startswith("def test_x")
    assert _fixture_slice_blank_target("/* a */\n/* eidos:fixture */\ndef test_y(): pass\n", is_rust=False).startswith(
        "/* eidos:fixture"
    )


def test_ast_diff_ts_const_rust_reexports_py_init_design_comments_and_php_define() -> None:
    """Scope G (ast_diff.py): TS export const value-only, Rust pub use */mod, Py __init__ method/try/alias/__all__, CSS/Vue comments, PHP define()."""
    # 1. TS/JS export const value-only change is non-structural
    assert (
        has_structural_changes("export const LIMIT: number = 10;\n", "export const LIMIT: number = 20;\n", "cfg.ts")[0]
        is False
    )

    # 2. Rust pub use wildcard, {self}, and pub mod changes are structural
    assert has_structural_changes("pub use crate::a::*;\n", "pub use crate::b::*;\n", "src/lib.rs")[0] is True
    assert (
        has_structural_changes("pub use crate::foo::{self, Bar};\n", "pub use crate::foo::{Bar};\n", "src/lib.rs")[0]
        is True
    )
    assert has_structural_changes("pub mod alpha;\n", "pub mod beta;\n", "src/lib.rs")[0] is True

    # 3. Python __init__.py: method does not shadow re-export; try/except, import as, __all__ private re-export
    init_src = (
        "from .m import Helper as PublicHelper\n"
        "from .priv import _secret\n"
        "try:\n"
        "    from .opt import OptionalSvc\n"
        "except ImportError:\n"
        "    pass\n"
        "class Box:\n"
        "    def PublicHelper(self): pass\n"
        "__all__ = ['PublicHelper', '_secret', 'OptionalSvc']\n"
    )
    bmap = boundary_symbol_map(init_src, "pkg/__init__.py")
    assert ("export", "", "PublicHelper") in bmap
    assert ("export", "", "_secret") in bmap
    assert ("export", "", "OptionalSvc") in bmap

    # 4. classify_design_changes: SCSS // comments, TSX/Vue/Svelte comments, quoted CSS '}', Vue < /* > */ >
    assert (
        classify_design_changes(":root { --c: red; }\n", "// --c: blue;\n:root { --c: red; }\n", "a.scss")[0]
        == "body_only"
    )
    assert (
        classify_design_changes(
            '.btn { content: "}"; --x: 1; }\n',
            '.btn { content: "}"; --x: 2; }\n',
            "a.css",
        )[0]
        == "token"
    )
    assert (
        classify_design_changes(
            "<script setup lang='ts'>\nconst props = defineProps<{ /* > */ label: string }>();\n</script>\n",
            "<script setup lang='ts'>\nconst props = defineProps<{ /* changed > */ label: string }>();\n</script>\n",
            "Btn.vue",
        )[0]
        == "body_only"
    )
    assert (
        classify_design_changes(
            "export interface BtnProps { label: string }\n",
            "// export interface FakeProps { x: number }\nexport interface BtnProps { label: string }\n",
            "Btn.tsx",
        )[0]
        == "body_only"
    )

    # 5. PHP define() with 'constant_name:' inside string value
    assert (
        has_structural_changes(
            "<?php define('MSG', 'constant_name: old');\n",
            "<?php define('MSG', 'constant_name: new');\n",
            "cfg.php",
        )[0]
        is False
    )


def test_stage3_additional_edge_branches(tmp_path: Path) -> None:
    """Cover remaining Scope E/F/G edge branches for >=94% diff-line coverage."""
    idx = AstGrepIndexer()

    # 1. schema.py: valid Avro schema (record, dotted name, enum, array items, map values, union) + complex strip_c_comments
    avsc = tmp_path / "order.avsc"
    avsc.write_text(
        '{"type":"record","name":"Order","namespace":"com.acme","fields":['
        '{"name":"id","type":"string"},'
        '{"name":"status","type":{"type":"enum","name":"com.acme.Status","symbols":["NEW","PAID"]}},'
        '{"name":"tags","type":{"type":"array","items":{"type":"record","name":"Tag","fields":[{"name":"k","type":"string"}]}}},'
        '{"name":"meta","type":{"type":"map","values":"string"}},'
        '{"name":"opt","type":["null","string"]}'
        "]}\n",
        encoding="utf-8",
    )
    r_av = ValidationReport()
    verify_avro_contract(
        _make_doc(
            "CTR-AVRO-OK",
            "## Schema\n- `Order`\n- `Status`\n- `Tag`\n- `id`\n- `status`\n- `tags`\n- `k`\n- `meta`\n- `opt`\n",
        ),
        avsc,
        r_av,
    )
    assert not r_av.broken_references, r_av.broken_references

    complex_ts = (
        '/* block\ncomment */\nconst s = `a ${fn("x\\"y", \'z\') + {k: 1} + \\n + `inner // keep`} // end`; // trailing'
    )
    stripped_ts = strip_c_comments(complex_ts)
    assert "block" not in stripped_ts
    assert "trailing" not in stripped_ts
    assert "inner // keep" in stripped_ts

    # 2. ast_diff.py: Py __init__ import statement + Rust nested pub use wildcard / restricted pub mod + CSS/HTML/Vue comments
    py_init = "import pkg.sub as sub_alias\nimport plain_pkg\n__all__ = ['sub_alias', 'plain_pkg']\n"
    py_bmap = boundary_symbol_map(py_init, "pkg/__init__.py")
    assert ("export", "", "sub_alias") in py_bmap
    assert ("export", "", "plain_pkg") in py_bmap

    rs_lib = "pub use crate::sub::{nested::*, self};\nmod priv_mod { pub mod hidden_mod; }\n"
    rs_bmap = boundary_symbol_map(rs_lib, "src/lib.rs")
    assert ("export", "", "crate::sub::nested::*") in rs_bmap
    assert ("export", "", "hidden_mod") not in rs_bmap

    assert (
        classify_design_changes(
            '.x { content: "a\\"b"; /* old */ --t: 1; } // tail',
            '.x { content: "a\\"b"; /* new */ --t: 1; } // tail2',
            "a.scss",
        )[0]
        == "body_only"
    )
    assert (
        classify_design_changes(
            "<!-- old --><button data-testid='ok'>A</button>",
            "<!-- new --><button data-testid='ok'>A</button>",
            "page.html",
        )[0]
        == "body_only"
    )
    assert (
        classify_design_changes(
            "<template><!-- a --><div/></template><script setup lang='ts'>\nconst p = defineProps<{\n // line >\n x: string }>();\n</script>",
            "<template><!-- b --><div/></template><script setup lang='ts'>\nconst p = defineProps<{\n // line2 >\n x: string }>();\n</script>",
            "Card.vue",
        )[0]
        == "body_only"
    )

    # 3. parity.py: bare wildcards, JSON Schema dependentSchemas/if/then/else, REST HTTP inline & contrast, AsyncAPI/JSON-RPC contrast
    validator = ContractParityValidator()
    rest_routes = validator._extract_documented_rest_http_routes(
        "## Endpoints\n"
        "| Method | Path |\n"
        "| --- | --- |\n"
        "| GET | `/assets/*/info` |\n"
        "| `GET / POST` | `/orders` |\n\n"
        "- Call `GET /health` instead of `GET /legacy`.\n"
        "- Wildcard `GET /files/...` rather than `GET /old`.\n"
    )
    assert ("GET", "/health") in rest_routes
    assert ("GET", "/legacy") not in rest_routes
    assert ("GET", "/old") not in rest_routes

    js_dep = tmp_path / "dep.json"
    js_dep.write_text(
        '{"type":"object","properties":{"a":{"type":"string"}},"dependentSchemas":{"a":{"properties":{"b":{"type":"string"}}}},'
        '"if":{"properties":{"a":{"const":"x"}}},"then":{"properties":{"c":{"type":"string"}}},"else":{"properties":{"d":{"type":"string"}}}}\n',
        encoding="utf-8",
    )
    r_js = ValidationReport()
    validator._verify_json_schema_contract(
        _make_doc("CTR-DEP", "## Schema\n| Field |\n| --- |\n| `a` |\n| `b` |\n| `c` |\n| `d` |\n"),
        js_dep,
        r_js,
    )
    assert not r_js.broken_references, r_js.broken_references

    # 4. test_spans.py: _fixture_slice_blank_target edge shapes & C# class-level [Ignore]
    inv_p = "INV" + "-"
    assert _fixture_slice_blank_target("", is_rust=False) == ""
    assert _fixture_slice_blank_target("/* line1\n * line2\n */\n\ndef test_f(): pass\n", is_rust=False).startswith(
        "def test_f"
    )
    assert _fixture_slice_blank_target("/* inline */ function f() {}\n", is_rust=False).startswith("/* inline */")
    cs_skip = (
        f"[Ignore]\npublic class IgnoredSuite {{\n  [Test]\n  public void TestSkip() {{ /* {inv_p}CS-SKIP */ }}\n}}\n"
    )
    cs_fns, cs_toks, _, _ = extract_test_file_cache_payload("tests/SkippedTests.cs", cs_skip, ast_idx=idx)
    assert cs_fns == {}
    assert f"{inv_p}CS-SKIP" not in cs_toks

    # 5. references.py: Rust generic impl Trait for &'a mut Wrapper<T>
    rs_gen_refs = idx.extract_references("g.rs", "impl<'a, T> Trait for &'a mut Wrapper<T> { fn go(&self) {} }\n")
    assert any(r.caller_symbol == "Wrapper" and r.referenced_symbol == "Trait" for r in rs_gen_refs)

    # 6. frameworks.py & expr.py: C# AllowAnonymous MapGroup + multiline raw string + Python escaped triple quote + JS helper wildcard
    cs_anon = 'app.MapGroup("/pub").AllowAnonymous().MapGet("/health", () => "ok");\n'
    cs_anon_eps = {(e.method, e.path): e for e in extract_http_endpoints_with_metadata(idx, Path("P.cs"), cs_anon)}
    assert cs_anon_eps[("GET", "/pub/health")].auth_mode == "allow_anonymous"

    assert _unquote_str_token('"""a\\"b"""') == ('a\\"b', False)
    cs_multi_raw = 'public class M { const string R = """\n/api/multi\n"""; }\n'
    cs_m_consts, _, _ = _collect_intra_file_url_env(cs_multi_raw, ".cs")
    assert "/api/multi" in (cs_m_consts.get("R") or "")

    js_helper = "const apiUrl = (p: string) => `${baseHost}/v1/${p}`;\nfetch(apiUrl('users'));\n"
    js_calls = _extract_polyglot_http_requests(idx, Path("h.ts"), js_helper)
    assert any(c.name == "GET /v1/users" for c in js_calls)

    # 7. generator.py: non-dict entry inside decisions list
    eidos_dir = tmp_path / "eidos_dec"
    (eidos_dir / "architecture" / "components").mkdir(parents=True)
    (eidos_dir / "architecture" / "components" / "c.md").write_text(
        "---\nid: CMP-D\ntype: architecture/component\ntitle: D\ndecisions:\n  - just-a-string\n---\n# D\n",
        encoding="utf-8",
    )
    assert get_portal_data(eidos_dir)["decisions"] == []
