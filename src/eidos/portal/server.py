"""Local HTTP server hosting the interactive Eidos Living Web Portal."""

import contextlib
import errno
import gzip
import logging
import os
import re
import select
import socket
import sys
import threading
import time
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.graph.storage import get_cached_spec_document
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    _safe_is_file,
    _safe_resolve_or_none,
    discover_nested_subproject_roots,
    expand_brace_globs,
    extract_entity_paths,
    is_dotnet_bin_dir,
    resolve_git_dirs,
)
from eidos.portal.assets import _get_portal_html_bundle_bytes, get_portal_favicon_svg
from eidos.portal.generator import _resolve_portal_roots, build_validation_summary, get_portal_data

logger = logging.getLogger("eidos.portal")

_SNAPSHOT_SKIP_DIRS: frozenset[str] = frozenset(STANDARD_EXCLUDED_DIRS)
_SNAPSHOT_SKIP_SUFFIXES: frozenset[str] = frozenset(
    {".pyc", ".pyo", ".pyd", ".swp", ".sqlite", ".sqlite3", ".db", ".lock", ".dll", ".pdb", ".exe", ".cache"}
)
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
_ALLOWED_SEC_FETCH_SITES: frozenset[str] = frozenset({"same-origin", "none"})
_DEFAULT_SCHEME_PORTS: dict[str, int] = {"http": 80, "https": 443}

_GOVERNED_ROOTS_LOCK = threading.Lock()
_GOVERNED_ROOTS_CACHE: dict[Path, tuple[tuple[int, int, int, int], list[Path]]] = {}


def _parse_host_port(raw_host_header: str | None) -> tuple[str, int | None] | None:
    """Parse an HTTP Host or Origin authority into ``(normalized_host, optional_port)``, or ``None`` if invalid."""
    if not raw_host_header:
        return None
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_host_header):
        return None
    raw = raw_host_header.strip(" \t").lower()
    if not raw or any(ch in raw for ch in ("/", "\\", "@", "?", "#", " ", "\t")):
        return None

    req_host: str
    req_port: int | None
    if raw.startswith("["):
        end_bracket = raw.find("]")
        if end_bracket <= 1:
            return None
        req_host = raw[: end_bracket + 1]
        rest = raw[end_bracket + 1 :]
        if rest == "":
            req_port = None
        elif rest.startswith(":"):
            port_str = rest[1:]
            if not (port_str.isascii() and port_str.isdigit() and 1 <= len(port_str) <= 5):
                return None
            req_port = int(port_str)
            if not (1 <= req_port <= 65535):
                return None
        else:
            return None
    elif ":" in raw:
        host_part, port_part = raw.rsplit(":", 1)
        if (
            not host_part
            or ":" in host_part
            or not (port_part.isascii() and port_part.isdigit() and 1 <= len(port_part) <= 5)
        ):
            return None
        req_port = int(port_part)
        if not (1 <= req_port <= 65535):
            return None
        req_host = host_part
    else:
        req_host = raw
        req_port = None
    return (req_host, req_port)


def _origin_matches_host(
    raw_origin: str | None,
    req_host: str,
    req_port: int | None,
    *,
    bound_port: int | None = None,
) -> bool:
    """Return True iff ``raw_origin`` is a valid http(s) origin whose host[:port] matches ``(req_host, req_port)``."""
    if not raw_origin:
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_origin):
        return False
    origin = raw_origin.strip(" \t")
    if not origin or origin.lower() == "null" or any(ch in origin for ch in (" ", "\t")):
        return False
    if "://" not in origin:
        return False
    scheme_raw, authority = origin.split("://", 1)
    default_port = _DEFAULT_SCHEME_PORTS.get(scheme_raw.lower())
    if default_port is None or not authority:
        return False
    parsed_authority = _parse_host_port(authority)
    if parsed_authority is None:
        return False
    orig_host, orig_port = parsed_authority
    eff_orig_port = orig_port if orig_port is not None else default_port
    eff_req_port = req_port if req_port is not None else (bound_port if bound_port else default_port)
    return orig_host.strip("[]") == req_host.strip("[]") and eff_orig_port == eff_req_port


def _is_client_disconnect_error(exc: BaseException) -> bool:
    """Return True when ``exc`` indicates the HTTP client closed/aborted the socket."""
    if isinstance(exc, (BrokenPipeError, ConnectionResetError)):
        return True
    return isinstance(exc, OSError) and exc.errno in (errno.EPIPE, errno.ECONNRESET, errno.ECONNABORTED)


