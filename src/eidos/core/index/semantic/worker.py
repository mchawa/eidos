"""Persistent stdio JSON-lines Harrier ONNX embedding worker (`eidos index embed-worker`).

Allows centralized index servers (such as ``eidos-factory`` ``index-service``) to keep a single
warm Harrier ONNX session loaded in an isolated subprocess without importing ML packages into
their own application dependency manifests.
"""

from __future__ import annotations

import base64
import contextlib
import sys
from pathlib import Path
from typing import Any, TextIO

import orjson

from eidos.core.index.semantic.model import (
    _VARIANT_FILES,
    HARRIER_EMBEDDING_DIM,
    HARRIER_MODEL_ID,
    SemanticEmbeddingEngine,
    _detect_installed_variant,
    is_semantic_runtime_available,
    resolve_semantic_model_dir,
)

_MAX_WORKER_BATCH_TEXTS = 256
_VALID_WORKER_OPS: frozenset[str] = frozenset({"embed", "health", "shutdown"})


def _write_jsonl(stream: TextIO, payload: dict[str, Any]) -> None:
    stream.write(orjson.dumps(payload).decode("utf-8") + "\n")
    stream.flush()


@contextlib.contextmanager
def _guard_worker_stdout(out_stream: TextIO) -> Any:
    """Redirect stray third-party stdout prints to stderr when framing JSON-lines over sys.stdout."""
    if out_stream is sys.stdout:
        with contextlib.redirect_stdout(sys.stderr):
            yield
    else:
        yield


def run_embed_worker_stdio(
    *,
    model_dir: Path | None = None,
    variant: str | None = None,
    eidos_dir: Path | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    engine: Any | None = None,
) -> int:
    """Run a newline-delimited JSON-lines Harrier embedding worker over ``stdin``/``stdout``."""
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout

    norm_variant: str | None = None
    if variant is not None:
        norm_variant = variant.strip().lower()
        if norm_variant not in _VARIANT_FILES:
            _write_jsonl(
                out_stream,
                {
                    "ready": False,
                    "error": f"Invalid model variant '{variant}'. Expected one of: {', '.join(sorted(_VARIANT_FILES))}.",
                },
            )
            return 1

    resolved_model_dir: Path | None = None
    active_engine = engine
    if active_engine is None:
        runtime = is_semantic_runtime_available()
        if not runtime["available"]:
            _write_jsonl(
                out_stream,
                {
                    "ready": False,
                    "error": "Harrier ONNX runtime dependencies (onnxruntime, tokenizers, numpy) are not installed.",
                },
            )
            return 1
        try:
            resolved_model_dir = resolve_semantic_model_dir(eidos_dir or Path("eidos"), model_dir=model_dir)
            onnx_rel = _detect_installed_variant(resolved_model_dir, preferred_variant=norm_variant)
            if onnx_rel is None or not (resolved_model_dir / "tokenizer.json").is_file():
                _write_jsonl(
                    out_stream,
                    {
                        "ready": False,
                        "error": f"Harrier ONNX artifacts not found under '{resolved_model_dir}'.",
                    },
                )
                return 1
            active_engine = SemanticEmbeddingEngine(model_dir=resolved_model_dir, onnx_rel_path=onnx_rel)
            with _guard_worker_stdout(out_stream):
                active_engine._ensure_loaded()
        except Exception as exc:
            _write_jsonl(out_stream, {"ready": False, "error": str(exc)})
            return 1

    ready_payload: dict[str, Any] = {
        "ready": True,
        "model_id": HARRIER_MODEL_ID,
        "embedding_dim": HARRIER_EMBEDDING_DIM,
    }
    if resolved_model_dir is not None:
        ready_payload["model_dir"] = str(resolved_model_dir)
    _write_jsonl(out_stream, ready_payload)

    for raw_line in in_stream:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = orjson.loads(line)
        except orjson.JSONDecodeError:
            _write_jsonl(out_stream, {"id": None, "error": "Invalid JSON request."})
            continue
        if not isinstance(req, dict):
            _write_jsonl(out_stream, {"id": None, "error": "Request must be a JSON object."})
            continue

        req_id = req.get("id")
        op = str(req.get("op") or "embed").strip().lower()
        if op not in _VALID_WORKER_OPS:
            _write_jsonl(out_stream, {"id": req_id, "error": f"Unknown operation '{op}'."})
            continue
        if op == "health":
            _write_jsonl(
                out_stream,
                {
                    "id": req_id,
                    "ok": True,
                    "model_id": HARRIER_MODEL_ID,
                    "embedding_dim": HARRIER_EMBEDDING_DIM,
                },
            )
            continue
        if op == "shutdown":
            _write_jsonl(out_stream, {"id": req_id, "ok": True})
            break

        texts = req.get("texts")
        if (
            not isinstance(texts, list)
            or not texts
            or len(texts) > _MAX_WORKER_BATCH_TEXTS
            or not all(isinstance(t, str) for t in texts)
        ):
            _write_jsonl(
                out_stream,
                {
                    "id": req_id,
                    "error": f"'texts' must be a non-empty list of <= {_MAX_WORKER_BATCH_TEXTS} strings.",
                },
            )
            continue

        is_query = bool(req.get("is_query", False))
        try:
            with _guard_worker_stdout(out_stream):
                blobs = active_engine.encode_texts(texts, is_query=is_query)
            encoded = [base64.b64encode(blob).decode("ascii") for blob in blobs]
            _write_jsonl(
                out_stream,
                {
                    "id": req_id,
                    "model_id": HARRIER_MODEL_ID,
                    "embedding_dim": HARRIER_EMBEDDING_DIM,
                    "embeddings_b64": encoded,
                },
            )
        except Exception as exc:
            _write_jsonl(out_stream, {"id": req_id, "error": str(exc)})

    return 0


__all__ = ["run_embed_worker_stdio"]
