"""Tests for remote index snapshot pull/auto-seed, public_surface_cache sha256 warm-start, --model-dir, remote /v1/embed, and stdio embed-worker (DLT-2026-244)."""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import orjson
import pytest
from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.storage import (
    EMBEDDING_SCHEMA_VERSION,
    SCHEMA_VERSION,
    ensure_cache_schema,
    load_public_surface_cache,
    open_cache_connection,
    save_public_surface_cache,
)
from eidos.core.index.remote import (
    RemoteIndexError,
    _decompress_snapshot_bounded,
    _NoCrossOriginAuthRedirectHandler,
    _validate_http_url,
    _verify_sqlite_snapshot,
    maybe_auto_seed_remote_snapshot,
    parse_git_remote_slug,
    pull_remote_index_snapshot,
    resolve_remote_index_token,
    resolve_remote_repo_id,
)
from eidos.core.index.semantic import (
    HARRIER_EMBEDDING_DIM,
    _refresh_stale_embeddings_for_query,
    encode_semantic_query,
    encode_texts_remote,
    get_semantic_engine,
    get_semantic_index_status,
    pack_embedding_f32,
    resolve_remote_embed_settings,
    resolve_semantic_model_dir,
    run_embed_worker_stdio,
    setup_semantic_model,
    sync_spec_embeddings,
)
from eidos.core.lifecycle.memory.overlaps import (
    _audit_overlaps_for_active_memories,
    _dot_vectors,
    _normalize_vector_tuple,
    _scan_precomputed_semantic_overlaps,
)
from eidos.core.spec.surface_validator import (
    PUBLIC_SURFACE_EXTRACTOR_VERSION,
    PublicSurfaceValidator,
)
from eidos.core.workspace.config import load_repo_config, load_repo_config_with_errors, validate_config_data

runner = CliRunner()


class _FakeHTTPResponse:
    """Minimal urllib response context manager for deterministic offline HTTP testing."""

    def __init__(self, body: bytes, headers: dict[str, str] | None = None, status: int = 200) -> None:
        self._buf = io.BytesIO(body)
        self.headers = headers or {}
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *_: Any) -> None:
        self._buf.close()


def _make_minimal_repo(root: Path, *, with_git_remote: str | None = None) -> Path:
    eidos_dir = root / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "memory").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-DEMO\ntitle: Demo\nstatus: active\n---\n# Demo\n",
        encoding="utf-8",
    )
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / "app.py").write_text("def greet(name: str) -> str:\n    return f'hi {name}'\n", encoding="utf-8")
    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: library\nruntime: Python\nsource_path: src\n---\n# App\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "greeter.md").write_text(
        "---\ntype: tech/component\nid: CMP-GREETER\ntitle: Greeter\ncontainer: CNT-APP\nstatus: active\nsource_path: src/app.py\n---\n# Greeter\n\n## Public Surface\n- `greet(name: str) -> str`\n",
        encoding="utf-8",
    )
    if with_git_remote:
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "remote", "add", "origin", with_git_remote], cwd=root, check=True)
    return eidos_dir


def _build_real_snapshot_bytes(src_root: Path, *, encoding: str = "gzip") -> tuple[bytes, str, str, bytes]:
    """Build a real synced Eidos SQLite index.db and compress it."""
    eidos_dir = src_root / "eidos"
    idx = ArchitecturalIndex(repo_root=src_root, eidos_dir=eidos_dir)
    idx.sync(force=True)
    db_path = eidos_dir / ".cache" / "index.db"
    # Also persist public_surface_cache with sha256
    validator = PublicSurfaceValidator()
    validator._extract_cached_public_surface_symbols(src_root / "src" / "app.py")
    PublicSurfaceValidator.flush_persistent_cache(db_path)
    idx.close()

    raw_db = db_path.read_bytes()
    uncompressed_sha = hashlib.sha256(raw_db).hexdigest()
    if encoding == "zstd":
        from compression import zstd

        wire = zstd.compress(raw_db)
    else:
        wire = gzip.compress(raw_db)
    wire_sha = hashlib.sha256(wire).hexdigest()
    return wire, wire_sha, uncompressed_sha, raw_db


def _make_unit_blob(seed: float = 1.0, dim: int = HARRIER_EMBEDDING_DIM) -> bytes:
    vec = [0.0] * dim
    vec[0] = seed
    vec[1] = 0.25
    return pack_embedding_f32(vec)


