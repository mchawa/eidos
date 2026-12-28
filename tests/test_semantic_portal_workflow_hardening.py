"""Regression tests for Track 2C semantic model locking/invalidation and supply-chain workflow hardening (INV-SEMANTIC-PORTAL-AND-WORKFLOW-HARDENING)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import textwrap
import threading
import time
from pathlib import Path
from typing import Any

import orjson
import pytest

import eidos.core.index.semantic.model as semantic_model
import eidos.core.index.semantic.sync as semantic_sync
from eidos.core.index.graph.storage import open_cache_connection
from eidos.core.spec.parser import safe_load_yaml

REPO_ROOT = Path(__file__).resolve().parents[1]


class _FakeHTTPResponse:
    def __init__(self, payload: bytes, headers: dict[str, str] | None = None, on_read: Any = None) -> None:
        self._buf = io.BytesIO(payload)
        self.headers = headers if headers is not None else {"Content-Length": str(len(payload))}
        self._on_read = on_read

    def read(self, size: int = -1) -> bytes:
        chunk = self._buf.read(size)
        if chunk and self._on_read is not None:
            self._on_read()
        return chunk

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


def _make_manifest(files: dict[str, bytes]) -> dict[str, tuple[int | None, str]]:
    return {rel: (len(data), hashlib.sha256(data).hexdigest()) for rel, data in files.items()}


def test_semantic_model_setup_lock_manifest_merge_and_cache_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify INV-SEMANTIC-PORTAL-AND-WORKFLOW-HARDENING for C1, C2, and C3."""
    eidos_dir = tmp_path / "eidos"
    eidos_dir.mkdir(parents=True)
    (eidos_dir / "eidos.yaml").write_text("version: 1\n", encoding="utf-8")
    model_dir = (eidos_dir / ".cache" / "models" / "harrier-oss-v1-0.6b").resolve()

    quant_files = {
        "config.json": b'{"hidden_size":1024}',
        "tokenizer.json": b'{"version":"1.0"}',
        "tokenizer_config.json": b'{"pad_token":"<|endoftext|>"}',
        "onnx/model_quantized.onnx": b"quant-onnx-v1",
        "onnx/model_quantized.onnx_data": b"quant-weights-v1",
    }
    fp16_files = {
        **{k: quant_files[k] for k in ("config.json", "tokenizer.json", "tokenizer_config.json")},
        "onnx/model_fp16.onnx": b"fp16-onnx-v1",
        "onnx/model_fp16.onnx_data": b"fp16-weights-v1",
    }
    all_files = {**quant_files, **fp16_files}
    manifest = _make_manifest(all_files)

    # C1: Concurrent setups serialize on model_setup.lock and merge .manifest.json entries cleanly
    active_downloads = 0
    max_concurrent_downloads = 0
    state_lock = threading.Lock()
    seen_part_names: list[str] = []

    def fake_urlopen(req: Any, timeout: int = 60) -> _FakeHTTPResponse:
        nonlocal active_downloads, max_concurrent_downloads
        rel = req.full_url.split("https://mirror.example.test/harrier/", 1)[1]
        with state_lock:
            active_downloads += 1
            max_concurrent_downloads = max(max_concurrent_downloads, active_downloads)
        time.sleep(0.03)

        def _after_chunk() -> None:
            for part in model_dir.rglob("*.part"):
                seen_part_names.append(part.name)

        try:
            return _FakeHTTPResponse(all_files[rel], on_read=_after_chunk)
        finally:
            with state_lock:
                active_downloads -= 1

    monkeypatch.setattr(semantic_model.urllib.request, "urlopen", fake_urlopen)

    results: list[dict[str, Any]] = []
    errors: list[BaseException] = []

    def _run_setup(variant: str) -> None:
        try:
            res = semantic_model.setup_semantic_model(
                eidos_dir,
                variant=variant,
                base_url="https://mirror.example.test/harrier",
                expected_manifest=manifest,
                _resolve_model_dir_fn=lambda _: model_dir,
            )
            results.append(res)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    t1 = threading.Thread(target=_run_setup, args=("quantized",))
    t2 = threading.Thread(target=_run_setup, args=("fp16",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert not errors, f"Concurrent setup failed: {errors}"
    assert len(results) == 2
    assert max_concurrent_downloads == 1, f"Expected lock serialization (max=1), got {max_concurrent_downloads}"
    assert seen_part_names, "Expected unique staged .part files during download"
    pid_token = f".{os.getpid()}."
    assert all(pid_token in name and name.endswith(".part") for name in seen_part_names)
    assert len(set(seen_part_names)) >= 5, f"Expected unique .part filenames per artifact, got {seen_part_names}"
    assert (model_dir / "model_setup.lock").is_file()
    # Both variants' artifacts must be recorded in the atomically merged .manifest.json
    sidecar = orjson.loads((model_dir / ".manifest.json").read_bytes())
    assert "onnx/model_quantized.onnx" in sidecar
    assert "onnx/model_fp16.onnx" in sidecar
    # No leftover .part or .json.tmp files
    assert list(model_dir.rglob("*.part")) == []
    assert list(model_dir.glob(".manifest.*.tmp")) == []

    # C1: Tampering with the staged .part file on disk before verification MUST be caught by on-disk SHA-256 check
    tampered_rel = "config.json"

    def fake_urlopen_tamper(req: Any, timeout: int = 60) -> _FakeHTTPResponse:
        rel = req.full_url.split("https://mirror.example.test/harrier/", 1)[1]
        return _FakeHTTPResponse(all_files[rel])

    orig_hash = semantic_model._hash_file_sha256

    def tamper_before_hash(path: Path) -> str:
        if path.name.startswith("config.json.") and path.name.endswith(".part"):
            path.write_bytes(b'{"hidden_size":9999}')
        return orig_hash(path)

    monkeypatch.setattr(semantic_model.urllib.request, "urlopen", fake_urlopen_tamper)
    monkeypatch.setattr(semantic_model, "_hash_file_sha256", tamper_before_hash)
    with pytest.raises(ValueError, match="SHA-256 verification failed"):
        semantic_model.setup_semantic_model(
            eidos_dir,
            variant="quantized",
            force=True,
            base_url="https://mirror.example.test/harrier",
            expected_manifest=manifest,
            _resolve_model_dir_fn=lambda _: model_dir,
        )
    assert list(model_dir.rglob("*.part")) == []
    assert (model_dir / tampered_rel).read_bytes() == quant_files[tampered_rel]
    monkeypatch.setattr(semantic_model, "_hash_file_sha256", orig_hash)

    # C1/C3 partial-download failure (force=False): replacing first artifact then failing on second MUST still evict _SESSION_CACHE and persist updated .manifest.json
    (model_dir / "config.json").write_bytes(b"corrupted-config")
    (model_dir / "tokenizer.json").write_bytes(b"corrupted-tokenizer")
    partial_cache_key = (str(model_dir.resolve()), "onnx/model_quantized.onnx")
    semantic_model._SESSION_CACHE[partial_cache_key] = semantic_model.SemanticEmbeddingEngine(
        model_dir=model_dir, onnx_rel_path="onnx/model_quantized.onnx"
    )

    def fake_urlopen_fail_second(req: Any, timeout: int = 60) -> _FakeHTTPResponse:
        rel = req.full_url.split("https://mirror.example.test/harrier/", 1)[1]
        if rel == "tokenizer.json":
            raise OSError("Simulated mid-setup network error")
        return _FakeHTTPResponse(all_files[rel])

    monkeypatch.setattr(semantic_model.urllib.request, "urlopen", fake_urlopen_fail_second)
    try:
        with pytest.raises(OSError, match="Simulated mid-setup network error"):
            semantic_model.setup_semantic_model(
                eidos_dir,
                variant="quantized",
                force=False,
                base_url="https://mirror.example.test/harrier",
                expected_manifest=manifest,
                _resolve_model_dir_fn=lambda _: model_dir,
            )
        assert partial_cache_key not in semantic_model._SESSION_CACHE
        partial_sidecar = orjson.loads((model_dir / ".manifest.json").read_bytes())
        assert partial_sidecar["config.json"]["sha256"] == manifest["config.json"][1]
    finally:
        semantic_model._SESSION_CACHE.pop(partial_cache_key, None)
        monkeypatch.setattr(semantic_model.urllib.request, "urlopen", fake_urlopen_tamper)

    # C3: setup_semantic_model(force=True) unlinks *.pruned.onnx and evicts _SESSION_CACHE
    pruned_quant = model_dir / "onnx" / "model_quantized.pruned.onnx"
    pruned_fp16 = model_dir / "onnx" / "model_fp16.pruned.onnx"
    pruned_quant.write_bytes(b"stale-pruned-quant")
    pruned_fp16.write_bytes(b"stale-pruned-fp16")
    cache_key = (str(model_dir.resolve()), "onnx/model_quantized.onnx")
    sentinel_engine = semantic_model.SemanticEmbeddingEngine(
        model_dir=model_dir, onnx_rel_path="onnx/model_quantized.onnx"
    )
    semantic_model._SESSION_CACHE[cache_key] = sentinel_engine

    try:
        semantic_model.setup_semantic_model(
            eidos_dir,
            variant="quantized",
            force=True,
            base_url="https://mirror.example.test/harrier",
            expected_manifest=manifest,
            _resolve_model_dir_fn=lambda _: model_dir,
        )
        assert not pruned_quant.exists()
        assert not pruned_fp16.exists()
        assert cache_key not in semantic_model._SESSION_CACHE
    finally:
        semantic_model._SESSION_CACHE.pop(cache_key, None)

    # C2: sync_spec_embeddings(..., encode_fn=None) clears stale _CUSTOM_ENCODE_FNS entry
    db_path = eidos_dir / ".cache" / "index.db"
    conn = open_cache_connection(db_path)
    resolved_key = str(eidos_dir.resolve())
    try:
        custom_blob = semantic_model.pack_embedding_f32([1.0, 0.0, 0.0, 0.0])
        default_blob = semantic_model.pack_embedding_f32([0.0, 1.0, 0.0, 0.0])
        semantic_sync.sync_spec_embeddings(
            conn,
            eidos_dir,
            encode_fn=lambda texts: [custom_blob for _ in texts],
        )
        assert resolved_key in semantic_model._CUSTOM_ENCODE_FNS
        assert semantic_model.encode_semantic_query("hello", eidos_dir) == custom_blob

        class _StubEngine(semantic_model.SemanticEmbeddingEngine):
            def __init__(self) -> None:
                super().__init__(model_dir=model_dir)

            def encode_texts(self, texts: Any, is_query: bool = False) -> list[bytes]:
                return [default_blob for _ in texts]

        semantic_sync.sync_spec_embeddings(
            conn,
            eidos_dir,
            encode_fn=None,
            _get_engine_fn=lambda _: _StubEngine(),
        )
        assert resolved_key not in semantic_model._CUSTOM_ENCODE_FNS
        assert (
            semantic_model.encode_semantic_query(
                "hello",
                eidos_dir,
                _get_engine_fn=lambda _: _StubEngine(),
            )
            == default_blob
        )
    finally:
        semantic_model._CUSTOM_ENCODE_FNS.pop(resolved_key, None)
        conn.close()


def _extract_dependabot_automerge_script() -> str:
    doc = safe_load_yaml(
        (REPO_ROOT / ".github" / "workflows" / "dependabot-auto-merge.yml").read_text(encoding="utf-8")
    )
    return str(doc["jobs"]["auto-merge"]["steps"][0]["run"])


def _extract_portal_bundle_scripts() -> tuple[str, str]:
    doc = safe_load_yaml(
        (REPO_ROOT / ".github" / "workflows" / "dependabot-portal-bundle.yml").read_text(encoding="utf-8")
    )
    build_script = str(doc["jobs"]["build-bundle"]["steps"][0]["run"])
    commit_script = str(doc["jobs"]["commit-bundle"]["steps"][0]["run"])
    return build_script, commit_script


def _make_gh_stub(bin_dir: Path, scenario_path: Path, merge_log: Path) -> None:
    stub = bin_dir / "gh"
    stub.write_text(
        textwrap.dedent(
            f"""\
            #!/usr/bin/env python3
            import json, sys
            from pathlib import Path

            scenario = json.loads(Path({str(scenario_path)!r}).read_text(encoding="utf-8"))
            args = sys.argv[1:]
            if args[:2] == ["pr", "merge"]:
                with open({str(merge_log)!r}, "a", encoding="utf-8") as f:
                    f.write(" ".join(args) + "\\n")
                sys.exit(0)
            if args[:1] == ["api"]:
                # Find endpoint (first positional arg without leading '-' that starts with 'repos/')
                endpoint = next((a for a in args[1:] if a.startswith("repos/")), "")
                slurp = "--slurp" in args
                if endpoint.endswith("/commits"):
                    data = scenario["commits"]
                    if slurp:
                        mid = max(1, len(data) // 2) if data else 0
                        pages = [data[:mid], data[mid:]] if len(data) > 1 else [data]
                        print(json.dumps(pages))
                    else:
                        print(json.dumps(data))
                    sys.exit(0)
                if endpoint.endswith("/reviews"):
                    data = scenario.get("reviews", [])
                    print(json.dumps([data] if slurp else data))
                    sys.exit(0)
                if "/actions/workflows/ci.yml/runs" in endpoint:
                    print(json.dumps(scenario.get("ci_runs", {{"workflow_runs": []}})))
                    sys.exit(0)
                if "/pulls/" in endpoint:
                    print(json.dumps(scenario["pr"]))
                    sys.exit(0)
            sys.stderr.write(f"Unexpected gh invocation: {{args}}\\n")
            sys.exit(1)
            """
        ),
        encoding="utf-8",
    )
    stub.chmod(0o755)


def test_dependabot_workflows_all_commit_provenance_and_review_guards(tmp_path: Path) -> None:
    """Verify INV-SEMANTIC-PORTAL-AND-WORKFLOW-HARDENING for C9 and C12 via behavioral shell execution."""
    if shutil.which("bash") is None:
        pytest.skip("bash binary not installed")
    if shutil.which("jq") is None:
        pytest.skip("jq binary not installed")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    scenario_path = tmp_path / "scenario.json"
    merge_log = tmp_path / "merges.log"
    _make_gh_stub(bin_dir, scenario_path, merge_log)

    automerge_sh = tmp_path / "automerge.sh"
    automerge_sh.write_text("#!/usr/bin/env bash\n" + _extract_dependabot_automerge_script(), encoding="utf-8")
    automerge_sh.chmod(0o755)

    build_script, commit_script = _extract_portal_bundle_scripts()
    bundle_build_sh = tmp_path / "bundle_build.sh"
    bundle_build_sh.write_text("#!/usr/bin/env bash\n" + build_script, encoding="utf-8")
    bundle_build_sh.chmod(0o755)
    bundle_commit_sh = tmp_path / "bundle_commit.sh"
    bundle_commit_sh.write_text("#!/usr/bin/env bash\n" + commit_script, encoding="utf-8")
    bundle_commit_sh.chmod(0o755)

    base_pr = {
        "state": "open",
        "draft": False,
        "base": {"ref": "main"},
        "head": {"repo": {"full_name": "mchawa/eidos"}, "sha": "headsha123"},
        "user": {"login": "dependabot[bot]", "type": "Bot"},
        "mergeable_state": "clean",
    }
    green_ci = {"workflow_runs": [{"id": 99, "event": "pull_request", "status": "completed", "conclusion": "success"}]}
    base_env = {
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "GH_TOKEN": "stub-token",
        "GH_REPO": "mchawa/eidos",
        "REPO_OWNER": "mchawa",
        "EVENT_NAME": "pull_request",
        "HEAD_SHA": "headsha123",
        "HEAD_REF": "dependabot/npm_and_yarn/src/eidos/portal/frontend/minor",
        "PR_NUMBER": "42",
    }

    # C9: Human commit at HEAD~1 masked by github-actions[bot] at HEAD MUST be rejected by all three gates
    human_masked_commits = [
        {"sha": "c1", "author": {"login": "dependabot[bot]", "type": "Bot"}},
        {"sha": "c2", "author": {"login": "human-dev", "type": "User"}},
        {"sha": "headsha123", "author": {"login": "github-actions[bot]", "type": "Bot"}},
    ]
    scenario_path.write_text(
        json.dumps({"pr": base_pr, "commits": human_masked_commits, "ci_runs": green_ci}), encoding="utf-8"
    )

    res_am = subprocess.run(["bash", str(automerge_sh)], env=base_env, capture_output=True, text=True, check=False)
    assert res_am.returncode == 0
    assert "non-bot commit" in res_am.stdout
    assert not merge_log.exists()

    gh_out = tmp_path / "gh_out.txt"
    res_bb = subprocess.run(
        ["bash", str(bundle_build_sh)],
        env={**base_env, "GITHUB_OUTPUT": str(gh_out)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_bb.returncode == 0
    assert "eligible=false" in gh_out.read_text(encoding="utf-8")

    res_bc = subprocess.run(["bash", str(bundle_commit_sh)], env=base_env, capture_output=True, text=True, check=False)
    assert res_bc.returncode != 0
    assert "all-commit bot provenance check" in res_bc.stdout

    # C12: mergeable_state in ("blocked", "behind", "dirty") skips cleanly with exit 0
    bot_commits = [
        {"sha": "c1", "author": {"login": "dependabot[bot]", "type": "Bot"}},
        {"sha": "headsha123", "author": {"login": "github-actions[bot]", "type": "Bot"}},
    ]
    for bad_state in ("blocked", "behind", "dirty"):
        scenario_path.write_text(
            json.dumps({"pr": {**base_pr, "mergeable_state": bad_state}, "commits": bot_commits, "ci_runs": green_ci}),
            encoding="utf-8",
        )
        res = subprocess.run(["bash", str(automerge_sh)], env=base_env, capture_output=True, text=True, check=False)
        assert res.returncode == 0, res.stderr
        assert f"mergeable_state={bad_state}" in res.stdout
        assert not merge_log.exists()

    # C12: Active CHANGES_REQUESTED review skips cleanly with exit 0
    scenario_path.write_text(
        json.dumps(
            {
                "pr": base_pr,
                "commits": bot_commits,
                "ci_runs": green_ci,
                "reviews": [
                    {"id": 1, "user": {"login": "reviewer1"}, "state": "CHANGES_REQUESTED"},
                    {"id": 2, "user": {"login": "reviewer1"}, "state": "COMMENTED"},
                ],
            }
        ),
        encoding="utf-8",
    )
    res_cr = subprocess.run(["bash", str(automerge_sh)], env=base_env, capture_output=True, text=True, check=False)
    assert res_cr.returncode == 0, res_cr.stderr
    assert "CHANGES_REQUESTED" in res_cr.stdout
    assert not merge_log.exists()

    # C12 + C9: Superseded CHANGES_REQUESTED -> APPROVED with all-bot commits merges cleanly
    scenario_path.write_text(
        json.dumps(
            {
                "pr": base_pr,
                "commits": bot_commits,
                "ci_runs": green_ci,
                "reviews": [
                    {"id": 1, "user": {"login": "reviewer1"}, "state": "CHANGES_REQUESTED"},
                    {"id": 3, "user": {"login": "reviewer1"}, "state": "APPROVED"},
                ],
            }
        ),
        encoding="utf-8",
    )
    res_ok = subprocess.run(["bash", str(automerge_sh)], env=base_env, capture_output=True, text=True, check=False)
    assert res_ok.returncode == 0, res_ok.stderr
    assert merge_log.is_file() and "pr merge 42" in merge_log.read_text(encoding="utf-8")


def test_devcontainer_pinned_uv_sha256_and_semantic_release_gate(tmp_path: Path) -> None:
    """Verify INV-SEMANTIC-PORTAL-AND-WORKFLOW-HARDENING for C10 and C11."""
    install_sh = REPO_ROOT / "devcontainer-features" / "src" / "eidos" / "install.sh"
    with_semantic_sh = REPO_ROOT / "devcontainer-features" / "test" / "eidos" / "with_semantic.sh"
    release_yml = REPO_ROOT / ".github" / "workflows" / "release.yml"

    install_text = install_sh.read_text(encoding="utf-8")
    # C10: No floating remote installer script
    assert "https://astral.sh/uv/install.sh" not in install_text
    assert 'UV_VERSION="0.13.13"' in install_text
    assert "https://github.com/astral-sh/uv/releases/download/" in install_text
    for target in (
        "x86_64-unknown-linux-gnu",
        "x86_64-unknown-linux-musl",
        "aarch64-unknown-linux-gnu",
        "aarch64-unknown-linux-musl",
    ):
        assert target in install_text

    # POSIX sh syntax check
    sh_check = subprocess.run(["sh", "-n", str(install_sh)], capture_output=True, text=True, check=False)
    assert sh_check.returncode == 0, sh_check.stderr

    # Behavioral C10 check: exercise pinned uv tarball download + SHA-256 verification (pass & tamper-fail)
    fake_bin = tmp_path / "fake_bin"
    fake_bin.mkdir()
    local_bin = tmp_path / "local_bin"
    uv_log = tmp_path / "uv_calls.log"

    # Build a tiny fake uv-x86_64-unknown-linux-gnu.tar.gz containing stub uv + uvx binaries
    tar_src = tmp_path / "tar_src" / "uv-x86_64-unknown-linux-gnu"
    tar_src.mkdir(parents=True)
    fake_uv_bin = tar_src / "uv"
    fake_uv_bin.write_text(f'#!/bin/sh\necho "$@" >> "{uv_log}"\n', encoding="utf-8")
    fake_uv_bin.chmod(0o755)
    fake_uvx_bin = tar_src / "uvx"
    fake_uvx_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_uvx_bin.chmod(0o755)

    good_tarball = tmp_path / "good_uv.tar.gz"
    with tarfile.open(good_tarball, "w:gz") as tf:
        tf.add(tar_src, arcname="uv-x86_64-unknown-linux-gnu")
    good_sha = hashlib.sha256(good_tarball.read_bytes()).hexdigest()

    bad_tarball = tmp_path / "bad_uv.tar.gz"
    bad_tarball.write_bytes(b"corrupted-archive")

    (fake_bin / "id").write_text("#!/bin/sh\necho 0\n", encoding="utf-8")
    (fake_bin / "uname").write_text("#!/bin/sh\necho x86_64\n", encoding="utf-8")
    (fake_bin / "chmod").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (fake_bin / "curl").write_text(
        '#!/bin/sh\nout=""\nwhile [ $# -gt 0 ]; do\n  if [ "$1" = "-o" ]; then out="$2"; shift 2; continue; fi\n  shift\ndone\ncp "${FAKE_UV_TARBALL}" "${out}"\n',
        encoding="utf-8",
    )
    for name in ("id", "uname", "chmod", "curl"):
        (fake_bin / name).chmod(0o755)

    # Patch install.sh to point /usr/local/bin to tmp_path and substitute expected SHA for good_tarball
    patched = (
        install_text.replace(
            'UV_EXPECTED_SHA256="f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9"',
            f'UV_EXPECTED_SHA256="{good_sha}"',
        )
        .replace('export PATH="/usr/local/bin:$PATH"', f'export PATH="{local_bin}:$PATH"')
        .replace('"/usr/local/bin"', f'"{local_bin}"')
        .replace('"/usr/local/share/uv/tools"', f'"{tmp_path / "uv_tools"}"')
        .replace('"/usr/local/share/uv/python"', f'"{tmp_path / "uv_python"}"')
        .replace("/usr/local/bin/eidos --version", "echo 'eidos 0.45.0'")
        .replace("/usr/local/share/uv /usr/local/bin/eidos", str(tmp_path))
    )
    patched_sh = tmp_path / "install_pinned.sh"
    patched_sh.write_text(patched, encoding="utf-8")
    patched_sh.chmod(0o755)

    # Ensure system uv is NOT visible so the pinned download branch executes!
    minimal_path = f"{fake_bin}:/usr/bin:/bin"
    # Verify mismatched SHA-256 fails closed before extracting anything
    res_bad = subprocess.run(
        ["sh", str(patched_sh)],
        env={"PATH": minimal_path, "FAKE_UV_TARBALL": str(bad_tarball)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_bad.returncode != 0
    assert "SHA-256 verification failed" in res_bad.stderr
    assert not (local_bin / "uv").exists()

    # Verify matching SHA-256 succeeds and installs uv + uvx
    res_good = subprocess.run(
        ["sh", str(patched_sh)],
        env={"PATH": minimal_path, "FAKE_UV_TARBALL": str(good_tarball)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_good.returncode == 0, f"stderr={res_good.stderr}\nstdout={res_good.stdout}"
    assert (local_bin / "uv").is_file()
    assert (local_bin / "uvx").is_file()

    # C11: with_semantic.sh verifies runtime_available=true and real module imports; release.yml tests before GHCR publish
    with_sem_text = with_semantic_sh.read_text(encoding="utf-8")
    assert '"runtime_available": true' in with_sem_text or '\\"runtime_available\\": true' in with_sem_text
    assert "import onnxruntime, tokenizers, numpy" in with_sem_text

    release_doc = safe_load_yaml(release_yml.read_text(encoding="utf-8"))
    jobs = release_doc["jobs"]
    assert "test-devcontainer-feature" in jobs, "Dedicated read-only test-devcontainer-feature job missing"
    test_job = jobs["test-devcontainer-feature"]
    assert test_job.get("permissions") == {"contents": "read"}, "test-devcontainer-feature must be read-only"
    assert int(test_job.get("timeout-minutes", 0)) >= 15
    assert any("features test" in str(s.get("run", "")) for s in test_job.get("steps", []))

    pub_job = jobs["publish-devcontainer-feature"]
    assert "test-devcontainer-feature" in pub_job.get("needs", [])
    assert "needs.test-devcontainer-feature.result == 'success'" in str(pub_job.get("if", ""))
    assert any(str(s.get("uses", "")).startswith("devcontainers/action@") for s in pub_job.get("steps", []))
