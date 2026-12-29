---
type: tech/component
id: CMP-PORTAL-SERVER
title: PortalServer
container: CNT-EIDOS-PORTAL
status: active
source_path: src/eidos/portal/server.py
---
# Component: PortalServer

## Responsibility
Hosts the same-origin isolated multi-threaded HTTP + Server-Sent Events preview server (`eidos portal serve`) exposing the interactive Web Portal SPA, `orjson`-serialized JSON API endpoints (`/api/data`, `/api/overview`, `/api/version`, `/api/drift`, `/api/validate`), and real-time `GET /api/events` SSE notifications.

## Key Responsibilities & Collaborators
- **Same-Origin Isolation, IPv6 Binding, Lock-Isolated Caching, Shared Validation Summary, `.NET`-Aware Snapshot & Non-Spinning SSE Live Drift (`DEC-PORTAL-STRICT-SANITIZATION-AND-SSE-CHUNKING`, `INV-PORTAL-AND-CLI-RESILIENCE-HARDENING`, `INV-PORTAL-UNIFIED-STAGE-DRAWER-AND-SELECTION`, `INV-PORTAL-SYNC-ISOLATION-AND-MERMAID-HARDENING`)**: Configures `PortalThreadingHTTPServer` with `socket.AF_INET6` when bound to IPv6 addresses (`--host ::1` / `[::1]`, formatting bracketed `http://[<host>]:<bound_port>` URLs with resolved ephemeral ports), parses request targets defensively via `_parse_request_target` (catching `urllib.parse.urlparse` `ValueError` on malformed IPv6 URLs to return HTTP `400 Bad Request` with security headers rather than dropping connections), validates incoming HTTP `Host` headers against the bound IPv4/IPv6 `host:port` while rejecting missing or duplicate `Host` headers with HTTP `403 Forbidden` (blocking DNS rebinding and Host smuggling), rejects `%00` NUL-byte request or validation directory paths with HTTP `400 Bad Request` (`(ValueError, OSError)` safe), rejects both `Sec-Fetch-Site: cross-site` and `Sec-Fetch-Site: same-site` API/event requests alongside mismatched or malformed `Origin` headers via `_check_request_isolation`, `_parse_host_port`, and `_origin_matches_host` (handling case-insensitivity, IPv4/IPv6, and default ports with zero wildcard CORS headers), isolates `/api/data`, `/api/validate` (reusing `build_validation_summary` from `CMP-PORTAL-GENERATOR` so repository-relative `schema_errors`, `broken_references`, and non-blocking advisory `warnings` / `warning_count` stay identical across `GET`/`POST /api/validate` and `/api/data`), and `/api/drift` (including `validation_warnings`) caches behind independent locks (`_portal_data_lock`, `_validation_lock`, `_drift_lock`) while pre-warming HTML/favicon bytes immediately at startup (staging deferred portal graph warm-up after a short startup grace window) and serving zero-copy `GET /` HTML and pre-serialized compact `orjson` + `gzip` `/api/data` responses with `Accept-Encoding: gzip` negotiation (`Vary: Accept-Encoding`), tracks `eidos/`, governed `src/`, and `tests/` trees via iterative `os.scandir` pruning (`STANDARD_EXCLUDED_DIRS`, `is_dotnet_bin_dir`) with adaptive SSE polling in `_compute_eidos_mtime_snapshot`, fails closed (`is_clean: False`) on exceptions in `_get_cached_drift`, suppresses expected client disconnects (`BrokenPipeError`, `ConnectionResetError`) cleanly across response writes, and drains unexpected readable client bytes until a monotonic deadline in `_handle_sse_events` (`GET /api/events`, preserving `max_events=1` whenever `once=1` is passed even alongside `max_events=0`) so trailing client bytes never trigger 100% CPU `MSG_PEEK` spin loops.

## Public Surface
- `run_portal_server(eidos_dir: Path, host: str = "127.0.0.1", port: int = 3000, open_browser: bool = False) -> None`
- `EidosPortalHandler`

## Design Constraints & Operational Notes
- **Path Traversal & Same-Origin Guard**: Validates all static asset fallback paths with `Path.is_relative_to` before reading from disk and enforces loopback `Host` header, `Origin` matching, and `Sec-Fetch-Site` (`cross-site` and `same-site` rejection) isolation across every route.