def test_remote_snapshot_pull_auto_seed_and_surface_sha256_warm_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """INV-REMOTE-INDEX-SNAPSHOT-PULL-AND-SEED: verify remote pull, auto-seed, SHA-256/schema validation, redirect stripping, and public_surface_cache sha256 warm-start."""
    # 1. Config schema & env precedence validation
    errs = validate_config_data(
        {
            "version": 1,
            "context": {
                "index": {"remote_url": "https://index.internal", "repo_id": 7, "auto_seed": True},
                "semantic": {"remote_embed_url": "https://index.internal/v1/embed", "remote_embed_docs": True},
            },
        }
    )
    assert errs == []
    bad_errs = validate_config_data(
        {
            "version": 1,
            "context": {
                "index": {"remote_url": "https://user:pass@index.internal"},
                "semantic": {"remote_embed_url": "ftp://bad.example/embed"},
            },
        }
    )
    assert len(bad_errs) >= 2

    # 2. Build a real snapshot from repo_a
    repo_a = tmp_path / "repo_a"
    _make_minimal_repo(repo_a)
    preferred_enc = "zstd" if sys.version_info >= (3, 14) else "gzip"
    wire_bytes, wire_sha, raw_sha, _raw_db = _build_real_snapshot_bytes(repo_a, encoding=preferred_enc)

    # 3. Pull snapshot into fresh repo_b using GET /v1/repos origin-slug discovery
    repo_b = tmp_path / "repo_b"
    eidos_b = _make_minimal_repo(repo_b, with_git_remote="git@github.com:Acme/Demo-Repo.git")
    seen_requests: list[tuple[str, str | None]] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float = 10.0) -> _FakeHTTPResponse:
        seen_requests.append((req.full_url, req.get_header("Authorization")))
        if req.full_url.endswith("/v1/repos"):
            return _FakeHTTPResponse(
                orjson.dumps({"items": [{"repo_id": 42, "slug": "acme/demo-repo"}]}),
                headers={"Content-Type": "application/json"},
            )
        assert "/v1/repos/42/index-snapshot?" in req.full_url
        return _FakeHTTPResponse(
            wire_bytes,
            headers={
                "X-Eidos-Snapshot-Encoding": preferred_enc,
                "X-Eidos-Snapshot-Sha256": raw_sha,
                "X-Eidos-Snapshot-Wire-Sha256": wire_sha,
                "X-Eidos-Commit-Sha": "abcdef123456",
            },
        )

    res = pull_remote_index_snapshot(
        eidos_b,
        repo_root=repo_b,
        remote_url="https://index.example.com/",
        env={"EIDOS_FACTORY_INDEX_TOKEN": "read-secret"},
        urlopen_fn=fake_urlopen,
    )
    assert res["pulled"] is True
    assert res["up_to_date"] is False
    assert res["repo_id"] == 42
    assert res["commit_sha"] == "abcdef123456"
    assert res["schema_version"] == SCHEMA_VERSION
    assert res["embedding_schema_version"] == EMBEDDING_SCHEMA_VERSION
    assert seen_requests[0][1] == "Bearer read-secret"
    assert (eidos_b / ".cache" / "index.db").is_file()

    # Second pull without --force sees identical SHA-256 and skips swap cleanly
    res_again = pull_remote_index_snapshot(
        eidos_b,
        repo_root=repo_b,
        remote_url="https://index.example.com",
        repo_id=42,
        env={"EIDOS_INDEX_REMOTE_TOKEN": "read-secret"},
        urlopen_fn=fake_urlopen,
    )
    assert res_again["pulled"] is False
    assert res_again["up_to_date"] is True

    # 4. Verify public_surface_cache sha256 warm-start in repo_b (DIFFERENT root path & mtime!)
    app_b = repo_b / "src" / "app.py"
    PublicSurfaceValidator._PUBLIC_SURFACE_SYMBOL_CACHE.clear()
    PublicSurfaceValidator._PUBLIC_SURFACE_SHA_CACHE.clear()
    validator_b = PublicSurfaceValidator()
    loaded_rows = PublicSurfaceValidator.hydrate_persistent_cache(eidos_b / ".cache" / "index.db")
    assert loaded_rows >= 1
    import ast as _ast

    parse_calls = 0
    orig_ast_parse = _ast.parse

    def spy_ast_parse(*args: Any, **kwargs: Any) -> Any:
        nonlocal parse_calls
        parse_calls += 1
        return orig_ast_parse(*args, **kwargs)

    monkeypatch.setattr(_ast, "parse", spy_ast_parse)
    syms = validator_b._extract_cached_public_surface_symbols(app_b)
    assert "greet" in syms[0]
    assert parse_calls == 0, "Expected sha256 public_surface_cache warm-start hit without AST re-parse!"

    # 5. Cold auto-seed on fresh repo_c via ArchitecturalIndex._init_db + offline fail-open on repo_d
    repo_c = tmp_path / "repo_c"
    eidos_c = _make_minimal_repo(repo_c)
    (eidos_c / "eidos.yaml").write_text(
        "version: 1\ncontext:\n  index:\n    remote_url: https://index.example.com\n    repo_id: 42\n    auto_seed: true\n",
        encoding="utf-8",
    )
    seeded = maybe_auto_seed_remote_snapshot(
        eidos_c,
        eidos_c / ".cache" / "index.db",
        repo_root=repo_c,
        urlopen_fn=fake_urlopen,
    )
    assert seeded is True
    # Already exists -> returns False immediately
    assert maybe_auto_seed_remote_snapshot(eidos_c, eidos_c / ".cache" / "index.db", urlopen_fn=fake_urlopen) is False

    # Fail-open when offline
    repo_d = tmp_path / "repo_d"
    eidos_d = _make_minimal_repo(repo_d)
    (eidos_d / "eidos.yaml").write_text(
        "version: 1\ncontext:\n  index:\n    remote_url: https://unreachable.invalid\n    repo_id: 42\n    auto_seed: true\n",
        encoding="utf-8",
    )

    def fail_urlopen(*_a: Any, **_kw: Any) -> Any:
        raise urllib.error.URLError("offline")

    assert (
        maybe_auto_seed_remote_snapshot(
            eidos_d,
            eidos_d / ".cache" / "index.db",
            repo_root=repo_d,
            urlopen_fn=fail_urlopen,
        )
        is False
    )
    # Local ArchitecturalIndex still initializes cleanly offline!
    monkeypatch.setattr(
        "eidos.core.index.remote.pull_remote_index_snapshot",
        lambda *a, **k: (_ for _ in ()).throw(RemoteIndexError("offline")),
    )
    idx_d = ArchitecturalIndex(repo_root=repo_d, eidos_dir=eidos_d)
    idx_d.sync(force=True)
    assert idx_d.get_entities()
    idx_d.close()

    # 6. Cross-origin redirect handler strips Authorization header and blocks non-HTTP schemes
    handler = _NoCrossOriginAuthRedirectHandler()
    orig_req = urllib.request.Request(
        "https://index.internal/v1/repos/1/index-snapshot", headers={"Authorization": "Bearer secret"}
    )
    same_origin = handler.redirect_request(orig_req, None, 302, "Found", {}, "https://index.internal/other")
    assert same_origin is not None and same_origin.get_header("Authorization") == "Bearer secret"
    cross_origin = handler.redirect_request(orig_req, None, 302, "Found", {}, "https://cdn.example.com/blob")
    assert cross_origin is not None and cross_origin.get_header("Authorization") is None
    with pytest.raises(RemoteIndexError):
        handler.redirect_request(orig_req, None, 302, "Found", {}, "file:///etc/passwd")