def _resolve_governed_candidate_dirs(raw_pat: str, repo_root: Path) -> list[Path]:
    """Resolve a declared ``source_path`` or ``specification_file`` pattern to existing directories under ``repo_root``."""
    cleaned = str(raw_pat or "").strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.lstrip("/")
    if not cleaned or cleaned.upper() in ("N/A", "TBD", "NONE"):
        return []

    repo_root_resolved = _safe_resolve_or_none(repo_root)
    if repo_root_resolved is None:
        return []

    results: list[Path] = []
    seen: set[Path] = set()
    for expanded in expand_brace_globs(cleaned):
        sub = expanded.strip().replace("\\", "/")
        while sub.startswith("./"):
            sub = sub[2:]
        sub = sub.lstrip("/")
        if not sub or sub.upper() in ("N/A", "TBD", "NONE"):
            continue

        segs = [s for s in sub.split("/") if s and s != "."]
        if not segs:
            continue

        cur = repo_root_resolved
        consumed = 0
        for seg in segs:
            if "*" in seg or "?" in seg or "{" in seg:
                break
            if "[" in seg:
                lit_cand = _safe_resolve_or_none(cur / seg)
                if lit_cand is None or not lit_cand.is_relative_to(repo_root_resolved):
                    break
                try:
                    lit_exists = lit_cand.exists()
                except OSError:
                    lit_exists = False
                if not lit_exists:
                    break
            cur = cur / seg
            consumed += 1

        if consumed == 0:
            continue

        cand_path = _safe_resolve_or_none(cur)
        if cand_path is None or not cand_path.is_relative_to(repo_root_resolved):
            continue
        try:
            if not cand_path.exists():
                continue
            target_dir = cand_path if cand_path.is_dir() else cand_path.parent
        except OSError:
            continue
        if target_dir.is_relative_to(repo_root_resolved) and target_dir not in seen:
            seen.add(target_dir)
            results.append(target_dir)
    return results


def _discover_governed_roots(eidos_path: Path, repo_root: Path) -> list[Path]:
    """Return deduplicated governed directories (eidos/, src/, tests/, and declared container/component source_path roots)."""
    eidos_resolved = eidos_path.resolve()
    src_dir = repo_root / "src"
    tests_dir = repo_root / "tests"

    spec_paths: list[Path] = []
    max_spec_mtime = 0
    for arch_sub in ("containers", "components"):
        sub_dir = eidos_resolved / "architecture" / arch_sub
        if not sub_dir.is_dir():
            continue
        with contextlib.suppress(OSError), os.scandir(sub_dir) as it:
            for entry in it:
                if entry.name.endswith(".md") and entry.is_file(follow_symlinks=False):
                    spec_paths.append(Path(entry.path))
                    with contextlib.suppress(OSError):
                        mtime_ns = entry.stat(follow_symlinks=False).st_mtime_ns
                        if mtime_ns > max_spec_mtime:
                            max_spec_mtime = mtime_ns

    sig = (len(spec_paths), max_spec_mtime, int(src_dir.is_dir()), int(tests_dir.is_dir()))
    with _GOVERNED_ROOTS_LOCK:
        cached = _GOVERNED_ROOTS_CACHE.get(eidos_resolved)
        if cached is not None and cached[0] == sig and all(p.exists() for p in cached[1]):
            return list(cached[1])

    candidates: list[Path] = [eidos_resolved]
    if src_dir.is_dir():
        candidates.append(src_dir)
    if tests_dir.is_dir():
        candidates.append(tests_dir)

    for spec_file in spec_paths:
        doc, _, _ = get_cached_spec_document(spec_file)
        if doc is not None and isinstance(doc.frontmatter, dict):
            for pat in extract_entity_paths(doc.frontmatter):
                candidates.extend(_resolve_governed_candidate_dirs(pat, repo_root))
            continue
        try:
            head = spec_file.read_text(encoding="utf-8", errors="ignore")[:4096]
        except OSError:
            continue
        for m in re.finditer(r"source_path\s*:\s*(.+)", head):
            raw_val = m.group(1).strip()
            tokens = re.findall(r'["\']([^"\']+)["\']', raw_val) or [raw_val.strip("[] ")]
            for tok in tokens:
                if not tok.strip().startswith("-"):
                    candidates.extend(_resolve_governed_candidate_dirs(tok, repo_root))

    resolved_unique: list[Path] = []
    for c in sorted({p.resolve() for p in candidates if p.exists()}, key=lambda p: len(p.parts)):
        if not any(c != parent and c.is_relative_to(parent) for parent in resolved_unique):
            resolved_unique.append(c)

    with _GOVERNED_ROOTS_LOCK:
        _GOVERNED_ROOTS_CACHE[eidos_resolved] = (sig, resolved_unique)
    return list(resolved_unique)


def _resolve_portal_repo_root(eidos_resolved: Path) -> Path:
    """Resolve the governing repository root for a resolved eidos/ directory."""
    return _resolve_portal_roots(eidos_resolved)[1]


