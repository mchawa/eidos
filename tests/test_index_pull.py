"""Comprehensive tests for remote prebuilt SQLite index snapshot pull (`eidos index pull`).

Covers ``INV-INDEX-REMOTE-SNAPSHOT-PULL``:
- Direct ``200 OK`` streaming (``zstd`` + ``gzip`` + Python 3.11-3.13 ``zstd`` -> ``gzip`` fallback).
- Conditional ``304 Not Modified`` caching via ``If-None-Match`` and ``--force`` bypass.
- Manual ``302 Found`` presigned S3/RustFS redirects with strict ``Authorization`` stripping,
  ``X-Eidos-*`` header preservation, HTTPS->HTTP downgrade blocking, scheme/credential/control-char guards,
  and redirect cap enforcement.
- ``404 Not Found`` Closest Merge-Base Snapshot Selection across all 5 table cases (exact hit, fresh branch
  ahead, coalesced commit, stale branch older than all retained, shallow ``--depth 1`` clone),
  incompatible ``schema_version`` skip, vanished-object retry, and ``GET /v1/repos`` fallback.
- Wire & uncompressed SHA-256 verification, decompression bomb protection (zstd & gzip), SQLite magic +
  ``PRAGMA quick_check`` + ``SCHEMA_VERSION`` validation, advisory-locked atomic DB install + stale sidecar
  cleanup, post-pull incremental ``sync_index``, token redaction, config precedence, and CLI ``--json``/Rich output.
"""

from __future__ import annotations

import contextlib
import email.message
import gzip
import hashlib
import http.client
import http.server
import importlib
import io
import json
import os
import sqlite3
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import eidos.core.index.remote_pull as remote_pull_mod
from eidos.cli.main import app
from eidos.core.index.graph.graph_index import ArchitecturalIndex, get_architectural_index
from eidos.core.index.graph.storage import SCHEMA_VERSION
from eidos.core.index.remote_pull import (
    RemotePullConfigError,
    RemotePullError,
    SnapshotIntegrityError,
    is_zstd_available,
    pull_remote_index,
    resolve_effective_encoding,
    resolve_local_git_context,
    resolve_remote_pull_settings,
    select_closest_snapshot,
    validate_redirect_url,
    validate_remote_base_url,
)
from eidos.core.workspace.config import ContextConfig, ContextIndexConfig, EidosConfig

runner = CliRunner()


def _zstd_compress(data: bytes) -> bytes:
    zstd_mod = importlib.import_module("compression.zstd")
    return bytes(zstd_mod.compress(data))


def _create_workspace(
    repo_root: Path,
    *,
    spec_title: str = "Demo System",
    extra_config_yaml: str = "",
) -> Path:
    eidos_dir = repo_root / "eidos"
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.md").write_text(
        f"---\ntype: tech/system\nid: SYS-DEMO\ntitle: {spec_title}\nstatus: active\n---\n# {spec_title}\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "demo.md").write_text(
        "---\ntype: tech/component\nid: CMP-DEMO\ntitle: Demo Component\nstatus: active\n---\n# Demo Component\n",
        encoding="utf-8",
    )
    if extra_config_yaml:
        (eidos_dir / "eidos.yaml").write_text(extra_config_yaml, encoding="utf-8")
    return eidos_dir


def _build_valid_snapshot_bytes(
    tmp_path: Path,
    *,
    spec_title: str = "Remote Snapshot System",
    mutate_schema_version: str | None = None,
    drop_table: str | None = None,
) -> bytes:
    """Build a real synced Eidos SQLite snapshot exported cleanly in DELETE journal mode."""
    src_repo = tmp_path / f"snap_builder_{os.urandom(4).hex()}"
    src_eidos = _create_workspace(src_repo, spec_title=spec_title)
    idx = ArchitecturalIndex(repo_root=src_repo, eidos_dir=src_eidos)
    try:
        idx.sync(force=True)
    finally:
        idx.close()

    exported = tmp_path / f"exported_{os.urandom(4).hex()}.db"
    with (
        contextlib.closing(sqlite3.connect(str(src_eidos / ".cache" / "index.db"))) as src_conn,
        contextlib.closing(sqlite3.connect(str(exported))) as dst_conn,
    ):
        src_conn.backup(dst_conn)
        dst_conn.execute("PRAGMA journal_mode = DELETE;")
        if mutate_schema_version is not None:
            dst_conn.execute(
                "INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', ?);",
                (mutate_schema_version,),
            )
        if drop_table is not None:
            dst_conn.execute(f"DROP TABLE IF EXISTS {drop_table};")
        dst_conn.commit()
    return exported.read_bytes()


def _make_snapshot_artifact(
    raw_bytes: bytes,
    *,
    repo_id: int = 42,
    branch: str = "main",
    commit_sha: str = "d" * 40,
    schema_version: str = SCHEMA_VERSION,
    embedding_schema_version: str = "1",
    has_embeddings: bool = True,
) -> dict[str, Any]:
    gz_bytes = gzip.compress(raw_bytes, compresslevel=6, mtime=0)
    zst_bytes = _zstd_compress(raw_bytes) if is_zstd_available() else b""
    return {
        "repo_id": repo_id,
        "branch": branch,
        "commit_sha": commit_sha.lower(),
        "schema_version": schema_version,
        "embedding_schema_version": embedding_schema_version,
        "has_embeddings": has_embeddings,
        "uncompressed_bytes": len(raw_bytes),
        "uncompressed_sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "gzip_bytes": gz_bytes,
        "gzip_sha256": hashlib.sha256(gz_bytes).hexdigest(),
        "zstd_bytes": zst_bytes,
        "zstd_sha256": hashlib.sha256(zst_bytes).hexdigest() if zst_bytes else "",
    }


def _snapshot_headers(artifact: dict[str, Any], *, encoding: str) -> dict[str, str]:
    wire_sha = artifact["zstd_sha256"] if encoding == "zstd" else artifact["gzip_sha256"]
    return {
        "ETag": f'"{artifact["uncompressed_sha256"]}"',
        "X-Eidos-Repo-Id": str(artifact["repo_id"]),
        "X-Eidos-Branch": artifact["branch"],
        "X-Eidos-Commit-Sha": artifact["commit_sha"],
        "X-Eidos-Snapshot-Sha256": artifact["uncompressed_sha256"],
        "X-Eidos-Snapshot-Wire-Sha256": wire_sha,
        "X-Eidos-Snapshot-Encoding": encoding,
        "X-Eidos-Snapshot-Uncompressed-Bytes": str(artifact["uncompressed_bytes"]),
        "X-Eidos-Schema-Version": artifact["schema_version"],
        "X-Eidos-Embedding-Schema-Version": artifact["embedding_schema_version"],
        "X-Eidos-Has-Embeddings": "true" if artifact["has_embeddings"] else "false",
    }


class _LocalTestServer:
    """Minimal threaded HTTP server capturing every request for real urllib wire-contract tests."""

    def __init__(self, responder: Any) -> None:
        self.requests: list[dict[str, Any]] = []
        self._responder = responder

        outer = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                rec = {"path": parsed.path, "raw_path": self.path, "query": query, "headers": hdrs}
                outer.requests.append(rec)
                status, resp_headers, body = outer._responder(rec)
                self.send_response(status)
                has_cl = any(k.lower() == "content-length" for k in resp_headers)
                for k, v in resp_headers.items():
                    self.send_header(k, v)
                if not has_cl and status not in (204, 304):
                    self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                if body and status != 304:
                    self.wfile.write(body)

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> _LocalTestServer:
        self._thread.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test Author",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test Author",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=True,
    )
    return res.stdout.strip()


def _init_git_history(repo: Path, commits: list[str]) -> dict[str, str]:
    """Create a linear Git repository on branch ``main`` plus ``refs/remotes/origin/main`` and return label->SHA."""
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    (repo / ".gitignore").write_text("eidos/.cache/\n", encoding="utf-8")
    _create_workspace(repo, spec_title="Git History System")
    shas: dict[str, str] = {}
    for label in commits:
        (repo / f"file_{label}.txt").write_text(f"commit {label}\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", f"commit {label}")
        shas[label] = _git(repo, "rev-parse", "HEAD").lower()
    _git(repo, "update-ref", "refs/remotes/origin/main", shas[commits[-1]])
    _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    return shas


