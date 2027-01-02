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
import logging
import os
import socket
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

import eidos.core.index.remote as remote_pull_mod
import eidos.core.index.remote.config as remote_config_mod
from eidos.cli.main import app
from eidos.core.index.graph.graph_index import ArchitecturalIndex, close_cached_index, get_architectural_index
from eidos.core.index.graph.storage import SCHEMA_VERSION
from eidos.core.index.remote import (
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
        f"---\ntype: product/system\nid: SYS-DEMO\ntitle: {spec_title}\nstatus: active\n---\n# {spec_title}\n",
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
    journal_mode: str = "DELETE",
) -> bytes:
    """Build a real synced Eidos SQLite snapshot exported cleanly in the requested journal mode."""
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
        dst_conn.execute(f"PRAGMA journal_mode = {journal_mode};")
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
def test_inv_index_remote_snapshot_pull(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-INDEX-REMOTE-SNAPSHOT-PULL: End-to-end verification of direct 200 (zstd & gzip), zstd->gzip fallback,
    conditional 304, presigned 302 with Authorization stripped & X-Eidos-* preserved, HTTPS->HTTP downgrade &
    malformed Location block, 404 Closest Merge-Base selection + GET /v1/repos fallback, integrity & decompression
    bomb rejection, WAL-mode snapshot sidecar cleanup, CLI `eidos index pull`, sync_after/skip_if_exists, and zero
    Bearer token leakage."""
    secret_token = "eidos_rk_super_secret_invariant_token_987654"
    raw_db = _build_valid_snapshot_bytes(tmp_path, spec_title="Pulled Invariant System")
    artifact = _make_snapshot_artifact(raw_db, repo_id=42, branch="main", commit_sha="a" * 40)

    # Secondary server simulating presigned S3/RustFS object storage (emits NO X-Eidos-* headers!)
    def s3_responder(rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        enc = rec["query"].get("enc", "gzip")
        body = artifact["zstd_bytes"] if enc == "zstd" else artifact["gzip_bytes"]
        return 200, {"Content-Type": "application/octet-stream"}, body

    mode: dict[str, Any] = {"redirect": False, "force_401": False, "malformed_302": False}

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
            if mode["malformed_302"]:
                return 302, {**hdrs, "Location": "http://[::1/bad"}, b""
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
            ws_eidos = _create_workspace(
                ws_repo,
                spec_title="Local Edited System",
                extra_config_yaml=(
                    "version: 1\n"
                    "context:\n"
                    "  index:\n"
                    f"    remote_url: {api_srv.base_url}\n"
                    "    repo_id: 42\n"
                    "    encoding: gzip\n"
                ),
            )

            # Seed stale SQLite files/sidecars before pull to verify atomic swap & cleanup.
            cache_dir = ws_eidos / ".cache"
            cache_dir.mkdir(parents=True)
            (cache_dir / "index.db").write_bytes(b"stale-old-db")
            (cache_dir / "index.db-wal").write_bytes(b"stale-wal")
            (cache_dir / "index.db-shm").write_bytes(b"stale-shm")
            (cache_dir / "index.db-journal").write_bytes(b"stale-journal")

            # 1. Direct 200 stream (zstd on Python 3.14+, gzip otherwise) + sync_after=False to inspect pure pulled DB.
            preferred_enc = "zstd" if is_zstd_available() else "gzip"
            res_200 = pull_remote_index(
                ws_repo,
                ws_eidos,
                url=api_srv.base_url,
                repo_id=42,
                sha=artifact["commit_sha"],
                encoding=preferred_enc,
                sync_after=False,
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

            # 1b. skip_if_exists=True skips cleanly with zero extra HTTP calls when index.db already exists.
            pre_req_count = len(api_srv.requests)
            res_exists = pull_remote_index(
                ws_repo,
                ws_eidos,
                url=api_srv.base_url,
                repo_id=42,
                sha=artifact["commit_sha"],
                sync_after=False,
                skip_if_exists=True,
                env={"EIDOS_INDEX_REMOTE_TOKEN": secret_token},
            )
            assert res_exists.status == "skipped"
            assert res_exists.skipped_reason == "local_index_already_exists"
            assert res_exists.synced is False
            assert len(api_srv.requests) == pre_req_count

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
            mode["redirect"] = False

            # 4. HTTPS->HTTP downgrade & malformed 302 Location blocked as RemotePullError (never raw ValueError).
            with pytest.raises(RemotePullError, match="HTTPS-to-HTTP"):
                validate_redirect_url("https://api.example.com/v1/repos/42/index-snapshot", "http://s3.example.com/obj")
            mode["malformed_302"] = True
            with pytest.raises(RemotePullError):
                pull_remote_index(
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
            mode["malformed_302"] = False

            # 5. zstd -> gzip fallback when compression.zstd is unavailable.
            with monkeypatch.context() as mp:
                mp.setattr(remote_config_mod, "_get_zstd_module", lambda: None)
                res_fb = pull_remote_index(
                    ws_repo,
                    ws_eidos,
                    url=api_srv.base_url,
                    repo_id=42,
                    sha=artifact["commit_sha"],
                    encoding="zstd",
                    force=True,
                    no_sync=True,
                    env={"EIDOS_INDEX_REMOTE_TOKEN": secret_token},
                )
            assert res_fb.status == "pulled"
            assert res_fb.encoding == "gzip"
            assert res_fb.encoding_fallback_reason is not None

            # 6. CLI `eidos index pull --json` reads eidos/eidos.yaml + env token and redacts secrets.
            with monkeypatch.context() as mp:
                mp.setenv("EIDOS_INDEX_REMOTE_TOKEN", secret_token)
                cli_res = runner.invoke(
                    app,
                    ["index", "pull", "-p", str(ws_eidos), "--sha", artifact["commit_sha"], "--force", "--json"],
                )
            assert cli_res.exit_code == 0, cli_res.output
            assert secret_token not in cli_res.stdout
            cli_payload = json.loads(cli_res.stdout)
            assert cli_payload["status"] == "pulled"
            assert cli_payload["repo_id"] == 42
            assert cli_payload["synced"] is True

            # 7. Token redaction on server error echoing Bearer token.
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

    # 8. 404 Closest Merge-Base selection + GET /v1/repos fallback on real Git repo.
    git_repo = tmp_path / "inv_git_repo"
    git_shas = _init_git_history(git_repo, ["C", "D", "E"])
    art_d = _make_snapshot_artifact(raw_db, commit_sha=git_shas["D"])

    def git_404_responder(rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        if rec["path"] == "/v1/repos":
            body = {
                "items": [
                    {
                        "id": 42,
                        "available_snapshots": [
                            {"commit_sha": git_shas["D"], "schema_version": SCHEMA_VERSION},
                            {"commit_sha": git_shas["C"], "schema_version": "0.1.0"},
                        ],
                    }
                ]
            }
            return 200, {"Content-Type": "application/json"}, json.dumps(body).encode()
        if rec["query"].get("sha", "").lower() == git_shas["D"]:
            return 200, _snapshot_headers(art_d, encoding="gzip"), art_d["gzip_bytes"]
        return 404, {"Content-Type": "application/json"}, json.dumps({"error": "Snapshot not found."}).encode()

    with _LocalTestServer(git_404_responder) as git_srv:
        res_404 = pull_remote_index(
            git_repo,
            git_repo / "eidos",
            url=git_srv.base_url,
            repo_id=42,
            encoding="gzip",
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": secret_token},
        )
        assert "/v1/repos" in [r["path"] for r in git_srv.requests]
    assert res_404.status == "pulled"
    assert res_404.commit_sha == git_shas["D"]
    assert res_404.selection_strategy == "newest_cached_ancestor"

    # 9. Integrity & decompression-bomb rejection preserves existing index.db and leaves zero temp files.
    bomb_raw = b"SQLite format 3\x00" + (b"\x00" * (2 * 1024 * 1024))
    bomb_gz = gzip.compress(bomb_raw, mtime=0)
    prev_db_bytes = (git_repo / "eidos" / ".cache" / "index.db").read_bytes()

    def bomb_responder(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        hdrs = {
            "ETag": f'"{hashlib.sha256(bomb_raw).hexdigest()}"',
            "X-Eidos-Repo-Id": "42",
            "X-Eidos-Branch": "main",
            "X-Eidos-Commit-Sha": "a" * 40,
            "X-Eidos-Snapshot-Sha256": hashlib.sha256(bomb_raw).hexdigest(),
            "X-Eidos-Snapshot-Wire-Sha256": hashlib.sha256(bomb_gz).hexdigest(),
            "X-Eidos-Snapshot-Encoding": "gzip",
            "X-Eidos-Snapshot-Uncompressed-Bytes": "4096",
            "X-Eidos-Schema-Version": SCHEMA_VERSION,
            "X-Eidos-Embedding-Schema-Version": "",
            "X-Eidos-Has-Embeddings": "false",
        }
        return 200, hdrs, bomb_gz

    with (
        _LocalTestServer(bomb_responder) as bomb_srv,
        pytest.raises(SnapshotIntegrityError, match="decompression bomb"),
    ):
        pull_remote_index(
            git_repo,
            git_repo / "eidos",
            url=bomb_srv.base_url,
            repo_id=42,
            sha="a" * 40,
            encoding="gzip",
            force=True,
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": secret_token},
        )
    assert (git_repo / "eidos" / ".cache" / "index.db").read_bytes() == prev_db_bytes
    assert list((git_repo / "eidos" / ".cache").glob(".index.db.pull.*")) == []

    # 10. Real WAL-mode SQLite snapshot (header bytes 18-19 == 2,2) leaves zero temp/WAL/SHM sidecars.
    wal_raw_db = _build_valid_snapshot_bytes(tmp_path, spec_title="WAL Mode Snapshot", journal_mode="WAL")
    assert wal_raw_db[18:20] == b"\x02\x02"
    wal_art = _make_snapshot_artifact(wal_raw_db, repo_id=42, commit_sha="b" * 40)
    wal_repo = tmp_path / "inv_wal_repo"
    wal_eidos = _create_workspace(wal_repo)

    def wal_responder(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return 200, _snapshot_headers(wal_art, encoding="gzip"), wal_art["gzip_bytes"]

    with _LocalTestServer(wal_responder) as wal_srv:
        res_wal = pull_remote_index(
            wal_repo,
            wal_eidos,
            url=wal_srv.base_url,
            repo_id=42,
            sha=wal_art["commit_sha"],
            encoding="gzip",
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": secret_token},
        )
    assert res_wal.status == "pulled"
    wal_cache = wal_eidos / ".cache"
    assert list(wal_cache.glob(".index.db.pull.*")) == []
    assert not any(p.name.endswith(("-wal", "-shm", "-journal")) for p in wal_cache.iterdir())

    # 11. Cold auto-seed via ArchitecturalIndex._ensure_synced() (auto_seed=true / EIDOS_INDEX_AUTO_SEED) catches up
    #     local uncommitted edits with sync_after=False & skip_if_exists=True, and skips when EIDOS_INDEX_AUTO_SEED=0.
    seed_repo = tmp_path / "inv_autoseed_repo"
    seed_shas = _init_git_history(seed_repo, ["A"])
    seed_eidos = seed_repo / "eidos"
    seed_db = _inject_sentinel_embedding(
        _build_valid_snapshot_bytes(tmp_path, spec_title="Git History System"),
        tmp_path,
        entity_id="CMP-DEMO",
    )
    seed_art = _make_snapshot_artifact(seed_db, repo_id=42, branch="main", commit_sha=seed_shas["A"])

    def seed_responder(rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        assert rec["headers"].get("authorization") == f"Bearer {secret_token}"
        return 200, _snapshot_headers(seed_art, encoding="gzip"), seed_art["gzip_bytes"]

    with _LocalTestServer(seed_responder) as seed_srv:
        (seed_eidos / "eidos.yaml").write_text(
            "version: 1\n"
            "context:\n"
            "  index:\n"
            f"    remote_url: {seed_srv.base_url}\n"
            "    repo_id: 42\n"
            "    encoding: gzip\n"
            "    auto_seed: true\n",
            encoding="utf-8",
        )
        (seed_eidos / "system.md").write_text(
            "---\ntype: product/system\nid: SYS-DEMO\ntitle: Invariant Local Catchup\nstatus: active\n---\n"
            "# Invariant Local Catchup\n",
            encoding="utf-8",
        )
        with monkeypatch.context() as mp:
            mp.setenv("EIDOS_INDEX_REMOTE_TOKEN", secret_token)
            mp.setenv("EIDOS_INDEX_AUTO_SEED", "0")
            idx_off = ArchitecturalIndex(repo_root=seed_repo, eidos_dir=seed_eidos)
            try:
                assert idx_off._maybe_auto_seed() is False
            finally:
                idx_off.close()
            assert seed_srv.requests == []

            mp.delenv("EIDOS_INDEX_AUTO_SEED", raising=False)
            idx_seed = ArchitecturalIndex(repo_root=seed_repo, eidos_dir=seed_eidos)
            try:
                assert not (seed_eidos / ".cache" / "index.db").exists()
                idx_seed._ensure_synced()
                ents_seed = {e["id"]: e["title"] for e in idx_seed.get_entities()}
                assert ents_seed["SYS-DEMO"] == "Invariant Local Catchup"
            finally:
                idx_seed.close()
        assert len(seed_srv.requests) == 1
        assert (seed_eidos / ".cache" / "remote_pull_state.json").is_file()
        with contextlib.closing(sqlite3.connect(str(seed_eidos / ".cache" / "index.db"))) as sconn:
            assert (
                sconn.execute("SELECT model_id FROM spec_embeddings WHERE entity_id = 'CMP-DEMO';").fetchone()[0]
                == "sentinel-remote-model"
            )


def test_zstd_unavailable_falls_back_cleanly_to_gzip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When compression.zstd is unavailable (Python 3.11-3.13), zstd falls back cleanly to encoding=gzip."""
    raw_db = _build_valid_snapshot_bytes(tmp_path)
    artifact = _make_snapshot_artifact(raw_db, commit_sha="b" * 40)

    monkeypatch.setattr(remote_config_mod, "_get_zstd_module", lambda: None)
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
        "https://s3.example.com/a\x7fb",
        "https://s3.example.com/a\x80b",
        "https://s3.example.com/a\x85b",
        "https://s3.example.com/a\x9fb",
        "https://s3.example.com/with space",
        "https://s3.example.com\\evil",
        "https://s3.example.com:/empty-port",
        "https:///no-host",
        "http://[::1/bad",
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

    # W2: Real 302 (and 301/307/308) with malformed Location 'http://[::1/bad' must raise RemotePullError (never raw ValueError).
    for status_3xx in (301, 302, 303, 307, 308):

        def _bad_loc_responder(
            _rec: dict[str, Any],
            _sc: int = status_3xx,
        ) -> tuple[int, dict[str, str], bytes]:
            return _sc, {**hdrs, "Location": "http://[::1/bad"}, b""

        with _LocalTestServer(_bad_loc_responder) as bad_srv:
            try:
                pull_remote_index(
                    ws_repo,
                    ws_eidos,
                    url=bad_srv.base_url,
                    repo_id=42,
                    sha=artifact["commit_sha"],
                    encoding="gzip",
                    no_sync=True,
                    env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
                )
            except RemotePullError as exc:
                assert "malformed redirect" in str(exc).lower() or "blocked" in str(exc).lower()
            else:
                pytest.fail(f"Expected RemotePullError for HTTP {status_3xx} malformed Location")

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

    # 1. YAML defaults used when CLI & env absent (or when EIDOS_INDEX_REMOTE_URL is pure spaces/tabs).
    s_yaml = resolve_remote_pull_settings(cfg, env={"YAML_TOKEN": "yaml_secret", "EIDOS_INDEX_REMOTE_URL": "  \t "})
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

    # W6: Trailing C0/C1 control chars on EIDOS_INDEX_REMOTE_URL fail closed rather than being stripped.
    for bad_env_url in (
        "https://env.example.com\n",
        "https://env.example.com\r",
        "https://env.example.com\x85",
        "https://env.example.com\x9f",
    ):
        with pytest.raises(RemotePullConfigError, match="control characters"):
            resolve_remote_pull_settings(
                cfg,
                env={
                    "EIDOS_INDEX_REMOTE_URL": bad_env_url,
                    "YAML_TOKEN": "yaml_secret",
                },
            )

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

    # 4. Validation failures (including C1 control-char parity W6).
    for bad_url in (
        "",
        "ftp://example.com",
        "https://user:pass@example.com",
        "https://example.com?q=1",
        "https://example.com#frag",
        "https://example.com/a\nb",
        "https://example.com/a\x7fb",
        "https://example.com/a\x80b",
        "https://example.com/a\x85b",
        "https://example.com/a\x9fb",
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
    """Verify HTTP 403/429/503 error reporting (redacted Retry-After & body) and symlinked eidos/.cache rejection."""
    ws_repo = tmp_path / "err_repo"
    ws_eidos = _create_workspace(ws_repo)

    for status_code, extra_hdrs, expected_substr, forbidden_substr in (
        (403, {}, "HTTP 403", ""),
        (429, {"Retry-After": "12"}, "(Retry-After: 12s)", ""),
        (
            429,
            {"Retry-After": "Wed, 21 Oct 2027 07:28:00 GMT"},
            "(Retry-After: Wed, 21 Oct 2027 07:28:00 GMT)",
            "GMTs)",
        ),
        (429, {"Retry-After": "Bearer secret_tok_999"}, "(Retry-After: Bearer [REDACTED])", "[REDACTED]s)"),
        (503, {}, "HTTP 503", ""),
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
        msg = str(ei.value)
        assert expected_substr in msg
        assert "secret_tok_999" not in msg
        if forbidden_substr:
            assert forbidden_substr not in msg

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
            "---\ntype: product/system\nid: SYS-DEMO\ntitle: Dirty Local Edit\nstatus: active\n---\n# Dirty\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(remote_config_mod, "_get_zstd_module", lambda: None)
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


def test_wal_mode_snapshot_pull_cleans_up_sidecars_and_temp_files(tmp_path: Path) -> None:
    """W1: Pulling a REAL WAL-mode SQLite snapshot (header bytes 18-19 == 2,2) leaves zero temp/WAL/SHM files."""
    wal_raw = _build_valid_snapshot_bytes(tmp_path, spec_title="Real WAL Snapshot", journal_mode="WAL")
    assert wal_raw[18:20] == b"\x02\x02", f"Expected SQLite WAL header bytes (2, 2), got {wal_raw[18:20]!r}"
    wal_art = _make_snapshot_artifact(wal_raw, repo_id=42, commit_sha="9" * 40)

    ws_repo = tmp_path / "wal_pull_repo"
    ws_eidos = _create_workspace(ws_repo)

    def ok_wal_responder(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return 200, _snapshot_headers(wal_art, encoding="gzip"), wal_art["gzip_bytes"]

    with _LocalTestServer(ok_wal_responder) as srv:
        res = pull_remote_index(
            ws_repo,
            ws_eidos,
            url=srv.base_url,
            repo_id=42,
            sha=wal_art["commit_sha"],
            encoding="gzip",
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )
    assert res.status == "pulled"
    cache_dir = ws_eidos / ".cache"
    assert list(cache_dir.glob(".index.db.pull.*")) == []
    assert not any(p.name.endswith(("-wal", "-shm", "-journal")) for p in cache_dir.iterdir())
    with contextlib.closing(sqlite3.connect(str(cache_dir / "index.db"))) as check_conn:
        row = check_conn.execute("SELECT title FROM entities WHERE id = 'SYS-DEMO';").fetchone()
        assert row is not None and row[0] == "Real WAL Snapshot"

    # Also verify a WAL-mode snapshot that FAILS _verify_staged_sqlite_snapshot leaves zero temp or -shm/-wal sidecars.
    bad_wal_raw = _build_valid_snapshot_bytes(
        tmp_path,
        spec_title="Bad Schema WAL Snapshot",
        mutate_schema_version="0.0.1-bad",
        journal_mode="WAL",
    )
    assert bad_wal_raw[18:20] == b"\x02\x02"
    bad_wal_art = _make_snapshot_artifact(bad_wal_raw, repo_id=42, commit_sha="8" * 40, schema_version=SCHEMA_VERSION)

    def bad_wal_responder(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return 200, _snapshot_headers(bad_wal_art, encoding="gzip"), bad_wal_art["gzip_bytes"]

    with (
        _LocalTestServer(bad_wal_responder) as bad_srv,
        pytest.raises(SnapshotIntegrityError, match=r"schema_version '0\.0\.1-bad'"),
    ):
        pull_remote_index(
            ws_repo,
            ws_eidos,
            url=bad_srv.base_url,
            repo_id=42,
            sha=bad_wal_art["commit_sha"],
            encoding="gzip",
            force=True,
            no_sync=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )
    assert list(cache_dir.glob(".index.db.pull.*")) == []
    assert not any(p.name.endswith(("-wal", "-shm", "-journal")) for p in cache_dir.iterdir())


def test_http_streams_closed_on_header_and_content_length_errors(tmp_path: Path) -> None:
    """W3: HTTP streams are always closed when header validation (304/200/302) or Content-Length parsing fails."""
    raw_db = _build_valid_snapshot_bytes(tmp_path)
    artifact = _make_snapshot_artifact(raw_db, commit_sha="a" * 40)
    base_hdrs = _snapshot_headers(artifact, encoding="gzip")
    ws_repo = tmp_path / "stream_close_repo"
    ws_eidos = _create_workspace(ws_repo)

    class _TrackableResponse:
        def __init__(self, status: int, hdrs: dict[str, str], body: bytes = b"") -> None:
            self.status = status
            self.code = status
            msg = email.message.Message()
            for k, v in hdrs.items():
                msg[k] = v
            self.headers = msg
            self._buf = io.BytesIO(body)
            self.closed = False

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def close(self) -> None:
            self.closed = True

    class _SingleResponseOpener(urllib.request.OpenerDirector):
        def __init__(self, resp: _TrackableResponse) -> None:
            super().__init__()
            self._resp = resp

        def open(self, fullurl: Any, data: Any = None, timeout: float | None = None) -> Any:
            return self._resp

    cases: list[tuple[int, dict[str, str], str]] = [
        (304, {**base_hdrs, "X-Eidos-Snapshot-Uncompressed-Bytes": "not-an-int"}, "Uncompressed-Bytes"),
        (200, {**base_hdrs, "X-Eidos-Snapshot-Sha256": "invalid"}, "X-Eidos-Snapshot-Sha256"),
        (302, {**base_hdrs, "X-Eidos-Snapshot-Sha256": "invalid", "Location": "https://s3.example.com/o"}, "Sha256"),
        (200, {**base_hdrs, "Content-Length": "not-numeric"}, "Content-Length"),
    ]
    for status_code, resp_hdrs, err_match in cases:
        resp = _TrackableResponse(status_code, resp_hdrs, body=artifact["gzip_bytes"])
        with pytest.raises(SnapshotIntegrityError, match=err_match):
            pull_remote_index(
                ws_repo,
                ws_eidos,
                url="https://api.example.com",
                repo_id=42,
                sha="a" * 40,
                encoding="gzip",
                no_sync=True,
                env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
                opener=_SingleResponseOpener(resp),
            )
        assert resp.closed is True, f"Stream leaked open on HTTP {status_code} ({err_match})"


def test_vanished_compatible_snapshots_raise_error_for_one_and_two_candidates(tmp_path: Path) -> None:
    """W4: When 1 or 2 schema-compatible candidates all 404 on retry, raise RemotePullError (never false skip)."""
    repo = tmp_path / "vanished_repo"
    shas = _init_git_history(repo, ["C", "D", "E", "F"])

    # Direct select_closest_snapshot distinguishes excluded compatible candidates from incompatible schemas.
    sel_one = select_closest_snapshot(
        [{"commit_sha": shas["E"], "schema_version": SCHEMA_VERSION}],
        schema_version=SCHEMA_VERSION,
        merge_base=shas["F"],
        first_parent_ancestors=(shas["E"], shas["D"], shas["C"]),
        exclude_shas=[shas["F"], shas["E"]],
    )
    assert sel_one.commit_sha is None
    assert sel_one.strategy == "all_candidates_exhausted"
    assert sel_one.excluded_compatible_count == 1

    sel_two = select_closest_snapshot(
        [
            {"commit_sha": shas["E"], "schema_version": SCHEMA_VERSION},
            {"commit_sha": shas["D"], "schema_version": SCHEMA_VERSION},
        ],
        schema_version=SCHEMA_VERSION,
        merge_base=shas["F"],
        first_parent_ancestors=(shas["E"], shas["D"], shas["C"]),
        exclude_shas=[shas["F"], shas["E"], shas["D"]],
    )
    assert sel_two.commit_sha is None
    assert sel_two.strategy == "all_candidates_exhausted"
    assert sel_two.excluded_compatible_count == 2

    # 1. End-to-end with 1 vanished schema-compatible candidate (still listed in 404 available_snapshots).
    one_cand = [{"commit_sha": shas["E"], "schema_version": SCHEMA_VERSION}]

    def one_vanished_keep(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return (
            404,
            {"Content-Type": "application/json"},
            json.dumps({"error": "vanished", "available_snapshots": one_cand}).encode(),
        )

    with _LocalTestServer(one_vanished_keep) as srv1:
        with pytest.raises(RemotePullError, match="compatible candidate"):
            pull_remote_index(
                repo,
                repo / "eidos",
                url=srv1.base_url,
                repo_id=42,
                encoding="gzip",
                no_sync=True,
                env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
            )
        assert len(srv1.requests) == 2

    # 1b. End-to-end with 1 vanished compatible candidate where server drops it from available_snapshots on retry.
    def one_vanished_drop(rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        q_sha = rec["query"].get("sha", "").lower()
        avail = one_cand if q_sha == shas["F"] else []
        return (
            404,
            {"Content-Type": "application/json"},
            json.dumps({"error": "vanished", "available_snapshots": avail}).encode(),
        )

    with _LocalTestServer(one_vanished_drop) as srv1b:
        with pytest.raises(RemotePullError, match="compatible candidate"):
            pull_remote_index(
                repo,
                repo / "eidos",
                url=srv1b.base_url,
                repo_id=42,
                encoding="gzip",
                no_sync=True,
                env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
            )
        assert len(srv1b.requests) == 2

    # 1c. End-to-end where merge_base itself (F) is the sole compatible candidate and returns 404 immediately.
    sole_mb = [{"commit_sha": shas["F"], "schema_version": SCHEMA_VERSION}]

    def sole_mb_404(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return (
            404,
            {"Content-Type": "application/json"},
            json.dumps({"error": "vanished", "available_snapshots": sole_mb}).encode(),
        )

    with _LocalTestServer(sole_mb_404) as srv1c:
        with pytest.raises(RemotePullError, match="compatible candidate"):
            pull_remote_index(
                repo,
                repo / "eidos",
                url=srv1c.base_url,
                repo_id=42,
                encoding="gzip",
                no_sync=True,
                env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
            )
        assert len(srv1c.requests) == 1

    # 2. End-to-end with 2 vanished schema-compatible candidates (E and D both 404 on retry).
    two_cands = [
        {"commit_sha": shas["E"], "schema_version": SCHEMA_VERSION},
        {"commit_sha": shas["D"], "schema_version": SCHEMA_VERSION},
    ]

    def two_vanished(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return (
            404,
            {"Content-Type": "application/json"},
            json.dumps({"error": "vanished", "available_snapshots": two_cands}).encode(),
        )

    with _LocalTestServer(two_vanished) as srv2:
        with pytest.raises(RemotePullError, match="compatible candidate"):
            pull_remote_index(
                repo,
                repo / "eidos",
                url=srv2.base_url,
                repo_id=42,
                encoding="gzip",
                no_sync=True,
                env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
            )
        assert len(srv2.requests) == 3


def test_sync_after_and_skip_if_exists_concurrent_cold_start(tmp_path: Path) -> None:
    """Verify sync_after override semantics and skip_if_exists pre-download + lock-protected concurrent cold-start."""
    raw_db = _build_valid_snapshot_bytes(tmp_path, spec_title="Cold Start Snapshot")
    artifact = _make_snapshot_artifact(raw_db, repo_id=42, commit_sha="7" * 40)

    ws_repo = tmp_path / "cold_start_repo"
    ws_eidos = _create_workspace(ws_repo, spec_title="Local Cold Start Spec")
    cache_dir = ws_eidos / ".cache"
    db_path = cache_dir / "index.db"

    # 1. Concurrent cold-start race: index.db does NOT exist before HTTP GET, but another process creates it
    #    while the snapshot is downloading. _atomic_install_snapshot must re-check under _advisory_db_lock,
    #    discard the staged file cleanly, preserve the winner DB untouched, and return status="skipped".
    winner_bytes = b"CONCURRENT-WINNER-INDEX-DB"

    def racing_responder(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        cache_dir.mkdir(parents=True, exist_ok=True)
        db_path.write_bytes(winner_bytes)
        return 200, _snapshot_headers(artifact, encoding="gzip"), artifact["gzip_bytes"]

    with _LocalTestServer(racing_responder) as race_srv:
        res_race = pull_remote_index(
            ws_repo,
            ws_eidos,
            url=race_srv.base_url,
            repo_id=42,
            sha=artifact["commit_sha"],
            encoding="gzip",
            sync_after=False,
            skip_if_exists=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )
        assert len(race_srv.requests) == 1

    assert res_race.status == "skipped"
    assert res_race.skipped_reason == "local_index_already_exists"
    assert res_race.synced is False
    assert db_path.read_bytes() == winner_bytes
    assert not (cache_dir / "remote_pull_state.json").exists()
    assert list(cache_dir.glob(".index.db.pull.*")) == []

    # 2. Pre-download fast-path: index.db already exists -> skip with ZERO HTTP requests.
    def should_not_be_called(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        raise AssertionError("HTTP request should not be issued when skip_if_exists=True and index.db exists")

    with _LocalTestServer(should_not_be_called) as fast_srv:
        res_fast = pull_remote_index(
            ws_repo,
            ws_eidos,
            url=fast_srv.base_url,
            repo_id=42,
            sha=artifact["commit_sha"],
            encoding="gzip",
            sync_after=False,
            skip_if_exists=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )
        assert fast_srv.requests == []
    assert res_fast.status == "skipped"
    assert res_fast.skipped_reason == "local_index_already_exists"
    assert res_fast.synced is False

    # 3. sync_after overrides no_sync (sync_after=True beats no_sync=True; sync_after=False beats no_sync=False).
    db_path.unlink()

    def ok_responder(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return 200, _snapshot_headers(artifact, encoding="gzip"), artifact["gzip_bytes"]

    with _LocalTestServer(ok_responder) as ok_srv:
        res_sync_true = pull_remote_index(
            ws_repo,
            ws_eidos,
            url=ok_srv.base_url,
            repo_id=42,
            sha=artifact["commit_sha"],
            encoding="gzip",
            no_sync=True,
            sync_after=True,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )
        assert res_sync_true.status == "pulled"
        assert res_sync_true.synced is True

        res_sync_false = pull_remote_index(
            ws_repo,
            ws_eidos,
            url=ok_srv.base_url,
            repo_id=42,
            sha=artifact["commit_sha"],
            encoding="gzip",
            force=True,
            no_sync=False,
            sync_after=False,
            env={"EIDOS_INDEX_REMOTE_TOKEN": "tok"},
        )
        assert res_sync_false.status == "pulled"
        assert res_sync_false.synced is False


def _inject_sentinel_embedding(raw_db_bytes: bytes, tmp_path: Path, *, entity_id: str = "CMP-DEMO") -> bytes:
    """Stamp a valid sentinel row in ``spec_embeddings`` inside a snapshot DB to prove remote seeding occurred."""
    db_file = tmp_path / f"embed_seed_{os.urandom(4).hex()}.db"
    db_file.write_bytes(raw_db_bytes)
    with contextlib.closing(sqlite3.connect(str(db_file))) as conn:
        row = conn.execute("SELECT embed_sha256 FROM entities WHERE id = ?;", (entity_id,)).fetchone()
        sha = str(row[0]) if row and row[0] else "sentinel-sha"
        conn.execute(
            "INSERT OR REPLACE INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) "
            "VALUES (?, ?, ?, ?);",
            (entity_id, sha, "sentinel-remote-model", b"\x00\x00\x80\x3f" * 4),
        )
        conn.commit()
    return db_file.read_bytes()


def test_auto_seed_cold_cli_context_sync_and_ensure_synced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify cold auto-seed across `eidos context --json`, `eidos index sync --json`, `ArchitecturalIndex._ensure_synced()`,
    `EIDOS_INDEX_AUTO_SEED=1`, zero recursion (`sync_after=False, skip_if_exists=True`), `close_cached_index`, and W5
    `get_index_status()` semantic summary projection."""
    secret_tok = "eidos_rk_autoseed_live_secret_12345"
    raw_db = _inject_sentinel_embedding(
        _build_valid_snapshot_bytes(tmp_path, spec_title="Git History System"),
        tmp_path,
        entity_id="CMP-DEMO",
    )

    def _setup_cold_git_repo(name: str) -> tuple[Path, Path, str]:
        repo = tmp_path / name
        shas = _init_git_history(repo, ["A", "B"])
        eidos_dir = repo / "eidos"
        return repo, eidos_dir, shas["B"]

    _repo_ctx, eidos_ctx, sha_ctx = _setup_cold_git_repo("autoseed_ctx_repo")
    _repo_sync, eidos_sync, sha_sync = _setup_cold_git_repo("autoseed_sync_repo")
    repo_api, eidos_api, sha_api = _setup_cold_git_repo("autoseed_api_repo")

    artifacts_by_sha = {
        sha_ctx: _make_snapshot_artifact(raw_db, repo_id=42, branch="main", commit_sha=sha_ctx),
        sha_sync: _make_snapshot_artifact(raw_db, repo_id=42, branch="main", commit_sha=sha_sync),
        sha_api: _make_snapshot_artifact(raw_db, repo_id=42, branch="main", commit_sha=sha_api),
    }

    def responder(rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        assert rec["headers"].get("authorization") == f"Bearer {secret_tok}"
        q_sha = rec["query"].get("sha", "").lower()
        art = artifacts_by_sha.get(q_sha)
        if art is None:
            return 404, {"Content-Type": "application/json"}, json.dumps({"error": "not found"}).encode()
        enc = rec["query"].get("encoding", "gzip")
        body = art["zstd_bytes"] if enc == "zstd" else art["gzip_bytes"]
        return 200, _snapshot_headers(art, encoding=enc), body

    with _LocalTestServer(responder) as srv:
        # 1. Cold `eidos context --json` with auto_seed: true in eidos.yaml + local uncommitted edit.
        (eidos_ctx / "eidos.yaml").write_text(
            "version: 1\n"
            "context:\n"
            "  index:\n"
            f"    remote_url: {srv.base_url}\n"
            "    repo_id: 42\n"
            "    encoding: gzip\n"
            "    auto_seed: true\n",
            encoding="utf-8",
        )
        (eidos_ctx / "system.md").write_text(
            "---\ntype: product/system\nid: SYS-DEMO\ntitle: Uncommitted Context Edit\nstatus: active\n---\n"
            "# Uncommitted Context Edit\n",
            encoding="utf-8",
        )
        assert not (eidos_ctx / ".cache" / "index.db").exists()
        with monkeypatch.context() as mp:
            mp.setenv("EIDOS_INDEX_REMOTE_TOKEN", secret_tok)
            mp.delenv("EIDOS_INDEX_AUTO_SEED", raising=False)
            res_ctx = runner.invoke(app, ["context", "-p", str(eidos_ctx), "-t", "Demo", "--json"])
        assert res_ctx.exit_code == 0, res_ctx.output
        assert secret_tok not in res_ctx.stdout
        ctx_payload = json.loads(res_ctx.stdout)
        assert "tier" in ctx_payload
        assert (eidos_ctx / ".cache" / "remote_pull_state.json").is_file()
        assert len(srv.requests) == 1
        with contextlib.closing(sqlite3.connect(str(eidos_ctx / ".cache" / "index.db"))) as conn:
            assert conn.execute("SELECT title FROM entities WHERE id = 'SYS-DEMO';").fetchone()[0] == (
                "Uncommitted Context Edit"
            )
            assert (
                conn.execute("SELECT model_id FROM spec_embeddings WHERE entity_id = 'CMP-DEMO';").fetchone()[0]
                == "sentinel-remote-model"
            )

        # 2. Cold `eidos index sync --json` with auto_seed: true + local uncommitted edit.
        (eidos_sync / "eidos.yaml").write_text(
            "version: 1\n"
            "context:\n"
            "  index:\n"
            f"    remote_url: {srv.base_url}\n"
            "    repo_id: 42\n"
            "    encoding: gzip\n"
            "    auto_seed: true\n",
            encoding="utf-8",
        )
        (eidos_sync / "system.md").write_text(
            "---\ntype: product/system\nid: SYS-DEMO\ntitle: Uncommitted Sync Edit\nstatus: active\n---\n"
            "# Uncommitted Sync Edit\n",
            encoding="utf-8",
        )
        assert not (eidos_sync / ".cache" / "index.db").exists()
        with monkeypatch.context() as mp:
            mp.setenv("EIDOS_INDEX_REMOTE_TOKEN", secret_tok)
            mp.delenv("EIDOS_INDEX_AUTO_SEED", raising=False)
            res_sync = runner.invoke(app, ["index", "sync", "-p", str(eidos_sync), "--json"])
        assert res_sync.exit_code == 0, res_sync.output
        assert secret_tok not in res_sync.stdout
        sync_payload = json.loads(res_sync.stdout)
        assert sync_payload["status"] in ("synchronized", "clean")
        assert (eidos_sync / ".cache" / "remote_pull_state.json").is_file()
        assert len(srv.requests) == 2
        with contextlib.closing(sqlite3.connect(str(eidos_sync / ".cache" / "index.db"))) as conn:
            assert conn.execute("SELECT title FROM entities WHERE id = 'SYS-DEMO';").fetchone()[0] == (
                "Uncommitted Sync Edit"
            )
            assert (
                conn.execute("SELECT model_id FROM spec_embeddings WHERE entity_id = 'CMP-DEMO';").fetchone()[0]
                == "sentinel-remote-model"
            )

        # 3. Cold `ArchitecturalIndex._ensure_synced()` enabled via `EIDOS_INDEX_AUTO_SEED=1` over YAML `auto_seed: false`,
        #    verifying exact call kwargs (sync_after=False, skip_if_exists=True) and zero recursion on subsequent calls.
        (eidos_api / "eidos.yaml").write_text(
            "version: 1\n"
            "context:\n"
            "  index:\n"
            f"    remote_url: {srv.base_url}\n"
            "    repo_id: 42\n"
            "    encoding: gzip\n"
            "    auto_seed: false\n"
            "  semantic:\n"
            f"    remote_embed_url: {srv.base_url}/v1/embed\n"
            "    remote_embed_docs: true\n",
            encoding="utf-8",
        )
        (eidos_api / "system.md").write_text(
            "---\ntype: product/system\nid: SYS-DEMO\ntitle: Uncommitted API Edit\nstatus: active\n---\n"
            "# Uncommitted API Edit\n",
            encoding="utf-8",
        )
        assert not (eidos_api / ".cache" / "index.db").exists()

        spy_calls: list[dict[str, Any]] = []
        real_pull = remote_pull_mod.pull_remote_index

        def _spy_pull(*args: Any, **kwargs: Any) -> Any:
            spy_calls.append({"args": args, "kwargs": dict(kwargs)})
            return real_pull(*args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setenv("EIDOS_INDEX_REMOTE_TOKEN", secret_tok)
            mp.setenv("EIDOS_INDEX_AUTO_SEED", "1")
            mp.setattr(remote_pull_mod, "pull_remote_index", _spy_pull)

            idx = get_architectural_index(repo_root=repo_api, eidos_dir=eidos_api)
            # __init__ must NOT create index.db before _maybe_auto_seed() runs!
            assert not (eidos_api / ".cache" / "index.db").exists()

            idx._ensure_synced()
            idx.query_fts("Uncommitted", limit=5, use_semantic=False)
            idx.sync(force=False)

            assert len(spy_calls) == 1
            assert spy_calls[0]["kwargs"]["sync_after"] is False
            assert spy_calls[0]["kwargs"]["skip_if_exists"] is True
            assert len(srv.requests) == 3

            ents = {e["id"]: e["title"] for e in idx.get_entities()}
            assert ents["SYS-DEMO"] == "Uncommitted API Edit"

            # W5: get_index_status() semantic summary projects remote_embed_configured & remote_embed_docs.
            status = idx.get_index_status()
            assert status["semantic"]["remote_embed_configured"] is True
            assert status["semantic"]["remote_embed_docs"] is True

            # close_cached_index closes & evicts cached instance cleanly (and handles absent/bad paths safely).
            cached_idx = get_architectural_index(repo_root=repo_api, eidos_dir=eidos_api)
            assert cached_idx._closed is False
            close_cached_index(eidos_api)
            assert cached_idx._closed is True
            close_cached_index(eidos_api)  # idempotent when already popped
            close_cached_index(Path("bad\x00path"))  # never raises on ValueError
            idx.close()


def test_auto_seed_skip_conditions_and_concurrent_cold_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify every auto-seed skip condition makes zero HTTP requests, and concurrent cold-start respects skip_if_exists."""
    secret_tok = "eidos_rk_skip_test_token_001"
    raw_db = _build_valid_snapshot_bytes(tmp_path, spec_title="Remote Skip Snapshot")

    def forbid_http(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        raise AssertionError("No HTTP request should be issued when auto-seed preconditions are not met")

    with _LocalTestServer(forbid_http) as srv:
        # 1. auto_seed: false (default / explicit) -> zero HTTP requests.
        r1 = tmp_path / "skip_false"
        e1 = _create_workspace(
            r1,
            extra_config_yaml=(
                f"version: 1\ncontext:\n  index:\n    remote_url: {srv.base_url}\n    repo_id: 42\n"
                "    auto_seed: false\n"
            ),
        )
        with monkeypatch.context() as mp:
            mp.setenv("EIDOS_INDEX_REMOTE_TOKEN", secret_tok)
            mp.delenv("EIDOS_INDEX_AUTO_SEED", raising=False)
            idx1 = ArchitecturalIndex(repo_root=r1, eidos_dir=e1)
            try:
                idx1._ensure_synced()
            finally:
                idx1.close()
        assert srv.requests == []

        # 2. index.db already exists -> zero HTTP requests.
        r2 = tmp_path / "skip_exists"
        e2 = _create_workspace(
            r2,
            extra_config_yaml=(
                f"version: 1\ncontext:\n  index:\n    remote_url: {srv.base_url}\n    repo_id: 42\n"
                "    auto_seed: true\n"
            ),
        )
        # Pre-create local DB first without token
        with monkeypatch.context() as mp:
            mp.delenv("EIDOS_INDEX_REMOTE_TOKEN", raising=False)
            idx2_pre = ArchitecturalIndex(repo_root=r2, eidos_dir=e2)
            idx2_pre.sync(force=True)
            idx2_pre.close()
        assert (e2 / ".cache" / "index.db").is_file()
        with monkeypatch.context() as mp:
            mp.setenv("EIDOS_INDEX_REMOTE_TOKEN", secret_tok)
            mp.delenv("EIDOS_INDEX_AUTO_SEED", raising=False)
            idx2 = ArchitecturalIndex(repo_root=r2, eidos_dir=e2)
            try:
                idx2._ensure_synced()
            finally:
                idx2.close()
        assert srv.requests == []

        # 3. sync(force=True) and CLI `eidos index sync --force` skip auto-seed.
        r3 = tmp_path / "skip_force"
        e3 = _create_workspace(
            r3,
            extra_config_yaml=(
                f"version: 1\ncontext:\n  index:\n    remote_url: {srv.base_url}\n    repo_id: 42\n"
                "    auto_seed: true\n"
            ),
        )
        with monkeypatch.context() as mp:
            mp.setenv("EIDOS_INDEX_REMOTE_TOKEN", secret_tok)
            mp.delenv("EIDOS_INDEX_AUTO_SEED", raising=False)
            idx3 = ArchitecturalIndex(repo_root=r3, eidos_dir=e3)
            try:
                idx3.sync(force=True)
            finally:
                idx3.close()
            (e3 / ".cache" / "index.db").unlink()
            res_force_cli = runner.invoke(app, ["index", "sync", "--force", "-p", str(e3), "--json"])
            assert res_force_cli.exit_code == 0, res_force_cli.output
        assert srv.requests == []

        # 4. Token env var unset, empty, or whitespace-only -> zero HTTP requests (worker-indexer safety).
        for tok_val in (None, "", "   \t  "):
            r4 = tmp_path / f"skip_notok_{hash(tok_val) & 0xFFFF}"
            e4 = _create_workspace(
                r4,
                extra_config_yaml=(
                    f"version: 1\ncontext:\n  index:\n    remote_url: {srv.base_url}\n    repo_id: 42\n"
                    "    auto_seed: true\n"
                ),
            )
            with monkeypatch.context() as mp:
                mp.delenv("EIDOS_INDEX_AUTO_SEED", raising=False)
                if tok_val is None:
                    mp.delenv("EIDOS_INDEX_REMOTE_TOKEN", raising=False)
                else:
                    mp.setenv("EIDOS_INDEX_REMOTE_TOKEN", tok_val)
                idx4 = ArchitecturalIndex(repo_root=r4, eidos_dir=e4)
                try:
                    idx4._ensure_synced()
                finally:
                    idx4.close()
        assert srv.requests == []

        # 5. EIDOS_INDEX_AUTO_SEED=0 disables auto_seed: true from YAML -> zero HTTP requests.
        r5 = tmp_path / "skip_env_zero"
        e5 = _create_workspace(
            r5,
            extra_config_yaml=(
                f"version: 1\ncontext:\n  index:\n    remote_url: {srv.base_url}\n    repo_id: 42\n"
                "    auto_seed: true\n"
            ),
        )
        with monkeypatch.context() as mp:
            mp.setenv("EIDOS_INDEX_REMOTE_TOKEN", secret_tok)
            mp.setenv("EIDOS_INDEX_AUTO_SEED", "0")
            idx5 = ArchitecturalIndex(repo_root=r5, eidos_dir=e5)
            try:
                idx5._ensure_synced()
            finally:
                idx5.close()
        assert srv.requests == []

        # 6. Custom DB path and in-memory `:memory:` DB path -> zero HTTP requests.
        r6 = tmp_path / "skip_custom_db"
        e6 = _create_workspace(
            r6,
            extra_config_yaml=(
                f"version: 1\ncontext:\n  index:\n    remote_url: {srv.base_url}\n    repo_id: 42\n"
                "    auto_seed: true\n"
            ),
        )
        with monkeypatch.context() as mp:
            mp.setenv("EIDOS_INDEX_REMOTE_TOKEN", secret_tok)
            mp.delenv("EIDOS_INDEX_AUTO_SEED", raising=False)
            idx_mem = ArchitecturalIndex(db_path=Path(":memory:"), repo_root=r6, eidos_dir=e6)
            try:
                idx_mem._ensure_synced()
            finally:
                idx_mem.close()
            idx_custom = ArchitecturalIndex(db_path=tmp_path / "custom_temp.db", repo_root=r6, eidos_dir=e6)
            try:
                idx_custom._ensure_synced()
            finally:
                idx_custom.close()
        assert srv.requests == []

    # 7. Concurrent cold-start race via ArchitecturalIndex._ensure_synced(): peer creates index.db mid-download.
    r_race = tmp_path / "race_autoseed_repo"
    shas_race = _init_git_history(r_race, ["A"])
    e_race = r_race / "eidos"
    art_race = _make_snapshot_artifact(raw_db, repo_id=42, branch="main", commit_sha=shas_race["A"])
    winner_db_bytes = _inject_sentinel_embedding(
        _build_valid_snapshot_bytes(tmp_path, spec_title="Peer Winner System"),
        tmp_path,
        entity_id="CMP-DEMO",
    )

    def race_responder(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        cache_dir = e_race / ".cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / "index.db").write_bytes(winner_db_bytes)
        return 200, _snapshot_headers(art_race, encoding="gzip"), art_race["gzip_bytes"]

    with _LocalTestServer(race_responder) as race_srv:
        (e_race / "eidos.yaml").write_text(
            "version: 1\n"
            "context:\n"
            "  index:\n"
            f"    remote_url: {race_srv.base_url}\n"
            "    repo_id: 42\n"
            "    encoding: gzip\n"
            "    auto_seed: true\n",
            encoding="utf-8",
        )
        with monkeypatch.context() as mp:
            mp.setenv("EIDOS_INDEX_REMOTE_TOKEN", secret_tok)
            mp.delenv("EIDOS_INDEX_AUTO_SEED", raising=False)
            idx_race = ArchitecturalIndex(repo_root=r_race, eidos_dir=e_race)
            try:
                assert idx_race._maybe_auto_seed() is False
                idx_race._ensure_synced()
                ents = {e["id"]: e["title"] for e in idx_race.get_entities()}
                assert ents["SYS-DEMO"] == "Git History System"
            finally:
                idx_race.close()
        assert len(race_srv.requests) == 1
        assert not (e_race / ".cache" / "remote_pull_state.json").exists()
        assert list((e_race / ".cache").glob(".index.db.pull.*")) == []
        with contextlib.closing(sqlite3.connect(str(e_race / ".cache" / "index.db"))) as conn:
            assert (
                conn.execute("SELECT model_id FROM spec_embeddings WHERE entity_id = 'CMP-DEMO';").fetchone()[0]
                == "sentinel-remote-model"
            )


def test_auto_seed_fail_open_fallback_and_token_redaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify auto-seed fails open cleanly to local indexing on unreachable server, timeout, 401, 404, and corrupt
    snapshots without leaking Bearer tokens to logs or stdout, and never retries on the same instance."""
    secret_tok = "eidos_rk_failopen_secret_999888"
    raw_db = _build_valid_snapshot_bytes(tmp_path, spec_title="Bad Snapshot")
    corrupt_art = _make_snapshot_artifact(raw_db, repo_id=42, branch="main", commit_sha="c" * 40)

    def _run_cold_case(
        name: str,
        remote_url: str,
        *,
        run_cli_context: bool = False,
    ) -> tuple[Path, ArchitecturalIndex | None]:
        repo = tmp_path / name
        eidos_dir = _create_workspace(
            repo,
            spec_title=f"Local Fallback {name}",
            extra_config_yaml=(
                "version: 1\n"
                "context:\n"
                "  index:\n"
                f"    remote_url: {remote_url}\n"
                "    repo_id: 42\n"
                "    encoding: gzip\n"
                "    auto_seed: true\n"
            ),
        )
        if run_cli_context:
            res = runner.invoke(app, ["context", "-p", str(eidos_dir), "-t", "Fallback", "--json"])
            assert res.exit_code == 0, res.output
            assert secret_tok not in res.stdout
            payload = json.loads(res.stdout)
            assert "tier" in payload
            assert (eidos_dir / ".cache" / "index.db").is_file()
            return eidos_dir, None

        idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
        idx._ensure_synced()
        ents = {e["id"]: e["title"] for e in idx.get_entities()}
        assert ents["SYS-DEMO"] == f"Local Fallback {name}"
        return eidos_dir, idx

    with monkeypatch.context() as mp, caplog.at_level(logging.WARNING, logger="eidos.core.index.graph.graph_index"):
        mp.setenv("EIDOS_INDEX_REMOTE_TOKEN", secret_tok)
        mp.delenv("EIDOS_INDEX_AUTO_SEED", raising=False)

        # 1. Unreachable server (closed ephemeral port).
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            dead_port = s.getsockname()[1]
        _, idx_dead = _run_cold_case("unreachable", f"http://127.0.0.1:{dead_port}")
        assert idx_dead is not None
        idx_dead.close()

        # 2. HTTP 401 echoing secret Bearer token -> redacted in warning logs, clean JSON on `eidos context --json`,
        #    and zero retry storms on subsequent `idx.sync(force=False)`.
        def resp_401(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
            return (
                401,
                {"Content-Type": "application/json"},
                json.dumps({"error": f"unauthorized Bearer {secret_tok}"}).encode(),
            )

        with _LocalTestServer(resp_401) as srv_401:
            caplog.clear()
            _, idx_401 = _run_cold_case("http_401", srv_401.base_url)
            assert idx_401 is not None
            assert len(srv_401.requests) == 1
            # Subsequent sync on the same instance must NOT retry auto-seed!
            idx_401.sync(force=False)
            assert len(srv_401.requests) == 1
            idx_401.close()

            log_text = "\n".join(rec.getMessage() for rec in caplog.records)
            assert secret_tok not in log_text
            assert "[REDACTED]" in log_text

            # CLI `eidos context --json` fails open cleanly with 100% valid JSON stdout!
            _run_cold_case("http_401_cli", srv_401.base_url, run_cli_context=True)

        # 3. HTTP 404 (empty available_snapshots -> skipped, and vanished compatible candidate -> RemotePullError).
        def resp_404_empty(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
            return (
                404,
                {"Content-Type": "application/json"},
                json.dumps({"error": "not found", "available_snapshots": []}).encode(),
            )

        with _LocalTestServer(resp_404_empty) as srv_404:
            _, idx_404 = _run_cold_case("http_404_empty", srv_404.base_url)
            assert idx_404 is not None
            idx_404.close()

        vanished_repo = tmp_path / "http_404_vanished"
        vanished_shas = _init_git_history(vanished_repo, ["A"])
        vanished_eidos = vanished_repo / "eidos"

        def resp_404_vanished(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
            return (
                404,
                {"Content-Type": "application/json"},
                json.dumps(
                    {
                        "error": f"vanished Bearer {secret_tok}",
                        "available_snapshots": [
                            {"commit_sha": vanished_shas["A"], "schema_version": SCHEMA_VERSION},
                        ],
                    }
                ).encode(),
            )

        with _LocalTestServer(resp_404_vanished) as srv_404_van:
            (vanished_eidos / "eidos.yaml").write_text(
                "version: 1\n"
                "context:\n"
                "  index:\n"
                f"    remote_url: {srv_404_van.base_url}\n"
                "    repo_id: 42\n"
                "    encoding: gzip\n"
                "    auto_seed: true\n",
                encoding="utf-8",
            )
            caplog.clear()
            idx_van = ArchitecturalIndex(repo_root=vanished_repo, eidos_dir=vanished_eidos)
            try:
                idx_van._ensure_synced()
                ents_van = {e["id"]: e["title"] for e in idx_van.get_entities()}
                assert ents_van["SYS-DEMO"] == "Git History System"
            finally:
                idx_van.close()
            van_logs = "\n".join(rec.getMessage() for rec in caplog.records)
            assert secret_tok not in van_logs
            assert "HTTP 404" in van_logs

        # 4. Corrupt snapshot (wire SHA mismatch -> SnapshotIntegrityError) -> falls back to local build with 0 temp files.
        def resp_corrupt(_rec: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
            hdrs = _snapshot_headers(corrupt_art, encoding="gzip")
            hdrs["X-Eidos-Snapshot-Wire-Sha256"] = "0" * 64
            return 200, hdrs, corrupt_art["gzip_bytes"]

        with _LocalTestServer(resp_corrupt) as srv_corrupt:
            e_corrupt, idx_corrupt = _run_cold_case("corrupt_snap", srv_corrupt.base_url)
            assert idx_corrupt is not None
            idx_corrupt.close()
            assert list((e_corrupt / ".cache").glob(".index.db.pull.*")) == []

        # 5. Timeout / transport error leaking raw token in exception string -> redacted in warning logs & fails open.
        timeout_calls = {"count": 0}

        def _timeout_pull(*_args: Any, **_kwargs: Any) -> Any:
            timeout_calls["count"] += 1
            raise RemotePullError(f"Connection timed out with Authorization: Bearer {secret_tok}")

        mp.setattr(remote_pull_mod, "pull_remote_index", _timeout_pull)
        caplog.clear()
        _, idx_timeout = _run_cold_case("timeout_err", "https://index.example.com")
        assert idx_timeout is not None
        idx_timeout.sync(force=False)
        idx_timeout.close()
        assert timeout_calls["count"] == 1
        timeout_logs = "\n".join(rec.getMessage() for rec in caplog.records)
        assert secret_tok not in timeout_logs
        assert "[REDACTED]" in timeout_logs


def test_zstd_streaming_decompression_and_install_edge_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise zstd streaming decompression loop (lines 188-230) deterministically on Python 3.11-3.13 plus
    gzip, SQLite verification, pull-state, and temp-file staging edge branches in remote/install.py."""
    from types import SimpleNamespace

    import eidos.core.index.remote.install as remote_install_mod
    from eidos.core.index.remote import SnapshotMetadata

    class _FakeZstdError(Exception):
        pass

    def _pack_frame(payload: bytes) -> bytes:
        return b"FZST" + len(payload).to_bytes(4, "big") + payload

    class _FakeZstdDecompressor:
        """Minimal framing decompressor mimicking Python 3.14 compression.zstd.ZstdDecompressor."""

        def __init__(self) -> None:
            self._buf = bytearray()
            self._expected_len: int | None = None
            self._payload = bytearray()
            self._out_offset = 0
            self.needs_input = True
            self.eof = False
            self.unused_data = b""

        def decompress(self, data: bytes, max_length: int = -1) -> bytes:
            if data:
                self._buf.extend(data)
            if self._expected_len is None:
                if len(self._buf) < 8:
                    self.needs_input = True
                    return b""
                if bytes(self._buf[:4]) != b"FZST":
                    raise _FakeZstdError("invalid fake zstd magic")
                self._expected_len = int.from_bytes(self._buf[4:8], "big")
                del self._buf[:8]
            need = self._expected_len - len(self._payload)
            if need > 0 and self._buf:
                take = min(need, len(self._buf))
                self._payload.extend(self._buf[:take])
                del self._buf[:take]
            if len(self._payload) < self._expected_len:
                self.needs_input = True
                return b""
            avail = len(self._payload) - self._out_offset
            emit_n = avail if max_length < 0 else min(avail, max_length)
            piece = bytes(self._payload[self._out_offset : self._out_offset + emit_n])
            self._out_offset += emit_n
            if self._out_offset >= self._expected_len:
                self.eof = True
                self.needs_input = False
                self.unused_data = bytes(self._buf)
                self._buf.clear()
            else:
                self.needs_input = False
            return piece

    fake_zstd_mod = SimpleNamespace(ZstdError=_FakeZstdError, ZstdDecompressor=_FakeZstdDecompressor)

    def _make_meta(
        raw: bytes,
        wire: bytes,
        *,
        encoding: str = "zstd",
        uncompressed_bytes: int | None = None,
    ) -> SnapshotMetadata:
        return SnapshotMetadata(
            repo_id=42,
            branch="main",
            commit_sha="a" * 40,
            uncompressed_sha256=hashlib.sha256(raw).hexdigest(),
            wire_sha256=hashlib.sha256(wire).hexdigest(),
            encoding=encoding,
            uncompressed_bytes=len(raw) if uncompressed_bytes is None else uncompressed_bytes,
            schema_version=SCHEMA_VERSION,
            embedding_schema_version="",
            has_embeddings=False,
            etag=f'"{hashlib.sha256(raw).hexdigest()}"',
        )

    # 1. Deterministic zstd streaming paths: multi-frame + needs_input=False multi-step drain (>64 KiB) + empty piece.
    big_raw = b"SQLite format 3\x00" + (b"A" * (96 * 1024)) + (b"B" * (48 * 1024))
    mid = 80 * 1024
    multi_frame_wire = _pack_frame(big_raw[:mid]) + _pack_frame(big_raw[mid:])
    with monkeypatch.context() as mp:
        mp.setattr(remote_config_mod, "_get_zstd_module", lambda: fake_zstd_mod)
        assert is_zstd_available() is True

        # Feed in small 7-byte chunks so initial decompress emits b"" (_emit_raw empty branch), then drains >64 KiB
        # across the `while not decomp.needs_input and not decomp.eof:` loop and transitions across 2 frames via unused_data.
        class _SmallChunkStream:
            def __init__(self, payload: bytes, step: int = 7) -> None:
                self._buf = io.BytesIO(payload)
                self._step = step

            def read(self, n: int = -1) -> bytes:
                return self._buf.read(min(self._step, n) if n > 0 else self._step)

        out = io.BytesIO()
        w_bytes, r_bytes = remote_install_mod._stream_verify_and_decompress_to_file(
            _SmallChunkStream(multi_frame_wire, step=5),
            out_fh=out,
            meta=_make_meta(big_raw, multi_frame_wire, encoding="zstd"),
            declared_content_length=len(multi_frame_wire),
            max_wire_bytes=10 * 1024 * 1024,
            max_uncompressed_bytes=10 * 1024 * 1024,
        )
        assert w_bytes == len(multi_frame_wire)
        assert r_bytes == len(big_raw)
        assert out.getvalue() == big_raw

        # Stalled decompressor (empty piece with needs_input=False and eof=False) breaks cleanly without infinite loop.
        class _StallOnceDecompressor(_FakeZstdDecompressor):
            def __init__(self) -> None:
                super().__init__()
                self._stalled = False

            def decompress(self, data: bytes, max_length: int = -1) -> bytes:
                if data == b"" and not self._stalled:
                    self._stalled = True
                    self.needs_input = False
                    self.eof = False
                    return b""
                return super().decompress(data, max_length=max_length)

        mp.setattr(
            remote_config_mod,
            "_get_zstd_module",
            lambda: SimpleNamespace(ZstdError=_FakeZstdError, ZstdDecompressor=_StallOnceDecompressor),
        )
        stall_raw = b"SQLite format 3\x00" + (b"Z" * (80 * 1024))
        stall_wire = _pack_frame(stall_raw)
        with pytest.raises(SnapshotIntegrityError, match="Truncated or incomplete zstd"):
            remote_install_mod._stream_verify_and_decompress_to_file(
                io.BytesIO(stall_wire),
                out_fh=io.BytesIO(),
                meta=_make_meta(stall_raw, stall_wire, encoding="zstd"),
                declared_content_length=None,
                max_wire_bytes=10 * 1024 * 1024,
                max_uncompressed_bytes=10 * 1024 * 1024,
            )

        # Restore normal fake zstd module for error branches.
        mp.setattr(remote_config_mod, "_get_zstd_module", lambda: fake_zstd_mod)

        # Wire overflow (declared_content_length=None so streaming loop catches wire_bytes > max_wire_bytes).
        with pytest.raises(SnapshotIntegrityError, match="exceeded maximum allowed size"):
            remote_install_mod._stream_verify_and_decompress_to_file(
                io.BytesIO(multi_frame_wire),
                out_fh=io.BytesIO(),
                meta=_make_meta(big_raw, multi_frame_wire, encoding="zstd"),
                declared_content_length=None,
                max_wire_bytes=32,
                max_uncompressed_bytes=10 * 1024 * 1024,
            )

        # Decompression bomb guard on zstd.
        bomb_raw = b"SQLite format 3\x00" + (b"\x00" * (128 * 1024))
        bomb_wire = _pack_frame(bomb_raw)
        with pytest.raises(SnapshotIntegrityError, match="decompression bomb"):
            remote_install_mod._stream_verify_and_decompress_to_file(
                io.BytesIO(bomb_wire),
                out_fh=io.BytesIO(),
                meta=_make_meta(bomb_raw, bomb_wire, encoding="zstd", uncompressed_bytes=1024),
                declared_content_length=None,
                max_wire_bytes=10 * 1024 * 1024,
                max_uncompressed_bytes=10 * 1024 * 1024,
            )

        # Corrupt zstd frame raises ZstdError -> SnapshotIntegrityError.
        bad_zst = b"NOTZ" + b"\x00" * 16
        with pytest.raises(SnapshotIntegrityError, match="Corrupt zstd"):
            remote_install_mod._stream_verify_and_decompress_to_file(
                io.BytesIO(bad_zst),
                out_fh=io.BytesIO(),
                meta=_make_meta(b"SQLite format 3\x00", bad_zst, encoding="zstd"),
                declared_content_length=None,
                max_wire_bytes=1024,
                max_uncompressed_bytes=1024,
            )

        # Truncated / empty zstd streams fail closed.
        for trunc_wire in (b"", _pack_frame(b"SQLite format 3\x00")[:-4]):
            with pytest.raises(SnapshotIntegrityError, match="Truncated or incomplete zstd"):
                remote_install_mod._stream_verify_and_decompress_to_file(
                    io.BytesIO(trunc_wire),
                    out_fh=io.BytesIO(),
                    meta=_make_meta(b"SQLite format 3\x00", trunc_wire, encoding="zstd"),
                    declared_content_length=None,
                    max_wire_bytes=1024,
                    max_uncompressed_bytes=1024,
                )

        # Stream read interruption inside zstd loop propagates RemotePullError cleanly.
        class _InterruptStream:
            def read(self, _n: int = -1) -> bytes:
                raise TimeoutError("zstd read timeout")

        with pytest.raises(RemotePullError, match="interrupted"):
            remote_install_mod._stream_verify_and_decompress_to_file(
                _InterruptStream(),
                out_fh=io.BytesIO(),
                meta=_make_meta(b"SQLite format 3\x00", b"x", encoding="zstd"),
                declared_content_length=None,
                max_wire_bytes=1024,
                max_uncompressed_bytes=1024,
            )

    # 2. Gzip streaming wire overflow, corrupt gzip (zlib.error), unsupported encoding, and short <16-byte EOF magic.
    gz_big = gzip.compress(b"SQLite format 3\x00" + os.urandom(2048), mtime=0)
    with pytest.raises(SnapshotIntegrityError, match="exceeded maximum allowed size"):
        remote_install_mod._stream_verify_and_decompress_to_file(
            io.BytesIO(gz_big),
            out_fh=io.BytesIO(),
            meta=_make_meta(b"SQLite format 3\x00" + b"x" * 2048, gz_big, encoding="gzip"),
            declared_content_length=None,
            max_wire_bytes=16,
            max_uncompressed_bytes=1024 * 1024,
        )

    bad_gz = b"not-a-gzip-stream-payload"
    with pytest.raises(SnapshotIntegrityError, match="Corrupt gzip"):
        remote_install_mod._stream_verify_and_decompress_to_file(
            io.BytesIO(bad_gz),
            out_fh=io.BytesIO(),
            meta=_make_meta(b"SQLite format 3\x00", bad_gz, encoding="gzip"),
            declared_content_length=None,
            max_wire_bytes=1024,
            max_uncompressed_bytes=1024,
        )

    with pytest.raises(SnapshotIntegrityError, match="Unsupported snapshot encoding"):
        remote_install_mod._stream_verify_and_decompress_to_file(
            io.BytesIO(b"x"),
            out_fh=io.BytesIO(),
            meta=_make_meta(b"SQLite format 3\x00", b"x", encoding="lz4"),
            declared_content_length=None,
            max_wire_bytes=1024,
            max_uncompressed_bytes=1024,
        )

    tiny_raw = b"SQLite"
    tiny_gz = gzip.compress(tiny_raw, mtime=0)
    with pytest.raises(SnapshotIntegrityError, match="missing SQLite 3 magic header"):
        remote_install_mod._stream_verify_and_decompress_to_file(
            io.BytesIO(tiny_gz),
            out_fh=io.BytesIO(),
            meta=_make_meta(tiny_raw, tiny_gz, encoding="gzip", uncompressed_bytes=16),
            declared_content_length=len(tiny_gz),
            max_wire_bytes=1024,
            max_uncompressed_bytes=1024,
        )

    # 3. _load_pull_state containment escape / oversized cap + _resolve_local_etag_for_request invalid ETag fallback.
    ws_repo = tmp_path / "state_edge_repo"
    ws_eidos = _create_workspace(ws_repo)
    cache_dir = ws_eidos / ".cache"
    cache_dir.mkdir(parents=True)
    db_file = cache_dir / "index.db"
    db_file.write_bytes(b"placeholder")
    state_file = cache_dir / "remote_pull_state.json"

    # Oversized >65536 bytes state file ignored safely.
    state_file.write_bytes(b"{" + (b" " * 70000) + b"}")
    assert remote_install_mod._load_pull_state(ws_eidos) == {}

    # Valid repo/schema but invalid ETag and missing uncompressed_sha256 -> returns None.
    state_file.write_text(
        json.dumps({"repo_id": 42, "schema_version": SCHEMA_VERSION, "etag": '"not-a-sha"'}),
        encoding="utf-8",
    )
    assert (
        remote_install_mod._resolve_local_etag_for_request(
            ws_eidos, db_file, repo_id=42, schema_version=SCHEMA_VERSION, force=False
        )
        is None
    )

    if os.name != "nt":
        outside_state = tmp_path / "outside_state.json"
        outside_state.write_text('{"repo_id": 42}', encoding="utf-8")
        state_file.unlink()
        state_file.symlink_to(outside_state)
        assert remote_install_mod._load_pull_state(ws_eidos) == {}
        state_file.unlink()

    # 4. _verify_staged_sqlite_snapshot PRAGMA quick_check failure & sqlite3.Error handling.
    class _FakeCursor:
        def __init__(self, rows: list[tuple[Any, ...]]) -> None:
            self._rows = rows

        def fetchall(self) -> list[tuple[Any, ...]]:
            return self._rows

    class _BadQuickCheckConn:
        def __init__(self, *, raise_err: bool = False) -> None:
            self._raise_err = raise_err
            self.closed = False

        def execute(self, sql: str) -> _FakeCursor:
            if self._raise_err:
                raise sqlite3.DatabaseError("simulated corruption")
            return _FakeCursor([("row 1 missing from index",)])

        def close(self) -> None:
            self.closed = True

    staged_dummy = cache_dir / ".index.db.pull.dummy.tmp"
    staged_dummy.write_bytes(b"dummy")
    with monkeypatch.context() as mp:
        qc_conn = _BadQuickCheckConn(raise_err=False)
        mp.setattr(remote_install_mod, "open_validated_cache_connection", lambda *_a, **_kw: qc_conn)
        with pytest.raises(SnapshotIntegrityError, match="PRAGMA quick_check"):
            remote_install_mod._verify_staged_sqlite_snapshot(
                staged_dummy, eidos_dir=ws_eidos, expected_schema_version=SCHEMA_VERSION
            )
        assert qc_conn.closed is True

        err_conn = _BadQuickCheckConn(raise_err=True)
        mp.setattr(remote_install_mod, "open_validated_cache_connection", lambda *_a, **_kw: err_conn)
        with pytest.raises(SnapshotIntegrityError, match="integrity check failed"):
            remote_install_mod._verify_staged_sqlite_snapshot(
                staged_dummy, eidos_dir=ws_eidos, expected_schema_version=SCHEMA_VERSION
            )
        assert err_conn.closed is True

    # 5. _allocate_staged_temp_file FileExistsError retry and 32-attempt exhaustion.
    real_open = os.open
    attempts = {"count": 0}

    def _flaky_open(path_str: str, flags: int, mode: int = 0o777) -> int:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise FileExistsError("collision")
        return real_open(path_str, flags, mode)

    with monkeypatch.context() as mp:
        mp.setattr(os, "open", _flaky_open)
        cand_path, fd = remote_install_mod._allocate_staged_temp_file(cache_dir)
        os.close(fd)
        cand_path.unlink()
        assert attempts["count"] == 2

    def _always_exists(path_str: str, flags: int, mode: int = 0o777) -> int:
        raise FileExistsError("permanent collision")

    with (
        monkeypatch.context() as mp,
        pytest.raises(RemotePullError, match="Could not allocate temporary staging file"),
    ):
        mp.setattr(os, "open", _always_exists)
        remote_install_mod._allocate_staged_temp_file(cache_dir)


def test_transport_and_selection_edge_branches(tmp_path: Path) -> None:
    """Exercise defensive edge branches in remote/transport.py and remote/selection.py for coverage headroom."""
    from collections.abc import Iterator, Mapping

    import eidos.core.index.remote.selection as remote_selection_mod
    import eidos.core.index.remote.transport as remote_transport_mod
    from eidos.core.index.remote import RemotePullSettings

    # 1. transport.py helpers: _NoRedirectHandler.redirect_request, _header_get, _read_bounded_stream_bytes,
    #    _parse_json_error_payload, _close_http_stream, _parse_content_length, _format_http_error(429 no Retry-After).
    req = urllib.request.Request("https://api.example.com/v1/repos/1/index-snapshot")
    assert remote_transport_mod._NoRedirectHandler().redirect_request(req, None, 302, "Found", {}, "https://x") is None

    class _CaseSensitiveMapping(Mapping[str, str]):
        def __init__(self, data: dict[str, str]) -> None:
            self._data = data

        def __getitem__(self, key: str) -> str:
            return self._data[key]

        def __iter__(self) -> Iterator[str]:
            return iter(self._data)

        def __len__(self) -> int:
            return len(self._data)

    assert remote_transport_mod._header_get(None, "ETag") == ""
    assert remote_transport_mod._header_get({"etag": '"abc"'}, "ETag") == '"abc"'
    assert remote_transport_mod._header_get(_CaseSensitiveMapping({"X-Custom-Hdr": " val "}), "x-custom-hdr") == "val"
    assert remote_transport_mod._header_get(_CaseSensitiveMapping({"Other": "1"}), "Missing") == ""

    assert remote_transport_mod._read_bounded_stream_bytes(None, max_bytes=16) == b""
    with pytest.raises(RemotePullError, match="exceeded safety bound"):
        remote_transport_mod._read_bounded_stream_bytes(io.BytesIO(b"0123456789abcdefX"), max_bytes=16)

    assert remote_transport_mod._parse_json_error_payload(b"") == {}
    assert remote_transport_mod._parse_json_error_payload(b"[1, 2, 3]") == {}
    assert remote_transport_mod._parse_content_length({}) is None
    remote_transport_mod._close_http_stream(None)

    settings = RemotePullSettings(
        remote_url="https://api.example.com",
        repo_id=42,
        token_env="EIDOS_INDEX_REMOTE_TOKEN",
        token="tok",
        encoding="gzip",
    )
    msg_429_plain = remote_transport_mod._format_http_error(429, payload={}, headers={}, settings=settings)
    assert "HTTP 429" in msg_429_plain and "Retry-After" not in msg_429_plain

    # 2. _fetch_available_snapshots_from_repos_endpoint defensive parsing branches.
    class _StaticOpener(urllib.request.OpenerDirector):
        def __init__(self, status: int, body: bytes) -> None:
            super().__init__()
            self._status = status
            self._body = body

        def open(self, fullurl: Any, data: Any = None, timeout: float | None = None) -> Any:
            return type(
                "_Resp",
                (),
                {
                    "status": self._status,
                    "headers": {},
                    "read": io.BytesIO(self._body).read,
                    "close": lambda self: None,
                },
            )()

    for status, body in (
        (500, b"{}"),
        (200, b"{not-json"),
        (200, b"[1, 2]"),
        (200, b'{"items": "not-a-list"}'),
        (200, b'{"items": ["not-a-dict", {"id": 99}]}'),
    ):
        assert (
            remote_transport_mod._fetch_available_snapshots_from_repos_endpoint(_StaticOpener(status, body), settings)
            is None
        )

    # 3. selection.py edge branches: failing git cmd, non-git & non-shallow graft reads, unsafe ref, branch/base_ref_hint,
    #    non-Mapping entries & duplicate SHAs in select_closest_snapshot.
    non_git = tmp_path / "plain_dir"
    non_git.mkdir()
    assert remote_selection_mod._read_shallow_graft_shas(non_git) == set()
    assert remote_selection_mod._git_commit_exists(non_git, "-unsafe-flag") is False
    assert remote_selection_mod._run_git_stdout(non_git, ["rev-parse", "--verify", "refs/heads/does-not-exist"]) is None

    repo = tmp_path / "sel_edge_repo"
    shas = _init_git_history(repo, ["A", "B"])
    assert remote_selection_mod._read_shallow_graft_shas(repo) == set()

    # Explicit branch parameter exercises `if branch is not None:` path.
    ctx_branch = resolve_local_git_context(repo, branch="main")
    assert ctx_branch.default_branch == "main"
    assert ctx_branch.merge_base == shas["B"]

    # Remove origin/HEAD so base_ref_hint + fallback branch derivation execute.
    _git(repo, "symbolic-ref", "-d", "refs/remotes/origin/HEAD")
    ctx_hint = resolve_local_git_context(repo, base_ref_hint="main")
    assert ctx_hint.base_ref == "main"
    assert ctx_hint.default_branch == "main"

    # Non-Mapping entries and duplicate compatible SHAs are ignored cleanly in select_closest_snapshot.
    mixed_entries: list[Any] = [
        "not-a-mapping",
        {"commit_sha": shas["B"], "schema_version": SCHEMA_VERSION},
        {"commit_sha": shas["B"], "schema_version": SCHEMA_VERSION},
    ]
    sel_dedup = select_closest_snapshot(
        mixed_entries,
        schema_version=SCHEMA_VERSION,
        merge_base=shas["B"],
    )
    assert sel_dedup.commit_sha == shas["B"]
    assert sel_dedup.compatible_count == 1
