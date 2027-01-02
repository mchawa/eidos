"""Harrier-OSS-v1-0.6B ONNX model management, session engine, and query encoding (CMP-SEMANTIC-EMBEDDING-ENGINE).

Extracted internal pipeline stage from ``eidos.core.index.semantic`` under
``DEC-ARCH-MODULAR-COMPONENT-COHESION``:
- Pinned Harrier artifact manifest, redirect-safe HTTPS downloader, and SHA-256 verification.
- ONNX protobuf dead-KV-cache GQA output pruning (``_strip_unused_gqa_outputs``).
- Zero-PyTorch ONNX Runtime ``SemanticEmbeddingEngine`` singleton cache and float32 packing.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import importlib.util
import logging
import math
import os
import secrets
import struct
import sys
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
# in `eidos.core.index.graph.storage` matches. Bump EMBEDDING_SCHEMA_VERSION whenever changing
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
_CUSTOM_ENCODE_FNS: dict[str, Callable[[list[str]], list[bytes]]] = {}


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
    ``eidos.core.index.graph.storage`` (``DEC-SEMANTIC-EMBEDDING-SCHEMA-BUMP-CONTRACT``).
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


def build_spec_embedding_doc_and_sha256(
    entity_id: str,
    entity_type: str,
    title: str,
    domain: str = "",
    jtbd_or_rule: str = "",
    body_text: str = "",
) -> tuple[str, str]:
    """Construct the canonical spec-only embedding text and SHA-256 digest (shared by structural and semantic sync)."""
    from eidos.core.index.graph.fts_query import compound_identifier_subtokens

    entity_id_s = str(entity_id or "")
    entity_type_s = str(entity_type or "")
    title_s = str(title or "")
    domain_s = str(domain or "")
    jtbd_s = str(jtbd_or_rule or "")
    body_s = str(body_text or "")
    spec_symbols = compound_identifier_subtokens(f"{title_s} {jtbd_s} {body_s}").strip()
    doc_text = format_spec_embedding_document(
        entity_id=entity_id_s,
        entity_type=entity_type_s,
        title=title_s,
        domain=domain_s,
        jtbd_or_rule=jtbd_s,
        body_text=body_s,
        spec_symbols=spec_symbols,
    )
    return doc_text, hashlib.sha256(doc_text.encode("utf-8")).hexdigest()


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
            and (local_variant := _detect_installed_variant(local_model_dir)) is not None
            and _is_tokenizer_ready(local_model_dir, active_variant=local_variant)
            and _detect_installed_variant(shared_model_dir) is None
        ):
            return local_model_dir
        return shared_model_dir
    return local_model_dir


def _load_sidecar_manifest(model_dir: Path) -> tuple[bool, dict[str, dict[str, Any]] | None]:
    """Load ``.manifest.json`` if present, returning ``(manifest_ok, records_or_none)``."""
    sidecar_path = model_dir / ".manifest.json"
    if not sidecar_path.exists():
        return True, None
    if not sidecar_path.is_file():
        return False, None
    try:
        loaded = orjson.loads(sidecar_path.read_bytes())
    except (OSError, ValueError, TypeError):
        return False, None
    if not isinstance(loaded, dict):
        return False, None
    return True, {str(k): v for k, v in loaded.items() if isinstance(v, dict)}


def _is_valid_onnx_protobuf(path: Path) -> bool:
    """Validate top-level ONNX ``ModelProto`` protobuf framing and presence of the ``graph`` field (field #7)."""
    try:
        buf = path.read_bytes()
    except OSError:
        return False
    end = len(buf)
    if end == 0:
        return False
    pos = 0
    has_graph = False
    try:
        while pos < end:
            tag, pos = _read_varint(buf, pos)
            field_num = tag >> 3
            wire_type = tag & 0x07
            if field_num == 0 or wire_type not in (0, 1, 2, 5):
                return False
            if wire_type == 0:
                _, pos = _read_varint(buf, pos)
            elif wire_type == 1:
                pos += 8
            elif wire_type == 2:
                length, pos = _read_varint(buf, pos)
                if length < 0 or pos + length > end:
                    return False
                if field_num == 7:
                    has_graph = True
                pos += length
            else:
                pos += 4
            if pos > end:
                return False
    except (IndexError, ValueError):
        return False
    return pos == end and has_graph


def _is_installed_artifact_valid(
    model_dir: Path,
    rel_path: str,
    sidecar: dict[str, dict[str, Any]] | None,
    *,
    enforce_harrier_manifest_size: bool = False,
) -> bool:
    """Verify an installed model artifact's presence, non-zero size, sidecar/manifest integrity, and file format."""
    dest = model_dir / rel_path
    try:
        if not dest.is_file():
            return False
        st = dest.stat()
    except OSError:
        return False
    if st.st_size <= 0:
        return False

    if sidecar is not None:
        rec = sidecar.get(rel_path)
        if not isinstance(rec, dict):
            return False
        exp_size = rec.get("size")
        if not isinstance(exp_size, int) or isinstance(exp_size, bool) or exp_size <= 0 or st.st_size != exp_size:
            return False
        exp_sha = str(rec.get("sha256") or "").strip().lower()
        if exp_sha and rec.get("mtime_ns") != st.st_mtime_ns:
            try:
                if _hash_file_sha256(dest) != exp_sha:
                    return False
            except OSError:
                return False
    else:
        if enforce_harrier_manifest_size:
            manifest_entry = HARRIER_ARTIFACT_MANIFEST.get(rel_path)
            if manifest_entry is not None and st.st_size != manifest_entry[0]:
                return False
        if rel_path.endswith(".onnx") and st.st_size >= 16 and not _is_valid_onnx_protobuf(dest):
            return False

    if rel_path == "tokenizer.json":
        try:
            parsed = orjson.loads(dest.read_bytes())
        except (OSError, ValueError, TypeError):
            return False
        if not isinstance(parsed, dict):
            return False

    return True


def _is_tokenizer_ready(model_dir: Path, *, active_variant: str | None = None) -> bool:
    """Return True iff ``tokenizer.json`` exists, parses as a JSON object, and matches any manifest record."""
    ok, sidecar = _load_sidecar_manifest(model_dir)
    if not ok:
        return False
    enforce_manifest = False
    if sidecar is None and active_variant and active_variant in HARRIER_ARTIFACT_MANIFEST:
        onnx_path = model_dir / active_variant
        try:
            if onnx_path.is_file() and onnx_path.stat().st_size == HARRIER_ARTIFACT_MANIFEST[active_variant][0]:
                enforce_manifest = True
        except OSError:
            enforce_manifest = False
    return _is_installed_artifact_valid(
        model_dir,
        "tokenizer.json",
        sidecar,
        enforce_harrier_manifest_size=enforce_manifest,
    )


def _detect_installed_variant(model_dir: Path, preferred_variant: str | None = None) -> str | None:
    """Return the preferred verified ONNX graph relative path present in ``model_dir``."""
    ok, sidecar = _load_sidecar_manifest(model_dir)
    if not ok:
        return None
    order: list[str] = []
    norm_pref = (preferred_variant or "").strip().lower()
    if norm_pref in _VARIANT_FILES:
        order.append(norm_pref)
    for variant_key in ("quantized", "fp32", "fp16"):
        if variant_key not in order:
            order.append(variant_key)
    for variant_key in order:
        req_files = _VARIANT_FILES[variant_key]
        onnx_rel = req_files[0]
        enforce_manifest = False
        if sidecar is None and onnx_rel in HARRIER_ARTIFACT_MANIFEST:
            onnx_path = model_dir / onnx_rel
            try:
                if onnx_path.is_file() and onnx_path.stat().st_size == HARRIER_ARTIFACT_MANIFEST[onnx_rel][0]:
                    enforce_manifest = True
            except OSError:
                enforce_manifest = False
        if all(
            _is_installed_artifact_valid(
                model_dir,
                rel,
                sidecar,
                enforce_harrier_manifest_size=enforce_manifest,
            )
            for rel in req_files
        ):
            return onnx_rel
    return None


def _resolve_configured_semantic_variant(eidos_dir: Path) -> str | None:
    """Resolve the configured Harrier ONNX variant from ``EIDOS_SEMANTIC_VARIANT`` or ``eidos.yaml``."""
    try:
        from eidos.core.workspace.config import load_repo_config_with_errors

        cfg, _ = load_repo_config_with_errors(eidos_dir=Path(eidos_dir).resolve())
        variant = str(cfg.context.semantic.variant or "").strip().lower()
        if variant in _VARIANT_FILES:
            return variant
    except (OSError, ValueError) as exc:
        _logger.debug("Unable to load configured semantic variant for %s: %s", eidos_dir, exc)
    raw_env = str(os.environ.get("EIDOS_SEMANTIC_VARIANT") or "").strip().lower()
    return raw_env if raw_env in _VARIANT_FILES else None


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
        if shift >= 64:
            raise ValueError("Protobuf varint exceeds 64 bits")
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
        tok_mod: Any = importlib.import_module("tokenizers")

        tok_path = self.model_dir / "tokenizer.json"
        onnx_path = self.model_dir / self.onnx_rel_path
        if not tok_path.is_file() or not onnx_path.is_file():
            raise FileNotFoundError(
                f"Harrier ONNX artifacts not found under '{self.model_dir}'. Run 'eidos index semantic setup' first."
            )

        tokenizer = tok_mod.Tokenizer.from_file(str(tok_path))
        # CRITICAL (EXP-2026-009 Spike 1): /model/st/pool_0/lasttoken_gather gathers at ReduceSum(attention_mask) - 1,
        # which strictly requires right-padding so the trailing <|endoftext|> (151643) token sits at sum(mask) - 1.
        # Bound document tokenization to HARRIER_DOC_MAX_LENGTH (4096), covering 100% of sliceable specs losslessly
        # while capping multi-spike exploration logs (DLT-2026-116-BOUND-SEMANTIC-893D).
        if callable(getattr(tokenizer, "enable_padding", None)):
            # tokenizers 0.x API
            tokenizer.enable_padding(
                direction="right",
                pad_id=HARRIER_PAD_TOKEN_ID,
                pad_token=HARRIER_PAD_TOKEN,
            )
            tokenizer.enable_truncation(max_length=HARRIER_DOC_MAX_LENGTH)
        else:
            # tokenizers 1.x API: Tokenizer is an editable spec; compile() returns CompiledTokenizer with encode_batch()
            tokenizer.padding = tok_mod.Padding(
                direction="right",
                pad_id=HARRIER_PAD_TOKEN_ID,
                pad_token=HARRIER_PAD_TOKEN,
            )
            tokenizer.truncation = tok_mod.Truncation(max_length=HARRIER_DOC_MAX_LENGTH)
            tokenizer = tokenizer.compile()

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


def get_semantic_engine(
    eidos_dir: Path,
    *,
    _preferred_variant: str | None = None,
    _runtime_available_fn: Callable[[], dict[str, bool]] | None = None,
    _resolve_model_dir_fn: Callable[[Path], Path] | None = None,
) -> SemanticEmbeddingEngine | None:
    """Return a cached ``SemanticEmbeddingEngine`` if runtime dependencies and model files are present."""
    runtime = (_runtime_available_fn or is_semantic_runtime_available)()
    if not runtime["available"]:
        return None
    preferred_variant = (
        _preferred_variant if _preferred_variant is not None else _resolve_configured_semantic_variant(eidos_dir)
    )
    model_dir = (_resolve_model_dir_fn or resolve_semantic_model_dir)(eidos_dir).resolve()
    variant_rel = _detect_installed_variant(model_dir, preferred_variant=preferred_variant)
    if variant_rel is None or not _is_tokenizer_ready(model_dir, active_variant=variant_rel):
        return None
    cache_key = (str(model_dir), variant_rel)
    engine = _SESSION_CACHE.get(cache_key)
    if engine is None:
        engine = SemanticEmbeddingEngine(model_dir=model_dir, onnx_rel_path=variant_rel)
        _SESSION_CACHE[cache_key] = engine
    return engine


def encode_semantic_query(
    text: str,
    eidos_dir: Path | None = None,
    *,
    _get_engine_fn: Callable[[Path], SemanticEmbeddingEngine | None] | None = None,
    _remote_encode_fn: Callable[[str, Path], bytes | None] | None = None,
) -> bytes | None:
    """Encode a search query into a normalized float32 BLOB using local ONNX, custom encoder, or remote fallback."""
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
    engine = (_get_engine_fn or get_semantic_engine)(eidos_dir)
    if engine is None:
        if _remote_encode_fn is not None:
            try:
                return _remote_encode_fn(text, eidos_dir)
            except Exception as exc:
                _logger.warning("Remote semantic query encoding failed; falling back to BM25: %s", exc)
                return None
        from eidos.core.index.semantic.remote import encode_remote_query

        return encode_remote_query(text, eidos_dir, expected_dim=HARRIER_EMBEDDING_DIM)
    try:
        blobs = engine.encode_texts([text], is_query=True)
        return blobs[0] if blobs else None
    except Exception as exc:
        _logger.warning("Semantic query encoding failed; falling back to BM25: %s", exc)
        return None


_WIN_MODEL_SETUP_LOCK_OFFSET = 8192


@contextlib.contextmanager
def _model_setup_lock(model_dir: Path) -> Generator[None, None, None]:
    """Serialize concurrent Harrier ONNX model downloads and manifest updates on ``model_dir/model_setup.lock``."""
    from eidos.core.index.graph.storage import (
        _acquire_os_file_lock,
        _release_os_file_lock,
        _write_lock_payload,
    )

    lock_path = Path(model_dir).resolve() / "model_setup.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o666)
    locked = False
    try:
        _acquire_os_file_lock(fd, blocking=True, win_offset=_WIN_MODEL_SETUP_LOCK_OFFSET)
        locked = True
        _write_lock_payload(fd, f"{os.getpid()}\n".encode())
        yield
    finally:
        if locked:
            _release_os_file_lock(fd, clear_payload=True, win_offset=_WIN_MODEL_SETUP_LOCK_OFFSET)
        with contextlib.suppress(OSError):
            os.close(fd)


def _evict_model_session_cache(model_dir: Path) -> int:
    """Evict all cached ONNX Runtime ``SemanticEmbeddingEngine`` instances rooted at ``model_dir``."""
    resolved = Path(model_dir).resolve()
    raw_str = str(model_dir)
    resolved_str = str(resolved)
    stale_keys = [
        key
        for key in list(_SESSION_CACHE)
        if key[0] == raw_str or key[0] == resolved_str or Path(key[0]).resolve() == resolved
    ]
    for key in stale_keys:
        _SESSION_CACHE.pop(key, None)
    return len(stale_keys)


def _unlink_pruned_onnx_graphs(model_dir: Path) -> int:
    """Remove sibling ``*.pruned.onnx`` cached graph headers under ``model_dir/onnx`` so they regenerate cleanly."""
    onnx_dir = Path(model_dir).resolve() / "onnx"
    if not onnx_dir.is_dir():
        return 0
    removed = 0
    for pruned in onnx_dir.glob("*.pruned.onnx"):
        with contextlib.suppress(OSError):
            pruned.unlink(missing_ok=True)
            removed += 1
    return removed


def _write_sidecar_manifest_atomically(sidecar_path: Path, sidecar_records: dict[str, dict[str, Any]]) -> None:
    """Persist ``.manifest.json`` via a unique temporary file and atomic ``os.replace``."""
    tmp_manifest = sidecar_path.with_name(f".manifest.{os.getpid()}.{secrets.token_hex(4)}.json.tmp")
    try:
        tmp_manifest.write_bytes(orjson.dumps(sidecar_records, option=orjson.OPT_INDENT_2))
        tmp_manifest.replace(sidecar_path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_manifest.unlink(missing_ok=True)
        raise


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
    *,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    _resolve_model_dir_fn: Callable[[Path], Path] | None = None,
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

    model_dir = (_resolve_model_dir_fn or resolve_semantic_model_dir)(eidos_dir).resolve()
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
    rel_files = (*_METADATA_FILES, *_VARIANT_FILES[norm_variant])
    downloaded: list[str] = []
    skipped: list[str] = []

    with _model_setup_lock(model_dir):
        sidecar_path = model_dir / ".manifest.json"
        sidecar_records: dict[str, dict[str, Any]] = {}
        if sidecar_path.is_file():
            with contextlib.suppress(OSError, ValueError, TypeError):
                loaded = orjson.loads(sidecar_path.read_bytes())
                if isinstance(loaded, dict):
                    sidecar_records = {str(k): v for k, v in loaded.items() if isinstance(v, dict)}
        sidecar_dirty = False

        if force:
            evicted = _evict_model_session_cache(model_dir)
            if evicted and sys.platform == "win32":
                import gc

                gc.collect()
            _unlink_pruned_onnx_graphs(model_dir)

        try:
            for idx, rel_path in enumerate(rel_files, start=1):
                dest = model_dir / rel_path
                dest.parent.mkdir(parents=True, exist_ok=True)
                expected_entry = manifest.get(rel_path)
                if not force:
                    valid_cached, marked_dirty = _is_cached_artifact_verified(
                        dest, rel_path, expected_entry, sidecar_records
                    )
                    if marked_dirty:
                        sidecar_dirty = True
                    if valid_cached:
                        skipped.append(rel_path)
                        continue

                url = f"{effective_base_url.rstrip('/')}/{rel_path}"
                tmp_dest = dest.with_name(f"{dest.name}.{os.getpid()}.{secrets.token_hex(4)}.part")
                req = urllib.request.Request(url, headers={"User-Agent": "eidos-ai/semantic-setup"})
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
                                str(headers.get("X-Checksum-Sha256") or headers.get("X-Linked-Etag") or "")
                                .strip()
                                .strip('"')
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
                            bytes_read += len(chunk)
                            if progress_cb is not None:
                                progress_cb({"phase": "file_chunk", "file": rel_path, "bytes": len(chunk)})

                    on_disk_size = tmp_dest.stat().st_size
                    if on_disk_size != bytes_read:
                        raise ValueError(
                            f"Staged file size mismatch for '{rel_path}': received {bytes_read} bytes, on-disk {on_disk_size} bytes."
                        )
                    if total_bytes is not None and on_disk_size != total_bytes:
                        raise ValueError(
                            f"Truncated download for '{rel_path}': Content-Length={total_bytes}, received={on_disk_size} bytes."
                        )
                    exp_size = expected_entry[0] if expected_entry is not None else None
                    exp_sha = (
                        expected_entry[1].strip().lower() if expected_entry is not None and expected_entry[1] else ""
                    ) or hdr_sha256
                    if exp_size is not None and on_disk_size != exp_size:
                        raise ValueError(
                            f"Size mismatch for '{rel_path}': expected {exp_size} bytes, received {on_disk_size} bytes."
                        )
                    actual_sha = _hash_file_sha256(tmp_dest)
                    if exp_sha and actual_sha != exp_sha:
                        raise ValueError(
                            f"SHA-256 verification failed for '{rel_path}': expected {exp_sha}, got {actual_sha}."
                        )
                    evicted_pre = _evict_model_session_cache(model_dir)
                    if evicted_pre and sys.platform == "win32":
                        import gc

                        gc.collect()
                    tmp_dest.replace(dest)
                    if rel_path.endswith(".onnx"):
                        pruned_sibling = dest.with_name(f"{dest.stem}.pruned.onnx")
                        with contextlib.suppress(OSError):
                            pruned_sibling.unlink(missing_ok=True)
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
        finally:
            if downloaded:
                _evict_model_session_cache(model_dir)

            if sidecar_dirty:
                with contextlib.suppress(OSError):
                    _write_sidecar_manifest_atomically(sidecar_path, sidecar_records)

    return {
        "model_id": HARRIER_MODEL_ID,
        "revision": HARRIER_HF_REVISION,
        "variant": norm_variant,
        "model_dir": str(model_dir),
        "downloaded": downloaded,
        "skipped": skipped,
    }