@pytest.mark.invariant("INV-INDEX-REMOTE-SNAPSHOT-PULL")
def test_inv_index_remote_snapshot_pull(tmp_path: Path) -> None:
    """INV-INDEX-REMOTE-SNAPSHOT-PULL: End-to-end verification of direct 200 (zstd & gzip), conditional 304,
    presigned 302 with Authorization stripped & X-Eidos-* preserved, HTTPS->HTTP downgrade block, atomic DB
    install + sidecar cleanup + incremental sync, and zero Bearer token leakage."""
    secret_token = "eidos_rk_super_secret_invariant_token_987654"
    raw_db = _build_valid_snapshot_bytes(tmp_path, spec_title="Pulled Invariant System")
    artifact = _make_snapshot_artifact(raw_db, repo_id=42, branch="main", commit_sha="a" * 40)

    # Secondary server simulating presigned S3/RustFS object storage (emits NO X-Eidos-* headers!)
    def s3_responder(rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        enc = rec["query"].get("enc", "gzip")
        body = artifact["zstd_bytes"] if enc == "zstd" else artifact["gzip_bytes"]
        return 200, {"Content-Type": "application/octet-stream"}, body

    mode = {"redirect": False, "force_401": False}

    with _LocalTestServer(s3_responder) as s3_srv:

        def api_responder(rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
            if mode["force_401"]:
                # Echo token in error body intentionally to prove client redacts it!
                return (
                    401,
                    {"Content-Type": "application/json"},
                    json.dumps({"error": f"bad token {secret_token}"}).encode(),
                )
            assert rec["headers"].get("authorization") == f"Bearer {secret_token}"
            assert rec["headers"].get("accept-encoding") == "identity"
            enc = rec["query"].get("encoding", "zstd")
            hdrs = _snapshot_headers(artifact, encoding=enc)
            inm = rec["headers"].get("if-none-match", "")
            if inm and inm.strip('"') == artifact["uncompressed_sha256"]:
                return 304, {**hdrs, "Cache-Control": "no-cache"}, b""
            if mode["redirect"]:
                return (
                    302,
                    {
                        **hdrs,
                        "Location": f"{s3_srv.base_url}/presigned/snap?enc={enc}&X-Amz-Signature=sig123",
                        "Cache-Control": "private, no-store",
                    },
                    b"",
                )
            body = artifact["zstd_bytes"] if enc == "zstd" else artifact["gzip_bytes"]
            return 200, {**hdrs, "Content-Type": "application/octet-stream"}, body

        with _LocalTestServer(api_responder) as api_srv:
            ws_repo = tmp_path / "client_repo"
            ws_eidos = _create_workspace(ws_repo, spec_title="Local Edited System")

            # Seed stale SQLite files/sidecars before pull to verify atomic swap & cleanup.
            cache_dir = ws_eidos / ".cache"
            cache_dir.mkdir(parents=True)
            (cache_dir / "index.db").write_bytes(b"stale-old-db")
            (cache_dir / "index.db-wal").write_bytes(b"stale-wal")
            (cache_dir / "index.db-shm").write_bytes(b"stale-shm")
            (cache_dir / "index.db-journal").write_bytes(b"stale-journal")

            # 1. Direct 200 stream (zstd on Python 3.14+, gzip otherwise) + --no-sync to inspect pure pulled DB.
            preferred_enc = "zstd" if is_zstd_available() else "gzip"
            res_200 = pull_remote_index(
                ws_repo,
                ws_eidos,
                url=api_srv.base_url,
                repo_id=42,
                sha=artifact["commit_sha"],
                encoding=preferred_enc,
                no_sync=True,
                env={"EIDOS_INDEX_REMOTE_TOKEN": secret_token},
            )
            assert res_200.status == "pulled"
            assert res_200.encoding == preferred_enc
            assert res_200.redirected is False
            assert res_200.synced is False
            assert res_200.uncompressed_sha256 == artifact["uncompressed_sha256"]
            assert not (cache_dir / "index.db-wal").exists()
            assert not (cache_dir / "index.db-shm").exists()
            assert not (cache_dir / "index.db-journal").exists()
            # Pulled DB contains the remote snapshot's title before local incremental sync runs!
            with contextlib.closing(sqlite3.connect(str(cache_dir / "index.db"))) as check_conn:
                row = check_conn.execute("SELECT title FROM entities WHERE id = 'SYS-DEMO';").fetchone()
                assert row is not None and row[0] == "Pulled Invariant System"
            # Verify token never appears in persisted pull state or result JSON!
            state_text = (cache_dir / "remote_pull_state.json").read_text(encoding="utf-8")
            assert secret_token not in state_text
            assert secret_token not in json.dumps(res_200.to_dict())

            # 2. Repeat pull hits 304 Not Modified and runs fast incremental sync picking up local edits!
            res_304 = pull_remote_index(
                ws_repo,
                ws_eidos,
                url=api_srv.base_url,
                repo_id=42,
                sha=artifact["commit_sha"],
                encoding=preferred_enc,
                no_sync=False,
                env={"EIDOS_INDEX_REMOTE_TOKEN": secret_token},
            )
            assert res_304.status == "not_modified"
            assert res_304.wire_bytes == 0
            assert res_304.synced is True
            assert res_304.sync_stats is not None
            assert res_304.sync_stats["was_clean"] is False
            assert api_srv.requests[-1]["headers"].get("if-none-match") == f'"{artifact["uncompressed_sha256"]}"'
            # Local incremental sync updated SYS-DEMO title to local disk state!
            idx = get_architectural_index(repo_root=ws_repo, eidos_dir=ws_eidos)
            ents = {e["id"]: e["title"] for e in idx.get_entities()}
            assert ents["SYS-DEMO"] == "Local Edited System"
            idx.close()

            # 3. 302 presigned redirect with --force (and gzip encoding): strips Authorization & If-None-Match on S3!
            mode["redirect"] = True
            res_302 = pull_remote_index(
                ws_repo,
                ws_eidos,
                url=api_srv.base_url,
                repo_id=42,
                sha=artifact["commit_sha"],
                encoding="gzip",
                force=True,
                no_sync=True,
                env={"EIDOS_INDEX_REMOTE_TOKEN": secret_token},
            )
            assert res_302.status == "pulled"
            assert res_302.redirected is True
            assert res_302.encoding == "gzip"
            assert len(s3_srv.requests) == 1
            s3_hdrs = s3_srv.requests[0]["headers"]
            assert "authorization" not in s3_hdrs
            assert "if-none-match" not in s3_hdrs
            assert s3_hdrs.get("accept-encoding") == "identity"

            # 4. HTTPS->HTTP downgrade redirect is strictly blocked!
            with pytest.raises(RemotePullError, match="HTTPS-to-HTTP"):
                validate_redirect_url("https://api.example.com/v1/repos/42/index-snapshot", "http://s3.example.com/obj")

            # 5. Token redaction on server error echoing Bearer token.
            mode["force_401"] = True
            with pytest.raises(RemotePullError) as err_info:
                pull_remote_index(
                    ws_repo,
                    ws_eidos,
                    url=api_srv.base_url,
                    repo_id=42,
                    sha=artifact["commit_sha"],
                    no_sync=True,
                    env={"EIDOS_INDEX_REMOTE_TOKEN": secret_token},
                )
            assert secret_token not in str(err_info.value)
            assert "[REDACTED]" in str(err_info.value)


def test_zstd_unavailable_falls_back_cleanly_to_gzip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When compression.zstd is unavailable (Python 3.11-3.13), zstd falls back cleanly to encoding=gzip."""
    raw_db = _build_valid_snapshot_bytes(tmp_path)
    artifact = _make_snapshot_artifact(raw_db, commit_sha="b" * 40)

    monkeypatch.setattr(remote_pull_mod, "_get_zstd_module", lambda: None)
    assert is_zstd_available() is False
    enc, reason = resolve_effective_encoding("zstd")
    assert enc == "gzip"
    assert reason is not None and "gzip" in reason

    def responder(rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        assert rec["query"]["encoding"] == "gzip"
        return 200, _snapshot_headers(artifact, encoding="gzip"), artifact["gzip_bytes"]

    ws_repo = tmp_path / "py311_repo"
    ws_eidos = _create_workspace(ws_repo)
    with _LocalTestServer(responder) as srv:
        res = pull_remote_index(
            ws_repo,
            ws_eidos,
            url=srv.base_url,
            repo_id=42,
            sha=artifact["commit_sha"],
            encoding="zstd",
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )
    assert res.status == "pulled"
    assert res.encoding == "gzip"
    assert res.encoding_fallback_reason is not None

    # If a misbehaving server STILL returns X-Eidos-Snapshot-Encoding: zstd when zstd is unavailable, fail closed!
    def bad_zstd_responder(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        hdrs = _snapshot_headers(artifact, encoding="gzip")
        hdrs["X-Eidos-Snapshot-Encoding"] = "zstd"
        return 200, hdrs, b"fake-zstd"

    with _LocalTestServer(bad_zstd_responder) as bad_srv, pytest.raises(SnapshotIntegrityError, match="unavailable"):
        pull_remote_index(
            ws_repo,
            ws_eidos,
            url=bad_srv.base_url,
            repo_id=42,
            sha=artifact["commit_sha"],
            encoding="gzip",
            force=True,
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )


def test_multiframe_zstd_and_multimember_gzip_streams(tmp_path: Path) -> None:
    """Verify streaming decompression handles multi-member gzip and (on 3.14+) multi-frame zstd streams."""
    raw_db = _build_valid_snapshot_bytes(tmp_path)
    mid = len(raw_db) // 2
    multi_gz = gzip.compress(raw_db[:mid], mtime=0) + gzip.compress(raw_db[mid:], mtime=0)
    raw_sha = hashlib.sha256(raw_db).hexdigest()

    def gz_responder(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        hdrs = {
            "ETag": f'"{raw_sha}"',
            "X-Eidos-Repo-Id": "7",
            "X-Eidos-Branch": "main",
            "X-Eidos-Commit-Sha": "c" * 40,
            "X-Eidos-Snapshot-Sha256": raw_sha,
            "X-Eidos-Snapshot-Wire-Sha256": hashlib.sha256(multi_gz).hexdigest(),
            "X-Eidos-Snapshot-Encoding": "gzip",
            "X-Eidos-Snapshot-Uncompressed-Bytes": str(len(raw_db)),
            "X-Eidos-Schema-Version": SCHEMA_VERSION,
            "X-Eidos-Embedding-Schema-Version": "",
            "X-Eidos-Has-Embeddings": "false",
        }
        return 200, hdrs, multi_gz

    ws_repo = tmp_path / "multi_repo"
    ws_eidos = _create_workspace(ws_repo)
    with _LocalTestServer(gz_responder) as srv:
        res_gz = pull_remote_index(
            ws_repo,
            ws_eidos,
            url=srv.base_url,
            repo_id=7,
            sha="c" * 40,
            encoding="gzip",
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )
    assert res_gz.status == "pulled"
    assert res_gz.uncompressed_bytes == len(raw_db)

    if is_zstd_available():
        multi_zst = _zstd_compress(raw_db[:mid]) + _zstd_compress(raw_db[mid:])

        def zst_responder(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
            hdrs = {
                "ETag": f'"{raw_sha}"',
                "X-Eidos-Repo-Id": "7",
                "X-Eidos-Branch": "main",
                "X-Eidos-Commit-Sha": "c" * 40,
                "X-Eidos-Snapshot-Sha256": raw_sha,
                "X-Eidos-Snapshot-Wire-Sha256": hashlib.sha256(multi_zst).hexdigest(),
                "X-Eidos-Snapshot-Encoding": "zstd",
                "X-Eidos-Snapshot-Uncompressed-Bytes": str(len(raw_db)),
                "X-Eidos-Schema-Version": SCHEMA_VERSION,
                "X-Eidos-Embedding-Schema-Version": "",
                "X-Eidos-Has-Embeddings": "false",
            }
            return 200, hdrs, multi_zst

        with _LocalTestServer(zst_responder) as srv:
            res_zst = pull_remote_index(
                ws_repo,
                ws_eidos,
                url=srv.base_url,
                repo_id=7,
                sha="c" * 40,
                encoding="zstd",
                force=True,
                no_sync=True,
                env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
            )
        assert res_zst.status == "pulled"
        assert res_zst.encoding == "zstd"


def test_select_closest_snapshot_all_5_table_cases_and_schema_filtering() -> None:
    """Verify all 5 table cases of the Closest Merge-Base Snapshot Selection algorithm plus schema filtering."""
    sha_b = "b" * 40
    sha_c = "c" * 40
    sha_d1 = "d1" + "0" * 38
    sha_d = "d" * 40
    sha_e = "e" * 40
    sha_f = "f" * 40

    # Newest -> oldest order matching api-index (with an incompatible newer schema mixed in).
    available = [
        {"commit_sha": sha_f, "schema_version": "99.0.0", "built_at": "2027-01-02T00:00:00+00:00"},
        {"commit_sha": sha_e.upper(), "schema_version": SCHEMA_VERSION, "built_at": "2027-01-01T17:00:00+00:00"},
        {"commit_sha": sha_d.upper(), "schema_version": SCHEMA_VERSION, "built_at": "2027-01-01T16:00:00+00:00"},
        {"commit_sha": sha_c, "schema_version": SCHEMA_VERSION, "built_at": "2027-01-01T15:00:00+00:00"},
        {"commit_sha": sha_b, "schema_version": "1.0.0", "built_at": "2027-01-01T14:00:00+00:00"},
    ]

    # Case 1: Exact hit (merge_base = D, case-insensitive hex, even on shallow clone).
    sel_exact = select_closest_snapshot(
        available,
        schema_version=SCHEMA_VERSION,
        merge_base=sha_d,
        first_parent_ancestors=(),
        is_shallow=True,
    )
    assert sel_exact.commit_sha == sha_d
    assert sel_exact.strategy == "exact_match"

    # Case 2: Fresh branch ahead of cache (merge_base = F; F has incompatible schema 99.0.0 -> picks E).
    sel_ahead = select_closest_snapshot(
        available,
        schema_version=SCHEMA_VERSION,
        merge_base=sha_f,
        first_parent_ancestors=(sha_e, sha_d, sha_d1, sha_c, sha_b),
        is_shallow=False,
    )
    assert sel_ahead.commit_sha == sha_e
    assert sel_ahead.strategy == "newest_cached_ancestor"

    # Case 3: Coalesced commit (merge_base = D1 between C and D -> picks C).
    sel_coalesced = select_closest_snapshot(
        available,
        schema_version=SCHEMA_VERSION,
        merge_base=sha_d1,
        first_parent_ancestors=(sha_c, sha_b),
        is_shallow=False,
    )
    assert sel_coalesced.commit_sha == sha_c
    assert sel_coalesced.strategy == "newest_cached_ancestor"

    # Case 4: Stale branch (merge_base = B older than C; B has incompatible schema 1.0.0 -> picks oldest compatible C).
    sel_stale = select_closest_snapshot(
        available,
        schema_version=SCHEMA_VERSION,
        merge_base=sha_b,
        first_parent_ancestors=("a" * 40,),
        is_shallow=False,
    )
    assert sel_stale.commit_sha == sha_c
    assert sel_stale.strategy == "oldest_compatible_retained"

    # Case 5a: Shallow --depth 1 clone where merge_base is None -> picks newest compatible E.
    sel_shallow_none = select_closest_snapshot(
        available,
        schema_version=SCHEMA_VERSION,
        merge_base=None,
        first_parent_ancestors=(),
        is_shallow=True,
    )
    assert sel_shallow_none.commit_sha == sha_e
    assert sel_shallow_none.strategy == "shallow_clone_fallback"

    # Case 5b: Shallow --depth 1 clone where merge_base = F missed and first_parent_ancestors is empty -> picks E.
    sel_shallow_empty = select_closest_snapshot(
        available,
        schema_version=SCHEMA_VERSION,
        merge_base=sha_f,
        first_parent_ancestors=(),
        is_shallow=True,
    )
    assert sel_shallow_empty.commit_sha == sha_e
    assert sel_shallow_empty.strategy == "shallow_clone_fallback"

    # Incompatible schema version: 0 compatible candidates -> skip cleanly.
    sel_incompat = select_closest_snapshot(
        available,
        schema_version="0.0.0-incompat",
        merge_base=sha_d,
        first_parent_ancestors=(sha_c,),
    )
    assert sel_incompat.commit_sha is None
    assert sel_incompat.strategy == "no_compatible_schema"
    assert sel_incompat.compatible_count == 0


def test_404_closest_merge_base_end_to_end_real_git_all_5_cases(tmp_path: Path) -> None:
    """Exercise real Git merge-base + 404 available_snapshots fallback across all 5 table cases."""
    raw_db = _build_valid_snapshot_bytes(tmp_path, spec_title="Git Matched Snapshot")
    # Build upstream repo with history A -> B -> C -> D1 -> D -> E -> F.
    upstream = tmp_path / "upstream"
    shas = _init_git_history(upstream, ["A", "B", "C", "D1", "D", "E", "F"])

    # Retained snapshots on server: E (newest), D, C (oldest).
    retained_map = {
        shas["E"]: _make_snapshot_artifact(raw_db, commit_sha=shas["E"]),
        shas["D"]: _make_snapshot_artifact(raw_db, commit_sha=shas["D"]),
        shas["C"]: _make_snapshot_artifact(raw_db, commit_sha=shas["C"]),
    }
    available_list = [
        {"commit_sha": shas["E"], "schema_version": SCHEMA_VERSION, "built_at": "2027-01-01T17:00:00+00:00"},
        {"commit_sha": shas["D"], "schema_version": SCHEMA_VERSION, "built_at": "2027-01-01T16:00:00+00:00"},
        {"commit_sha": shas["C"], "schema_version": SCHEMA_VERSION, "built_at": "2027-01-01T15:00:00+00:00"},
    ]

    def responder(rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        q_sha = rec["query"].get("sha", "latest").lower()
        q_sv = rec["query"].get("schema_version")
        enc = rec["query"].get("encoding", "gzip")
        if q_sha == "latest" and q_sv == SCHEMA_VERSION:
            art = retained_map[shas["E"]]
            return 200, _snapshot_headers(art, encoding=enc), art["gzip_bytes"]
        if q_sha in retained_map and q_sv == SCHEMA_VERSION:
            art = retained_map[q_sha]
            return 200, _snapshot_headers(art, encoding=enc), art["gzip_bytes"]
        return (
            404,
            {"Content-Type": "application/json", "Cache-Control": "no-store"},
            json.dumps({"error": "Snapshot not found.", "available_snapshots": available_list}).encode(),
        )

    def _run_branch_case(branch_name: str, base_label: str) -> Any:
        _git(upstream, "checkout", "-B", branch_name, shas[base_label])
        feat_file = f"feat_{branch_name}.txt"
        (upstream / feat_file).write_text("feature work\n", encoding="utf-8")
        _git(upstream, "add", feat_file)
        _git(upstream, "commit", "-m", f"feature on {base_label}")
        with _LocalTestServer(responder) as srv:
            return pull_remote_index(
                upstream,
                upstream / "eidos",
                url=srv.base_url,
                repo_id=42,
                encoding="gzip",
                force=True,
                no_sync=True,
                env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
            )

    # Case 1: Exact hit (merge_base = D).
    res_exact = _run_branch_case("feat-d", "D")
    assert res_exact.status == "pulled"
    assert res_exact.commit_sha == shas["D"]
    assert res_exact.selection_strategy == "exact_match"

    # Case 2: Fresh branch ahead of cache (merge_base = F -> 404 -> selects E).
    res_ahead = _run_branch_case("feat-f", "F")
    assert res_ahead.status == "pulled"
    assert res_ahead.commit_sha == shas["E"]
    assert res_ahead.selection_strategy == "newest_cached_ancestor"

    # Case 3: Coalesced commit (merge_base = D1 -> 404 -> selects C).
    res_coalesced = _run_branch_case("feat-d1", "D1")
    assert res_coalesced.status == "pulled"
    assert res_coalesced.commit_sha == shas["C"]
    assert res_coalesced.selection_strategy == "newest_cached_ancestor"

    # Case 4: Stale branch older than all retained (merge_base = B -> 404 -> selects C).
    res_stale = _run_branch_case("feat-b", "B")
    assert res_stale.status == "pulled"
    assert res_stale.commit_sha == shas["C"]
    assert res_stale.selection_strategy == "oldest_compatible_retained"

    # Case 5: Real shallow `--depth 1` clone at F (head=origin/main=F, empty ancestry -> 404 -> selects E).
    _git(upstream, "checkout", "main")
    shallow_dir = tmp_path / "shallow_clone"
    subprocess.run(
        ["git", "clone", "--depth", "1", f"file://{upstream}", str(shallow_dir)],
        capture_output=True,
        check=True,
    )
    ctx_shallow = resolve_local_git_context(shallow_dir)
    assert ctx_shallow.is_shallow is True
    assert ctx_shallow.first_parent_ancestors == ()
    assert ctx_shallow.history_truncated is True
    with _LocalTestServer(responder) as srv:
        res_shallow = pull_remote_index(
            shallow_dir,
            shallow_dir / "eidos",
            url=srv.base_url,
            repo_id=42,
            encoding="gzip",
            force=True,
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )
    assert res_shallow.status == "pulled"
    assert res_shallow.commit_sha == shas["E"]
    assert res_shallow.selection_strategy == "shallow_clone_fallback"


def test_404_incompatible_schema_skip_repos_fallback_and_vanished_object_retry(tmp_path: Path) -> None:
    """Test incompatible schema skip, GET /v1/repos fallback when 404 omits available_snapshots, and vanished-object retry."""
    raw_db = _build_valid_snapshot_bytes(tmp_path)
    repo = tmp_path / "fallback_repo"
    shas = _init_git_history(repo, ["C", "D", "E", "F"])
    art_d = _make_snapshot_artifact(raw_db, commit_sha=shas["D"])

    # 1. Incompatible schema skip (runs local sync unless --no-sync).
    def incompat_responder(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return (
            404,
            {"Content-Type": "application/json"},
            json.dumps(
                {
                    "error": "Snapshot not found.",
                    "available_snapshots": [{"commit_sha": shas["E"], "schema_version": "0.1.0"}],
                }
            ).encode(),
        )

    with _LocalTestServer(incompat_responder) as srv:
        res_skip = pull_remote_index(
            repo,
            repo / "eidos",
            url=srv.base_url,
            repo_id=42,
            encoding="gzip",
            no_sync=False,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )
    assert res_skip.status == "skipped"
    assert res_skip.selection_strategy == "no_compatible_schema"
    assert res_skip.skipped_reason is not None and SCHEMA_VERSION in res_skip.skipped_reason
    assert res_skip.synced is True

    # 2. 404 omits available_snapshots -> fallback to GET /v1/repos, PLUS vanished-object retry (E vanishes -> D succeeds).
    def repos_fallback_responder(rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        if rec["path"] == "/v1/repos":
            body = {
                "items": [
                    {
                        "id": 42,
                        "repo_id": 42,
                        "available_snapshots": [
                            {"commit_sha": shas["E"], "schema_version": SCHEMA_VERSION},
                            {"commit_sha": shas["D"], "schema_version": SCHEMA_VERSION},
                        ],
                    }
                ]
            }
            return 200, {"Content-Type": "application/json"}, json.dumps(body).encode()
        q_sha = rec["query"].get("sha", "").lower()
        if q_sha == shas["F"]:
            # Omit available_snapshots to trigger GET /v1/repos fallback.
            return 404, {"Content-Type": "application/json"}, json.dumps({"error": "Snapshot not found."}).encode()
        if q_sha == shas["E"]:
            # Simulate vanished backing object for E (server excludes E from available_snapshots).
            return (
                404,
                {"Content-Type": "application/json"},
                json.dumps(
                    {
                        "error": "Snapshot artifact is no longer available in object storage.",
                        "available_snapshots": [{"commit_sha": shas["D"], "schema_version": SCHEMA_VERSION}],
                    }
                ).encode(),
            )
        if q_sha == shas["D"]:
            return 200, _snapshot_headers(art_d, encoding="gzip"), art_d["gzip_bytes"]
        return 404, {"Content-Type": "application/json"}, json.dumps({"error": "Not found."}).encode()

    with _LocalTestServer(repos_fallback_responder) as srv:
        res_retry = pull_remote_index(
            repo,
            repo / "eidos",
            url=srv.base_url,
            repo_id=42,
            encoding="gzip",
            force=True,
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )
        paths = [r["path"] for r in srv.requests]
    assert "/v1/repos" in paths
    assert res_retry.status == "pulled"
    assert res_retry.commit_sha == shas["D"]

    # 3. 404 with repo truly missing in GET /v1/repos raises RemotePullError.
    def missing_repo_responder(rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        if rec["path"] == "/v1/repos":
            return 200, {"Content-Type": "application/json"}, json.dumps({"items": []}).encode()
        return 404, {"Content-Type": "application/json"}, json.dumps({"error": "Repository not found."}).encode()

    with _LocalTestServer(missing_repo_responder) as srv, pytest.raises(RemotePullError, match="Repository not found"):
        pull_remote_index(
            repo,
            repo / "eidos",
            url=srv.base_url,
            repo_id=999,
            encoding="gzip",
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )

    # 4. Explicit pinned --sha missing with compatible schema raises RemotePullError; with incompatible schema skips.
    with _LocalTestServer(incompat_responder) as srv:
        res_exp_skip = pull_remote_index(
            repo,
            repo / "eidos",
            url=srv.base_url,
            repo_id=42,
            sha="1" * 40,
            encoding="gzip",
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )
    assert res_exp_skip.status == "skipped"

    def compat_404_responder(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return (
            404,
            {"Content-Type": "application/json"},
            json.dumps(
                {
                    "error": "Snapshot not found.",
                    "available_snapshots": [{"commit_sha": shas["D"], "schema_version": SCHEMA_VERSION}],
                }
            ).encode(),
        )

    with _LocalTestServer(compat_404_responder) as srv, pytest.raises(RemotePullError, match="not found"):
        pull_remote_index(
            repo,
            repo / "eidos",
            url=srv.base_url,
            repo_id=42,
            sha="1" * 40,
            encoding="gzip",
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )


def test_integrity_failures_tampered_hashes_bombs_corrupt_sqlite_preserve_existing_db(tmp_path: Path) -> None:
    """Reject wire/raw SHA-256 mismatch, decompression bombs (gzip & zstd), bad SQLite magic, corrupt SQLite,
    missing tables, wrong schema_version, and oversized wire streams without damaging existing index.db."""
    raw_db = _build_valid_snapshot_bytes(tmp_path)
    artifact = _make_snapshot_artifact(raw_db, commit_sha="e" * 40)

    ws_repo = tmp_path / "integrity_repo"
    ws_eidos = _create_workspace(ws_repo)
    cache_dir = ws_eidos / ".cache"
    cache_dir.mkdir(parents=True)
    sentinel_bytes = b"ORIGINAL-EXISTING-DB-SENTINEL"
    (cache_dir / "index.db").write_bytes(sentinel_bytes)

    def _expect_integrity_fail(
        responder: Any,
        *,
        match: str,
        encoding: str = "gzip",
        max_wire_bytes: int = 512 * 1024 * 1024,
        max_uncompressed_bytes: int = 2 * 1024 * 1024 * 1024,
    ) -> None:
        with (
            _LocalTestServer(responder) as srv,
            pytest.raises(SnapshotIntegrityError, match=match),
        ):
            pull_remote_index(
                ws_repo,
                ws_eidos,
                url=srv.base_url,
                repo_id=42,
                sha=artifact["commit_sha"],
                encoding=encoding,
                force=True,
                no_sync=True,
                max_wire_bytes=max_wire_bytes,
                max_uncompressed_bytes=max_uncompressed_bytes,
                env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
            )
        # Existing DB is untouched and zero stray .tmp files left behind!
        assert (cache_dir / "index.db").read_bytes() == sentinel_bytes
        assert list(cache_dir.glob("*.tmp")) == []

    # 1. Wire SHA-256 mismatch.
    def bad_wire_sha(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        hdrs = _snapshot_headers(artifact, encoding="gzip")
        hdrs["X-Eidos-Snapshot-Wire-Sha256"] = "0" * 64
        return 200, hdrs, artifact["gzip_bytes"]

    _expect_integrity_fail(bad_wire_sha, match="wire SHA-256 mismatch")

    # 2. Uncompressed SHA-256 mismatch (wire SHA matches compressed bytes, raw SHA tampered).
    def bad_raw_sha(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        hdrs = _snapshot_headers(artifact, encoding="gzip")
        hdrs["X-Eidos-Snapshot-Sha256"] = "f" * 64
        return 200, hdrs, artifact["gzip_bytes"]

    _expect_integrity_fail(bad_raw_sha, match="Decompressed snapshot SHA-256 mismatch")

    # 3. Gzip decompression bomb: 2 MiB of zeros (compressed ~2 KB) with declared expected size 4096 bytes!
    bomb_raw = b"SQLite format 3\x00" + (b"\x00" * (2 * 1024 * 1024))
    bomb_gz = gzip.compress(bomb_raw, mtime=0)

    def gz_bomb(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        hdrs = {
            "ETag": f'"{hashlib.sha256(bomb_raw).hexdigest()}"',
            "X-Eidos-Repo-Id": "42",
            "X-Eidos-Branch": "main",
            "X-Eidos-Commit-Sha": artifact["commit_sha"],
            "X-Eidos-Snapshot-Sha256": hashlib.sha256(bomb_raw).hexdigest(),
            "X-Eidos-Snapshot-Wire-Sha256": hashlib.sha256(bomb_gz).hexdigest(),
            "X-Eidos-Snapshot-Encoding": "gzip",
            "X-Eidos-Snapshot-Uncompressed-Bytes": "4096",
            "X-Eidos-Schema-Version": SCHEMA_VERSION,
            "X-Eidos-Embedding-Schema-Version": "",
            "X-Eidos-Has-Embeddings": "false",
        }
        return 200, hdrs, bomb_gz

    _expect_integrity_fail(gz_bomb, match="decompression bomb")

    # 4. Zstd decompression bomb on Python 3.14+.
    if is_zstd_available():
        bomb_zst = _zstd_compress(bomb_raw)

        def zst_bomb(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
            hdrs = {
                "ETag": f'"{hashlib.sha256(bomb_raw).hexdigest()}"',
                "X-Eidos-Repo-Id": "42",
                "X-Eidos-Branch": "main",
                "X-Eidos-Commit-Sha": artifact["commit_sha"],
                "X-Eidos-Snapshot-Sha256": hashlib.sha256(bomb_raw).hexdigest(),
                "X-Eidos-Snapshot-Wire-Sha256": hashlib.sha256(bomb_zst).hexdigest(),
                "X-Eidos-Snapshot-Encoding": "zstd",
                "X-Eidos-Snapshot-Uncompressed-Bytes": "4096",
                "X-Eidos-Schema-Version": SCHEMA_VERSION,
                "X-Eidos-Embedding-Schema-Version": "",
                "X-Eidos-Has-Embeddings": "false",
            }
            return 200, hdrs, bomb_zst

        _expect_integrity_fail(zst_bomb, match="decompression bomb", encoding="zstd")

        # Corrupt / truncated zstd stream.
        def bad_zst(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
            return 200, _snapshot_headers(artifact, encoding="zstd"), artifact["zstd_bytes"][:-6]

        _expect_integrity_fail(bad_zst, match="zstd", encoding="zstd")

    # 5. Non-SQLite magic header rejected immediately during decompression.
    not_sqlite = b"NOT-A-SQLITE-FILE-PAYLOAD-1234567890"
    not_sqlite_art = _make_snapshot_artifact(not_sqlite, commit_sha=artifact["commit_sha"])

    def bad_magic(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return 200, _snapshot_headers(not_sqlite_art, encoding="gzip"), not_sqlite_art["gzip_bytes"]

    _expect_integrity_fail(bad_magic, match="SQLite 3 magic")

    # 6. Corrupt SQLite body (valid 16-byte SQLite header + garbage pages -> fails PRAGMA quick_check).
    corrupt_sqlite = b"SQLite format 3\x00" + (b"\xff" * 4096)
    corrupt_art = _make_snapshot_artifact(corrupt_sqlite, commit_sha=artifact["commit_sha"])

    def bad_quick_check(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return 200, _snapshot_headers(corrupt_art, encoding="gzip"), corrupt_art["gzip_bytes"]

    _expect_integrity_fail(bad_quick_check, match="could not be opened|quick_check|integrity")

    # 7. Valid SQLite DB with mismatched schema_version inside metadata table.
    wrong_sv_db = _build_valid_snapshot_bytes(tmp_path, mutate_schema_version="0.99.0")
    wrong_sv_art = _make_snapshot_artifact(
        wrong_sv_db, commit_sha=artifact["commit_sha"], schema_version=SCHEMA_VERSION
    )

    def bad_db_schema(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return 200, _snapshot_headers(wrong_sv_art, encoding="gzip"), wrong_sv_art["gzip_bytes"]

    _expect_integrity_fail(bad_db_schema, match="schema_version '0.99.0' does not match")

    # 8. Valid SQLite DB missing required core table (`entities`).
    missing_tbl_db = _build_valid_snapshot_bytes(tmp_path, drop_table="entities")
    missing_tbl_art = _make_snapshot_artifact(missing_tbl_db, commit_sha=artifact["commit_sha"])

    def bad_missing_tbl(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return 200, _snapshot_headers(missing_tbl_art, encoding="gzip"), missing_tbl_art["gzip_bytes"]

    _expect_integrity_fail(bad_missing_tbl, match="missing required Eidos index tables")

    # 9. Wire stream exceeding max_wire_bytes rejected before installing.
    def normal_gz(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return 200, _snapshot_headers(artifact, encoding="gzip"), artifact["gzip_bytes"]

    _expect_integrity_fail(normal_gz, match="max_wire_bytes", max_wire_bytes=16)

    # 10. Truncated gzip stream rejected.
    def trunc_gz(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return 200, _snapshot_headers(artifact, encoding="gzip"), artifact["gzip_bytes"][:-6]

    _expect_integrity_fail(trunc_gz, match="gzip")

    # 11. Incompatible X-Eidos-Schema-Version header on 200 rejected before download.
    def bad_hdr_schema(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        hdrs = _snapshot_headers(artifact, encoding="gzip")
        hdrs["X-Eidos-Schema-Version"] = "99.9.9"
        return 200, hdrs, artifact["gzip_bytes"]

    _expect_integrity_fail(bad_hdr_schema, match="schema_version '99.9.9'")


def test_redirect_security_guards_and_https_downgrade_via_opener(tmp_path: Path) -> None:
    """Validate redirect URL security rules, max redirect cap, and HTTPS->HTTP downgrade through opener."""
    # Direct validate_redirect_url checks.
    assert (
        validate_redirect_url("https://api.example.com/v1/repos/1/index-snapshot", "https://s3.example.com/k?sig=1")
        == "https://s3.example.com/k?sig=1"
    )
    assert (
        validate_redirect_url("https://api.example.com/v1/repos/1/index-snapshot", "/signed/k?sig=1")
        == "https://api.example.com/signed/k?sig=1"
    )
    for bad_loc in (
        "",
        "http://s3.example.com/downgrade",
        "file:///etc/passwd",
        "ftp://s3.example.com/obj",
        "javascript:alert(1)",
        "https://user:pass@s3.example.com/obj",
        "https://s3.example.com/a\r\nb",
        "https://s3.example.com/with space",
        "https://s3.example.com\\evil",
        "https://s3.example.com:/empty-port",
        "https:///no-host",
    ):
        with pytest.raises(RemotePullError):
            validate_redirect_url("https://api.example.com/v1/repos/1/index-snapshot", bad_loc)

    # End-to-end HTTPS -> HTTP downgrade via custom OpenerDirector.
    raw_db = _build_valid_snapshot_bytes(tmp_path)
    artifact = _make_snapshot_artifact(raw_db, commit_sha="a" * 40)
    hdrs = _snapshot_headers(artifact, encoding="gzip")

    class _FakeDowngradeOpener(urllib.request.OpenerDirector):
        def open(self, fullurl: Any, data: Any = None, timeout: float | None = None) -> Any:
            msg = email.message.Message()
            for k, v in {**hdrs, "Location": "http://insecure.s3.example.com/obj"}.items():
                msg[k] = v
            raise urllib.error.HTTPError(
                fullurl.full_url,
                302,
                "Found",
                msg,
                io.BytesIO(b""),
            )

    ws_repo = tmp_path / "downgrade_repo"
    ws_eidos = _create_workspace(ws_repo)
    with pytest.raises(RemotePullError, match="HTTPS-to-HTTP"):
        pull_remote_index(
            ws_repo,
            ws_eidos,
            url="https://api.example.com",
            repo_id=42,
            sha=artifact["commit_sha"],
            encoding="gzip",
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
            opener=_FakeDowngradeOpener(),
        )

    # Max redirect limit enforcement on real local loop server.
    def loop_responder(rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return 302, {**hdrs, "Location": "/loop-again"}, b""

    with _LocalTestServer(loop_responder) as srv, pytest.raises(RemotePullError, match="maximum redirect limit"):
        pull_remote_index(
            ws_repo,
            ws_eidos,
            url=srv.base_url,
            repo_id=42,
            sha=artifact["commit_sha"],
            encoding="gzip",
            max_redirects=2,
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )


def test_settings_precedence_and_validation_errors(tmp_path: Path) -> None:
    """Verify CLI > env > eidos.yaml precedence, token redaction in repr, and fail-closed validation."""
    cfg = EidosConfig(
        context=ContextConfig(
            index=ContextIndexConfig(
                remote_url="https://yaml.example.com/",
                repo_id=11,
                token_env="YAML_TOKEN",
                encoding="gzip",
            )
        )
    )

    # 1. YAML defaults used when CLI & env absent.
    s_yaml = resolve_remote_pull_settings(cfg, env={"YAML_TOKEN": "yaml_secret"})
    assert s_yaml.remote_url == "https://yaml.example.com"
    assert s_yaml.repo_id == 11
    assert s_yaml.token_env == "YAML_TOKEN"
    assert s_yaml.encoding == "gzip"
    assert "yaml_secret" not in repr(s_yaml)
    assert "[REDACTED]" in repr(s_yaml)

    # 2. Env vars override YAML (including leading-zero repo IDs like "007" accepted by config.py).
    s_env = resolve_remote_pull_settings(
        cfg,
        env={
            "EIDOS_INDEX_REMOTE_URL": "https://env.example.com/",
            "EIDOS_INDEX_REMOTE_REPO_ID": "007",
            "YAML_TOKEN": "yaml_secret",
        },
    )
    assert s_env.remote_url == "https://env.example.com"
    assert s_env.repo_id == 7

    # Zero-only and oversized env repo_id values remain rejected.
    for bad_env_id in ("0", "000", "99999999999999999"):
        with pytest.raises(RemotePullConfigError, match="EIDOS_INDEX_REMOTE_REPO_ID"):
            resolve_remote_pull_settings(
                cfg,
                env={
                    "EIDOS_INDEX_REMOTE_URL": "https://env.example.com",
                    "EIDOS_INDEX_REMOTE_REPO_ID": bad_env_id,
                    "YAML_TOKEN": "yaml_secret",
                },
            )

    # 3. CLI flags override both env and YAML.
    s_cli = resolve_remote_pull_settings(
        cfg,
        url="https://cli.example.com/",
        repo_id=33,
        token_env="CLI_TOKEN",
        encoding="gzip",
        env={
            "EIDOS_INDEX_REMOTE_URL": "https://env.example.com",
            "EIDOS_INDEX_REMOTE_REPO_ID": "22",
            "CLI_TOKEN": "cli_secret",
        },
    )
    assert s_cli.remote_url == "https://cli.example.com"
    assert s_cli.repo_id == 33
    assert s_cli.token_env == "CLI_TOKEN"
    assert s_cli.token == "cli_secret"

    # 4. Validation failures.
    for bad_url in (
        "",
        "ftp://example.com",
        "https://user:pass@example.com",
        "https://example.com?q=1",
        "https://example.com#frag",
        "https://example.com/a\nb",
        "https://example.com:/",
        "https://example.com:99999",
    ):
        with pytest.raises(RemotePullConfigError):
            validate_remote_base_url(bad_url)

    empty_cfg = EidosConfig()
    with pytest.raises(RemotePullConfigError, match="Remote snapshot URL"):
        resolve_remote_pull_settings(empty_cfg, env={})
    with pytest.raises(RemotePullConfigError, match="repository ID"):
        resolve_remote_pull_settings(empty_cfg, url="https://a.example.com", env={})
    with pytest.raises(RemotePullConfigError, match="authentication token"):
        resolve_remote_pull_settings(empty_cfg, url="https://a.example.com", repo_id=1, env={})
    with pytest.raises(RemotePullConfigError, match="control characters"):
        resolve_remote_pull_settings(
            empty_cfg, url="https://a.example.com", repo_id=1, env={"EIDOS_INDEX_REMOTE_TOKEN": "abc\r\n"}
        )
    for bad_tok in ("tok en", "tok\u200b", "tok\u2019", "tok\x85"):
        with pytest.raises(RemotePullConfigError) as tok_ei:
            resolve_remote_pull_settings(
                empty_cfg, url="https://a.example.com", repo_id=1, env={"EIDOS_INDEX_REMOTE_TOKEN": bad_tok}
            )
        assert bad_tok not in str(tok_ei.value)
    with pytest.raises(RemotePullConfigError, match="token environment variable"):
        resolve_remote_pull_settings(
            empty_cfg, url="https://a.example.com", repo_id=1, token_env="bad-env", env={"bad-env": "x"}
        )
    with pytest.raises(RemotePullConfigError, match="Invalid encoding"):
        resolve_remote_pull_settings(
            empty_cfg,
            url="https://a.example.com",
            repo_id=1,
            encoding="brotli",
            env={"EIDOS_INDEX_REMOTE_TOKEN": "x"},
        )
    with pytest.raises(RemotePullConfigError, match="positive integer"):
        resolve_remote_pull_settings(
            empty_cfg,
            url="https://a.example.com",
            repo_id=True,  # type: ignore[arg-type]
            env={"EIDOS_INDEX_REMOTE_TOKEN": "x"},
        )


def test_http_error_statuses_and_symlink_cache_rejection(tmp_path: Path) -> None:
    """Verify HTTP 403/429/503 error reporting (redacted) and symlinked eidos/.cache fail-closed rejection."""
    ws_repo = tmp_path / "err_repo"
    ws_eidos = _create_workspace(ws_repo)

    for status_code, extra_hdrs, expected_substr in (
        (403, {}, "HTTP 403"),
        (429, {"Retry-After": "12"}, "HTTP 429"),
        (503, {}, "HTTP 503"),
    ):

        def _err_resp(
            _rec: dict[str, Any],
            _sc: int = status_code,
            _eh: dict[str, str] = extra_hdrs,
        ) -> tuple[int, dict[str, str], bytes]:
            return (
                _sc,
                {"Content-Type": "application/json", **_eh},
                json.dumps({"error": "upstream secret_tok_999 failure"}).encode(),
            )

        with _LocalTestServer(_err_resp) as srv, pytest.raises(RemotePullError) as ei:
            pull_remote_index(
                ws_repo,
                ws_eidos,
                url=srv.base_url,
                repo_id=42,
                sha="a" * 40,
                encoding="gzip",
                no_sync=True,
                env={"EIDOS_INDEX_REMOTE_TOKEN": "secret_tok_999"},
            )
        assert expected_substr in str(ei.value)
        assert "secret_tok_999" not in str(ei.value)

    if os.name != "nt":
        outside = tmp_path / "outside_cache"
        outside.mkdir()
        sym_repo = tmp_path / "sym_repo"
        sym_eidos = _create_workspace(sym_repo)
        (sym_eidos / ".cache").symlink_to(outside)
        with pytest.raises(ValueError, match="symbolic link"):
            pull_remote_index(
                sym_repo,
                sym_eidos,
                url="https://api.example.com",
                repo_id=42,
                sha="a" * 40,
                no_sync=True,
                env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
            )


def test_cli_index_pull_json_rich_and_error_envelopes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise `eidos index pull` CLI across --json, Rich output, eidos.yaml config, 304, skipped, and error envelopes."""
    raw_db = _build_valid_snapshot_bytes(tmp_path, spec_title="CLI Pulled System")
    artifact = _make_snapshot_artifact(raw_db, repo_id=42, branch="main", commit_sha="f" * 40)
    secret_tok = "eidos_rk_cli_secret_value_0001"
    state = {"mode": "ok"}

    def api_responder(rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        if state["mode"] == "skip":
            return (
                404,
                {"Content-Type": "application/json"},
                json.dumps({"error": "Snapshot not found.", "available_snapshots": []}).encode(),
            )
        enc = rec["query"].get("encoding", "gzip")
        hdrs = _snapshot_headers(artifact, encoding=enc)
        inm = rec["headers"].get("if-none-match", "")
        if inm and inm.strip('"') == artifact["uncompressed_sha256"]:
            return 304, hdrs, b""
        body = artifact["zstd_bytes"] if enc == "zstd" else artifact["gzip_bytes"]
        return 200, hdrs, body

    with _LocalTestServer(api_responder) as srv:
        ws_repo = tmp_path / "cli_repo"
        ws_eidos = _create_workspace(
            ws_repo,
            spec_title="CLI Local System",
            extra_config_yaml=(
                "version: 1\n"
                "context:\n"
                "  index:\n"
                f"    remote_url: {srv.base_url}\n"
                "    repo_id: 42\n"
                "    token_env: CUSTOM_EIDOS_TOK\n"
                "    encoding: gzip\n"
            ),
        )
        monkeypatch.setenv("CUSTOM_EIDOS_TOK", secret_tok)

        # 1. CLI --json pull using eidos.yaml context.index settings.
        res_json = runner.invoke(
            app,
            ["index", "pull", "-p", str(ws_eidos), "--sha", artifact["commit_sha"], "--branch", "main", "--json"],
        )
        assert res_json.exit_code == 0, res_json.output
        assert secret_tok not in res_json.stdout
        payload = json.loads(res_json.stdout)
        assert payload["status"] == "pulled"
        assert payload["repo_id"] == 42
        assert payload["commit_sha"] == artifact["commit_sha"]
        assert payload["schema_version"] == SCHEMA_VERSION
        assert payload["encoding"] == "gzip"
        assert payload["synced"] is True
        assert payload["sync"] is not None

        # 2. Repeat pull in Rich mode -> 304 Not Modified + clean local sync line.
        res_304_rich = runner.invoke(
            app,
            ["index", "pull", "-p", str(ws_eidos), "--sha", artifact["commit_sha"]],
        )
        assert res_304_rich.exit_code == 0, res_304_rich.output
        assert "304 Not Modified" in res_304_rich.output
        assert secret_tok not in res_304_rich.output

        # 2b. Modify local spec and run Rich pull with --force + zstd fallback warning -> covers dirty sync + warning lines.
        (ws_eidos / "system.md").write_text(
            "---\ntype: tech/system\nid: SYS-DEMO\ntitle: Dirty Local Edit\nstatus: active\n---\n# Dirty\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(remote_pull_mod, "_get_zstd_module", lambda: None)
        res_dirty_rich = runner.invoke(
            app,
            ["index", "pull", "-p", str(ws_eidos), "--sha", artifact["commit_sha"], "--encoding", "zstd", "--force"],
        )
        monkeypatch.undo()
        monkeypatch.setenv("CUSTOM_EIDOS_TOK", secret_tok)
        assert res_dirty_rich.exit_code == 0, res_dirty_rich.output
        assert "Pulled remote index snapshot" in res_dirty_rich.output
        assert "fell back to gzip" in res_dirty_rich.output
        assert "Incremental local sync applied" in res_dirty_rich.output

        # 3. Force pull in Rich mode -> pulled summary.
        res_force_rich = runner.invoke(
            app,
            ["index", "pull", "-p", str(ws_eidos), "--sha", artifact["commit_sha"], "--force", "--no-sync"],
        )
        assert res_force_rich.exit_code == 0, res_force_rich.output
        assert "Pulled remote index snapshot" in res_force_rich.output

        # 4. Skipped status in Rich mode.
        state["mode"] = "skip"
        res_skip_rich = runner.invoke(
            app,
            ["index", "pull", "-p", str(ws_eidos), "--no-sync"],
        )
        assert res_skip_rich.exit_code == 0, res_skip_rich.output
        assert "Skipped remote snapshot pull" in res_skip_rich.output

        # 5. Structured JSON error envelopes for invalid CLI options & missing token.
        res_bad_id = runner.invoke(
            app,
            ["index", "pull", "-p", str(ws_eidos), "--repo-id", "0", "--json"],
        )
        assert res_bad_id.exit_code == 1
        assert "error" in json.loads(res_bad_id.stdout)

        monkeypatch.delenv("CUSTOM_EIDOS_TOK", raising=False)
        res_no_tok = runner.invoke(
            app,
            ["index", "pull", "-p", str(ws_eidos), "--json"],
        )
        assert res_no_tok.exit_code == 1
        err_payload = json.loads(res_no_tok.stdout)
        assert "CUSTOM_EIDOS_TOK" in err_payload["error"]


def test_remote_pull_edge_branches_headers_network_state_and_non_git(tmp_path: Path) -> None:
    """Cover remaining edge branches: header validation, network/timeout redaction, redirect failure,
    non-git sha=latest, invalid sha/branch/timeout, pull-state invalidation, and exhausted fallback retries."""
    raw_db = _build_valid_snapshot_bytes(tmp_path)
    artifact = _make_snapshot_artifact(raw_db, commit_sha="a" * 40)
    ws_repo = tmp_path / "edge_repo"
    ws_eidos = _create_workspace(ws_repo)

    # 1. Non-git workspace falls back to sha=latest cleanly.
    ctx_nongit = resolve_local_git_context(ws_repo)
    assert ctx_nongit.git_root is None
    assert ctx_nongit.merge_base is None

    def latest_responder(rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        assert rec["query"]["sha"] == "latest"
        return 200, _snapshot_headers(artifact, encoding="gzip"), artifact["gzip_bytes"]

    with _LocalTestServer(latest_responder) as srv:
        res_latest = pull_remote_index(
            ws_repo,
            ws_eidos,
            url=srv.base_url,
            repo_id=42,
            encoding="gzip",
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )
    assert res_latest.status == "pulled"
    assert res_latest.requested_sha == "latest"
    assert res_latest.selection_strategy == "shallow_clone_fallback"

    # 2. Stale/mismatched/corrupt remote_pull_state.json or deleted index.db skips If-None-Match.
    state_path = ws_eidos / ".cache" / "remote_pull_state.json"
    state_path.write_text("{not-json", encoding="utf-8")
    assert (
        remote_pull_mod._resolve_local_etag_for_request(
            ws_eidos, ws_eidos / ".cache" / "index.db", repo_id=42, schema_version=SCHEMA_VERSION, force=False
        )
        is None
    )
    state_path.write_text(
        json.dumps({"repo_id": 99, "schema_version": SCHEMA_VERSION, "uncompressed_sha256": "a" * 64}),
        encoding="utf-8",
    )
    assert (
        remote_pull_mod._resolve_local_etag_for_request(
            ws_eidos, ws_eidos / ".cache" / "index.db", repo_id=42, schema_version=SCHEMA_VERSION, force=False
        )
        is None
    )
    state_path.write_text(
        json.dumps({"repo_id": 42, "schema_version": "0.0.1", "uncompressed_sha256": "a" * 64}),
        encoding="utf-8",
    )
    assert (
        remote_pull_mod._resolve_local_etag_for_request(
            ws_eidos, ws_eidos / ".cache" / "index.db", repo_id=42, schema_version=SCHEMA_VERSION, force=False
        )
        is None
    )
    state_path.write_text(
        json.dumps({"repo_id": 42, "schema_version": SCHEMA_VERSION, "etag": f'"{"b" * 64}"'}),
        encoding="utf-8",
    )
    assert (
        remote_pull_mod._resolve_local_etag_for_request(
            ws_eidos, ws_eidos / ".cache" / "index.db", repo_id=42, schema_version=SCHEMA_VERSION, force=False
        )
        == f'"{"b" * 64}"'
    )
    (ws_eidos / ".cache" / "index.db").unlink()
    assert (
        remote_pull_mod._resolve_local_etag_for_request(
            ws_eidos, ws_eidos / ".cache" / "index.db", repo_id=42, schema_version=SCHEMA_VERSION, force=False
        )
        is None
    )

    # 3. Header parsing validation failures on 200 and 302 responses.
    base_hdrs = _snapshot_headers(artifact, encoding="gzip")
    bad_header_cases: list[tuple[dict[str, str], str]] = [
        ({**base_hdrs, "X-Eidos-Repo-Id": "not-an-int"}, "X-Eidos-Repo-Id"),
        ({**base_hdrs, "X-Eidos-Snapshot-Sha256": "short"}, "X-Eidos-Snapshot-Sha256"),
        ({**base_hdrs, "X-Eidos-Snapshot-Wire-Sha256": "short"}, "X-Eidos-Snapshot-Wire-Sha256"),
        ({**base_hdrs, "X-Eidos-Snapshot-Encoding": "lz4"}, "X-Eidos-Snapshot-Encoding"),
        ({**base_hdrs, "X-Eidos-Snapshot-Uncompressed-Bytes": "bad"}, "X-Eidos-Snapshot-Uncompressed-Bytes"),
        ({**base_hdrs, "X-Eidos-Snapshot-Uncompressed-Bytes": "5"}, "X-Eidos-Snapshot-Uncompressed-Bytes"),
        ({**base_hdrs, "X-Eidos-Schema-Version": ""}, "X-Eidos-Schema-Version"),
    ]
    for mutated_hdrs, err_pat in bad_header_cases:
        with pytest.raises(SnapshotIntegrityError, match=err_pat):
            remote_pull_mod._parse_snapshot_headers(
                mutated_hdrs,
                requested_encoding="gzip",
                require_download_fields=True,
            )

    # 4. Content-Length mismatch, invalid Content-Length, max_uncompressed_bytes cap, and short decompressed payload.
    with pytest.raises(SnapshotIntegrityError, match="Content-Length"):
        remote_pull_mod._parse_content_length({"Content-Length": "abc"})

    with pytest.raises(SnapshotIntegrityError, match="max_uncompressed_bytes"):
        remote_pull_mod._stream_verify_and_decompress_to_file(
            io.BytesIO(artifact["gzip_bytes"]),
            out_fh=io.BytesIO(),
            meta=remote_pull_mod._parse_snapshot_headers(
                base_hdrs, requested_encoding="gzip", require_download_fields=True
            ),
            declared_content_length=len(artifact["gzip_bytes"]),
            max_wire_bytes=10 * 1024 * 1024,
            max_uncompressed_bytes=128,
        )

    with pytest.raises(SnapshotIntegrityError, match="wire stream size mismatch"):
        remote_pull_mod._stream_verify_and_decompress_to_file(
            io.BytesIO(artifact["gzip_bytes"]),
            out_fh=io.BytesIO(),
            meta=remote_pull_mod._parse_snapshot_headers(
                base_hdrs, requested_encoding="gzip", require_download_fields=True
            ),
            declared_content_length=len(artifact["gzip_bytes"]) + 10,
            max_wire_bytes=10 * 1024 * 1024,
            max_uncompressed_bytes=10 * 1024 * 1024,
        )

    bigger_hdrs = {**base_hdrs, "X-Eidos-Snapshot-Uncompressed-Bytes": str(len(raw_db) + 100)}
    with pytest.raises(SnapshotIntegrityError, match="Decompressed snapshot size mismatch"):
        remote_pull_mod._stream_verify_and_decompress_to_file(
            io.BytesIO(artifact["gzip_bytes"]),
            out_fh=io.BytesIO(),
            meta=remote_pull_mod._parse_snapshot_headers(
                bigger_hdrs, requested_encoding="gzip", require_download_fields=True
            ),
            declared_content_length=len(artifact["gzip_bytes"]),
            max_wire_bytes=10 * 1024 * 1024,
            max_uncompressed_bytes=10 * 1024 * 1024,
        )

    # 5. Redirect hop HTTP 403 error and 302 with incompatible schema version.
    def hop_403_responder(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return 403, {"Content-Type": "application/json"}, json.dumps({"error": "presigned expired secret_tok"}).encode()

    with _LocalTestServer(hop_403_responder) as s3_err:

        def api_302_err(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
            return 302, {**base_hdrs, "Location": f"{s3_err.base_url}/expired"}, b""

        with _LocalTestServer(api_302_err) as api_err, pytest.raises(RemotePullError) as hop_ei:
            pull_remote_index(
                ws_repo,
                ws_eidos,
                url=api_err.base_url,
                repo_id=42,
                sha="a" * 40,
                encoding="gzip",
                no_sync=True,
                env={"EIDOS_INDEX_REMOTE_TOKEN": "secret_tok"},
            )
        assert "HTTP 403" in str(hop_ei.value)
        assert "secret_tok" not in str(hop_ei.value)

    def api_302_bad_schema(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return 302, {**base_hdrs, "X-Eidos-Schema-Version": "0.0.0", "Location": "http://127.0.0.1/never"}, b""

    with _LocalTestServer(api_302_bad_schema) as api_bs, pytest.raises(SnapshotIntegrityError, match="schema_version"):
        pull_remote_index(
            ws_repo,
            ws_eidos,
            url=api_bs.base_url,
            repo_id=42,
            sha="a" * 40,
            encoding="gzip",
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "secret_tok"},
        )

    # 6. Network URLError and TimeoutError with Bearer token redaction.
    class _NetFailOpener(urllib.request.OpenerDirector):
        def __init__(self, exc: Exception) -> None:
            super().__init__()
            self._exc = exc

        def open(self, fullurl: Any, data: Any = None, timeout: float | None = None) -> Any:
            raise self._exc

    for exc in (
        urllib.error.URLError("dns failed for secret_tok"),
        TimeoutError("timed out secret_tok"),
        http.client.RemoteDisconnected("remote closed Bearer leaked_other_tok and secret_tok"),
    ):
        with pytest.raises(RemotePullError) as net_ei:
            pull_remote_index(
                ws_repo,
                ws_eidos,
                url="https://api.example.com",
                repo_id=42,
                sha="a" * 40,
                encoding="gzip",
                no_sync=True,
                env={"EIDOS_INDEX_REMOTE_TOKEN": "secret_tok"},
                opener=_NetFailOpener(exc),
            )
        assert "secret_tok" not in str(net_ei.value)
        assert "leaked_other_tok" not in str(net_ei.value)

    # 6b. Mid-stream http.client.IncompleteRead and TimeoutError during snapshot download wrap cleanly into RemotePullError.
    for enc in ("gzip", "zstd") if is_zstd_available() else ("gzip",):
        enc_hdrs = _snapshot_headers(artifact, encoding=enc)
        enc_meta = remote_pull_mod._parse_snapshot_headers(
            enc_hdrs, requested_encoding=enc, require_download_fields=True
        )
        for stream_exc in (
            http.client.IncompleteRead(b"partial", expected=1024),
            TimeoutError("socket read timed out Bearer leaked_mid_tok"),
        ):

            class _FailingReadStream:
                def __init__(self, err: Exception) -> None:
                    self._err = err
                    self._reads = 0

                def read(self, _n: int = -1) -> bytes:
                    self._reads += 1
                    if self._reads == 1:
                        return b"" if isinstance(self._err, StopIteration) else (_ for _ in ()).throw(self._err)
                    return b""

            with pytest.raises(RemotePullError, match="interrupted") as st_ei:
                remote_pull_mod._stream_verify_and_decompress_to_file(
                    _FailingReadStream(stream_exc),
                    out_fh=io.BytesIO(),
                    meta=enc_meta,
                    declared_content_length=None,
                    max_wire_bytes=10 * 1024 * 1024,
                    max_uncompressed_bytes=10 * 1024 * 1024,
                    secret_token="secret_tok",
                )
            assert "leaked_mid_tok" not in str(st_ei.value)

    # Mid-stream error reading bounded JSON error response wraps cleanly.
    class _FailErrStream:
        def read(self, _n: int = -1) -> bytes:
            raise http.client.IncompleteRead(b"{", expected=50)

    with pytest.raises(RemotePullError, match="interrupted"):
        remote_pull_mod._read_bounded_stream_bytes(_FailErrStream(), max_bytes=1024, secret_token="secret_tok")

    # 6c. Cross-repo X-Eidos-Repo-Id mismatch rejected on 200, 302 (before S3), and 304.
    wrong_repo_hdrs = {**base_hdrs, "X-Eidos-Repo-Id": "999"}

    def api_200_wrong_repo(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return 200, wrong_repo_hdrs, artifact["gzip_bytes"]

    with _LocalTestServer(api_200_wrong_repo) as srv_wr, pytest.raises(SnapshotIntegrityError, match="X-Eidos-Repo-Id"):
        pull_remote_index(
            ws_repo,
            ws_eidos,
            url=srv_wr.base_url,
            repo_id=42,
            sha="a" * 40,
            encoding="gzip",
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )

    def api_302_wrong_repo(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return 302, {**wrong_repo_hdrs, "Location": "http://127.0.0.1/never"}, b""

    with (
        _LocalTestServer(api_302_wrong_repo) as srv_wr302,
        pytest.raises(SnapshotIntegrityError, match="X-Eidos-Repo-Id"),
    ):
        pull_remote_index(
            ws_repo,
            ws_eidos,
            url=srv_wr302.base_url,
            repo_id=42,
            sha="a" * 40,
            encoding="gzip",
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )

    def api_304_wrong_repo(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return 304, wrong_repo_hdrs, b""

    with (
        _LocalTestServer(api_304_wrong_repo) as srv_wr304,
        pytest.raises(SnapshotIntegrityError, match="X-Eidos-Repo-Id"),
    ):
        pull_remote_index(
            ws_repo,
            ws_eidos,
            url=srv_wr304.base_url,
            repo_id=42,
            sha="a" * 40,
            encoding="gzip",
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )

    # Generic Bearer redaction even when secret is None.
    assert remote_pull_mod._redact_secret("Failed with Bearer abc.def_123!", None) == "Failed with Bearer [REDACTED]"

    # 7. Invalid --sha, --branch, timeout_seconds <= 0, and non-numeric env repo_id.
    with pytest.raises(RemotePullConfigError, match="--sha"):
        pull_remote_index(
            ws_repo,
            ws_eidos,
            url="https://api.example.com",
            repo_id=42,
            sha="not-hex!",
            env={"EIDOS_INDEX_REMOTE_TOKEN": "t"},
        )
    with pytest.raises(RemotePullConfigError, match="--branch"):
        pull_remote_index(
            ws_repo,
            ws_eidos,
            url="https://api.example.com",
            repo_id=42,
            branch="-bad",
            env={"EIDOS_INDEX_REMOTE_TOKEN": "t"},
        )
    with pytest.raises(RemotePullConfigError, match="timeout_seconds"):
        resolve_remote_pull_settings(
            EidosConfig(),
            url="https://api.example.com",
            repo_id=42,
            timeout_seconds=0,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "t"},
        )
    with pytest.raises(RemotePullConfigError, match="EIDOS_INDEX_REMOTE_REPO_ID"):
        resolve_remote_pull_settings(
            EidosConfig(),
            url="https://api.example.com",
            env={"EIDOS_INDEX_REMOTE_REPO_ID": "abc", "EIDOS_INDEX_REMOTE_TOKEN": "t"},
        )

    # 8. Repeated vanished-object 404s exhaust retry cap cleanly.
    cands = [
        {"commit_sha": "1" * 40, "schema_version": SCHEMA_VERSION},
        {"commit_sha": "2" * 40, "schema_version": SCHEMA_VERSION},
        {"commit_sha": "3" * 40, "schema_version": SCHEMA_VERSION},
        {"commit_sha": "4" * 40, "schema_version": SCHEMA_VERSION},
    ]

    def always_404(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return (
            404,
            {"Content-Type": "application/json"},
            json.dumps({"error": "vanished", "available_snapshots": cands}).encode(),
        )

    with _LocalTestServer(always_404) as srv404, pytest.raises(RemotePullError, match="retrying"):
        pull_remote_index(
            ws_repo,
            ws_eidos,
            url=srv404.base_url,
            repo_id=42,
            encoding="gzip",
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )
