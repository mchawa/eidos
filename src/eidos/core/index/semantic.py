"""Opt-in local Harrier-OSS-v1-0.6B ONNX semantic embedding engine and Hybrid RRF fusion (CMP-SEMANTIC-EMBEDDING-ENGINE).

Graduated from EXP-2026-009 via DLT-2026-115-HYBRID-SEMANTIC-8B5F (DEC-INDEX-HYBRID-SEMANTIC-RRF):
- Uses onnxruntime + tokenizers + numpy when installed via ``eidos-ai[semantic]`` with 0.0ms overhead when absent.
- Enforces right-padding (``direction="right"``, ``pad_id=151643``, ``<|endoftext|>``) for in-graph ``sentence_embedding`` pooling.
- Formats queries with the canonical pre-trained ``sts_query`` instruction prefix (``Instruct: Retrieve semantically similar text\\nQuery: ``).
- Persists content-addressed 1,024-dim float32 vectors in ``spec_embeddings`` keyed by spec-only ``content_sha256``
  (isolated from post-sync AST ``code_symbols`` so source-code edits incur 0.0ms re-embedding overhead).
- Executes sub-millisecond SQLite BLOB + NumPy BLAS cosine similarity scans and gated Reciprocal Rank Fusion (RRF)
  with explicit entity ID pinning (+1.0), multi-term AND boost (+0.25), k0=20, w_lex=1.0, w_sem=0.50, and tau_min=0.50.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import importlib.util
import logging
import math
import os
import sqlite3
import struct
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Generator, Sequence
from pathlib import Path
from typing import Any

import orjson

_logger = logging.getLogger(__name__)
_STDLIB_URLOPEN = urllib.request.urlopen


class _SafeHTTPSRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler blocking non-HTTP(S) schemes (e.g. ftp://, file://) and HTTPS->HTTP downgrades."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        orig_scheme = urllib.parse.urlparse(req.full_url).scheme.lower()
        new_scheme = urllib.parse.urlparse(newurl).scheme.lower()
        if new_scheme not in ("http", "https"):
            raise ValueError(f"Blocked redirect to unsupported URL scheme '{new_scheme}' ({newurl}).")
        if orig_scheme == "https" and new_scheme == "http":
            raise ValueError(f"Blocked insecure HTTPS-to-HTTP redirect ({req.full_url} -> {newurl}).")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_artifact_url(req: urllib.request.Request, *, timeout: int = 60) -> Any:
    """Open an artifact URL with strict redirect scheme/downgrade protection (honoring test urlopen monkeypatches)."""
    if urllib.request.urlopen is not _STDLIB_URLOPEN:
        return urllib.request.urlopen(req, timeout=timeout)
    opener = urllib.request.build_opener(_SafeHTTPSRedirectHandler())
    return opener.open(req, timeout=timeout)


# NOTE (DEC-INDEX-PRESERVE-EMBEDDINGS-ON-SCHEMA-MIGRATION, DLT-2026-179):
# spec_embeddings survives unrelated SQLite SCHEMA_VERSION bumps when EMBEDDING_SCHEMA_VERSION
# in `eidos.core.index.storage` matches. Bump EMBEDDING_SCHEMA_VERSION whenever changing
# HARRIER_MODEL_ID, HARRIER_HF_REVISION, HARRIER_EMBEDDING_DIM, HARRIER_DOC_MAX_LENGTH,
# HARRIER_STS_INSTRUCTION, vector normalization/dtype, or format_spec_embedding_document().
HARRIER_MODEL_ID = "onnx-community/harrier-oss-v1-0.6b-ONNX"
HARRIER_HF_REVISION = "e4daffa011e666dcd2ff2a3c6c05084090ac314d"
HARRIER_HF_BASE_URL = f"https://huggingface.co/{HARRIER_MODEL_ID}/resolve/{HARRIER_HF_REVISION}"
HARRIER_EMBEDDING_DIM = 1024
HARRIER_PAD_TOKEN_ID = 151643
HARRIER_PAD_TOKEN = "<|endoftext|>"
HARRIER_MAX_LENGTH = 32768
HARRIER_DOC_MAX_LENGTH = 4096
HARRIER_MAX_BATCH_TOKENS = 2048

# Immutable artifact manifest (size_bytes, sha256) pinned to HARRIER_HF_REVISION (DLT-2026-133)
HARRIER_ARTIFACT_MANIFEST: dict[str, tuple[int, str]] = {
    "config.json": (1530, "c55e075ac57223f7442ef1755051e9bd212e0d4ff2ed68694037f5a21dba7eeb"),
    "tokenizer.json": (9117473, "2320ebaed2032c36f5c539cb8531d0642a10024e164f1d81ebbe163b259e3ba5"),
    "tokenizer_config.json": (4650, "e1c8a5341a350885510d652a3a303beabf3a76ef745af6c6b4c3f0d815ccfb5c"),
    "onnx/model_quantized.onnx": (393942, "3c7c03247bf681338ea079ca3875fa48d6b339bacd3abb6b7ce81afa5a357861"),
    "onnx/model_quantized.onnx_data": (706117632, "95e9e447398ba3ef59d54888c820ee8c1b80e4373c56cc5d09b2358ee25d893c"),
    "onnx/model.onnx": (299981, "46e6d18455f25b2ebe9bccdc0fe3bf2a36442796ecc0991141c12c1f098f27b9"),
    "onnx/model.onnx_data": (2094723072, "1f936ece1604ac0117e808f9db9959e3e8b6b860d44d1a6ecf55a5353ee2d55c"),
    "onnx/model.onnx_data_1": (306225152, "5b2a43d2df8ba4706d44769c023f2627309a8e48ec0fea70e92afc1a974e169f"),
    "onnx/model_fp16.onnx": (286948, "460cf6e8d8da587e60976b1e36bb5e433c79e5af9681dbab48abad9353d4957c"),
    "onnx/model_fp16.onnx_data": (1200474112, "b6e76ada3c256d01a39f5896d3cb96d78fcdf566927da0d9445cc9c999e96069"),
}

# Pre-trained canonical MTEB sts_query instruction prefix (config_sentence_transformers.json)
HARRIER_STS_INSTRUCTION = "Instruct: Retrieve semantically similar text\nQuery: "
HARRIER_QUERY_INSTRUCTION = HARRIER_STS_INSTRUCTION

# Calibrated zero-regression Hybrid RRF hyperparameters (EXP-2026-009 Spike 3)
HYBRID_RRF_K0 = 20
HYBRID_RRF_W_LEX = 1.0
HYBRID_RRF_W_SEM = 0.50
HYBRID_RRF_TAU_MIN = 0.50
DEFAULT_RRF_K0 = HYBRID_RRF_K0
DEFAULT_RRF_W_LEX = HYBRID_RRF_W_LEX
DEFAULT_RRF_W_SEM = HYBRID_RRF_W_SEM
DEFAULT_SEMANTIC_MIN_COSINE = HYBRID_RRF_TAU_MIN

_VARIANT_FILES: dict[str, tuple[str, ...]] = {
    "quantized": ("onnx/model_quantized.onnx", "onnx/model_quantized.onnx_data"),
    "fp32": ("onnx/model.onnx", "onnx/model.onnx_data", "onnx/model.onnx_data_1"),
    "fp16": ("onnx/model_fp16.onnx", "onnx/model_fp16.onnx_data"),
}

_METADATA_FILES: tuple[str, ...] = (
    "config.json",
    "tokenizer.json",
    "tokenizer_config.json",
)

# Process-local singleton cache keyed by (resolved_model_dir, onnx_rel_path)
_SESSION_CACHE: dict[tuple[str, str], SemanticEmbeddingEngine] = {}


def format_harrier_query(query: str) -> str:
    """Format a search or similarity query with Harrier's canonical ``sts_query`` instruction prefix."""
    clean = (query or "").strip()
    if clean.startswith("Instruct:"):
        return clean
    return f"{HARRIER_STS_INSTRUCTION}{clean}"


def format_spec_embedding_document(
    entity_id: str,
    entity_type: str,
    title: str,
    domain: str = "",
    jtbd_or_rule: str = "",
    body_text: str = "",
    spec_symbols: str = "",
) -> str:
    """Construct the deterministic unprefixed specification text used for content-addressed embedding.

    Note: Changing this layout invalidates persisted vectors—bump ``EMBEDDING_SCHEMA_VERSION`` in
    ``eidos.core.index.storage`` (``DEC-SEMANTIC-EMBEDDING-SCHEMA-BUMP-CONTRACT``).
    """
    return (
        f"[{entity_id}] ({entity_type}) {title or entity_id}\n"
        f"Domain: {domain or ''} | Symbols: {spec_symbols or ''}\n"
        f"Rule/JTBD: {jtbd_or_rule or ''}\n"
        f"{body_text or ''}"
    ).strip()


def compute_spec_embedding_sha256(
    entity_id: str,
    entity_type: str,
    title: str,
    domain: str = "",
    jtbd_or_rule: str = "",
    body_text: str = "",
    spec_symbols: str = "",
) -> str:
    """Compute a spec-only SHA-256 digest isolated from derived AST ``code_symbols``."""
    doc_text = format_spec_embedding_document(
        entity_id=entity_id,
        entity_type=entity_type,
        title=title,
        domain=domain,
        jtbd_or_rule=jtbd_or_rule,
        body_text=body_text,
        spec_symbols=spec_symbols,
    )
    return hashlib.sha256(doc_text.encode("utf-8")).hexdigest()


def pack_embedding_f32(values: Sequence[float] | Any) -> bytes:
    """Pack a sequence of floats into an L2-normalized little-endian float32 BLOB."""
    floats = [float(x) for x in values]
    norm = math.sqrt(math.fsum(x * x for x in floats))
    if norm > 1e-12:
        floats = [x / norm for x in floats]
    return struct.pack(f"<{len(floats)}f", *floats)


def unpack_embedding_f32(blob: bytes) -> tuple[float, ...]:
    """Unpack a little-endian float32 BLOB into a tuple of floats."""
    count = len(blob) // 4
    return struct.unpack(f"<{count}f", blob[: count * 4])


def resolve_semantic_model_dir(eidos_dir: Path) -> Path:
    """Return the canonical local cache directory for Harrier ONNX artifacts.

    In a Git repository (including monorepos with multiple sub-project ``eidos/`` folders),
    always resolves to ``<git_root>/eidos/.cache/models/harrier-oss-v1-0.6b`` so all
    sub-projects share a single gitignored ONNX model cache (with a read fallback to a
    pre-existing local sub-project cache, or ``<eidos_dir>/.cache/models/harrier-oss-v1-0.6b``
    outside a Git worktree).
    """
    from eidos.core.workspace.project import find_git_root

    resolved_eidos = Path(eidos_dir).resolve()
    local_model_dir = (resolved_eidos / ".cache" / "models" / "harrier-oss-v1-0.6b").resolve()
    start_dir = resolved_eidos if resolved_eidos.exists() else resolved_eidos.parent
    git_root = find_git_root(start_dir)
    if git_root is not None:
        shared_model_dir = (git_root.resolve() / "eidos" / ".cache" / "models" / "harrier-oss-v1-0.6b").resolve()
        if (
            shared_model_dir != local_model_dir
            and _detect_installed_variant(local_model_dir) is not None
            and (local_model_dir / "tokenizer.json").is_file()
            and _detect_installed_variant(shared_model_dir) is None
        ):
            return local_model_dir
        return shared_model_dir
    return local_model_dir


def _detect_installed_variant(model_dir: Path) -> str | None:
    """Return the preferred ONNX graph relative path present in ``model_dir``."""
    for variant_key in ("quantized", "fp32", "fp16"):
        req_files = _VARIANT_FILES[variant_key]
        if all((model_dir / rel).is_file() and (model_dir / rel).stat().st_size > 0 for rel in req_files):
            return req_files[0]
    return None


def is_semantic_runtime_available() -> dict[str, bool]:
    """Check whether ``onnxruntime``, ``tokenizers``, and ``numpy`` are importable without importing them eagerly."""
    has_ort = importlib.util.find_spec("onnxruntime") is not None
    has_tok = importlib.util.find_spec("tokenizers") is not None
    has_np = importlib.util.find_spec("numpy") is not None
    return {
        "onnxruntime": has_ort,
        "tokenizers": has_tok,
        "numpy": has_np,
        "available": has_ort and has_tok and has_np,
    }


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    """Read a base-128 protobuf varint from ``buf`` starting at ``pos``."""
    val = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7


def _encode_varint(val: int) -> bytes:
    """Encode a non-negative integer as a base-128 protobuf varint."""
    out = bytearray()
    while val > 0x7F:
        out.append((val & 0x7F) | 0x80)
        val >>= 7
    out.append(val & 0x7F)
    return bytes(out)


def _strip_unused_gqa_outputs(onnx_bytes: bytes) -> bytes:
    """Replace unconsumed GroupQueryAttention ``present_k_dummy`` / ``present_v_dummy`` output names with ``""``.

    In ``onnx-community/harrier-oss-v1-0.6b-ONNX``, each of the 28 ``com.microsoft::GroupQueryAttention``
    nodes declares 3 outputs (``output_0``, ``present_k_dummy``, ``present_v_dummy``). Because the 56
    dummy KV-cache outputs have zero downstream consumers and are not graph outputs, ONNX Runtime's
    ``AllocationPlanner`` never schedules post-consumer release actions for them, retaining all 56
    ``[B, 8, S, 128]`` float32 tensors (``224 KB`` per padded token) across all 28 layers. Replacing
    those optional output slots with ``""`` prevents ONNX Runtime from allocating the dead KV-cache buffers.
    """
    if b"present_k_dummy" not in onnx_bytes and b"present_v_dummy" not in onnx_bytes:
        return onnx_bytes

    def _skip_field(buf: bytes, pos: int, wire_type: int) -> int:
        if wire_type == 0:
            _, pos = _read_varint(buf, pos)
            return pos
        if wire_type == 1:
            return pos + 8
        if wire_type == 2:
            length, pos = _read_varint(buf, pos)
            return pos + length
        if wire_type == 5:
            return pos + 4
        raise ValueError(f"Unsupported protobuf wire_type={wire_type}")

    def _rewrite_node(node_buf: bytes) -> bytes:
        if b"present_k_dummy" not in node_buf and b"present_v_dummy" not in node_buf:
            return node_buf
        pos = 0
        end = len(node_buf)
        out = bytearray()
        while pos < end:
            tag_start = pos
            tag, pos = _read_varint(node_buf, pos)
            field_num = tag >> 3
            wire_type = tag & 0x07
            if field_num == 2 and wire_type == 2:
                length, val_start = _read_varint(node_buf, pos)
                val_end = val_start + length
                val = node_buf[val_start:val_end]
                if val.endswith((b"/present_k_dummy", b"/present_v_dummy")):
                    out.extend(_encode_varint(tag))
                    out.extend(_encode_varint(0))
                else:
                    out.extend(node_buf[tag_start:val_end])
                pos = val_end
            else:
                pos = _skip_field(node_buf, pos, wire_type)
                out.extend(node_buf[tag_start:pos])
        return bytes(out)

    def _rewrite_graph(graph_buf: bytes) -> bytes:
        pos = 0
        end = len(graph_buf)
        out = bytearray()
        while pos < end:
            tag_start = pos
            tag, pos = _read_varint(graph_buf, pos)
            field_num = tag >> 3
            wire_type = tag & 0x07
            if field_num == 1 and wire_type == 2:
                length, val_start = _read_varint(graph_buf, pos)
                val_end = val_start + length
                new_node = _rewrite_node(graph_buf[val_start:val_end])
                out.extend(_encode_varint(tag))
                out.extend(_encode_varint(len(new_node)))
                out.extend(new_node)
                pos = val_end
            else:
                pos = _skip_field(graph_buf, pos, wire_type)
                out.extend(graph_buf[tag_start:pos])
        return bytes(out)

    pos = 0
    end = len(onnx_bytes)
    out = bytearray()
    while pos < end:
        tag_start = pos
        tag, pos = _read_varint(onnx_bytes, pos)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if field_num == 7 and wire_type == 2:
            length, val_start = _read_varint(onnx_bytes, pos)
            val_end = val_start + length
            new_graph = _rewrite_graph(onnx_bytes[val_start:val_end])
            out.extend(_encode_varint(tag))
            out.extend(_encode_varint(len(new_graph)))
            out.extend(new_graph)
            pos = val_end
        else:
            pos = _skip_field(onnx_bytes, pos, wire_type)
            out.extend(onnx_bytes[tag_start:pos])
    return bytes(out)


def _ensure_pruned_onnx_graph(onnx_path: Path) -> Path:
    """Write a sibling ``*.pruned.onnx`` graph header inside ``onnx_path.parent`` with dead GQA outputs stripped.

    Keeping the pruned ``.onnx`` file inside ``onnx_path.parent`` ensures ONNX Runtime's
    ``ValidateExternalDataPathFromDir`` resolves external weight files (``model_quantized.onnx_data``)
    relative to the model directory regardless of the caller's current working directory.
    """
    onnx_path = Path(onnx_path).resolve()
    if onnx_path.name.endswith(".pruned.onnx"):
        return onnx_path
    pruned_path = onnx_path.with_name(f"{onnx_path.stem}.pruned.onnx")
    try:
        src_stat = onnx_path.stat()
        if pruned_path.is_file():
            pruned_stat = pruned_path.stat()
            if pruned_stat.st_size > 0 and pruned_stat.st_mtime >= src_stat.st_mtime:
                return pruned_path
        raw_bytes = onnx_path.read_bytes()
        pruned_bytes = _strip_unused_gqa_outputs(raw_bytes)
        if pruned_bytes == raw_bytes:
            return onnx_path
        tmp_path = pruned_path.with_suffix(f".{os.getpid()}.tmp")
        tmp_path.write_bytes(pruned_bytes)
        tmp_path.replace(pruned_path)
        return pruned_path
    except (OSError, ValueError, RuntimeError, IndexError) as exc:
        _logger.warning("Failed to write pruned ONNX graph for %s; falling back to original: %s", onnx_path.name, exc)
        return onnx_path


class SemanticEmbeddingEngine:
    """Zero-PyTorch ONNX Runtime wrapper for ``microsoft/harrier-oss-v1-0.6b`` (`CMP-SEMANTIC-EMBEDDING-ENGINE`)."""

    def __init__(self, model_dir: Path, onnx_rel_path: str | None = None) -> None:
        self.model_dir = Path(model_dir).resolve()
        self.onnx_rel_path = onnx_rel_path or _detect_installed_variant(self.model_dir) or "onnx/model_quantized.onnx"
        self._tokenizer: Any = None
        self._session: Any = None

    def _ensure_loaded(self) -> None:
        if self._tokenizer is not None and self._session is not None:
            return
        ort: Any = importlib.import_module("onnxruntime")
        from tokenizers import Tokenizer

        tok_path = self.model_dir / "tokenizer.json"
        onnx_path = self.model_dir / self.onnx_rel_path
        if not tok_path.is_file() or not onnx_path.is_file():
            raise FileNotFoundError(
                f"Harrier ONNX artifacts not found under '{self.model_dir}'. Run 'eidos index semantic setup' first."
            )

        tokenizer = Tokenizer.from_file(str(tok_path))
        # CRITICAL (EXP-2026-009 Spike 1): /model/st/pool_0/lasttoken_gather gathers at ReduceSum(attention_mask) - 1,
        # which strictly requires right-padding so the trailing <|endoftext|> (151643) token sits at sum(mask) - 1.
        tokenizer.enable_padding(
            direction="right",
            pad_id=HARRIER_PAD_TOKEN_ID,
            pad_token=HARRIER_PAD_TOKEN,
        )
        # Bound document tokenization to HARRIER_DOC_MAX_LENGTH (4096), covering 100% of sliceable specs losslessly
        # while capping multi-spike exploration logs (DLT-2026-116-BOUND-SEMANTIC-893D).
        tokenizer.enable_truncation(max_length=HARRIER_DOC_MAX_LENGTH)

        sess_opts = ort.SessionOptions()
        cpu_threads = min(8, max(1, (os.cpu_count() or 4) // 2))
        sess_opts.intra_op_num_threads = cpu_threads
        sess_opts.enable_cpu_mem_arena = False
        sess_opts.enable_mem_pattern = False
        if onnx_path.name == "model.onnx":
            sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        else:
            sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC

        pruned_onnx_path = _ensure_pruned_onnx_graph(onnx_path)
        self._session = ort.InferenceSession(
            str(pruned_onnx_path),
            sess_options=sess_opts,
            providers=["CPUExecutionProvider"],
        )
        self._tokenizer = tokenizer

    def encode_texts(self, texts: Sequence[str], is_query: bool = False) -> list[bytes]:
        """Encode texts into L2-normalized 1,024-dim float32 BLOBs using in-graph ``sentence_embedding``."""
        if not texts:
            return []
        self._ensure_loaded()
        import numpy as np

        formatted = [format_harrier_query(t) if is_query else t for t in texts]
        encodings = self._tokenizer.encode_batch(formatted)
        input_ids = np.array([e.ids for e in encodings], dtype=np.int64)
        attention_mask = np.array([e.attention_mask for e in encodings], dtype=np.int64)

        (sentence_embeddings,) = self._session.run(
            ["sentence_embedding"],
            {"input_ids": input_ids, "attention_mask": attention_mask},
        )
        vecs = np.asarray(sentence_embeddings, dtype=np.float32)
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        normalized = np.ascontiguousarray(vecs / np.clip(norms, a_min=1e-12, a_max=None), dtype=np.float32)
        return [normalized[i].tobytes() for i in range(normalized.shape[0])]


def get_semantic_engine(eidos_dir: Path) -> SemanticEmbeddingEngine | None:
    """Return a cached ``SemanticEmbeddingEngine`` if runtime dependencies and model files are present."""
    runtime = is_semantic_runtime_available()
    if not runtime["available"]:
        return None
    model_dir = resolve_semantic_model_dir(eidos_dir)
    variant_rel = _detect_installed_variant(model_dir)
    if variant_rel is None or not (model_dir / "tokenizer.json").is_file():
        return None
    cache_key = (str(model_dir), variant_rel)
    engine = _SESSION_CACHE.get(cache_key)
    if engine is None:
        engine = SemanticEmbeddingEngine(model_dir=model_dir, onnx_rel_path=variant_rel)
        _SESSION_CACHE[cache_key] = engine
    return engine


_CUSTOM_ENCODE_FNS: dict[str, Callable[[list[str]], list[bytes]]] = {}


def encode_semantic_query(text: str, eidos_dir: Path | None = None) -> bytes | None:
    """Encode a search query into a normalized float32 BLOB using the configured semantic engine or custom encoder."""
    if not text or not text.strip() or eidos_dir is None:
        return None
    custom_fn = _CUSTOM_ENCODE_FNS.get(str(eidos_dir.resolve()))
    if custom_fn is not None:
        try:
            blobs = custom_fn([format_harrier_query(text)])
            return blobs[0] if blobs else None
        except Exception as exc:
            _logger.warning("Custom semantic encoder failed; falling back to BM25: %s", exc)
            return None
    engine = get_semantic_engine(eidos_dir)
    if engine is None:
        return None
    try:
        blobs = engine.encode_texts([text], is_query=True)
        return blobs[0] if blobs else None
    except Exception as exc:
        _logger.warning("Semantic query encoding failed; falling back to BM25: %s", exc)
        return None


SEMANTIC_SYNC_COMPLETE_KEY = "semantic_sync_complete"
SEMANTIC_SYNC_LOG_NAME = "semantic_sync.log"
_SEMANTIC_MAX_INCREMENTAL_GAP = 10
_SEMANTIC_MIN_COMPLETE_RATIO = 0.85


def _get_semantic_worker_log_path(eidos_dir: Path) -> Path:
    """Return the path to the per-run detached semantic worker stderr log (``eidos/.cache/semantic_sync.log``)."""
    return Path(eidos_dir).resolve() / ".cache" / SEMANTIC_SYNC_LOG_NAME


def _clear_semantic_worker_log(eidos_dir: Path, *, truncate_stderr: bool = False) -> None:
    """Clear ``eidos/.cache/semantic_sync.log`` after a successful semantic sync."""
    log_path = _get_semantic_worker_log_path(eidos_dir)
    if truncate_stderr:
        import sys

        with contextlib.suppress(OSError, ValueError, AttributeError):
            sys.stderr.flush()
            stderr_fd = sys.stderr.fileno()
            if log_path.is_file() and os.path.samestat(os.fstat(stderr_fd), log_path.stat()):
                os.ftruncate(stderr_fd, 0)
                os.lseek(stderr_fd, 0, os.SEEK_SET)
                if os.name == "nt":  # pragma: no cover
                    # On Windows, redirect fd 2 to NUL before unlinking so WinError 32 does not retain a 0-byte log.
                    devnull_fd = os.open(os.devnull, os.O_WRONLY)
                    try:
                        os.dup2(devnull_fd, stderr_fd)
                    finally:
                        os.close(devnull_fd)
    with contextlib.suppress(OSError):
        log_path.unlink(missing_ok=True)


def _read_last_semantic_worker_error(eidos_dir: Path, *, sync_in_progress: bool | None = None) -> str | None:
    """Return a concise single-line summary of the last detached worker stderr failure, or ``None`` if clean/running."""
    resolved = Path(eidos_dir).resolve()
    if sync_in_progress is None:
        sync_in_progress = _is_semantic_sync_locked_by_other(resolved)
    if sync_in_progress:
        return None
    log_path = _get_semantic_worker_log_path(resolved)
    if not log_path.is_file() or log_path.is_symlink():
        return None
    try:
        with open(log_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            if size <= 0:
                return None
            fh.seek(max(0, size - 8192))
            raw = fh.read()
    except OSError:
        return None
    lines = [ln.strip() for ln in raw.decode("utf-8", errors="replace").splitlines() if ln.strip()]
    if not lines:
        return None
    summary = lines[-1]
    return summary if len(summary) <= 240 else f"{summary[:237]}..."


def is_semantic_index_complete(conn: sqlite3.Connection | None) -> bool:
    """Return True iff ``spec_embeddings`` reflects a completed semantic sync rather than an interrupted partial run."""
    if conn is None:
        return False
    try:
        emb_row = conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()
        if not emb_row or int(emb_row[0]) <= 0:
            return False

        marker_row = conn.execute(
            "SELECT value FROM metadata WHERE key = ?;",
            (SEMANTIC_SYNC_COMPLETE_KEY,),
        ).fetchone()
        marker = str(marker_row[0]).strip() if marker_row and marker_row[0] is not None else None
        if marker == "0":
            return False

        total_row = conn.execute(
            """
            SELECT COUNT(*)
            FROM specs_fts f
            JOIN entities e ON e.id = f.entity_id
            WHERE e.type NOT IN ('delta/mutation', 'product/exploration');
            """
        ).fetchone()
        total_embeddable = int(total_row[0]) if total_row else 0
        if total_embeddable <= 0:
            return False

        covered_row = conn.execute(
            """
            SELECT COUNT(*)
            FROM spec_embeddings s
            JOIN entities e ON e.id = s.entity_id
            JOIN specs_fts f ON f.entity_id = s.entity_id
            WHERE e.type NOT IN ('delta/mutation', 'product/exploration');
            """
        ).fetchone()
        covered_count = int(covered_row[0]) if covered_row else 0
        if covered_count <= 0:
            return False

        missing = max(0, total_embeddable - covered_count)
        if missing == 0:
            return True
        if missing > _SEMANTIC_MAX_INCREMENTAL_GAP:
            return False
        if marker == "1":
            return True
        return total_embeddable >= 10 and (covered_count / total_embeddable) >= _SEMANTIC_MIN_COMPLETE_RATIO
    except sqlite3.Error:
        return False


def get_semantic_index_status(conn: sqlite3.Connection | None, eidos_dir: Path) -> dict[str, Any]:
    """Return read-only telemetry for the optional semantic embedding index (`eidos index semantic status` / `eidos index status`)."""
    resolved_eidos = Path(eidos_dir).resolve()
    runtime = is_semantic_runtime_available()
    runtime_available = bool(runtime.get("available"))
    model_dir = resolve_semantic_model_dir(resolved_eidos)
    active_variant = _detect_installed_variant(model_dir)
    tokenizer_ready = (model_dir / "tokenizer.json").is_file()
    model_ready = bool(active_variant and tokenizer_ready)

    enabled = True
    try:
        from eidos.core.workspace.config import load_repo_config_with_errors

        cfg, _ = load_repo_config_with_errors(eidos_dir=resolved_eidos)
        enabled = bool(cfg.context.semantic.enabled)
    except (OSError, ValueError) as exc:
        _logger.debug("Unable to load semantic config for %s; defaulting to enabled: %s", resolved_eidos, exc)
        enabled = True

    sync_in_progress = _is_semantic_sync_locked_by_other(resolved_eidos)
    last_sync_error = _read_last_semantic_worker_error(resolved_eidos, sync_in_progress=sync_in_progress)
    last_sync_error_log = str(_get_semantic_worker_log_path(resolved_eidos)) if last_sync_error else None

    embedded_count = 0
    total_sliceable = 0
    matching_fresh = 0
    if conn is not None:
        try:
            row = conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()
            embedded_count = int(row[0]) if row else 0
            spec_rows = _collect_embeddable_spec_records(conn)
            total_sliceable = len(spec_rows)
            existing_rows = {
                str(r[0]): (str(r[1]), str(r[2]))
                for r in conn.execute("SELECT entity_id, content_sha256, model_id FROM spec_embeddings;").fetchall()
            }
            for rec in spec_rows:
                if existing_rows.get(rec["entity_id"]) == (rec["content_sha256"], HARRIER_MODEL_ID):
                    matching_fresh += 1
        except sqlite3.Error:
            pass

    stale_or_missing = max(0, total_sliceable - matching_fresh)
    is_complete = is_semantic_index_complete(conn)

    if not enabled:
        state = "disabled"
    elif not runtime_available:
        state = "not_installed"
    elif not model_ready:
        state = "not_provisioned"
    elif sync_in_progress:
        state = "syncing"
    elif embedded_count <= 0:
        state = "not_synced"
    elif not is_complete:
        state = "incomplete"
    elif stale_or_missing > 0:
        state = "stale"
    else:
        state = "ready"

    return {
        "state": state,
        "enabled": enabled,
        "sync_in_progress": sync_in_progress,
        "model_id": HARRIER_MODEL_ID,
        "embedding_dim": HARRIER_EMBEDDING_DIM,
        "model_dir": str(model_dir),
        "model_ready": model_ready,
        "active_variant": active_variant,
        "runtime": runtime,
        "runtime_available": runtime_available,
        "embedded_entities": embedded_count,
        "total_embeddable_entities": total_sliceable,
        "total_sliceable_entities": total_sliceable,
        "fresh_entities": matching_fresh,
        "fresh_embeddings": matching_fresh,
        "stale_or_missing_entities": stale_or_missing,
        "stale_or_missing_embeddings": stale_or_missing,
        "is_complete": is_complete,
        "last_sync_error": last_sync_error,
        "last_sync_error_log": last_sync_error_log,
        "hybrid_rrf": {
            "k0": HYBRID_RRF_K0,
            "w_lex": HYBRID_RRF_W_LEX,
            "w_sem": HYBRID_RRF_W_SEM,
            "tau_min": HYBRID_RRF_TAU_MIN,
        },
    }


class _nullcontext:
    def __init__(self, obj: Any) -> None:
        self.obj = obj

    def __enter__(self) -> Any:
        return self.obj

    def __exit__(self, *_: Any) -> None:
        return None


_ACTIVE_PROGRESS_CALLBACK: Callable[[dict[str, Any]], None] | None = None
_SUPPRESS_AUTO_SEMANTIC_REFRESH: int = 0


def _try_acquire_semantic_worker_lock(lock_path: Path) -> int | None:
    """Atomically acquire ``semantic_sync.lock`` via non-blocking ``flock`` / ``O_EXCL`` before worker spawn."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":  # pragma: no cover
        for attempt in range(2):
            try:
                fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o666)
                with contextlib.suppress(OSError):
                    os.write(fd, f"{os.getpid()}\n".encode())
                return fd
            except FileExistsError:
                if attempt == 0 and not _is_lockfile_pid_alive(lock_path):
                    with contextlib.suppress(OSError):
                        lock_path.unlink(missing_ok=True)
                    continue
                return None
            except OSError:
                return None
        return None

    import fcntl

    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o666)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Keep POSIX lockfile empty until the child worker writes its own PID; kernel flock already
        # enforces mutual exclusion across parent->child handoff without risking stale parent-PID poisoning.
        os.ftruncate(fd, 0)
        return fd
    except (BlockingIOError, OSError):
        with contextlib.suppress(OSError):
            os.close(fd)
        return None


def _is_pid_alive(pid: int) -> bool:
    """Return True iff ``pid`` (> 0) refers to a currently running OS process (POSIX and Windows-safe)."""
    if pid <= 0:
        return False
    if os.name == "nt":  # pragma: no cover
        import ctypes

        # Never call os.kill(pid, 0) on Windows: signal 0 is CTRL_C_EVENT and can broadcast Ctrl+C to the console!
        process_query_limited = 0x1000
        still_active = 259
        error_access_denied = 5
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(process_query_limited, False, int(pid))
        if not handle:
            return int(ctypes.get_last_error()) == error_access_denied
        try:
            exit_code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return int(exit_code.value) == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _is_lockfile_pid_alive(lock_path: Path) -> bool:
    """Return True if ``lock_path`` contains a live non-self PID."""
    try:
        pid_val = int(lock_path.read_text(encoding="utf-8").strip())
        if pid_val <= 0 or pid_val == os.getpid():
            return False
        return _is_pid_alive(pid_val)
    except (ValueError, OSError):
        return False


def _release_semantic_worker_lock(fd: int, lock_path: Path) -> None:
    """Release ``semantic_sync.lock`` cleanly on failed worker startup (truncating without unlinking on POSIX)."""
    if os.name != "nt":
        import fcntl

        with contextlib.suppress(OSError):
            os.ftruncate(fd, 0)
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(fd)
        return
    with contextlib.suppress(OSError):
        os.close(fd)
    with contextlib.suppress(OSError):
        lock_path.unlink(missing_ok=True)


def _is_semantic_sync_locked_by_other(eidos_dir: Path) -> bool:
    """Return True if another live process or open descriptor currently holds ``eidos/.cache/semantic_sync.lock``."""
    lock_path = Path(eidos_dir).resolve() / ".cache" / "semantic_sync.lock"
    if not lock_path.is_file():
        return False
    if os.name != "nt":
        import errno
        import fcntl

        probe_fd: int | None = None
        try:
            probe_fd = os.open(str(lock_path), os.O_RDONLY)
            fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(probe_fd, fcntl.LOCK_UN)
        except BlockingIOError:
            return True
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                return True
        finally:
            if probe_fd is not None:
                with contextlib.suppress(OSError):
                    os.close(probe_fd)
    try:
        pid_val = int(lock_path.read_text(encoding="utf-8").strip())
        if pid_val <= 0 or pid_val == os.getpid():
            return False
        return _is_pid_alive(pid_val)
    except (ValueError, OSError):
        return False


_WIN_SEMANTIC_LOCK_OFFSET = 4096


@contextlib.contextmanager
def _semantic_sync_lock(eidos_dir: Path) -> Generator[None, None, None]:
    """Serialize foreground and background Harrier ONNX encoding on ``eidos/.cache/semantic_sync.lock``."""
    lock_path = Path(eidos_dir).resolve() / ".cache" / "semantic_sync.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o666)
    locked = False
    try:
        if os.name == "nt":  # pragma: no cover
            import msvcrt

            # Lock a sentinel byte at offset 4096 so bytes 0..4095 remain readable without WinError 33.
            os.lseek(fd, _WIN_SEMANTIC_LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            locked = True
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, f"{os.getpid()}\n".encode())
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, f"{os.getpid()}\n".encode())
            locked = True
        yield
    finally:
        if locked:
            with contextlib.suppress(OSError):
                if os.name == "nt":  # pragma: no cover
                    import msvcrt

                    os.lseek(fd, 0, os.SEEK_SET)
                    os.write(fd, b"\n")
                    os.lseek(fd, _WIN_SEMANTIC_LOCK_OFFSET, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    os.ftruncate(fd, 0)
                    fcntl.flock(fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(fd)
        if os.name == "nt":  # pragma: no cover
            with contextlib.suppress(OSError):
                lock_path.unlink(missing_ok=True)


class _semantic_cli_progress:
    """Rich progress bar context manager for ``eidos index semantic setup`` and ``eidos index semantic sync``."""

    def __init__(self, console: Any, mode: str, enabled: bool = True) -> None:
        self.console = console
        self.mode = mode
        self.enabled = enabled
        self._progress: Any = None
        self._task_id: Any = None
        self._prev_cb: Callable[[dict[str, Any]], None] | None = None

    def __enter__(self) -> _semantic_cli_progress:
        global _ACTIVE_PROGRESS_CALLBACK, _SUPPRESS_AUTO_SEMANTIC_REFRESH
        _SUPPRESS_AUTO_SEMANTIC_REFRESH += 1
        self._prev_cb = _ACTIVE_PROGRESS_CALLBACK
        if self.enabled:
            _ACTIVE_PROGRESS_CALLBACK = self._on_event
        return self

    def _ensure_progress_started(self, event: dict[str, Any]) -> None:
        if self._progress is not None:
            return
        from rich.progress import (
            BarColumn,
            DownloadColumn,
            MofNCompleteColumn,
            Progress,
            SpinnerColumn,
            TaskProgressColumn,
            TextColumn,
            TimeElapsedColumn,
            TransferSpeedColumn,
        )

        if self.mode == "setup":
            self._progress = Progress(
                SpinnerColumn(),
                TextColumn("[bold blue]{task.description}"),
                BarColumn(),
                DownloadColumn(),
                TransferSpeedColumn(),
                TimeElapsedColumn(),
                console=self.console,
                transient=True,
            )
            self._progress.start()
            self._task_id = self._progress.add_task(
                "Provisioning Harrier ONNX artifacts...",
                total=event.get("total_bytes") or None,
            )
        else:
            self._progress = Progress(
                SpinnerColumn(),
                TextColumn("[bold blue]{task.description}"),
                BarColumn(),
                MofNCompleteColumn(),
                TaskProgressColumn(),
                TimeElapsedColumn(),
                console=self.console,
                transient=True,
            )
            self._progress.start()
            self._task_id = self._progress.add_task(
                "Synchronizing semantic embeddings...",
                total=max(1, int(event.get("total") or 1)),
            )

    def _on_event(self, event: dict[str, Any]) -> None:
        phase = event.get("phase")
        if self.mode == "setup":
            if phase == "file_start":
                self._ensure_progress_started(event)
                rel_path = event.get("file", "")
                idx = event.get("file_index", 1)
                total_files = event.get("total_files", 1)
                total_bytes = event.get("total_bytes")
                self._progress.reset(
                    self._task_id,
                    total=total_bytes if total_bytes and total_bytes > 0 else None,
                    completed=0,
                    description=f"Downloading {rel_path} ({idx}/{total_files})",
                )
            elif phase == "file_chunk" and self._progress is not None and self._task_id is not None:
                self._progress.update(self._task_id, advance=int(event.get("bytes", 0)))
        elif self.mode == "sync":
            total = int(event.get("total") or 0)
            if total <= 0:
                return
            self._ensure_progress_started(event)
            if phase == "sync_start":
                self._progress.update(
                    self._task_id,
                    total=total,
                    completed=0,
                    description=f"Loading Harrier ONNX & encoding {total} specs...",
                )
            elif phase == "batch_start":
                batch_ids = event.get("batch_ids") or []
                label = (
                    f"{batch_ids[0]} .. {batch_ids[-1]}"
                    if len(batch_ids) > 1
                    else (batch_ids[0] if batch_ids else "batch")
                )
                self._progress.update(
                    self._task_id,
                    description=f"Encoding [{label}]",
                )
            elif phase == "batch_done":
                self._progress.update(
                    self._task_id,
                    advance=int(event.get("batch_size", 0)),
                )

    def __exit__(self, *_: Any) -> None:
        global _ACTIVE_PROGRESS_CALLBACK, _SUPPRESS_AUTO_SEMANTIC_REFRESH
        _SUPPRESS_AUTO_SEMANTIC_REFRESH = max(0, _SUPPRESS_AUTO_SEMANTIC_REFRESH - 1)
        _ACTIVE_PROGRESS_CALLBACK = self._prev_cb
        if self._progress is not None:
            self._progress.stop()
            self._progress = None
            self._task_id = None


def _hash_file_sha256(path: Path) -> str:
    """Compute hex SHA-256 digest of ``path`` in 1 MiB chunks."""
    hasher = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def _is_cached_artifact_verified(
    dest: Path,
    rel_path: str,
    expected_entry: tuple[int | None, str] | None,
    sidecar_records: dict[str, dict[str, Any]],
) -> tuple[bool, bool]:
    """Return ``(is_valid, sidecar_dirty)`` for a cached Harrier artifact."""
    if not dest.is_file():
        return False, False
    try:
        st = dest.stat()
    except OSError:
        return False, False
    if st.st_size <= 0:
        return False, False
    if expected_entry is None:
        return True, False
    exp_size, exp_sha256 = expected_entry
    norm_exp_sha = (exp_sha256 or "").strip().lower()
    if exp_size is not None and st.st_size != exp_size:
        return False, False
    if not norm_exp_sha:
        return True, False
    rec = sidecar_records.get(rel_path)
    if (
        isinstance(rec, dict)
        and rec.get("size") == st.st_size
        and rec.get("mtime_ns") == st.st_mtime_ns
        and str(rec.get("sha256") or "").lower() == norm_exp_sha
    ):
        return True, False
    actual_sha = _hash_file_sha256(dest)
    if actual_sha != norm_exp_sha:
        return False, False
    sidecar_records[rel_path] = {
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "sha256": actual_sha,
    }
    return True, True


def setup_semantic_model(
    eidos_dir: Path,
    variant: str | None = None,
    force: bool = False,
    base_url: str | None = None,
    expected_manifest: dict[str, tuple[int | None, str]] | None = None,
) -> dict[str, Any]:
    """Download Harrier-OSS-v1-0.6B ONNX artifacts into ``eidos/.cache/models/harrier-oss-v1-0.6b/``."""
    from eidos.core.workspace.config import _validate_mirror_url, load_repo_config

    repo_cfg = load_repo_config(eidos_dir=eidos_dir)
    effective_variant = variant if variant is not None else repo_cfg.context.semantic.variant
    norm_variant = (effective_variant or "quantized").strip().lower()
    if norm_variant not in _VARIANT_FILES:
        raise ValueError(
            f"Unsupported Harrier ONNX variant '{effective_variant}'. Supported variants: {', '.join(sorted(_VARIANT_FILES))}."
        )
    if base_url is not None:
        url_err = _validate_mirror_url(base_url, field_label="base_url")
        if url_err is not None:
            raise ValueError(url_err)
        effective_base_url = base_url.strip()
    else:
        effective_base_url = repo_cfg.context.semantic.model_mirror_url or HARRIER_HF_BASE_URL

    model_dir = resolve_semantic_model_dir(eidos_dir)
    (model_dir / "onnx").mkdir(parents=True, exist_ok=True)
    try:
        from eidos.core.lifecycle.initializer import _ensure_eidos_gitignore

        cache_eidos_dir = model_dir.parents[2]
        cache_dir = model_dir.parents[1]
        _ensure_eidos_gitignore(cache_eidos_dir)
        cache_gitignore = cache_dir / ".gitignore"
        if not cache_gitignore.exists():
            cache_gitignore.write_text("# Ignore all cached Eidos index and model artifacts\n*\n", encoding="utf-8")
    except OSError as exc:
        _logger.debug("Unable to update semantic model cache .gitignore: %s", exc)

    manifest: dict[str, tuple[int | None, str]] = (
        dict(expected_manifest) if expected_manifest is not None else dict(HARRIER_ARTIFACT_MANIFEST)
    )
    sidecar_path = model_dir / ".manifest.json"
    sidecar_records: dict[str, dict[str, Any]] = {}
    if sidecar_path.is_file():
        with contextlib.suppress(OSError, ValueError, TypeError):
            loaded = orjson.loads(sidecar_path.read_bytes())
            if isinstance(loaded, dict):
                sidecar_records = {str(k): v for k, v in loaded.items() if isinstance(v, dict)}
    sidecar_dirty = False

    rel_files = (*_METADATA_FILES, *_VARIANT_FILES[norm_variant])
    downloaded: list[str] = []
    skipped: list[str] = []
    progress_cb = _ACTIVE_PROGRESS_CALLBACK

    for idx, rel_path in enumerate(rel_files, start=1):
        dest = model_dir / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        expected_entry = manifest.get(rel_path)
        if not force:
            valid_cached, marked_dirty = _is_cached_artifact_verified(dest, rel_path, expected_entry, sidecar_records)
            if marked_dirty:
                sidecar_dirty = True
            if valid_cached:
                skipped.append(rel_path)
                continue

        url = f"{effective_base_url.rstrip('/')}/{rel_path}"
        tmp_dest = dest.with_suffix(dest.suffix + ".part")
        req = urllib.request.Request(url, headers={"User-Agent": "eidos-ai/semantic-setup"})
        hasher = hashlib.sha256()
        bytes_read = 0
        total_bytes: int | None = None
        hdr_sha256 = ""
        try:
            with _open_artifact_url(req, timeout=60) as resp, open(tmp_dest, "wb") as out_f:
                headers = getattr(resp, "headers", None) or {}
                content_len_hdr = headers.get("Content-Length") if hasattr(headers, "get") else None
                total_bytes = (
                    int(content_len_hdr)
                    if content_len_hdr is not None and str(content_len_hdr).strip().isdigit()
                    else None
                )
                if hasattr(headers, "get"):
                    raw_etag = (
                        str(headers.get("X-Checksum-Sha256") or headers.get("X-Linked-Etag") or "").strip().strip('"')
                    )
                    if len(raw_etag) == 64 and all(c in "0123456789abcdefABCDEF" for c in raw_etag):
                        hdr_sha256 = raw_etag.lower()
                if progress_cb is not None:
                    progress_cb(
                        {
                            "phase": "file_start",
                            "file": rel_path,
                            "file_index": idx,
                            "total_files": len(rel_files),
                            "total_bytes": total_bytes,
                        }
                    )
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    out_f.write(chunk)
                    hasher.update(chunk)
                    bytes_read += len(chunk)
                    if progress_cb is not None:
                        progress_cb({"phase": "file_chunk", "file": rel_path, "bytes": len(chunk)})

            if total_bytes is not None and bytes_read != total_bytes:
                raise ValueError(
                    f"Truncated download for '{rel_path}': Content-Length={total_bytes}, received={bytes_read} bytes."
                )
            exp_size = expected_entry[0] if expected_entry is not None else None
            exp_sha = (
                expected_entry[1].strip().lower() if expected_entry is not None and expected_entry[1] else ""
            ) or hdr_sha256
            if exp_size is not None and bytes_read != exp_size:
                raise ValueError(
                    f"Size mismatch for '{rel_path}': expected {exp_size} bytes, received {bytes_read} bytes."
                )
            actual_sha = hasher.hexdigest()
            if exp_sha and actual_sha != exp_sha:
                raise ValueError(f"SHA-256 verification failed for '{rel_path}': expected {exp_sha}, got {actual_sha}.")
            tmp_dest.replace(dest)
            st_final = dest.stat()
            sidecar_records[rel_path] = {
                "size": st_final.st_size,
                "mtime_ns": st_final.st_mtime_ns,
                "sha256": actual_sha,
            }
            sidecar_dirty = True
            downloaded.append(rel_path)
        except Exception:
            with contextlib.suppress(OSError):
                tmp_dest.unlink(missing_ok=True)
            raise

    if sidecar_dirty:
        with contextlib.suppress(OSError):
            sidecar_path.write_bytes(orjson.dumps(sidecar_records, option=orjson.OPT_INDENT_2))

    return {
        "model_id": HARRIER_MODEL_ID,
        "revision": HARRIER_HF_REVISION,
        "variant": norm_variant,
        "model_dir": str(model_dir),
        "downloaded": downloaded,
        "skipped": skipped,
    }


def _collect_embeddable_spec_records(conn: sqlite3.Connection) -> list[dict[str, str]]:
    """Collect active living specification and invariant records (excluding ``delta/mutation`` and ``product/exploration``)."""
    from eidos.core.index.fts_query import compound_identifier_subtokens

    rows = conn.execute(
        """
        SELECT f.entity_id, e.type, e.title, e.domain, e.file_path, f.jtbd_or_rule, f.body_text
        FROM specs_fts f
        JOIN entities e ON e.id = f.entity_id
        WHERE e.type NOT IN ('delta/mutation', 'product/exploration')
        ORDER BY f.entity_id;
        """
    ).fetchall()
    records: list[dict[str, str]] = []
    for row in rows:
        entity_id = str(row[0] or "")
        entity_type = str(row[1] or "")
        title = str(row[2] or "")
        domain = str(row[3] or "")
        jtbd_or_rule = str(row[5] or "")
        body_text = str(row[6] or "")
        spec_symbols = compound_identifier_subtokens(f"{title} {jtbd_or_rule} {body_text}").strip()
        doc_text = format_spec_embedding_document(
            entity_id=entity_id,
            entity_type=entity_type,
            title=title,
            domain=domain,
            jtbd_or_rule=jtbd_or_rule,
            body_text=body_text,
            spec_symbols=spec_symbols,
        )
        content_sha = hashlib.sha256(doc_text.encode("utf-8")).hexdigest()
        records.append(
            {
                "entity_id": entity_id,
                "entity_type": entity_type,
                "doc_text": doc_text,
                "content_sha256": content_sha,
            }
        )
    return records


def _build_semantic_sync_batches(
    records: Sequence[dict[str, str]],
    batch_size: int = 8,
    max_batch_tokens: int = HARRIER_MAX_BATCH_TOKENS,
) -> list[list[dict[str, str]]]:
    """Sort records by ascending estimated token count and group under a bounded padded token budget.

    Uses a deterministic character-to-token estimate ``min(HARRIER_DOC_MAX_LENGTH, max(1, len(doc_text) // 4))``
    so length-sorted dynamic batching works identically in unit tests (custom ``encode_fn`` without
    ``tokenizer.json``) and production ONNX runs. Any document with ``>= 1024`` estimated tokens is
    encoded solo (``batch_size = 1``) so long specifications never multiply quadratic attention buffers
    across batch peers.
    """
    if not records:
        return []

    def _est_tokens(rec: dict[str, str]) -> int:
        return min(HARRIER_DOC_MAX_LENGTH, max(1, len(rec.get("doc_text", "")) // 4))

    sorted_records = sorted(records, key=lambda rec: (_est_tokens(rec), rec.get("entity_id", "")))
    max_items = min(max(1, int(batch_size)), 4)
    budget = max(1, int(max_batch_tokens))

    batches: list[list[dict[str, str]]] = []
    current_batch: list[dict[str, str]] = []
    for rec in sorted_records:
        tok = _est_tokens(rec)
        if tok >= 1024 or max_items == 1:
            if current_batch:
                batches.append(current_batch)
                current_batch = []
            batches.append([rec])
            continue
        new_len = len(current_batch) + 1
        if current_batch and (new_len > max_items or new_len * tok > budget):
            batches.append(current_batch)
            current_batch = [rec]
        else:
            current_batch.append(rec)
    if current_batch:
        batches.append(current_batch)
    return batches


def sync_spec_embeddings(
    conn: sqlite3.Connection,
    eidos_dir: Path,
    force: bool = False,
    batch_size: int = 8,
    encode_fn: Callable[[list[str]], list[bytes]] | None = None,
    model_id: str = HARRIER_MODEL_ID,
    *,
    _holds_worker_lock: bool = False,
) -> dict[str, Any]:
    """Synchronize ``spec_embeddings`` using spec-only ``content_sha256`` caching and length-sorted dynamic batching."""
    t0 = time.perf_counter()
    if encode_fn is None:
        engine = get_semantic_engine(eidos_dir)
        if engine is None:
            raise RuntimeError(
                "Harrier ONNX runtime or model artifacts are not available. "
                "Install 'eidos-ai[semantic]' and run 'eidos index semantic setup'."
            )
        encode_fn = lambda texts: engine.encode_texts(texts, is_query=False)  # noqa: E731
        needs_sync_lock = not _holds_worker_lock
    else:
        _CUSTOM_ENCODE_FNS[str(eidos_dir.resolve())] = encode_fn
        needs_sync_lock = False

    def _compute_pending() -> tuple[list[dict[str, str]], list[dict[str, str]], int]:
        recs = _collect_embeddable_spec_records(conn)
        existing_map: dict[str, tuple[str, str]] = {}
        if not force:
            for row in conn.execute("SELECT entity_id, content_sha256, model_id FROM spec_embeddings;").fetchall():
                existing_map[str(row[0])] = (str(row[1]), str(row[2]))
        pending: list[dict[str, str]] = []
        reused_cnt = 0
        for rec in recs:
            eid = rec["entity_id"]
            prev = existing_map.get(eid)
            if not force and prev is not None and prev[0] == rec["content_sha256"] and prev[1] == model_id:
                reused_cnt += 1
            else:
                pending.append(rec)
        return recs, pending, reused_cnt

    records, to_encode, reused = _compute_pending()

    upserted = 0
    progress_cb = _ACTIVE_PROGRESS_CALLBACK
    with contextlib.ExitStack() as lock_stack:
        if to_encode and needs_sync_lock:
            lock_stack.enter_context(_semantic_sync_lock(eidos_dir))
            if not force:
                records, to_encode, reused = _compute_pending()

        total_to_encode = len(to_encode)
        if total_to_encode > 0:
            with conn:
                conn.execute(
                    "INSERT OR REPLACE INTO metadata (key, value) VALUES (?, '0');",
                    (SEMANTIC_SYNC_COMPLETE_KEY,),
                )
        if progress_cb is not None and total_to_encode > 0:
            progress_cb({"phase": "sync_start", "total": total_to_encode})
        for batch in _build_semantic_sync_batches(to_encode, batch_size=batch_size):
            if progress_cb is not None and total_to_encode > 0:
                progress_cb(
                    {
                        "phase": "batch_start",
                        "total": total_to_encode,
                        "batch_ids": [item["entity_id"] for item in batch],
                    }
                )
            blobs = encode_fn([item["doc_text"] for item in batch])
            with conn:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO spec_embeddings (entity_id, content_sha256, model_id, embedding)
                    VALUES (?, ?, ?, ?);
                    """,
                    [
                        (item["entity_id"], item["content_sha256"], model_id, blob)
                        for item, blob in zip(batch, blobs, strict=True)
                    ],
                )
            upserted += len(batch)
            if progress_cb is not None and total_to_encode > 0:
                progress_cb(
                    {
                        "phase": "batch_done",
                        "total": total_to_encode,
                        "batch_size": len(batch),
                        "completed": upserted,
                    }
                )

    with conn:
        cur = conn.execute(
            """
            DELETE FROM spec_embeddings
            WHERE entity_id NOT IN (
                SELECT id FROM entities WHERE type NOT IN ('delta/mutation', 'product/exploration')
            )
               OR entity_id NOT IN (SELECT entity_id FROM specs_fts);
            """
        )
        pruned = max(0, cur.rowcount or 0)
        conn.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?);",
            (SEMANTIC_SYNC_COMPLETE_KEY, "1" if len(records) > 0 else "0"),
        )

    if not _holds_worker_lock:
        _clear_semantic_worker_log(eidos_dir, truncate_stderr=False)

    duration_ms = (time.perf_counter() - t0) * 1000
    return {
        "model_id": model_id,
        "total_entities": len(records),
        "encoded_entities": upserted,
        "reused_entities": reused,
        "pruned_entities": pruned,
        "pruned_orphans": pruned,
        "duration_ms": round(duration_ms, 2),
    }


def _is_conn_read_only(conn: sqlite3.Connection) -> bool:
    """Return True if ``conn`` has ``PRAGMA query_only = ON``."""
    try:
        row = conn.execute("PRAGMA query_only;").fetchone()
        return bool(row and int(row[0]) != 0)
    except sqlite3.Error:
        return False


def _passes_detached_worker_preflight(conn: sqlite3.Connection, resolved_eidos: Path) -> bool:
    """Shared O(1) preflight gate before spawning a detached background semantic sync worker."""
    if _SUPPRESS_AUTO_SEMANTIC_REFRESH > 0 or "PYTEST_CURRENT_TEST" in os.environ:
        return False
    if not is_semantic_runtime_available()["available"]:
        return False
    if _is_semantic_sync_locked_by_other(resolved_eidos):
        return False
    return conn.execute("SELECT 1 FROM spec_embeddings LIMIT 1;").fetchone() is not None


def _maybe_trigger_semantic_catchup_for_query(
    conn: sqlite3.Connection,
    eidos_dir: Path | None,
    *,
    _skip_staleness_check: bool = False,
) -> None:
    """Trigger a non-blocking background semantic sync when a populated index is incomplete or >max_stale behind."""
    if eidos_dir is None:
        return
    try:
        if _is_conn_read_only(conn):
            return
        resolved_eidos = Path(eidos_dir).resolve()
        if _CUSTOM_ENCODE_FNS.get(str(resolved_eidos)) is not None:
            return
        if not _passes_detached_worker_preflight(conn, resolved_eidos):
            return
        from eidos.core.index.storage import _resolve_conn_db_path

        db_path = _resolve_conn_db_path(conn)
        if db_path is None:
            return
        from eidos.core.workspace.config import load_repo_config_with_errors

        cfg, _ = load_repo_config_with_errors(eidos_dir=resolved_eidos)
        if not cfg.context.semantic.enabled:
            return
        _spawn_detached_semantic_worker(
            conn,
            resolved_eidos,
            db_path,
            _skip_staleness_check=_skip_staleness_check,
            _preflight_checked=True,
        )
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        _logger.warning("Failed to trigger background semantic catch-up: %s", exc)
        return


def _refresh_stale_embeddings_for_query(
    conn: sqlite3.Connection,
    eidos_dir: Path | None,
    max_stale: int = _SEMANTIC_MAX_INCREMENTAL_GAP,
) -> int:
    """Incrementally re-embed up to ``max_stale`` (default 10) modified specifications before a semantic query.

    When more than ``max_stale`` specifications are stale, defers re-embedding to a non-blocking
    background worker (``_maybe_trigger_semantic_catchup_for_query``) so query latency stays bounded.
    Because the subsequent ``encode_semantic_query`` call reuses the same ``_SESSION_CACHE``
    ``SemanticEmbeddingEngine`` singleton, refreshing modified specs here incurs 0.0ms of
    additional ONNX session initialization overhead.
    """
    if eidos_dir is None:
        return 0
    try:
        if _is_conn_read_only(conn):
            return 0
        has_any = conn.execute("SELECT 1 FROM spec_embeddings LIMIT 1;").fetchone() is not None
        if not has_any:
            return 0
        resolved_eidos = Path(eidos_dir).resolve()
        custom_fn = _CUSTOM_ENCODE_FNS.get(str(resolved_eidos))
        if custom_fn is None and (
            _is_semantic_sync_locked_by_other(resolved_eidos) or get_semantic_engine(resolved_eidos) is None
        ):
            return 0
        records = _collect_embeddable_spec_records(conn)
        existing = {
            str(r[0]): (str(r[1]), str(r[2]))
            for r in conn.execute("SELECT entity_id, content_sha256, model_id FROM spec_embeddings;").fetchall()
        }
        stale_count = sum(
            1 for rec in records if existing.get(rec["entity_id"]) != (rec["content_sha256"], HARRIER_MODEL_ID)
        )
        if 1 <= stale_count <= max_stale:
            res = sync_spec_embeddings(conn, resolved_eidos, force=False, encode_fn=custom_fn)
            return int(res.get("encoded_entities", 0))
        if stale_count > max_stale and custom_fn is None:
            _maybe_trigger_semantic_catchup_for_query(conn, resolved_eidos, _skip_staleness_check=True)
    except Exception as exc:
        # onnxruntime pybind11 and tokenizers Rust FFI exceptions inherit directly from Exception
        _logger.warning("Query-time semantic refresh failed; proceeding with existing embeddings: %s", exc)
        return 0
    return 0


def _run_detached_semantic_worker(
    db_path: str | Path,
    eidos_dir: str | Path,
    lock_path: str | Path,
    lock_fd: int | None = None,
    *,
    _exit_on_error: bool = False,
) -> None:
    """Execute detached background semantic embedding synchronization while holding ``semantic_sync.lock``."""
    resolved_db = Path(db_path).resolve()
    resolved_eidos = Path(eidos_dir).resolve()
    resolved_lock = Path(lock_path).resolve()
    conn: sqlite3.Connection | None = None
    exit_code = 0
    try:
        if lock_fd is not None and os.name != "nt":
            with contextlib.suppress(OSError):
                os.ftruncate(lock_fd, 0)
                os.lseek(lock_fd, 0, os.SEEK_SET)
                os.write(lock_fd, f"{os.getpid()}\n".encode())
        else:
            with contextlib.suppress(OSError):
                resolved_lock.parent.mkdir(parents=True, exist_ok=True)
                resolved_lock.write_text(f"{os.getpid()}\n", encoding="utf-8")

        conn = sqlite3.connect(str(resolved_db), timeout=30.0)
        conn.execute("PRAGMA busy_timeout=30000;")
        jm_row = conn.execute("PRAGMA journal_mode;").fetchone()
        if not jm_row or str(jm_row[0]).lower() != "wal":
            with contextlib.suppress(sqlite3.OperationalError):
                conn.execute("PRAGMA journal_mode=WAL;")
        sync_spec_embeddings(conn, resolved_eidos, force=False, _holds_worker_lock=True)
        _clear_semantic_worker_log(resolved_eidos, truncate_stderr=True)
    except BaseException:
        if not _exit_on_error:
            raise
        import sys
        import traceback

        # Flush traceback into semantic_sync.log BEFORE finally releases semantic_sync.lock
        # so readers observing an unlocked status never race against an in-flight stderr write.
        with contextlib.suppress(OSError):
            traceback.print_exc(file=sys.stderr)
            sys.stderr.flush()
        exit_code = 1
    finally:
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                conn.close()
        if lock_fd is not None and os.name != "nt":
            import fcntl

            with contextlib.suppress(OSError):
                os.ftruncate(lock_fd, 0)
            with contextlib.suppress(OSError):
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            with contextlib.suppress(OSError):
                os.close(lock_fd)
        else:
            with contextlib.suppress(OSError):
                resolved_lock.unlink(missing_ok=True)
    if exit_code:
        import sys

        sys.exit(exit_code)


def _spawn_detached_semantic_worker(
    conn: sqlite3.Connection,
    eidos_dir: Path,
    db_path: Path,
    *,
    _skip_staleness_check: bool = False,
    _preflight_checked: bool = False,
) -> None:
    """Spawn a lock-deduplicated detached background worker to catch up ``spec_embeddings`` on query-time drift."""
    try:
        resolved_eidos = Path(eidos_dir).resolve()
        if not _preflight_checked and not _passes_detached_worker_preflight(conn, resolved_eidos):
            return
        model_dir = resolve_semantic_model_dir(resolved_eidos)
        if _detect_installed_variant(model_dir) is None or not (model_dir / "tokenizer.json").is_file():
            return

        if not _skip_staleness_check:
            records = _collect_embeddable_spec_records(conn)
            existing = {
                str(r[0]): (str(r[1]), str(r[2]))
                for r in conn.execute("SELECT entity_id, content_sha256, model_id FROM spec_embeddings;").fetchall()
            }
            stale_count = sum(
                1 for rec in records if existing.get(rec["entity_id"]) != (rec["content_sha256"], HARRIER_MODEL_ID)
            )
            if stale_count == 0 and is_semantic_index_complete(conn):
                return

        lock_path = resolved_eidos / ".cache" / "semantic_sync.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fd = _try_acquire_semantic_worker_lock(lock_path)
        if lock_fd is None:
            return
        import subprocess
        import sys

        popen_succeeded = False
        fd_open = True
        log_path = _get_semantic_worker_log_path(resolved_eidos)
        log_file: Any = None
        try:
            inherited_fd = lock_fd if os.name != "nt" else None
            if os.name == "nt":  # pragma: no cover
                # On Windows, close the parent's O_EXCL handle before spawning so the child worker
                # can write its PID and unlink semantic_sync.lock without WinError 32 contention.
                with contextlib.suppress(OSError):
                    os.close(lock_fd)
                fd_open = False
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                log_file = open(log_path, "wb")  # noqa: SIM115
            except OSError as log_exc:
                _logger.warning("Unable to open semantic worker log %s: %s", log_path, log_exc)
                log_file = None
            worker_code = (
                "from eidos.core.index.semantic import _run_detached_semantic_worker; "
                f"_run_detached_semantic_worker({str(Path(db_path).resolve())!r}, "
                f"{str(resolved_eidos)!r}, {str(lock_path)!r}, {inherited_fd!r}, _exit_on_error=True)"
            )
            popen_kwargs: dict[str, Any] = {
                "start_new_session": True,
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": log_file if log_file is not None else subprocess.DEVNULL,
            }
            if inherited_fd is not None:
                popen_kwargs["pass_fds"] = (inherited_fd,)
            subprocess.Popen([sys.executable, "-c", worker_code], **popen_kwargs)
            popen_succeeded = True
        finally:
            if log_file is not None:
                with contextlib.suppress(OSError):
                    log_file.close()
            if not popen_succeeded:
                if fd_open:
                    _release_semantic_worker_lock(lock_fd, lock_path)
                else:  # pragma: no cover
                    with contextlib.suppress(OSError):
                        lock_path.unlink(missing_ok=True)
            elif fd_open:
                with contextlib.suppress(OSError):
                    os.close(lock_fd)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        _logger.warning("Failed to spawn detached semantic worker: %s", exc)
        with contextlib.suppress(OSError):
            err_log = _get_semantic_worker_log_path(Path(eidos_dir).resolve())
            err_log.parent.mkdir(parents=True, exist_ok=True)
            err_log.write_text(f"Failed to spawn detached semantic worker: {exc}\n", encoding="utf-8")
        return


def query_semantic_embeddings(
    conn: sqlite3.Connection,
    query_embedding: bytes | Sequence[float],
    limit: int = 20,
    include_types: Sequence[str] | set[str] | None = None,
    exclude_types: Sequence[str] | set[str] = (),
    tau_min: float = HYBRID_RRF_TAU_MIN,
) -> list[dict[str, Any]]:
    """Scan ``spec_embeddings`` in SQLite via NumPy BLAS (or stdlib fallback) and return top cosine matches."""
    q_blob = query_embedding if isinstance(query_embedding, (bytes, bytearray)) else pack_embedding_f32(query_embedding)
    if not q_blob:
        return []

    type_clauses: list[str] = ["e.type NOT IN ('delta/mutation', 'product/exploration')"]
    type_params: list[str] = []
    if include_types is not None:
        inc = list(include_types)
        if not inc:
            return []
        type_clauses.append(f"e.type IN ({','.join('?' for _ in inc)})")
        type_params.extend(inc)
    exc = list(exclude_types or ())
    if exc:
        type_clauses.append(f"e.type NOT IN ({','.join('?' for _ in exc)})")
        type_params.extend(exc)
    where_sql = " AND ".join(type_clauses)

    try:
        rows = conn.execute(
            f"""
            SELECT e.id, e.type, e.title, e.domain, e.file_path, e.data_json, s.embedding
            FROM spec_embeddings s
            JOIN entities e ON e.id = s.entity_id
            WHERE {where_sql}
            ORDER BY e.id;
            """,
            tuple(type_params),
        ).fetchall()
    except sqlite3.OperationalError:
        return []

    if not rows:
        return []

    dim = len(q_blob) // 4
    valid_rows = [r for r in rows if len(r[6]) == len(q_blob)]
    if not valid_rows:
        return []

    has_np = importlib.util.find_spec("numpy") is not None
    scores: list[float]
    if has_np:
        import numpy as np

        q_vec = np.frombuffer(q_blob, dtype=np.float32)
        q_norm = float(np.linalg.norm(q_vec))
        if q_norm > 1e-12:
            q_vec = q_vec / q_norm
        matrix = np.frombuffer(b"".join(bytes(r[6]) for r in valid_rows), dtype=np.float32).reshape(
            len(valid_rows), dim
        )
        scores = [float(x) for x in (matrix @ q_vec)]
    else:
        q_tuple = unpack_embedding_f32(bytes(q_blob))
        q_norm = math.sqrt(math.fsum(x * x for x in q_tuple))
        if q_norm > 1e-12:
            q_tuple = tuple(x / q_norm for x in q_tuple)
        scores = []
        for r in valid_rows:
            d_tuple = unpack_embedding_f32(bytes(r[6]))
            scores.append(math.fsum(a * b for a, b in zip(q_tuple, d_tuple, strict=False)))

    scored_items: list[tuple[float, Any]] = [
        (score, row) for score, row in zip(scores, valid_rows, strict=True) if score >= tau_min
    ]
    scored_items.sort(key=lambda item: (-item[0], str(item[1][0])))

    results: list[dict[str, Any]] = []
    for sem_rank, (cos_score, row) in enumerate(scored_items[:limit], start=1):
        data = orjson.loads(row[5])
        raw_sp = data.get("source_path") or ""
        source_path = raw_sp[0] if isinstance(raw_sp, list) and raw_sp else (raw_sp if isinstance(raw_sp, str) else "")
        results.append(
            {
                "id": row[0],
                "type": row[1],
                "title": row[2],
                "domain": row[3],
                "source_path": source_path,
                "file_path": row[4],
                "rank": -float(cos_score),
                "semantic_score": round(float(cos_score), 6),
                "semantic_rank": sem_rank,
                "match_source": "semantic",
                "data": data,
            }
        )
    return results


def fuse_hybrid_rrf(
    lex_results: list[dict[str, Any]],
    sem_results: list[dict[str, Any]],
    *,
    explicit_ids: Sequence[str] = (),
    and_matched_ids: set[str] | Sequence[str] = (),
    limit: int = 10,
    k0: int = HYBRID_RRF_K0,
    w_lex: float = HYBRID_RRF_W_LEX,
    w_sem: float = HYBRID_RRF_W_SEM,
    tau_min: float = HYBRID_RRF_TAU_MIN,
) -> list[dict[str, Any]]:
    """Fuse FTS5 BM25 lexical results and Harrier semantic results via gated Reciprocal Rank Fusion (RRF)."""
    if not sem_results:
        return lex_results[:limit]

    explicit_upper = {str(eid).upper() for eid in explicit_ids if eid}
    and_set = set(and_matched_ids or ())

    by_id: dict[str, dict[str, Any]] = {}
    lex_rank_map: dict[str, int] = {}
    sem_rank_map: dict[str, int] = {}
    sem_score_map: dict[str, float] = {}

    for idx, item in enumerate(lex_results, start=1):
        eid = str(item["id"])
        by_id[eid] = dict(item)
        lex_rank_map[eid] = idx

    for idx, item in enumerate(sem_results, start=1):
        cos_val = float(item.get("semantic_score", -float(item.get("rank", 0.0))))
        if cos_val < tau_min:
            continue
        eid = str(item["id"])
        if eid not in by_id:
            by_id[eid] = dict(item)
        sem_rank_map[eid] = idx
        sem_score_map[eid] = cos_val

    if not sem_rank_map:
        return lex_results[:limit]

    fused: list[tuple[float, int, str, dict[str, Any]]] = []
    for eid, entry in by_id.items():
        score = 0.0
        l_rank = lex_rank_map.get(eid)
        s_rank = sem_rank_map.get(eid)
        if eid.upper() in explicit_upper or (l_rank is not None and float(entry.get("rank", 0.0)) <= -900.0):
            score += 1.0
        if eid in and_set:
            score += 0.25
        if l_rank is not None:
            score += w_lex / (k0 + l_rank)
        if s_rank is not None:
            score += w_sem / (k0 + s_rank)

        if l_rank is not None and s_rank is not None:
            entry["match_source"] = "hybrid"
            entry["bm25_rank"] = l_rank
            entry["lexical_rank"] = l_rank
            entry["semantic_rank"] = s_rank
            entry["semantic_score"] = round(sem_score_map[eid], 6)
        elif s_rank is not None:
            entry["match_source"] = "semantic"
            entry["semantic_rank"] = s_rank
            entry["semantic_score"] = round(sem_score_map[eid], 6)
        else:
            entry["match_source"] = "lexical"
            entry["bm25_rank"] = l_rank
            entry["lexical_rank"] = l_rank

        entry["rrf_score"] = round(score, 6)
        tie_rank = l_rank if l_rank is not None else (1000 + (s_rank or 999))
        fused.append((score, tie_rank, eid, entry))

    fused.sort(key=lambda item: (-item[0], item[1], item[2]))
    return [item[3] for item in fused[:limit]]