def _compute_eidos_mtime_snapshot_timed(eidos_dir: Path) -> tuple[tuple[int, int, int], float]:
    """Compute a lightweight ``(file_count, max_mtime_ns, total_size)`` snapshot and scan duration in seconds."""
    t0 = time.perf_counter()
    if not eidos_dir.is_dir():
        return ((0, 0, 0), time.perf_counter() - t0)
    eidos_resolved = eidos_dir.resolve()
    repo_root = _resolve_portal_repo_root(eidos_resolved)
    roots = _discover_governed_roots(eidos_resolved, repo_root)
    nested_subprojects = set(discover_nested_subproject_roots(repo_root))

    count = 0
    max_mtime = 0
    total_size = 0
    stack: list[Path] = list(roots)
    while stack:
        cur_dir = stack.pop()
        with contextlib.suppress(OSError), os.scandir(cur_dir) as it:
            for entry in it:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    dname = entry.name
                    if dname in _SNAPSHOT_SKIP_DIRS:
                        continue
                    entry_path = Path(entry.path)
                    if nested_subprojects and entry_path.resolve() in nested_subprojects:
                        continue
                    if dname.lower() == "bin" and is_dotnet_bin_dir(entry_path):
                        continue
                    stack.append(entry_path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                fname = entry.name
                if fname == ".coverage" or fname.endswith("~"):
                    continue
                lower_ext = os.path.splitext(fname)[1].lower()
                if lower_ext in _SNAPSHOT_SKIP_SUFFIXES:
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                count += 1
                if st.st_mtime_ns > max_mtime:
                    max_mtime = st.st_mtime_ns
                total_size += st.st_size
    git_dirs = resolve_git_dirs(repo_root)
    if git_dirs is not None:
        git_dir, common_dir = git_dirs
        git_meta_paths: list[Path] = [git_dir / "index", git_dir / "HEAD"]
        head_file = git_dir / "HEAD"
        if _safe_is_file(head_file):
            with contextlib.suppress(OSError):
                head_txt = head_file.read_text(encoding="utf-8", errors="ignore").strip()
                if head_txt.startswith("ref:"):
                    ref_rel = head_txt[4:].strip()
                    if ref_rel and not ref_rel.startswith(("/", "\\")) and ".." not in Path(ref_rel).parts:
                        git_meta_paths.append(git_dir / ref_rel)
                        if common_dir != git_dir:
                            git_meta_paths.append(common_dir / ref_rel)
        git_meta_paths.append(common_dir / "packed-refs")
        if git_dir != common_dir:
            git_meta_paths.append(git_dir / "packed-refs")
        seen_git_meta: set[Path] = set()
        for git_meta in git_meta_paths:
            if git_meta in seen_git_meta:
                continue
            seen_git_meta.add(git_meta)
            if _safe_is_file(git_meta):
                with contextlib.suppress(OSError):
                    st_r = git_meta.stat(follow_symlinks=False)
                    if st_r.st_mtime_ns > max_mtime:
                        max_mtime = st_r.st_mtime_ns
                    total_size += st_r.st_size
    return ((count, max_mtime, total_size), time.perf_counter() - t0)


def _compute_eidos_mtime_snapshot(eidos_dir: Path) -> tuple[int, int, int]:
    """Compute a lightweight (file_count, max_mtime_ns, total_size) snapshot across eidos/, src/, and tests/."""
    return _compute_eidos_mtime_snapshot_timed(eidos_dir)[0]


class PortalThreadingHTTPServer(ThreadingHTTPServer):
    """Threaded HTTP server using daemon worker threads so SSE streams never block shutdown."""

    daemon_threads = True
    allow_reuse_address = True
    portal_bound_host: str = "127.0.0.1"
    _portal_shutting_down: bool = False

    def __init__(
        self, server_address: tuple[Any, ...], RequestHandlerClass: Any, bind_and_activate: bool = True
    ) -> None:
        raw_host = str(server_address[0] if server_address else "127.0.0.1").strip()
        bind_host = raw_host[1:-1].strip() if (raw_host.startswith("[") and raw_host.endswith("]")) else raw_host
        if ":" in bind_host:
            self.address_family = socket.AF_INET6
        norm_addr = (bind_host, int(server_address[1]), *server_address[2:])
        self.portal_bound_host = bind_host
        super().__init__(norm_addr, RequestHandlerClass, bind_and_activate=bind_and_activate)

    def server_close(self) -> None:
        self._portal_shutting_down = True
        super().server_close()


class EidosPortalHandler(BaseHTTPRequestHandler):
    """HTTP Request Handler dispatching Portal UI, SSE stream, and JSON API endpoints."""

    eidos_dir: Path = Path("eidos")
    static_dir: Path | None = None
    _sse_poll_interval: float = 0.5
    _portal_data_lock: threading.Lock = threading.Lock()
    _cache_lock: threading.Lock = _portal_data_lock
    _validation_lock: threading.Lock = threading.Lock()
    _drift_lock: threading.Lock = threading.Lock()
    _cache_key: tuple[str, int, int, int] | None = None
    _cached_portal_data: dict[str, Any] | None = None
    _cached_portal_json_bytes: bytes | None = None
    _cached_portal_gzip_bytes: bytes | None = None
    _cached_portal_bundle: tuple[tuple[str, int, int, int], dict[str, Any], bytes, bytes] | None = None
    _cached_validation_key: tuple[str, int, int, int] | None = None
    _cached_validation_res: dict[str, Any] | None = None
    _cached_drift_key: tuple[str, int, int, int] | None = None
    _cached_drift_res: dict[str, Any] | None = None
    _security_headers_sent: bool = False

    def send_response(self, code: int, message: str | None = None) -> None:
        self._security_headers_sent = False
        super().send_response(code, message)

    def end_headers(self) -> None:
        if not getattr(self, "_security_headers_sent", False):
            self._security_headers_sent = True
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        super().end_headers()

    def _validate_allowed_host(self, raw_host_header: str | None) -> tuple[str, int | None] | None:
        """Validate HTTP Host header against bound host:port and return ``(host, port)`` if allowed."""
        parsed = _parse_host_port(raw_host_header)
        if parsed is None:
            return None
        req_host, req_port = parsed

        srv_addr = getattr(self.server, "server_address", ("127.0.0.1", 0))
        bound_host = str(srv_addr[0]).strip().lower() if srv_addr else "127.0.0.1"
        bound_port = int(srv_addr[1]) if srv_addr and len(srv_addr) > 1 else 0
        explicit_host = str(getattr(self.server, "portal_bound_host", "") or "").strip().lower()

        if bound_host in _LOOPBACK_HOSTS or explicit_host in _LOOPBACK_HOSTS:
            allowed_hosts = {"127.0.0.1", "localhost", "::1", "[::1]"}
        elif bound_host in ("0.0.0.0", "::", "[::]", ""):
            allowed_hosts = {"127.0.0.1", "localhost", "::1", "[::1]", "::", "[::]", bound_host}
            if explicit_host and explicit_host not in ("0.0.0.0", "::", "[::]"):
                exp_bare = explicit_host.strip("[]")
                allowed_hosts.update({exp_bare, f"[{exp_bare}]"})
        else:
            bound_bare = bound_host.strip("[]")
            allowed_hosts = {bound_bare, f"[{bound_bare}]"}
            if explicit_host:
                exp_bare = explicit_host.strip("[]")
                allowed_hosts.update({exp_bare, f"[{exp_bare}]"})

        if req_host not in allowed_hosts:
            return None
        if req_port is not None and bool(bound_port) and req_port != bound_port:
            return None
        return (req_host, req_port)

    def _is_allowed_host(self, raw_host_header: str | None) -> bool:
        """Validate HTTP Host header against bound host:port to prevent DNS rebinding."""
        return self._validate_allowed_host(raw_host_header) is not None

    def _safe_send_error(self, code: int, message: str | None = None) -> None:
        safe_message: str | None = None
        if message is not None:
            ascii_msg = str(message).replace("\r", " ").replace("\n", " ").encode("ascii", "replace").decode("ascii")
            safe_message = "".join(ch if 0x20 <= ord(ch) <= 0x7E else " " for ch in ascii_msg).strip() or None
        try:
            self.send_error(code, safe_message)
        except OSError as exc:
            if _is_client_disconnect_error(exc):
                self.close_connection = True
                logger.debug("Client disconnected during error response %s: %s", getattr(self, "path", ""), exc)
                return
            raise

    def _get_header_values(self, name: str) -> list[str]:
        """Return all values for ``name`` across duplicate headers, supporting plain dict test doubles."""
        get_all = getattr(self.headers, "get_all", None)
        if callable(get_all):
            return [str(v) for v in (get_all(name) or [])]
        val = self.headers.get(name)
        return [str(val)] if val is not None else []

    def _check_request_isolation(self, path: str) -> bool:
        """Enforce single allowed Host header on all routes and Sec-Fetch-Site/Origin isolation on /api/* and POST."""
        host_headers = self._get_header_values("Host")
        validated_host = self._validate_allowed_host(host_headers[0]) if len(host_headers) == 1 else None
        if validated_host is None:
            self._safe_send_error(HTTPStatus.FORBIDDEN, "Forbidden Host header.")
            return False
        req_host, req_port = validated_host

        is_api = path == "/api" or path.startswith("/api/")
        is_post = str(getattr(self, "command", "") or "").upper() == "POST"
        if is_api or is_post:
            for raw_sfs in self._get_header_values("Sec-Fetch-Site"):
                if raw_sfs.strip().lower() not in _ALLOWED_SEC_FETCH_SITES:
                    self._safe_send_error(HTTPStatus.FORBIDDEN, "Cross-origin API requests are forbidden.")
                    return False
            origin_headers = self._get_header_values("Origin")
            srv_addr = getattr(getattr(self, "server", None), "server_address", None)
            bound_port = (
                int(srv_addr[1])
                if isinstance(srv_addr, tuple) and len(srv_addr) >= 2 and isinstance(srv_addr[1], int)
                else None
            )
            if origin_headers and (
                len(origin_headers) != 1
                or not _origin_matches_host(origin_headers[0], req_host, req_port, bound_port=bound_port)
            ):
                self._safe_send_error(HTTPStatus.FORBIDDEN, "Cross-origin API requests are forbidden.")
                return False
        return True

    def _get_cached_portal_bundle(self) -> tuple[dict[str, Any], bytes, bytes]:
        snap = (str(self.eidos_dir.resolve()), *_compute_eidos_mtime_snapshot(self.eidos_dir))
        with EidosPortalHandler._portal_data_lock:
            bundle = EidosPortalHandler._cached_portal_bundle
            if (
                bundle is not None
                and bundle[0] == snap
                and EidosPortalHandler._cache_key == snap
                and EidosPortalHandler._cached_portal_data is bundle[1]
            ):
                return (bundle[1], bundle[2], bundle[3])
            data = get_portal_data(self.eidos_dir)
            raw_bytes = orjson.dumps(data, default=str, option=orjson.OPT_NON_STR_KEYS)
            gz_bytes = gzip.compress(raw_bytes, compresslevel=5)
            # Publish the immutable (snap, data, raw_bytes, gz_bytes) tuple atomically after updating
            # legacy attributes so lock-free readers can never observe a torn (key, data) pair.
            EidosPortalHandler._cached_portal_data = data
            EidosPortalHandler._cached_portal_json_bytes = raw_bytes
            EidosPortalHandler._cached_portal_gzip_bytes = gz_bytes
            EidosPortalHandler._cache_key = snap
            EidosPortalHandler._cached_portal_bundle = (snap, data, raw_bytes, gz_bytes)
            return (data, raw_bytes, gz_bytes)

    def _get_cached_portal_data(self) -> dict[str, Any]:
        return self._get_cached_portal_bundle()[0]

    def _get_cached_validation(self) -> dict[str, Any]:
        eidos_resolved = self.eidos_dir.resolve()
        repo_root_resolved = _resolve_portal_repo_root(eidos_resolved)
        snap = (str(eidos_resolved), *_compute_eidos_mtime_snapshot(self.eidos_dir))
        with EidosPortalHandler._validation_lock:
            if (
                EidosPortalHandler._cached_validation_key == snap
                and EidosPortalHandler._cached_validation_res is not None
            ):
                return EidosPortalHandler._cached_validation_res
            bundle = EidosPortalHandler._cached_portal_bundle
            if (
                bundle is not None
                and bundle[0] == snap
                and EidosPortalHandler._cache_key is not None
                and EidosPortalHandler._cached_portal_data is not None
                and isinstance(bundle[1].get("validation"), dict)
            ):
                res = dict(bundle[1]["validation"])
                EidosPortalHandler._cached_validation_key = snap
                EidosPortalHandler._cached_validation_res = res
                return res
            validator = SpecValidator()
            report = validator.validate_directory(self.eidos_dir)
            res = build_validation_summary(report, repo_root_resolved)
            EidosPortalHandler._cached_validation_key = snap
            EidosPortalHandler._cached_validation_res = res
            return res

    def _get_cached_drift(self) -> dict[str, Any]:
        from eidos.vcs.drift import detect_drift

        eidos_resolved = self.eidos_dir.resolve()
        snap = (str(eidos_resolved), *_compute_eidos_mtime_snapshot(self.eidos_dir))
        with EidosPortalHandler._drift_lock:
            if EidosPortalHandler._cached_drift_key == snap and EidosPortalHandler._cached_drift_res is not None:
                return EidosPortalHandler._cached_drift_res
            try:
                res_obj = detect_drift(
                    _resolve_portal_repo_root(eidos_resolved),
                    eidos_dir=eidos_resolved,
                    uncommitted=True,
                )
                cls = res_obj.classification
                changed_files = list(
                    dict.fromkeys(
                        cls.code_files
                        + cls.spec_files
                        + cls.delta_files
                        + cls.memory_files
                        + cls.test_files
                        + cls.doc_files
                        + cls.other_files
                    )
                )
                res = {
                    "is_clean": res_obj.is_clean,
                    "drift_detected": res_obj.drift_detected,
                    "workflow_mode": res_obj.workflow_mode,
                    "touched_components": res_obj.touched_components,
                    "changed_files": changed_files,
                    "unmapped_files": list(res_obj.unmapped_code_files),
                    "validation_passed": res_obj.validation_passed,
                    "validation_errors": res_obj.validation_errors,
                    "validation_warnings": list(res_obj.validation_warnings),
                    "uncovered_invariants": [inv.invariant_id for inv in res_obj.uncovered_invariants],
                    "orphan_invariants": [
                        {"test_id": loc, "invariant_id": inv_id} for inv_id, loc in res_obj.orphan_invariants
                    ],
                    "remediation_suggestions": res_obj.remediation_suggestions,
                }
            except Exception as exc:
                return {
                    "is_clean": False,
                    "drift_detected": True,
                    "workflow_mode": "unknown",
                    "touched_components": [],
                    "changed_files": [],
                    "unmapped_files": [],
                    "validation_passed": False,
                    "validation_errors": [str(exc)],
                    "validation_warnings": [],
                    "uncovered_invariants": [],
                    "orphan_invariants": [],
                    "remediation_suggestions": [
                        "Inspect repository and Git workspace state; drift check failed closed."
                    ],
                    "error": str(exc),
                }
            EidosPortalHandler._cached_drift_key = snap
            EidosPortalHandler._cached_drift_res = res
            return res

    def _build_sse_status_payload(self, snap_tuple: tuple[int, int, int]) -> dict[str, Any]:
        count, max_mtime, total_size = snap_tuple
        return {
            "version": {"count": count, "max_mtime_ns": max_mtime, "total_size": total_size},
            "drift": self._get_cached_drift(),
        }

    def _handle_sse_events(self, query: str) -> None:
        qs = urllib.parse.parse_qs(query)
        once = qs.get("once", ["0"])[0].strip().lower() in ("1", "true", "yes")
        max_events_raw = qs.get("max_events", [None])[0]
        max_events = 1 if once else 0
        if max_events_raw is not None:
            raw_me = str(max_events_raw).strip()
            if raw_me.isascii() and raw_me.isdigit() and len(raw_me) <= 6:
                with contextlib.suppress(ValueError):
                    parsed_max_events = int(raw_me)
                    if parsed_max_events > 0:
                        max_events = min(max_events, parsed_max_events) if once else parsed_max_events

        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "close" if max_events == 1 else "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            last_snap, scan_elapsed = _compute_eidos_mtime_snapshot_timed(self.eidos_dir)
            initial_json = orjson.dumps(self._build_sse_status_payload(last_snap)).decode("utf-8")
            self.wfile.write(f"event: status\ndata: {initial_json}\n\n".encode())
            self.wfile.flush()
            emitted = 1
            if max_events and emitted >= max_events:
                self.close_connection = True
                return

            while not getattr(self.server, "_portal_shutting_down", False):
                base_interval = max(0.02, float(self._sse_poll_interval))
                poll_interval = (
                    max(base_interval, min(5.0, scan_elapsed * 4.0)) if base_interval >= 0.5 else base_interval
                )
                deadline = time.monotonic() + poll_interval
                eof_closed = False
                while not getattr(self.server, "_portal_shutting_down", False):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    try:
                        readable, _, _ = select.select([self.connection], [], [], remaining)
                    except (OSError, ValueError, TypeError):
                        sleep_rem = deadline - time.monotonic()
                        if sleep_rem > 0:
                            time.sleep(sleep_rem)
                        break
                    if readable:
                        try:
                            chunk = self.connection.recv(4096)
                        except BlockingIOError:
                            continue
                        if not chunk:
                            eof_closed = True
                            break

                if eof_closed or getattr(self.server, "_portal_shutting_down", False):
                    break

                curr_snap, scan_elapsed = _compute_eidos_mtime_snapshot_timed(self.eidos_dir)
                if curr_snap != last_snap:
                    last_snap = curr_snap
                    update_json = orjson.dumps(self._build_sse_status_payload(curr_snap)).decode("utf-8")
                    self.wfile.write(f"event: status\ndata: {update_json}\n\n".encode())
                    self.wfile.flush()
                    emitted += 1
                    if max_events and emitted >= max_events:
                        break
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.close_connection = True

    def _parse_request_target(self) -> tuple[urllib.parse.ParseResult, str] | None:
        """Parse self.path safely, returning 400 Bad Request instead of crashing on malformed IPv6 URLs."""
        try:
            parsed_url = urllib.parse.urlparse(self.path)
        except ValueError:
            self._safe_send_error(HTTPStatus.BAD_REQUEST, "Malformed request URL.")
            return None
        return parsed_url, urllib.parse.unquote(parsed_url.path)

    def do_GET(self) -> None:
        parsed_target = self._parse_request_target()
        if parsed_target is None:
            return
        parsed_url, path = parsed_target
        if not self._check_request_isolation(path):
            return
        if any(ch in path or ch in self.path for ch in ("\x00", "\r", "\n")):
            self._safe_send_error(HTTPStatus.BAD_REQUEST, "Bad Request")
            return

        if path in ("/", "/index.html"):
            self._send_portal_bundle_html()
        elif path in ("/favicon.svg", "/favicon.ico"):
            self._send_svg(get_portal_favicon_svg())
        elif path == "/api/data":
            _data, raw_bytes, gz_bytes = self._get_cached_portal_bundle()
            self._send_json_bytes(raw_bytes, gz_bytes)
        elif path == "/api/overview":
            data = self._get_cached_portal_data()
            self._send_json(data.get("overview", {}))
        elif path == "/api/version":
            count, max_mtime, total_size = _compute_eidos_mtime_snapshot(self.eidos_dir)
            self._send_json({"count": count, "max_mtime_ns": max_mtime, "total_size": total_size})
        elif path == "/api/validate":
            res = self._get_cached_validation()
            self._send_json(res)
        elif path == "/api/drift":
            res = self._get_cached_drift()
            self._send_json(res)
        elif path == "/api/events":
            self._handle_sse_events(parsed_url.query)
        elif path in ("/health", "/api/health"):
            self._send_json({"status": "ok", "system": "eidos-portal"})
        elif self.static_dir is not None:
            import mimetypes

            static_root = _safe_resolve_or_none(self.static_dir)
            rel_path = path.lstrip("/")
            full_path = _safe_resolve_or_none(static_root / rel_path) if static_root is not None else None
            if static_root is None or full_path is None:
                self._safe_send_error(HTTPStatus.BAD_REQUEST, "Invalid static asset path.")
                return
            if not full_path.is_relative_to(static_root):
                self._safe_send_error(HTTPStatus.FORBIDDEN, "Access denied.")
                return
            if _safe_is_file(full_path):
                try:
                    payload = full_path.read_bytes()
                except OSError:
                    self._safe_send_error(HTTPStatus.FORBIDDEN, "Access denied.")
                    return
                mime_type = mimetypes.guess_type(str(full_path))[0] or "application/octet-stream"
                self._write_response(HTTPStatus.OK, mime_type, payload)
                return
            self._safe_send_error(HTTPStatus.NOT_FOUND, "Not Found")
        else:
            self._safe_send_error(HTTPStatus.NOT_FOUND, "Not Found")

    def do_POST(self) -> None:
        parsed_target = self._parse_request_target()
        if parsed_target is None:
            return
        _parsed_url, path = parsed_target
        if not self._check_request_isolation(path):
            return
        if any(ch in path or ch in self.path for ch in ("\x00", "\r", "\n")):
            self._safe_send_error(HTTPStatus.BAD_REQUEST, "Bad Request")
            return

        if path != "/api/validate":
            self._safe_send_error(HTTPStatus.NOT_FOUND, "Not Found")
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            self._safe_send_error(HTTPStatus.BAD_REQUEST, "Invalid Content-Length header.")
            return
        if content_length < 0 or content_length > 10 * 1024 * 1024:
            self._safe_send_error(HTTPStatus.BAD_REQUEST, "Invalid or excessive Content-Length header.")
            return
        payload: dict[str, Any] = {}
        if content_length > 0:
            raw_body = self.rfile.read(content_length)
            try:
                parsed = orjson.loads(raw_body)
                if isinstance(parsed, dict):
                    payload = parsed
            except (UnicodeDecodeError, orjson.JSONDecodeError, ValueError):
                self._safe_send_error(HTTPStatus.BAD_REQUEST, "Invalid JSON payload.")
                return

        resolved_eidos = self.eidos_dir.resolve()
        target_dir_str = str(payload.get("dir") or resolved_eidos.name)
        raw_target = Path(target_dir_str)
        target_dir = _safe_resolve_or_none(
            raw_target if raw_target.is_absolute() else (resolved_eidos.parent / raw_target)
        )
        if target_dir is None:
            self._safe_send_error(HTTPStatus.BAD_REQUEST, "Invalid target directory path.")
            return
        if target_dir != resolved_eidos:
            self._safe_send_error(HTTPStatus.FORBIDDEN, "Validation is restricted to the active eidos directory.")
            return

        res = self._get_cached_validation()
        self._send_json(res)

    def _accepts_gzip(self) -> bool:
        headers = getattr(self, "headers", None)
        header = (headers.get("Accept-Encoding") or "").lower() if headers is not None else ""
        for part in header.split(","):
            tokens = [t.strip() for t in part.split(";") if t.strip()]
            if not tokens or tokens[0] != "gzip":
                continue
            q_val = 1.0
            for param in tokens[1:]:
                if param.startswith("q="):
                    with contextlib.suppress(ValueError):
                        q_val = float(param[2:].strip())
            return q_val > 0.0
        return False

    def _write_response(
        self,
        status: HTTPStatus,
        content_type: str,
        payload: bytes,
        extra_headers: tuple[tuple[str, str], ...] = (),
    ) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            for header_name, header_val in extra_headers:
                self.send_header(header_name, header_val)
            self.end_headers()
            self.wfile.write(payload)
        except OSError as exc:
            if _is_client_disconnect_error(exc):
                self.close_connection = True
                logger.debug("Client disconnected while writing %s: %s", getattr(self, "path", ""), exc)
                return
            raise

    def _send_negotiated_bytes(self, content_type: str, raw_bytes: bytes, gz_bytes: bytes | None = None) -> None:
        if self._accepts_gzip():
            body = gz_bytes if gz_bytes is not None else gzip.compress(raw_bytes, compresslevel=5)
            extra = (
                ("Cache-Control", "no-cache"),
                ("Content-Encoding", "gzip"),
                ("Vary", "Accept-Encoding"),
            )
        else:
            body = raw_bytes
            extra = (
                ("Cache-Control", "no-cache"),
                ("Vary", "Accept-Encoding"),
            )
        self._write_response(HTTPStatus.OK, content_type, body, extra)

    def _send_portal_bundle_html(self) -> None:
        raw_bytes, gz_bytes = _get_portal_html_bundle_bytes()
        self._send_negotiated_bytes("text/html; charset=utf-8", raw_bytes, gz_bytes)

    def _send_svg(self, svg_content: str) -> None:
        self._write_response(
            HTTPStatus.OK,
            "image/svg+xml",
            svg_content.encode("utf-8"),
            (("Cache-Control", "public, max-age=86400"),),
        )

    def _send_json_bytes(self, raw_bytes: bytes, gz_bytes: bytes | None = None) -> None:
        self._send_negotiated_bytes("application/json; charset=utf-8", raw_bytes, gz_bytes)

    def _send_json(self, data: dict[str, Any]) -> None:
        self._send_json_bytes(orjson.dumps(data, default=str, option=orjson.OPT_NON_STR_KEYS))

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress noisy standard request logging in production/CLI
        pass


def _safe_portal_banner_prefix(stream: Any | None = None) -> str:
    """Return a Unicode lightning prefix when stdout can encode it, else an ASCII fallback."""
    target = sys.stdout if stream is None else stream
    encoding = getattr(target, "encoding", None) or "utf-8"
    try:
        "⚡".encode(encoding)
    except (LookupError, UnicodeEncodeError):
        return "*"
    return "⚡"


def run_portal_server(
    eidos_dir: Path,
    host: str = "127.0.0.1",
    port: int = 3000,
    open_browser: bool = False,
) -> None:
    """Launch the Eidos Living Web Portal HTTP server."""
    target_dir, _ = _resolve_portal_roots(eidos_dir)
    if EidosPortalHandler.eidos_dir != target_dir:
        EidosPortalHandler._cached_portal_bundle = None
        EidosPortalHandler._cache_key = None
        EidosPortalHandler._cached_portal_data = None
        EidosPortalHandler._cached_portal_json_bytes = None
        EidosPortalHandler._cached_portal_gzip_bytes = None
        EidosPortalHandler._cached_validation_key = None
        EidosPortalHandler._cached_validation_res = None
        EidosPortalHandler._cached_drift_key = None
        EidosPortalHandler._cached_drift_res = None
    EidosPortalHandler.eidos_dir = target_dir

    raw_host = str(host or "127.0.0.1").strip()
    bind_host = raw_host[1:-1].strip() if (raw_host.startswith("[") and raw_host.endswith("]")) else raw_host
    httpd = PortalThreadingHTTPServer((bind_host, port), EidosPortalHandler)
    httpd.portal_bound_host = bind_host

    def _warm_portal_caches() -> None:
        try:
            _get_portal_html_bundle_bytes()
            get_portal_favicon_svg()
        except Exception as exc:
            logger.debug("Portal static asset cache warmup failed: %s", exc)
        time.sleep(0.4)
        if getattr(httpd, "_portal_shutting_down", False):
            return
        try:
            warm_handler = EidosPortalHandler.__new__(EidosPortalHandler)
            warm_handler.eidos_dir = target_dir
            warm_handler._get_cached_portal_bundle()
        except Exception as exc:
            logger.debug("Portal payload cache warmup failed: %s", exc)

    threading.Thread(target=_warm_portal_caches, name="eidos-portal-warmup", daemon=True).start()

    bound_port = int(httpd.server_address[1])
    url_host = f"[{bind_host}]" if ":" in bind_host else bind_host
    url = f"http://{url_host}:{bound_port}"
    banner_prefix = _safe_portal_banner_prefix()
    print(f"\n{banner_prefix} Eidos Living Web Portal serving at: {url}")
    print(f"   Root directory: {target_dir}")
    print("   Press Ctrl+C to terminate.")

    if open_browser:
        webbrowser.open(url)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Eidos Web Portal server...")
    finally:
        httpd._portal_shutting_down = True
        httpd.server_close()
