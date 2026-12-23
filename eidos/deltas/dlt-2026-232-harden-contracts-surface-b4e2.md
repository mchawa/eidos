---
type: delta/mutation
id: DLT-2026-232-HARDEN-CONTRACTS-SURFACE-B4E2
title: "Harden Contract Parity, Shared Schema Reference Resolution, Python CLI Extraction, and Public Surface Validation"
status: applied
intent:
  kind: enabler
  motivation: "Introduce a pure-stdlib shared JSON-Pointer/schema-$ref, XML probe, JS regex-literal, and route-token leaf module (src/eidos/core/spec/contracts/schema_ref.py) and eliminate 22 verified critical/high/medium contract DSL, OpenAPI, JSON Schema, AsyncAPI, OpenRPC, gRPC, Python Protocol, REST HTTP, WSDL, tRPC, MCP, Python CLI, and Public Surface validation bugs."
mutations:
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
    details: "Add acyclic pure-stdlib leaf module src/eidos/core/spec/contracts/schema_ref.py (< 1,200 LOC) to source_path, record DEC-CONTRACT-SHARED-SCHEMA-REF-RESOLVER, document resolve_local_json_pointer, resolve_schema_node, collect_composed_object_properties, extract_openapi_base_prefixes, decode_xml_probe_without_comments, and try_scan_js_regex_literal on Public Surface, and harden OpenAPI, JSON Schema, AsyncAPI, OpenRPC, gRPC/Protobuf, Python Protocol/ABC, REST HTTP, SQL DDL, GraphQL, WSDL, JS/TS comment stripping, tRPC, MCP, and Python CLI (Typer/Click/argparse) extractors."
    expect:
      frontmatter:
        source_path:
          - "src/eidos/core/spec/contracts/schema_ref.py"
        decisions.id:
          - "DEC-CONTRACT-SHARED-SCHEMA-REF-RESOLVER"
      body:
        contains:
          - "schema_ref.py"
          - "DEC-CONTRACT-SHARED-SCHEMA-REF-RESOLVER"
          - "resolve_local_json_pointer"
          - "resolve_schema_node"
          - "collect_composed_object_properties"
          - "extract_openapi_base_prefixes"
          - "decode_xml_probe_without_comments"
          - "try_scan_js_regex_literal"
  - operation: modify
    target: CMP-ARCHITECTURE-BOUNDARY-VALIDATOR
    details: "Bump PUBLIC_SURFACE_EXTRACTOR_VERSION to '12', migrate == Public Surface table extraction onto canonical iter_asciidoc_section_rows / _split_asciidoc_table_cells, support bold-labeled lists, definition lists, Rust impl<T> / turbofish, return-typed C#/Java/C++ methods, module/namespace-qualified symbols, cross-component ancestor walks, shared _NEUTRAL_BASES in prose drift, stdlib external types, container __all__ AnnAssign/AugAssign, and TS destructured / CJS string-key / UMD exports."
    expect:
      body:
        contains:
          - "\"12\""
          - "iter_asciidoc_section_rows"
          - "_split_asciidoc_table_cells"
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
    details: "Bump CAP-LIVING-SPEC-ENGINE from 1.35.0 to 1.36.0, relax INV-SURFACE-VALIDATOR-SGROOT-AST-EXTRACTION version check to >= '11', and bind INV-CONTRACT-AND-SURFACE-HARDENING."
    expect:
      frontmatter:
        version: "1.36.0"
        technical.invariants.id:
          - "INV-CONTRACT-AND-SURFACE-HARDENING"
      body:
        contains:
          - "INV-CONTRACT-AND-SURFACE-HARDENING"
  - operation: add
    target: INV-CONTRACT-AND-SURFACE-HARDENING
    details: "Bind INV-CONTRACT-AND-SURFACE-HARDENING on CAP-LIVING-SPEC-ENGINE to tests/test_contract_and_surface_hardening.py::test_inv_contract_and_surface_hardening."
    expect:
      frontmatter:
        rule: "schema_ref.py"
        test_binding: "tests/test_contract_and_surface_hardening.py::test_inv_contract_and_surface_hardening"
vcs:
  branch: feat/dlt-2026-232-contracts-surface-hardening
  base_commit: 08adb3fcce523b06d697da67d7c7fd50d2defac4
---
# SpecDelta: Harden Contract Parity, Shared Schema Reference Resolution, Python CLI Extraction, and Public Surface Validation

## Problem Statement

A deep audit of `v0.44.0` uncovered **22 functional bugs** across `CMP-CONTRACT-PARITY-VALIDATOR` and `CMP-ARCHITECTURE-BOUNDARY-VALIDATOR` rooted in missing shared `$ref`/route/XML/JS-regex helpers and ad-hoc AsciiDoc pipe splitting:

- **OpenAPI & JSON Schema parity**: OpenAPI ignored HTTP methods, broke on `.:` suffixes, spoofed `/` in prose, and ignored Swagger 2.0 `basePath` / OpenAPI 3.x `servers`; JSON Schema skipped root `allOf`/`oneOf`/`anyOf` and root `$ref` required properties and false-positived on Draft-07 `dependencies`.
- **Protocol DSLs & RPC/HTTP**: AsyncAPI and OpenRPC left local `#/components/...` `$ref` unresolved; gRPC reverse verification truncated dotted `a.b.Symbol` and conflated `service` vs `rpc`; Python Protocol/ABC demanded private `_InternalBase(ABC)` and missed transitive subclasses; REST HTTP inverted `"no anonymous"` / `"not public"`, dropped ASP.NET `{id:range(1,10)}`, and treated non-path `/`-prefixed table cells as routes; SQL DDL mishandled MySQL `\'`, semicolon-less T-SQL `GRANT`, `BEGIN ... END` temp tables, `FOREIGN`/`RECURSIVE`/`PROC`/`DEFINER`/`ALGORITHM`/`SQL SECURITY`, PostgreSQL nested `/* /* */ */`, and `$` identifiers; GraphQL broke on comma/space `implements`; WSDL DTD probing missed BOM-less UTF-16 and false-positived on XML comments; `strip_c_comments` desynced on JS `${...}` comments and `/[//]/` regexes; tRPC dropped namespace prefixes on identifier-referenced sub-routers; MCP dropped `add_tool(fn, name=...)` and RFC 6570 `{?q}` templates.
- **Python CLI extractor**: Multi-file Typer `mounted_on_imported_root` passed a `.py` file as `root_dir` and skipped `_scan_module_imports`; Click/argparse aborted on non-empty bodies without `===`/`|===`/`` ` ``; `add_typer(typer_instance=...)`, `add_command(cmd=...)`, duplicate Click alias mounts, stringified `"typer.Context"`, aliased `Option`/`Argument`, `default_factory=...`, Click `LazyGroup` dot-format `"foo.cli"`, `argparse` `aliases` and nested subparsers, relative `from . import sub_app`, plural `Subcommands` without hyphen, heading `[OPTIONS]`/`--flag`, 3-level hierarchy preservation, and `[<src> <dst>]` placeholders were broken.
- **Public Surface & AST validator**: Naive `line.split("|")` broke `\|`, `a|`, and multi-line tables; bold-labeled lists, definition lists, Rust `impl<T>` / turbofish, and return-typed C#/Java/C++ methods dropped phantoms; module/namespace-qualified symbols (`parser.parse_doc()`, `MyApp.Core.Engine`, `Core::init()`) false-positived; external-base fallback accepted unrelated classes' methods while prose drift omitted `_NEUTRAL_BASES` and stdlib types; container `__all__` missed `AnnAssign`/`AugAssign` and `surface_ast.py` missed TS destructured, CJS string-key, and UMD exports.

## Proposed Specification Changes

- **Shared Pure-Stdlib Contract Leaf (`src/eidos/core/spec/contracts/schema_ref.py`, `DEC-CONTRACT-SHARED-SCHEMA-REF-RESOLVER`)**: Extract cycle-safe `resolve_local_json_pointer`, `resolve_schema_node`, `collect_composed_object_properties`, `extract_openapi_base_prefixes`, `decode_xml_probe_without_comments`, `try_scan_js_regex_literal`, and pure route-token helpers into an acyclic `< 1,200` LOC leaf module owned by `CMP-CONTRACT-PARITY-VALIDATOR`.
- **Contract & CLI Extractor Hardening (`CMP-CONTRACT-PARITY-VALIDATOR`)**: Upgrade `parity.py`, `dsl_parsers.py`, `schema.py`, `source_rpc.py`, `cli_lazy.py`, `cli_python.py`, and `cli.py` (every decomposed module strictly `< 1,200` LOC) to fix all verified protocol and CLI parity bugs.
- **Public Surface & AST Hardening (`CMP-ARCHITECTURE-BOUNDARY-VALIDATOR`)**: Bump `PUBLIC_SURFACE_EXTRACTOR_VERSION` to `"12"`, delegate `== Public Surface` table parsing to `iter_asciidoc_section_rows` and `_split_asciidoc_table_cells`, add bold-label/definition-list/Rust/C#/Java/C++/namespace-qualified handling, tighten cross-component inheritance and prose `_NEUTRAL_BASES`, and extend `surface_ast.py` for TS destructured, CJS string-key, and UMD exports.
- **Capability Invariant (`CAP-LIVING-SPEC-ENGINE` `1.36.0`)**: Bind `INV-CONTRACT-AND-SURFACE-HARDENING` to `tests/test_contract_and_surface_hardening.py::test_inv_contract_and_surface_hardening`.

## Implementation Plan

1. Add `src/eidos/core/spec/contracts/schema_ref.py` and refactor `parity.py`, `schema.py`, `dsl_parsers.py`, `source_rpc.py`, `cli_lazy.py`, `cli_python.py`, `cli.py`, `surface_ast.py`, and `surface_validator.py`.
2. Co-evolve `CMP-CONTRACT-PARITY-VALIDATOR`, `CMP-ARCHITECTURE-BOUNDARY-VALIDATOR`, and `CAP-LIVING-SPEC-ENGINE` (`1.36.0`).
3. Add `tests/test_contract_and_surface_hardening.py::test_inv_contract_and_surface_hardening` covering all 22 fixes with `> 90.0%` per-file statement coverage.
4. Verify via `eidos delta verify`, `eidos delta apply`, `ruff`, `ty`, `pytest`, adversarial diff review, and `eidos drift --base main --head HEAD --json`.
