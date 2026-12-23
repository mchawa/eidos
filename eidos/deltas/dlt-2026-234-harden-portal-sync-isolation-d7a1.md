---
type: delta/mutation
id: DLT-2026-234-HARDEN-PORTAL-SYNC-ISOLATION-D7A1
title: "Harden Portal Live-Reload Sync, Chunk Safety, DOM Isolation, Server URL/Host Guards, and Mermaid Sanitization"
status: applied
intent:
  kind: enabler
  motivation: "Resolve all verified Domain 4 findings from the v0.44.0 deep audit: eliminate chunkCache vs React state split-brain so SSE frontmatter-only reloads immediately update SpecReader, enforce collision-loop and length-bounded _spec_chunk_filename naming, accept single-slash rooted /eidos/... links in isSpecDocumentPath, strip reserved portal classes and untrusted data-spec-ref with spec- ID isolation and /\\ external-link hardening in asciidoc.ts plus stageRef-scoped DOM lookups in SpecReader, return HTTP 400 on malformed IPv6 URLs and HTTP 403 on duplicate Host headers in PortalServer, extract mermaid_sanitize.py to unify _sanitize_mermaid_node_id across C4 Levels 1-3 and strip unsafe classDiagram/sequenceDiagram link/links directives in parity with frontend mermaid.ts, reset pipe/bracket state across ';' splits, and copy safeSource in DocumentMermaidBlock."
mutations:
  - operation: modify
    target: CMP-PORTAL-GENERATOR
    details: "Extract src/eidos/portal/mermaid_sanitize.py, unify _sanitize_mermaid_node_id across C4 Levels 1-3, add classDiagram/sequenceDiagram link/links sanitization, and reset pipe/bracket state on ';' splits."
    expect:
      frontmatter:
        source_path:
          - "src/eidos/portal/mermaid_sanitize.py"
      body:
        contains:
          - "_sanitize_mermaid_node_id"
          - "mermaid_sanitize.py"
  - operation: modify
    target: CMP-PORTAL-BUILDER
    details: "Bound _spec_chunk_filename base length (<= 120 chars) and loop collision counter until unique."
    expect:
      body:
        contains:
          - "_spec_chunk_filename"
          - "ENAMETOOLONG"
  - operation: modify
    target: CMP-PORTAL-SERVER
    details: "Catch urlparse ValueError on malformed IPv6 URLs with HTTP 400 + security headers and reject duplicate Host headers with HTTP 403."
    expect:
      body:
        contains:
          - "_parse_request_target"
          - "duplicate `Host`"
  - operation: modify
    target: CMP-PORTAL-ASSETS
    details: "Subscribe useResolvedSpecBody via React.useSyncExternalStore, prefer live spec.frontmatter and stageRef-scoped queries in SpecReader, accept single-slash rooted spec links in isSpecDocumentPath, enforce spec- ID isolation and reserved-class stripping in asciidoc.ts, add link/links sanitization and ';' reset in mermaid.ts, and copy safeSource in DocumentMermaidBlock."
    expect:
      body:
        contains:
          - "React.useSyncExternalStore"
          - "safeSource"
  - operation: modify
    target: CAP-LIVING-WEB-PORTAL
    details: "Bump capability version from 1.13.0 to 1.14.0 and bind INV-PORTAL-SYNC-ISOLATION-AND-MERMAID-HARDENING."
    expect:
      frontmatter:
        version: "1.14.0"
        technical.invariants.id:
          - "INV-PORTAL-SYNC-ISOLATION-AND-MERMAID-HARDENING"
  - operation: add
    target: INV-PORTAL-SYNC-ISOLATION-AND-MERMAID-HARDENING
    details: "Bind INV-PORTAL-SYNC-ISOLATION-AND-MERMAID-HARDENING on CAP-LIVING-WEB-PORTAL to tests/test_portal_sync_and_isolation_hardening.py::test_inv_portal_sync_isolation_and_mermaid_hardening."
    expect:
      frontmatter:
        rule: "useSyncExternalStore"
        test_binding: "tests/test_portal_sync_and_isolation_hardening.py::test_inv_portal_sync_isolation_and_mermaid_hardening"
vcs:
  branch: feat/dlt-2026-234-portal-sync-isolation-hardening
  base_commit: 08adb3fcce523b06d697da67d7c7fd50d2defac4
---
# SpecDelta: Harden Portal Live-Reload Sync, Chunk Safety, DOM Isolation, Server URL/Host Guards, and Mermaid Sanitization

## Summary
Eliminates frontend cache/state split-brain on live SSE reloads, hardens static chunk filename generation and HTTP server URL/Host validation, enforces `spec-` DOM isolation and reserved-class stripping in `asciidoc.ts`, supports single-slash rooted `/eidos/...` spec links, and extracts `src/eidos/portal/mermaid_sanitize.py` to unify C4 Level 1–3 node-ID sanitization and `classDiagram`/`sequenceDiagram` `link`/`links` directive filtering in 100% Python/TypeScript parity.
