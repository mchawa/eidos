---
type: tech/contract
id: CTR-EIDOS-PORTAL
title: "Eidos Living Web Portal HTTP Interface Contract"
status: active
version: "1.4.1"
protocol: "rest_http"
container: "CNT-EIDOS-PORTAL"
specification_file: "src/eidos/portal/server.py"
---
# Contract: Eidos Living Web Portal HTTP Interface

## Architectural Boundary
This contract defines the local loopback HTTP and Server-Sent Events (SSE) endpoints exposed by the Eidos Living Web Portal server (`CNT-EIDOS-PORTAL`). All endpoints enforce `Host` header validation against the bound `host:port` (mitigating DNS rebinding), reject both `Sec-Fetch-Site: cross-site` and `Sec-Fetch-Site: same-site` API/event requests alongside mismatched or malformed `Origin` headers (handling IPv4, IPv6, and default ports), and emit `Cross-Origin-Resource-Policy: same-origin`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Content-Security-Policy: frame-ancestors 'none'` headers with zero wildcard CORS headers. JSON responses conform strictly to the Draft 2020-12 portal contract schema (`assets/schemas/portal/portal-data.v1.schema.yaml`, `INV-PORTAL-SCHEMA-CONTRACT`, `INV-PORTAL-DRAFT-FRONTMATTER-FUZZ-SCHEMA`), strictly coerce malformed draft frontmatter and non-string YAML scalars across domain/capability/persona/policy/exploration/flow fields, emit Markdown headings for terminal SpecDeltas, default empty `eidos/` catalogs to `overview.system_id == "SYS-001"`, enforce Option A strict HTML/class/CSS tokenizer allowlist sanitization (allowing safe child combinator `>`, stripping fixed-point `%%...%%` directives and Mermaid v12 `@{ ... img ... }` image shapes, locking Mermaid `secure` keys, blocking `<math>`, and sanitizing `<desc>`/`<title>`) on rendered Mermaid SVGs alongside shared Python/TypeScript C4 node slug vectors (`tests/fixtures/mermaid_node_slug_vectors.json`), prefix Windows reserved chunk stems (including dotted variants like `CON.v1`) in static exports, support optional `Accept-Encoding: gzip` negotiation (`Content-Encoding: gzip`, `Vary: Accept-Encoding`), and handle mid-response client socket disconnects gracefully without crashing worker threads.

## Endpoints

| Method | Path | Response Type | Description |
| --- | --- | --- | --- |
| `GET` | `/` | `text/html` | Serves the interactive single-page web portal application (`/index.html` alias supported). |
| `GET` | `/api/data` | `application/json` | Returns the complete Draft 2020-12 schema-validated (`portal-data.v1.schema.yaml`) unified living specification data graph including coerced string scalars, `validation.warnings`, `validation.warning_count`, `governance_health` (including advisory `hotspots`, `shadow_boundary_violations` with resolved human titles, and optional `analysis_coverage` telemetry while keeping top-level `edges` free of `git_cochange`), `memories`, and dedicated non-blocking `memory_audit` hygiene diagnostics (pre-serialized compact JSON with `gzip` encoding when accepted). |
| `GET` | `/api/overview` | `application/json` | Returns aggregate statistics and document counts including `memories_count` and `active_memories_count` (defaulting `system_id` to `"SYS-001"` on empty `eidos/` catalogs). |
| `GET`, `POST` | `/api/validate` | `application/json` | Executes dynamic specification validation (`GET` over catalog or `POST` for an inline YAML/Markdown draft payload up to 5 MiB) with repo-relative `schema_errors` keys and non-blocking advisory `warnings` / `warning_count`, returning the report. |
| `GET` | `/api/version` | `application/json` | Returns lightweight repository file mtime snapshot (`count`, `max_mtime_ns`, `total_size`) across `eidos/`, governed `src/`, and `tests/`. |
| `GET` | `/api/drift` | `application/json` | Executes cached, fail-closed uncommitted drift detection (`detect_drift`) and returns live governance health status. |
| `GET` | `/api/events` | `text/event-stream` | Streams real-time Server-Sent Events (`event: status`) carrying `version` and cached `drift` payloads whenever `eidos/`, governed `src/`, or `tests/` change (`?once=1` / `?max_events=N` supported, preserving `max_events=1` when `once=1` even if `max_events=0` is also supplied). |
| `GET` | `/health` | `application/json` | Health check endpoint returning server availability status (`/api/health` alias supported). |
| `GET` | `/favicon.svg` | `image/svg+xml` | Serves the official Eidos Form brand mark vector favicon (`/favicon.ico` alias supported). |