def test_remote_snapshot_edge_cases_and_cli_pull(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Exercise error branches in remote.py (gzip/zstd, bad sha, bomb cap, corrupt sqlite, CLI pull)."""
    assert parse_git_remote_slug("https://github.com/Org/Sub/Repo.git") == "org/sub/repo"
    assert parse_git_remote_slug("git@gitlab.com:group/sub/proj.git") == "group/sub/proj"
    assert parse_git_remote_slug("invalid") is None
    assert parse_git_remote_slug("") is None
    assert parse_git_remote_slug("https://github.com/onlyone") is None
    assert (
        resolve_remote_index_token({"EIDOS_INDEX_REMOTE_TOKEN": "tok1", "EIDOS_FACTORY_INDEX_TOKEN": "tok2"}) == "tok1"
    )
    assert resolve_remote_index_token({}) == ""

    with pytest.raises(RemoteIndexError):
        _validate_http_url("ftp://example.com")
    with pytest.raises(RemoteIndexError):
        _validate_http_url("https://u:p@example.com")

    # resolve_remote_repo_id validation & error branches
    with pytest.raises(RemoteIndexError):
        resolve_remote_repo_id("https://x", repo_root=tmp_path, configured_repo_id=0)
    assert resolve_remote_repo_id("https://x", repo_root=tmp_path, configured_repo_id=5) == 5
    # Non-git directory -> returns None
    assert resolve_remote_repo_id("https://x", repo_root=tmp_path) is None

    git_repo = tmp_path / "git_slug"
    eidos_dir = _make_minimal_repo(git_repo, with_git_remote="https://github.com/Acme/App.git")
    with pytest.raises(RemoteIndexError):
        resolve_remote_repo_id(
            "https://x", repo_root=git_repo, urlopen_fn=lambda *a, **k: _FakeHTTPResponse(b"not-json")
        )
    assert (
        resolve_remote_repo_id(
            "https://x", repo_root=git_repo, urlopen_fn=lambda *a, **k: _FakeHTTPResponse(b'{"items": "bad"}')
        )
        is None
    )
    assert (
        resolve_remote_repo_id(
            "https://x",
            repo_root=git_repo,
            urlopen_fn=lambda *a, **k: _FakeHTTPResponse(
                orjson.dumps({"items": ["skip", {"slug": "other/repo", "id": 1}]})
            ),
        )
        is None
    )

    # Decompression bomb, bad gzip, unsupported encoding
    gz_small = gzip.compress(b"A" * 2048)
    with pytest.raises(RemoteIndexError, match="exceeds limit"):
        _decompress_snapshot_bounded(gz_small, encoding="gzip", max_bytes=100)
    with pytest.raises(RemoteIndexError, match="Failed to decompress gzip"):
        _decompress_snapshot_bounded(b"not gzip", encoding="gzip", max_bytes=10000)
    with pytest.raises(RemoteIndexError, match="Unsupported snapshot encoding"):
        _decompress_snapshot_bounded(gz_small, encoding="brotli", max_bytes=10000)
    if sys.version_info >= (3, 14):
        with pytest.raises(RemoteIndexError, match="Failed to decompress zstd"):
            _decompress_snapshot_bounded(b"not zstd", encoding="zstd", max_bytes=10000)

    # SQLite verification error branches
    not_sqlite = tmp_path / "not_sqlite.db"
    not_sqlite.write_bytes(b"not a sqlite db at all")
    with pytest.raises(RemoteIndexError):
        _verify_sqlite_snapshot(not_sqlite)

    bad_meta_db = tmp_path / "bad_meta.db"
    c = sqlite3.connect(bad_meta_db)
    c.execute("CREATE TABLE entities (id TEXT PRIMARY KEY);")
    c.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT);")
    c.commit()
    c.close()
    with pytest.raises(RemoteIndexError, match="missing metadata"):
        _verify_sqlite_snapshot(bad_meta_db)

    bad_schema_db = tmp_path / "bad_schema.db"
    c = sqlite3.connect(bad_schema_db)
    c.execute("CREATE TABLE entities (id TEXT PRIMARY KEY);")
    c.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT);")
    c.execute("INSERT INTO metadata VALUES ('schema_version', '0.0.1'), ('embedding_schema_ver', '999');")
    c.commit()
    c.close()
    with pytest.raises(RemoteIndexError, match="Incompatible snapshot schema"):
        _verify_sqlite_snapshot(bad_schema_db)

    no_entities_db = tmp_path / "no_entities.db"
    c = sqlite3.connect(no_entities_db)
    c.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT);")
    c.execute(
        "INSERT INTO metadata VALUES ('schema_version', ?), ('embedding_schema_ver', ?);",
        (SCHEMA_VERSION, EMBEDDING_SCHEMA_VERSION),
    )
    c.commit()
    c.close()
    with pytest.raises(RemoteIndexError, match="missing the 'entities' table"):
        _verify_sqlite_snapshot(no_entities_db)

    # pull_remote_index_snapshot error checks
    with pytest.raises(RemoteIndexError, match="No remote index URL"):
        pull_remote_index_snapshot(eidos_dir, repo_root=git_repo, env={})
    with pytest.raises(RemoteIndexError, match="Invalid snapshot sha"):
        pull_remote_index_snapshot(eidos_dir, repo_root=git_repo, remote_url="https://x", repo_id=1, sha="bad sha!")

    # Wire SHA mismatch, missing uncompressed SHA header, uncompressed SHA mismatch, HTTP error, size limit
    gz_payload = gzip.compress(b"hello")
    with pytest.raises(RemoteIndexError, match="Wire SHA-256 mismatch"):
        pull_remote_index_snapshot(
            eidos_dir,
            repo_root=git_repo,
            remote_url="https://x",
            repo_id=1,
            urlopen_fn=lambda *a, **k: _FakeHTTPResponse(
                gz_payload,
                headers={
                    "X-Eidos-Snapshot-Wire-Sha256": "0" * 64,
                    "X-Eidos-Snapshot-Sha256": hashlib.sha256(b"hello").hexdigest(),
                },
            ),
        )
    with pytest.raises(RemoteIndexError, match="missing valid X-Eidos-Snapshot-Sha256"):
        pull_remote_index_snapshot(
            eidos_dir,
            repo_root=git_repo,
            remote_url="https://x",
            repo_id=1,
            urlopen_fn=lambda *a, **k: _FakeHTTPResponse(gz_payload, headers={}),
        )
    with pytest.raises(RemoteIndexError, match="Uncompressed snapshot SHA-256 mismatch"):
        pull_remote_index_snapshot(
            eidos_dir,
            repo_root=git_repo,
            remote_url="https://x",
            repo_id=1,
            urlopen_fn=lambda *a, **k: _FakeHTTPResponse(
                gz_payload,
                headers={"X-Eidos-Snapshot-Encoding": "gzip", "X-Eidos-Snapshot-Sha256": "a" * 64},
            ),
        )
    with pytest.raises(RemoteIndexError, match="Compressed snapshot exceeds limit"):
        pull_remote_index_snapshot(
            eidos_dir,
            repo_root=git_repo,
            remote_url="https://x",
            repo_id=1,
            max_uncompressed_bytes=2,
            urlopen_fn=lambda *a, **k: _FakeHTTPResponse(gz_payload, headers={"X-Eidos-Snapshot-Sha256": "a" * 64}),
        )
    with pytest.raises(RemoteIndexError, match="HTTP 404"):
        pull_remote_index_snapshot(
            eidos_dir,
            repo_root=git_repo,
            remote_url="https://x",
            repo_id=1,
            urlopen_fn=lambda *a, **k: (_ for _ in ()).throw(
                urllib.error.HTTPError("https://x", 404, "Not Found", {}, None)
            ),
        )

    # CLI `eidos index pull` (JSON + Rich + up_to_date + failure)
    snap_repo = tmp_path / "cli_snap_src"
    _make_minimal_repo(snap_repo)
    wire, _wsha, rsha, _ = _build_real_snapshot_bytes(snap_repo, encoding="gzip")

    cli_repo = tmp_path / "cli_pull_dst"
    cli_eidos = _make_minimal_repo(cli_repo)
    monkeypatch.setattr(
        "eidos.core.index.remote.pull_remote_index_snapshot",
        lambda *a, **k: {
            "pulled": True,
            "up_to_date": False,
            "repo_id": 1,
            "commit_sha": "deadbeef",
            "encoding": "gzip",
            "wire_bytes": len(wire),
            "uncompressed_bytes": 4096,
            "sha256": rsha,
            "schema_version": SCHEMA_VERSION,
            "embedding_schema_version": EMBEDDING_SCHEMA_VERSION,
            "db_path": str(cli_eidos / ".cache" / "index.db"),
        },
    )
    res_json = runner.invoke(
        app,
        ["index", "pull", "--remote-url", "https://idx.test", "--repo-id", "1", "--path", str(cli_eidos), "--json"],
    )
    assert res_json.exit_code == 0, res_json.stdout
    assert orjson.loads(res_json.stdout)["pulled"] is True

    res_rich = runner.invoke(
        app,
        ["index", "pull", "--remote-url", "https://idx.test", "--repo-id", "1", "--path", str(cli_eidos)],
    )
    assert res_rich.exit_code == 0, res_rich.stdout
    assert "Pulled remote index snapshot" in res_rich.stdout

    monkeypatch.setattr(
        "eidos.core.index.remote.pull_remote_index_snapshot",
        lambda *a, **k: {
            "pulled": False,
            "up_to_date": True,
            "repo_id": 1,
            "commit_sha": "deadbeef",
            "encoding": "gzip",
            "wire_bytes": len(wire),
            "uncompressed_bytes": 4096,
            "sha256": rsha,
            "schema_version": SCHEMA_VERSION,
            "embedding_schema_version": EMBEDDING_SCHEMA_VERSION,
            "db_path": str(cli_eidos / ".cache" / "index.db"),
        },
    )
    res_up = runner.invoke(app, ["index", "pull", "--path", str(cli_eidos)])
    assert res_up.exit_code == 0 and "already up to date" in res_up.stdout

    monkeypatch.setattr(
        "eidos.core.index.remote.pull_remote_index_snapshot",
        lambda *a, **k: (_ for _ in ()).throw(RemoteIndexError("boom")),
    )
    res_err = runner.invoke(app, ["index", "pull", "--path", str(cli_eidos), "--json"])
    assert res_err.exit_code == 1


def test_remote_embed_client_model_dir_and_stdio_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """INV-REMOTE-EMBED-CLIENT-AND-WORKER: verify --model-dir / EIDOS_SEMANTIC_MODEL_DIR, stdio embed-worker, remote /v1/embed query & doc sync with BM25 fallback, and memory overlap remote/stdlib cosine."""
    repo = tmp_path / "sem_repo"
    eidos_dir = _make_minimal_repo(repo)

    # 1. --model-dir > EIDOS_SEMANTIC_MODEL_DIR > repo cache precedence
    env_dir = tmp_path / "env_models"
    explicit_dir = tmp_path / "explicit_models"
    monkeypatch.setenv("EIDOS_SEMANTIC_MODEL_DIR", str(env_dir))
    assert resolve_semantic_model_dir(eidos_dir) == env_dir.resolve()
    assert resolve_semantic_model_dir(eidos_dir, model_dir=explicit_dir) == explicit_dir.resolve()
    monkeypatch.delenv("EIDOS_SEMANTIC_MODEL_DIR", raising=False)
    assert resolve_semantic_model_dir(eidos_dir).name == "harrier-oss-v1-0.6b"

    # setup_semantic_model honors explicit model_dir outside eidos/.cache/models without touching parent .gitignore
    custom_dir = tmp_path / "shared_models"
    fake_bytes = b"model-payload"
    fake_sha = hashlib.sha256(fake_bytes).hexdigest()
    manifest = {
        "config.json": (len(fake_bytes), fake_sha),
        "tokenizer.json": (len(fake_bytes), fake_sha),
        "tokenizer_config.json": (len(fake_bytes), fake_sha),
        "onnx/model_quantized.onnx": (len(fake_bytes), fake_sha),
        "onnx/model_quantized.onnx_data": (len(fake_bytes), fake_sha),
    }
    monkeypatch.setattr(
        "eidos.core.index.semantic.model._open_artifact_url",
        lambda req, timeout=60: _FakeHTTPResponse(fake_bytes, headers={"Content-Length": str(len(fake_bytes))}),
    )
    setup_res = setup_semantic_model(
        eidos_dir,
        variant="quantized",
        base_url="https://mirror.example/harrier",
        expected_manifest=manifest,
        model_dir=custom_dir,
    )
    assert Path(setup_res["model_dir"]) == custom_dir.resolve()
    assert (custom_dir / "tokenizer.json").is_file()
    with monkeypatch.context() as mp:
        mp.setattr("eidos.core.index.semantic.is_semantic_runtime_available", lambda: {"available": True})
        mp.setattr("eidos.core.index.semantic.model.is_semantic_runtime_available", lambda: {"available": True})
        eng = get_semantic_engine(eidos_dir, model_dir=custom_dir)
    assert eng is not None and eng.model_dir == custom_dir.resolve()

    # 2. Persistent stdio `embed-worker` protocol (health, embed, errors, shutdown)
    unit_blob = _make_unit_blob(1.0)

    class _FakeEngine:
        def encode_texts(self, texts: list[str], is_query: bool = False) -> list[bytes]:
            if texts == ["explode"]:
                raise RuntimeError("onnx boom")
            return [_make_unit_blob(2.0 if is_query else 1.0) for _ in texts]

    stdin_buf = io.StringIO(
        "\n".join(
            [
                "",
                "not-json",
                "[]",
                orjson.dumps({"id": "h1", "op": "health"}).decode(),
                orjson.dumps({"id": "e1", "texts": ["hello world"], "is_query": True}).decode(),
                orjson.dumps({"id": "bad1", "texts": []}).decode(),
                orjson.dumps({"id": "boom1", "texts": ["explode"]}).decode(),
                orjson.dumps({"id": "bye", "op": "shutdown"}).decode(),
            ]
        )
        + "\n"
    )
    stdout_buf = io.StringIO()
    rc = run_embed_worker_stdio(stdin=stdin_buf, stdout=stdout_buf, engine=_FakeEngine())
    assert rc == 0
    lines = [orjson.loads(line) for line in stdout_buf.getvalue().splitlines() if line.strip()]
    assert lines[0]["ready"] is True
    assert lines[0]["embedding_dim"] == HARRIER_EMBEDDING_DIM
    assert lines[1]["error"] == "Invalid JSON request."
    assert lines[2]["error"] == "Request must be a JSON object."
    assert lines[3]["id"] == "h1" and lines[3]["ok"] is True
    assert lines[4]["id"] == "e1" and len(base64.b64decode(lines[4]["embeddings_b64"][0])) == HARRIER_EMBEDDING_DIM * 4
    assert lines[5]["id"] == "bad1" and "error" in lines[5]
    assert lines[6]["id"] == "boom1" and "onnx boom" in lines[6]["error"]
    assert lines[7]["id"] == "bye" and lines[7]["ok"] is True

    # Worker startup error when runtime unavailable or model artifacts missing
    out_no_rt = io.StringIO()
    monkeypatch.setattr("eidos.core.index.semantic.worker.is_semantic_runtime_available", lambda: {"available": False})
    assert run_embed_worker_stdio(stdin=io.StringIO(""), stdout=out_no_rt) == 1
    assert orjson.loads(out_no_rt.getvalue())["ready"] is False

    out_no_model = io.StringIO()
    monkeypatch.setattr("eidos.core.index.semantic.worker.is_semantic_runtime_available", lambda: {"available": True})
    assert run_embed_worker_stdio(model_dir=tmp_path / "empty_models", stdin=io.StringIO(""), stdout=out_no_model) == 1
    assert orjson.loads(out_no_model.getvalue())["ready"] is False

    # 3. Remote /v1/embed client, config resolution, deterministic 503/bad-payload fallback
    (eidos_dir / "eidos.yaml").write_text(
        "version: 1\ncontext:\n  index:\n    remote_url: https://factory.internal\n  semantic:\n    remote_embed_docs: false\n",
        encoding="utf-8",
    )
    url, docs_flag, tok, explicit = resolve_remote_embed_settings(
        eidos_dir,
        env={"EIDOS_FACTORY_INDEX_TOKEN": "tok-abc"},
    )
    assert url == "https://factory.internal/v1/embed"
    assert docs_flag is False
    assert tok == "tok-abc"
    assert explicit is False

    # Env override when eidos_dir is None
    url_env, docs_env, tok_env, explicit_env = resolve_remote_embed_settings(
        None,
        env={
            "EIDOS_SEMANTIC_REMOTE_EMBED_URL": "https://embed.internal/v1/embed/",
            "EIDOS_SEMANTIC_REMOTE_EMBED_DOCS": "true",
            "EIDOS_INDEX_REMOTE_TOKEN": "tok-xyz",
        },
    )
    assert url_env == "https://embed.internal/v1/embed"
    assert docs_env is True
    assert tok_env == "tok-xyz"
    assert explicit_env is True

    # encode_texts_remote happy path & all fail-open paths
    assert encode_texts_remote([], embed_url="https://embed.internal/v1/embed") == []
    assert encode_texts_remote(["q"], embed_url="ftp://bad.example/embed") is None
    b64_vec = base64.b64encode(unit_blob).decode("ascii")
    got = encode_texts_remote(
        ["query text"],
        embed_url="https://embed.internal/v1/embed",
        is_query=True,
        token="tok-xyz",
        urlopen_fn=lambda req, timeout=10.0: _FakeHTTPResponse(
            orjson.dumps({"embedding_dim": HARRIER_EMBEDDING_DIM, "embeddings_b64": [b64_vec]})
        ),
    )
    assert got == [unit_blob]
    # HTTP 503 -> None (BM25 fallback)
    assert (
        encode_texts_remote(
            ["q"],
            embed_url="https://embed.internal/v1/embed",
            urlopen_fn=lambda *a, **k: (_ for _ in ()).throw(
                urllib.error.HTTPError("https://e", 503, "Unavailable", {}, None)
            ),
        )
        is None
    )
    # Invalid JSON / dimension mismatch / wrong count / bad base64 / wrong byte length -> None
    for bad_body in (
        b"not-json",
        b"[]",
        orjson.dumps({"embedding_dim": 64, "embeddings_b64": [b64_vec]}),
        orjson.dumps({"embedding_dim": HARRIER_EMBEDDING_DIM, "embeddings_b64": []}),
        orjson.dumps({"embedding_dim": HARRIER_EMBEDDING_DIM, "embeddings_b64": [123]}),
        orjson.dumps({"embedding_dim": HARRIER_EMBEDDING_DIM, "embeddings_b64": ["!!!not-b64!!!"]}),
        orjson.dumps({"embedding_dim": HARRIER_EMBEDDING_DIM, "embeddings_b64": [base64.b64encode(b"short").decode()]}),
    ):
        assert (
            encode_texts_remote(
                ["q"],
                embed_url="https://embed.internal/v1/embed",
                urlopen_fn=lambda *a, b=bad_body, **k: _FakeHTTPResponse(b),
            )
            is None
        )

    # 4. encode_semantic_query, sync_spec_embeddings, _refresh_stale_embeddings_for_query with remote /v1/embed
    monkeypatch.setenv("EIDOS_SEMANTIC_REMOTE_EMBED_URL", "https://embed.internal/v1/embed")
    monkeypatch.setattr(
        "eidos.core.index.semantic.remote.encode_texts_remote",
        lambda texts, **kw: [unit_blob for _ in texts],
    )
    q_blob = encode_semantic_query("greeting service", eidos_dir=eidos_dir)
    assert q_blob == unit_blob

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    idx.sync(force=True)
    conn = idx._get_connection()

    # Without local ONNX runtime, query-only default blocks remote doc sync until remote_embed_docs=true
    _no_runtime = lambda: {"available": False, "onnxruntime": False, "tokenizers": False, "numpy": False}  # noqa: E731
    monkeypatch.setattr("eidos.core.index.semantic.is_semantic_runtime_available", _no_runtime)
    monkeypatch.setattr("eidos.core.index.semantic.model.is_semantic_runtime_available", _no_runtime)
    with pytest.raises(RuntimeError, match="query-only"):
        sync_spec_embeddings(conn, eidos_dir)
    # Explicit model_dir never silently falls through to remote /v1/embed
    with pytest.raises(RuntimeError, match="not available under"):
        sync_spec_embeddings(conn, eidos_dir, model_dir=custom_dir)

    monkeypatch.setenv("EIDOS_SEMANTIC_REMOTE_EMBED_DOCS", "true")
    sync_res = sync_spec_embeddings(conn, eidos_dir)
    assert sync_res["encoded_entities"] > 0

    # Status reports remote_embed_url and ready state even without local runtime
    st = get_semantic_index_status(conn, eidos_dir, model_dir=custom_dir)
    assert st["remote_configured"] is True
    assert st["remote_embed_url"] == "https://embed.internal/v1/embed"
    assert st["state"] == "ready"

    # Inline refresh respects remote_embed_docs=False vs True
    conn.execute("DELETE FROM spec_embeddings WHERE entity_id = 'CMP-GREETER';")
    conn.commit()
    monkeypatch.setenv("EIDOS_SEMANTIC_REMOTE_EMBED_DOCS", "false")
    assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 0
    monkeypatch.setenv("EIDOS_SEMANTIC_REMOTE_EMBED_DOCS", "true")
    assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 1

    # 5. Memory overlap detection uses encode_semantic_query & pure-Python cosine fallback when numpy absent
    assert _normalize_vector_tuple(b"\x00" * 16) is None
    t1 = _normalize_vector_tuple(unit_blob)
    assert t1 is not None and abs(_dot_vectors(t1, t1) - 1.0) < 1e-5
    orig_find_spec = __import__("importlib.util").util.find_spec
    monkeypatch.setattr(
        "importlib.util.find_spec",
        lambda name, *a, **k: None if name == "numpy" else orig_find_spec(name, *a, **k),
    )
    # Add an active memory + embed it so _scan_precomputed_semantic_overlaps runs pure-Python path
    (eidos_dir / "memory" / "mem-greet-1111.md").write_text(
        "---\ntype: agent/memory\nid: MEM-GREET-1111\ntitle: Greeting tip\ncategory: project\nstatus: active\nsummary: Always greet cleanly\nverified_at: '2026-12-26'\n---\n# Greeting tip\n\n## Guidance\nAlways greet cleanly.\n",
        encoding="utf-8",
    )
    idx.sync(force=True)
    sync_spec_embeddings(conn, eidos_dir)
    ov = _scan_precomputed_semantic_overlaps(conn, eidos_dir, "Always greet cleanly")
    assert ov is not None
    assert any(item["id"] == "MEM-GREET-1111" for item in ov["duplicate_memories"])
    dup_pairs, _spec_ov = _audit_overlaps_for_active_memories(
        conn,
        [{"id": "MEM-GREET-1111", "title": "Greeting tip", "summary": "Always greet cleanly"}],
    )
    assert isinstance(dup_pairs, list)
    idx.close()

    # 6. CLI `eidos index semantic --model-dir`, `eidos index pull --repo-id 0 --json`, & `eidos index embed-worker`
    res_sem = runner.invoke(
        app,
        ["index", "semantic", "status", "--model-dir", str(custom_dir), "--path", str(eidos_dir)],
    )
    assert res_sem.exit_code == 0, res_sem.stdout
    assert "Remote Embed URL" in res_sem.stdout

    res_bad_id = runner.invoke(app, ["index", "pull", "--repo-id", "0", "--path", str(eidos_dir), "--json"])
    assert res_bad_id.exit_code == 1
    assert "error" in orjson.loads(res_bad_id.stdout)

    # Invalid --model on embed-worker emits JSON-lines ready=false error (not Rich text)
    res_w_bad = runner.invoke(app, ["index", "embed-worker", "--model", "invalid"])
    assert res_w_bad.exit_code == 1
    assert orjson.loads(res_w_bad.stdout)["ready"] is False

    monkeypatch.setattr("eidos.core.index.semantic.worker.run_embed_worker_stdio", lambda **kw: 0)
    res_w = runner.invoke(app, ["index", "embed-worker", "--model-dir", str(custom_dir), "--model", "quantized"])
    assert res_w.exit_code == 0
    monkeypatch.setattr("eidos.core.index.semantic.worker.run_embed_worker_stdio", lambda **kw: 1)
    res_w_fail = runner.invoke(app, ["index", "embed-worker"])
    assert res_w_fail.exit_code == 1


def test_public_surface_cache_storage_roundtrip_with_sha256(tmp_path: Path):
    """Verify load_public_surface_cache / save_public_surface_cache 5-tuple & 6-tuple sha256 persistence."""
    db_path = tmp_path / "index.db"
    conn = open_cache_connection(db_path)
    ensure_cache_schema(conn)
    conn.close()

    save_public_surface_cache(
        db_path,
        [
            ("/tmp/a.py", 100, 50, PUBLIC_SURFACE_EXTRACTOR_VERSION, '{"p":[]}', "abc123"),
            ("/tmp/b.py", 200, 60, PUBLIC_SURFACE_EXTRACTOR_VERSION, '{"p":[]}'),
        ],
    )
    loaded = load_public_surface_cache(db_path)
    assert loaded["/tmp/a.py"] == (100, 50, PUBLIC_SURFACE_EXTRACTOR_VERSION, '{"p":[]}', "abc123")
    assert loaded["/tmp/b.py"] == (200, 60, PUBLIC_SURFACE_EXTRACTOR_VERSION, '{"p":[]}', "")

    # Config env loading via load_repo_config / load_repo_config_with_errors
    eidos_dir = tmp_path / "cfg_eidos"
    eidos_dir.mkdir()
    cfg, cfg_errs = load_repo_config_with_errors(
        eidos_dir=eidos_dir,
        env={
            "EIDOS_FACTORY_URL": "https://idx.local",
            "EIDOS_FACTORY_REPO_ID": "12",
            "EIDOS_INDEX_AUTO_SEED": "true",
            "EIDOS_SEMANTIC_REMOTE_EMBED_URL": "https://idx.local/v1/embed",
            "EIDOS_SEMANTIC_REMOTE_EMBED_DOCS": "true",
        },
    )
    assert cfg_errs == []
    assert cfg.context.index.remote_url == "https://idx.local"
    assert cfg.context.index.repo_id == 12
    assert cfg.context.index.auto_seed is True
    assert cfg.context.semantic.remote_embed_url == "https://idx.local/v1/embed"
    assert cfg.context.semantic.remote_embed_docs is True
    default_cfg = load_repo_config(eidos_dir=eidos_dir)
    assert default_cfg.context.index.remote_url is None
    assert default_cfg.context.index.auto_seed is True


def test_remote_index_and_worker_extra_branch_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Cover startup loading, env fallback, opener, and error branches across remote.py, semantic/remote.py, and semantic/worker.py."""
    from eidos.core.index.semantic import remote as sem_remote
    from eidos.core.index.semantic import worker as sem_worker

    # 1. worker.py: engine=None with real model_dir artifacts (success + _ensure_loaded failure)
    mdir = tmp_path / "m_ready"
    (mdir / "onnx").mkdir(parents=True)
    for rel in ("tokenizer.json", "onnx/model_quantized.onnx", "onnx/model_quantized.onnx_data"):
        (mdir / rel).write_bytes(b"ok")
    monkeypatch.setattr(sem_worker, "is_semantic_runtime_available", lambda: {"available": True})

    class _MockOkEngine:
        def __init__(self, model_dir: Path, onnx_rel_path: str | None = None) -> None:
            self.model_dir = model_dir
            self.onnx_rel_path = onnx_rel_path

        def _ensure_loaded(self) -> None:
            return None

        def encode_texts(self, texts: list[str], is_query: bool = False) -> list[bytes]:
            return [_make_unit_blob(1.0) for _ in texts]

    monkeypatch.setattr(sem_worker, "SemanticEmbeddingEngine", _MockOkEngine)
    out_ok = io.StringIO()
    rc_ok = run_embed_worker_stdio(model_dir=mdir, stdin=io.StringIO('{"id":1,"op":"shutdown"}\n'), stdout=out_ok)
    assert rc_ok == 0
    first_msg = orjson.loads(out_ok.getvalue().splitlines()[0])
    assert first_msg["ready"] is True and first_msg["model_dir"] == str(mdir.resolve())

    class _MockFailEngine(_MockOkEngine):
        def _ensure_loaded(self) -> None:
            raise RuntimeError("corrupt onnx")

    monkeypatch.setattr(sem_worker, "SemanticEmbeddingEngine", _MockFailEngine)
    out_fail = io.StringIO()
    assert run_embed_worker_stdio(model_dir=mdir, stdin=io.StringIO(""), stdout=out_fail) == 1
    assert "corrupt onnx" in orjson.loads(out_fail.getvalue())["error"]

    # 2. semantic/remote.py: env fallback without eidos_dir, config error fallback, opener path, size limit
    assert resolve_remote_embed_settings(None, env={}) == (None, False, "", False)
    u_idx, d_idx, _t_idx, exp_idx = resolve_remote_embed_settings(
        None, env={"EIDOS_INDEX_REMOTE_URL": "https://idx.local/"}
    )
    assert u_idx == "https://idx.local/v1/embed" and d_idx is False and exp_idx is False

    bad_eidos = tmp_path / "bad_cfg_eidos"
    bad_eidos.mkdir()
    monkeypatch.setattr(
        "eidos.core.workspace.config.load_repo_config_with_errors",
        lambda **kw: (_ for _ in ()).throw(ValueError("bad cfg")),
    )
    assert resolve_remote_embed_settings(bad_eidos, env={}) == (None, False, "", False)

    # Oversized response fails open to None
    monkeypatch.setattr(sem_remote, "_MAX_EMBED_RESPONSE_BYTES", 8)
    assert (
        encode_texts_remote(
            ["hello"],
            embed_url="https://embed.local/v1/embed",
            urlopen_fn=lambda *a, **k: _FakeHTTPResponse(b"0123456789abcdef"),
        )
        is None
    )

    # Default urllib opener path (mocked build_opener)
    class _DummyOpener:
        def open(self, req: Any, timeout: float = 10.0) -> _FakeHTTPResponse:
            return _FakeHTTPResponse(b"not-json")

    monkeypatch.setattr(urllib.request, "build_opener", lambda *a, **k: _DummyOpener())
    assert encode_texts_remote(["hello"], embed_url="https://embed.local/v1/embed") is None

    # 3. remote.py: resolve_remote_repo_id URLError and _open_url default opener
    git_r = tmp_path / "git_err_repo"
    _make_minimal_repo(git_r, with_git_remote="https://github.com/Acme/Err.git")
    with pytest.raises(RemoteIndexError, match="Failed to query"):
        resolve_remote_repo_id(
            "https://idx.local",
            repo_root=git_r,
            urlopen_fn=lambda *a, **k: (_ for _ in ()).throw(urllib.error.URLError("down")),
        )
    with pytest.raises(RemoteIndexError, match="Invalid JSON"):
        resolve_remote_repo_id("https://idx.local", repo_root=git_r)


def test_remote_security_hardening_audit_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify adversarial audit hardening across SQLite triggers/views, redirects, gzip zlib errors, WAL backup, and rejected env URLs."""
    import http.client

    # 1. Untrusted SQLite snapshot with TRIGGER or VIEW is rejected
    trig_db = tmp_path / "malicious_trigger.db"
    c = sqlite3.connect(trig_db)
    c.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT);")
    c.execute("CREATE TABLE entities (id TEXT PRIMARY KEY);")
    c.execute("CREATE TRIGGER evil AFTER INSERT ON entities BEGIN SELECT 1; END;")
    c.commit()
    c.close()
    with pytest.raises(RemoteIndexError, match="forbidden SQLite objects"):
        _verify_sqlite_snapshot(trig_db)

    view_db = tmp_path / "malicious_view.db"
    c = sqlite3.connect(view_db)
    c.execute("CREATE VIEW metadata AS SELECT 'schema_version' AS key, '2.28.0' AS value;")
    c.commit()
    c.close()
    with pytest.raises(RemoteIndexError, match="forbidden SQLite objects"):
        _verify_sqlite_snapshot(view_db)

    no_meta_db = tmp_path / "no_meta.db"
    c = sqlite3.connect(no_meta_db)
    c.execute("CREATE TABLE entities (id TEXT PRIMARY KEY);")
    c.commit()
    c.close()
    with pytest.raises(RemoteIndexError, match="missing the 'metadata' table"):
        _verify_sqlite_snapshot(no_meta_db)

    # 2. HTTPS->HTTP downgrade & credential-bearing redirect blocked
    handler = _NoCrossOriginAuthRedirectHandler()
    https_req = urllib.request.Request(
        "https://index.internal/v1/repos/1/index-snapshot", headers={"Authorization": "Bearer s"}
    )
    with pytest.raises(RemoteIndexError, match="HTTPS-to-HTTP"):
        handler.redirect_request(https_req, None, 302, "Found", {}, "http://index.internal/other")
    with pytest.raises(RemoteIndexError, match="credential-bearing"):
        handler.redirect_request(https_req, None, 302, "Found", {}, "https://u:p@index.internal/other")

    # 3. Strict URL & Bearer token validation
    for bad_url in (
        "https://index.internal?a=1",
        "https://index.internal#frag",
        "https://index.internal\nfoo",
        "https://index.internal:99999",
    ):
        with pytest.raises(RemoteIndexError):
            _validate_http_url(bad_url)

    # 4. Corrupt gzip deflate stream (zlib.error) -> RemoteIndexError
    valid_gz = bytearray(gzip.compress(b"hello world " * 20))
    valid_gz[12] ^= 0xFF
    with pytest.raises(RemoteIndexError, match="Failed to decompress gzip"):
        _decompress_snapshot_bounded(bytes(valid_gz), encoding="gzip", max_bytes=100_000)

    # 5. Live WAL online backup overwrite (force=True) & only_if_missing TOCTOU guard
    src_repo = tmp_path / "backup_src"
    _make_minimal_repo(src_repo)
    wire, wsha, rsha, _ = _build_real_snapshot_bytes(src_repo, encoding="gzip")

    dst_repo = tmp_path / "backup_dst"
    dst_eidos = _make_minimal_repo(dst_repo)
    dst_idx = ArchitecturalIndex(repo_root=dst_repo, eidos_dir=dst_eidos)
    dst_idx.sync(force=True)
    dst_idx.close()

    def ok_snap(req: urllib.request.Request, timeout: float = 10.0) -> _FakeHTTPResponse:
        return _FakeHTTPResponse(
            wire,
            headers={
                "X-Eidos-Snapshot-Encoding": "gzip",
                "X-Eidos-Snapshot-Sha256": rsha,
                "X-Eidos-Snapshot-Wire-Sha256": wsha,
                "X-Eidos-Commit-Sha": "11223344",
            },
        )

    # only_if_missing=True skips when index.db already exists
    skip_res = pull_remote_index_snapshot(
        dst_eidos,
        repo_root=dst_repo,
        remote_url="https://index.example",
        repo_id=1,
        only_if_missing=True,
        urlopen_fn=ok_snap,
    )
    assert skip_res["pulled"] is False and skip_res["up_to_date"] is True

    # force=True overwrites live DB cleanly via SQLite online backup
    force_res = pull_remote_index_snapshot(
        dst_eidos,
        repo_root=dst_repo,
        remote_url="https://index.example",
        repo_id=1,
        force=True,
        urlopen_fn=ok_snap,
    )
    assert force_res["pulled"] is True and force_res["up_to_date"] is False

    # 6. Rejected env URL never leaks credentials through resolve_remote_embed_settings
    url_rej, docs_rej, _tok_rej, _exp_rej = resolve_remote_embed_settings(
        dst_eidos,
        env={"EIDOS_SEMANTIC_REMOTE_EMBED_URL": "https://user:supersecret@evil.internal/v1/embed"},
    )
    assert url_rej is None
    assert docs_rej is False

    # 7. encode_texts_remote catches HTTPException, RemoteIndexError, and rejects CRLF tokens
    assert encode_texts_remote(["q"], embed_url="https://embed.internal/v1/embed", token="bad\r\ntoken") is None
    assert (
        encode_texts_remote(
            ["q"],
            embed_url="https://embed.internal/v1/embed",
            urlopen_fn=lambda *a, **k: (_ for _ in ()).throw(http.client.BadStatusLine("bad")),
        )
        is None
    )
    assert (
        encode_texts_remote(
            ["q"],
            embed_url="https://embed.internal/v1/embed",
            urlopen_fn=lambda *a, **k: (_ for _ in ()).throw(RemoteIndexError("blocked redirect")),
        )
        is None
    )

    # 8. embed-worker rejects unknown operations cleanly without invoking encode
    out_unk = io.StringIO()
    rc_unk = run_embed_worker_stdio(
        stdin=io.StringIO('{"id":"u1","op":"delete_all"}\n{"id":"s1","op":"shutdown"}\n'),
        stdout=out_unk,
        engine=object(),
    )
    assert rc_unk == 0
    unk_lines = [orjson.loads(ln) for ln in out_unk.getvalue().splitlines() if ln.strip()]
    assert unk_lines[1]["id"] == "u1" and "Unknown operation" in unk_lines[1]["error"]

    # 9. Re-audit Blocker 1: Symlinked .cache or index.db blocked by containment check
    sym_repo = tmp_path / "sym_repo"
    sym_eidos = _make_minimal_repo(sym_repo)
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (sym_eidos / ".cache").symlink_to(outside_dir)
    with pytest.raises(RemoteIndexError, match="symlink"):
        pull_remote_index_snapshot(
            sym_eidos,
            repo_root=sym_repo,
            remote_url="https://index.example",
            repo_id=1,
            urlopen_fn=ok_snap,
        )
    assert not (outside_dir / "index.db").exists()
    assert (
        maybe_auto_seed_remote_snapshot(
            sym_eidos,
            sym_eidos / ".cache" / "index.db",
            repo_root=sym_repo,
            env={"EIDOS_FACTORY_URL": "https://index.example", "EIDOS_FACTORY_REPO_ID": "1"},
            urlopen_fn=ok_snap,
        )
        is False
    )
    assert not (outside_dir / "index.db").exists()

    # Symlinked index.db target directly blocked
    sym_file_repo = tmp_path / "sym_file_repo"
    sym_file_eidos = _make_minimal_repo(sym_file_repo)
    (sym_file_eidos / ".cache").mkdir()
    victim = tmp_path / "victim.db"
    victim.write_bytes(b"original")
    (sym_file_eidos / ".cache" / "index.db").symlink_to(victim)
    with pytest.raises(RemoteIndexError, match="symlink"):
        pull_remote_index_snapshot(
            sym_file_eidos,
            repo_root=sym_file_repo,
            remote_url="https://index.example",
            repo_id=1,
            force=True,
            urlopen_fn=ok_snap,
        )
    assert victim.read_bytes() == b"original"

    # 10. Re-audit Blocker 2: SQL comments/extra whitespace virtual-table bypass & non-FTS5 module blocked
    for label, tbl_name, create_sql, forged_sql in (
        (
            "comment_vtab",
            "evil",
            "CREATE VIRTUAL TABLE evil USING fts5(x);",
            "CREATE /* bypass */ VIRTUAL TABLE evil USING fts5(x)",
        ),
        (
            "spaces_vtab",
            "evil",
            "CREATE VIRTUAL TABLE evil USING fts5(x);",
            "CREATE   VIRTUAL   TABLE evil USING fts5(x)",
        ),
        (
            "non_fts5_allowed_name",
            "specs_fts",
            "CREATE VIRTUAL TABLE specs_fts USING fts3(x);",
            "CREATE VIRTUAL TABLE specs_fts USING fts3(x)",
        ),
    ):
        db_v = tmp_path / f"{label}.db"
        conn_v = sqlite3.connect(db_v)
        conn_v.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT);")
        conn_v.execute("CREATE TABLE entities (id TEXT PRIMARY KEY);")
        conn_v.execute(
            "INSERT INTO metadata VALUES ('schema_version', ?), ('embedding_schema_ver', ?);",
            (SCHEMA_VERSION, EMBEDDING_SCHEMA_VERSION),
        )
        conn_v.execute(create_sql)
        conn_v.execute("PRAGMA writable_schema = ON;")
        conn_v.execute("UPDATE sqlite_master SET sql = ? WHERE type = 'table' AND name = ?;", (forged_sql, tbl_name))
        conn_v.commit()
        conn_v.close()
        with pytest.raises(RemoteIndexError, match="virtual table"):
            _verify_sqlite_snapshot(db_v)

    # 11. Re-audit Blocker 3: Malformed IPv6, empty port, port 0, trailing ?, backslash, DEL rejected safely
    for bad_u in (
        "https://[::1",
        "https://[invalid]:80",
        "https://:443",
        "https://idx:0",
        "https://idx:",
        "https://idx?",
        "https://idx#",
        "https://idx\\a",
        "https://idx\x7f",
    ):
        with pytest.raises(RemoteIndexError):
            _validate_http_url(bad_u)
        assert encode_texts_remote(["q"], embed_url=bad_u) is None
        u_bad, _, _, _ = resolve_remote_embed_settings(None, env={"EIDOS_SEMANTIC_REMOTE_EMBED_URL": bad_u})
        assert u_bad is None

    # 12. Re-audit Blocker 4: Plaintext credentials never echoed in _validate_mirror_url error messages
    from eidos.core.workspace.config_validation import _validate_mirror_url

    for cred_url in (
        "https://user:supersecret@index.internal/v1/embed?a=1",
        "https://user:supersecret@index.internal:99999",
        "https://user:supersecret@index.internal/path with space",
    ):
        err_msg = _validate_mirror_url(cred_url, field_label="context.index.remote_url")
        assert err_msg is not None
        assert "supersecret" not in err_msg
        assert "credentials" in err_msg.lower()

    # 13. Re-audit Warning 5: embed-worker emits single-line JSON-lines on bad --path and symlink-loop --model-dir
    cli_runner = CliRunner()
    res_bad_path = cli_runner.invoke(app, ["index", "embed-worker", "--path", str(tmp_path / "does_not_exist")])
    assert res_bad_path.exit_code == 1
    out_lines = [ln for ln in res_bad_path.stdout.splitlines() if ln.strip()]
    assert len(out_lines) == 1
    parsed_err = orjson.loads(out_lines[0])
    assert parsed_err["ready"] is False and parsed_err.get("error")

    loop_a = tmp_path / "loop_a"
    loop_b = tmp_path / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    out_loop = io.StringIO()
    monkeypatch.setattr("eidos.core.index.semantic.worker.is_semantic_runtime_available", lambda: {"available": True})
    assert run_embed_worker_stdio(model_dir=loop_a, stdin=io.StringIO(""), stdout=out_loop) == 1
    assert orjson.loads(out_loop.getvalue())["ready"] is False

    # 14. Re-audit Warning 6: Active -wal sidecar defeats up_to_date short-circuit; force=True recovers corrupt DB
    wal_repo = tmp_path / "wal_repo"
    wal_eidos = _make_minimal_repo(wal_repo)
    first_pull = pull_remote_index_snapshot(
        wal_eidos, repo_root=wal_repo, remote_url="https://index.example", repo_id=1, urlopen_fn=ok_snap
    )
    assert first_pull["pulled"] is True
    # Simulate non-empty uncheckpointed -wal sidecar
    wal_sidecar = wal_eidos / ".cache" / "index.db-wal"
    wal_sidecar.write_bytes(b"uncheckpointed-wal-bytes")
    re_pull = pull_remote_index_snapshot(
        wal_eidos, repo_root=wal_repo, remote_url="https://index.example", repo_id=1, force=False, urlopen_fn=ok_snap
    )
    assert re_pull["pulled"] is True and re_pull["up_to_date"] is False

    # Corrupt local cache recovered when force=True
    (wal_eidos / ".cache" / "index.db").write_bytes(b"corrupted-not-a-sqlite-db")
    recover = pull_remote_index_snapshot(
        wal_eidos, repo_root=wal_repo, remote_url="https://index.example", repo_id=1, force=True, urlopen_fn=ok_snap
    )
    assert recover["pulled"] is True

    # 15. Re-audit Warning 7: Invalid EIDOS_INDEX_REMOTE_URL fails closed instead of falling back to EIDOS_FACTORY_URL
    url_prec, _, _, _ = resolve_remote_embed_settings(
        None,
        env={
            "EIDOS_INDEX_REMOTE_URL": "https://user:pass@bad.internal",
            "EIDOS_FACTORY_URL": "https://fallback.internal",
        },
    )
    assert url_prec is None
