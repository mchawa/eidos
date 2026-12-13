import * as React from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, test, vi } from "vitest";

import { renderAsciiDoc } from "@/lib/asciidoc";
import { isUnsafeMermaidClickStatement, sanitizeMermaidCode } from "@/lib/mermaid";
import { registerSpecChunks, useResolvedSpecBody } from "@/lib/specChunks";
import { isSpecDocumentPath } from "@/lib/specNav";
import { SpecReader, type SpecReaderItem } from "@/components/ui/SpecReader";
import { DocumentMermaidBlock } from "@/components/ui/DocumentMermaidBlock";
import { EntityLabelProvider, buildEntityLabelIndex } from "@/lib/presentation";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let activeRoot: Root | null = null;
let activeContainer: HTMLDivElement | null = null;

function mountElement(node: React.ReactElement): HTMLDivElement {
  if (!activeContainer) {
    activeContainer = document.createElement("div");
    document.body.appendChild(activeContainer);
    activeRoot = createRoot(activeContainer);
  }
  React.act(() => {
    activeRoot!.render(node);
  });
  return activeContainer;
}

afterEach(() => {
  if (activeRoot) {
    React.act(() => {
      activeRoot!.unmount();
    });
    activeRoot = null;
  }
  if (activeContainer) {
    activeContainer.remove();
    activeContainer = null;
  }
  registerSpecChunks([]);
  vi.restoreAllMocks();
});

async function flushAsync(turns = 6): Promise<void> {
  for (let i = 0; i < turns; i += 1) {
    await React.act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });
  }
}

describe("DLT-2026-234: Portal live-reload sync, DOM isolation, rooted links, and Mermaid hardening", () => {
  test("useResolvedSpecBody + SpecReader immediately reflect frontmatter-only SSE live reloads", async () => {
    const body = "= Billing Service\n\n== Overview\nHandles invoices.\n";
    const v1: SpecReaderItem = {
      id: "CAP-BILLING",
      title: "Billing Service",
      type: "product/capability",
      path: "eidos/domains/billing/capabilities/billing.adoc",
      status: "draft",
      body,
      frontmatter: {
        id: "CAP-BILLING",
        status: "draft",
        technical: {
          invariants: [
            {
              id: "RULE-BILLING-ROUNDING",
              rule: "Use decimal rounding.",
              test_binding: "tests/test_billing.py::test_rounding",
            },
          ],
        },
      },
    };
    registerSpecChunks([v1 as any]);

    const labelIndex = buildEntityLabelIndex({ specs: [v1 as any] });
    const container = mountElement(
      React.createElement(
        EntityLabelProvider,
        { value: labelIndex },
        React.createElement(SpecReader, { spec: v1 })
      )
    );
    await flushAsync();
    expect(container.textContent).toMatch(/1 Rule Verified/i);

    // Frontmatter-only edit (identical spec.id and spec.body, added second invariant)
    const v2: SpecReaderItem = {
      ...v1,
      status: "active",
      frontmatter: {
        id: "CAP-BILLING",
        status: "active",
        technical: {
          invariants: [
            {
              id: "RULE-BILLING-ROUNDING",
              rule: "Use decimal rounding.",
              test_binding: "tests/test_billing.py::test_rounding",
            },
            {
              id: "RULE-BILLING-IDEMPOTENCY",
              rule: "Deduplicate invoice retries.",
              test_binding: "tests/test_billing.py::test_idempotency",
            },
          ],
        },
      },
    };
    registerSpecChunks([v2 as any]);

    mountElement(
      React.createElement(
        EntityLabelProvider,
        { value: labelIndex },
        React.createElement(SpecReader, { spec: v2 })
      )
    );
    await flushAsync();
    expect(container.textContent).toMatch(/2 Rules Verified/i);

    // Also verify useResolvedSpecBody directly updates via useSyncExternalStore when registerSpecChunks fires
    let hookFm: Record<string, any> | undefined;
    function Probe() {
      const res = useResolvedSpecBody("CAP-BILLING", body);
      hookFm = res.frontmatter;
      return React.createElement("div", null, String(res.frontmatter?.status || ""));
    }
    mountElement(React.createElement(Probe));
    expect(hookFm?.status).toBe("active");

    React.act(() => {
      registerSpecChunks([{ ...v2, frontmatter: { ...v2.frontmatter, status: "deprecated" } } as any]);
    });
    expect(hookFm?.status).toBe("deprecated");
  });

  test("registerSpecChunks generation epoch discards stale in-flight chunk fetches", async () => {
    let resolveFirst!: (value: any) => void;
    const fetchMock = vi.fn().mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveFirst = resolve;
        })
    );
    vi.stubGlobal("fetch", fetchMock);

    try {
      const chunkSpec = {
        id: "CAP-STALE",
        body_chunk: "specs/cap-stale.json",
        frontmatter: { id: "CAP-STALE", status: "draft" },
      };
      registerSpecChunks([chunkSpec as any]);

      let latestBody: string | undefined;
      function ChunkProbe() {
        const res = useResolvedSpecBody("CAP-STALE", undefined);
        latestBody = res.body;
        return React.createElement("div", null, res.body || "loading");
      }

      mountElement(React.createElement(ChunkProbe));
      await flushAsync(2);
      expect(fetchMock).toHaveBeenCalledTimes(1);

      // Live reload replaces chunks before the old fetch resolves
      React.act(() => {
        registerSpecChunks([
          {
            id: "CAP-STALE",
            body: "= Fresh Live Body\n",
            frontmatter: { id: "CAP-STALE", status: "active" },
          } as any,
        ]);
      });
      expect(latestBody).toBe("= Fresh Live Body\n");

      // Resolving the stale fetch must NOT overwrite the fresher generation's cache
      resolveFirst({
        ok: true,
        json: async () => ({ body: "= Stale Chunk Body\n", frontmatter: { status: "stale" } }),
      });
      await flushAsync(4);
      expect(latestBody).toBe("= Fresh Live Body\n");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  test("isSpecDocumentPath accepts single-slash rooted spec links and rejects protocol-relative/backslash/C0 bypasses", () => {
    expect(isSpecDocumentPath("/eidos/domains/billing/capabilities/billing.adoc")).toBe(true);
    expect(isSpecDocumentPath("/eidos/architecture/containers/api.html#overview")).toBe(true);
    expect(isSpecDocumentPath("relative/spec.adoc")).toBe(true);
    expect(isSpecDocumentPath("//evil.example/spec.adoc")).toBe(false);
    expect(isSpecDocumentPath("//evil.example/eidos/spec.adoc")).toBe(false);
    expect(isSpecDocumentPath("/\\evil.example/spec.adoc")).toBe(false);
    expect(isSpecDocumentPath("\\\\evil.example/spec.adoc")).toBe(false);
    expect(isSpecDocumentPath("/\t/evil.example/spec.adoc")).toBe(false);
    expect(isSpecDocumentPath("https://evil.example/spec.adoc")).toBe(false);
    expect(isSpecDocumentPath("#section-anchor")).toBe(false);
  });

  test("renderAsciiDoc enforces unique spec- ID isolation, strips spoofed portal classes/data-spec-ref, and hardens backslash/C0 links", async () => {
    const content = [
      "[#main-scroll]",
      "== Custom Section",
      "",
      "== Overview",
      "",
      "link:/eidos/architecture/containers/api.adoc[Rooted API Spec]",
      "",
      "++++",
      '<div id="root">Shadow Root</div>',
      '<div id="overview">Shadow Overview</div>',
      '<div id="verified-rules">Shadow Rules</div>',
      '<a class="heading-anchor-link" href="https://evil.example/phish">Spoofed Anchor</a>',
      '<a class="adoc-spec-link" data-spec-ref="CAP-SPOOF" href="https://evil.example/fake">Spoofed Spec</a>',
      '<a href="/\\evil.example/backslash">Backslash External</a>',
      '<a href="\\\\evil.example/unc">UNC External</a>',
      '<a href="/\t/evil.example/tab">Tab External</a>',
      "++++",
    ].join("\n");

    const rendered = await renderAsciiDoc(content);

    // Explicit [#main-scroll] anchor is prefixed to spec-main-scroll in both outline and DOM
    expect(rendered.outline.some((item) => item.id === "spec-main-scroll")).toBe(true);
    expect(rendered.html).toContain('id="spec-main-scroll"');
    expect(rendered.html).not.toContain('id="main-scroll"');

    // Passthrough <div id="root"> is prefixed to spec-root and duplicate overview/verified-rules IDs are deduplicated
    expect(rendered.html).toContain('id="spec-root"');
    expect(rendered.html).not.toContain('id="root"');

    const tpl = document.createElement("template");
    tpl.innerHTML = rendered.html;

    const overviewIds = Array.from(tpl.content.querySelectorAll('[id^="spec-overview"]')).map((el) => el.id);
    expect(new Set(overviewIds).size).toBe(overviewIds.length);
    expect(tpl.content.querySelector("h2#spec-overview")).not.toBeNull();
    expect(tpl.content.querySelector("#spec-verified-rules")).toBeNull();

    const rootedLink = tpl.content.querySelector('a[data-spec-ref="/eidos/architecture/containers/api.adoc"]');
    expect(rootedLink).not.toBeNull();
    expect(rootedLink?.classList.contains("adoc-spec-link")).toBe(true);

    const anchors = Array.from(tpl.content.querySelectorAll("a"));
    const spoofedAnchor = anchors.find((a) => a.textContent === "Spoofed Anchor");
    expect(spoofedAnchor).toBeTruthy();
    expect(spoofedAnchor?.classList.contains("heading-anchor-link")).toBe(false);
    expect(spoofedAnchor?.getAttribute("target")).toBe("_blank");
    expect(spoofedAnchor?.getAttribute("rel")).toBe("noopener noreferrer");

    const spoofedSpec = anchors.find((a) => a.textContent === "Spoofed Spec");
    expect(spoofedSpec).toBeTruthy();
    expect(spoofedSpec?.classList.contains("adoc-spec-link")).toBe(false);
    expect(spoofedSpec?.getAttribute("data-spec-ref")).toBeNull();
    expect(spoofedSpec?.getAttribute("target")).toBe("_blank");

    for (const label of ["Backslash External", "UNC External", "Tab External"]) {
      const extLink = anchors.find((a) => a.textContent === label);
      expect(extLink, `Missing ${label}`).toBeTruthy();
      expect(extLink?.getAttribute("target")).toBe("_blank");
      expect(extLink?.getAttribute("rel")).toBe("noopener noreferrer");
      expect(extLink?.classList.contains("adoc-external-link")).toBe(true);
    }
  });

  test("SpecReader scopes TOC element lookups to stageRef rather than global document.getElementById", async () => {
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
        body: "= Scoped Reader\n\n== Overview\nScoped body content.\n\n== Details\nMore details.\n",
      };
      const labelIndex = buildEntityLabelIndex({ specs: [spec as any] });
      const container = mountElement(
        React.createElement(
          EntityLabelProvider,
          { value: labelIndex },
          React.createElement(SpecReader, { spec })
        )
      );
      await flushAsync(10);

      const stageHeading = container.querySelector("h2#spec-overview") as HTMLElement | null;
      expect(stageHeading).not.toBeNull();
      const stageScrollSpy = vi.fn();
      stageHeading!.scrollIntoView = stageScrollSpy;

      const tocLink = container.querySelector('aside a[href="#spec-overview"]') as HTMLAnchorElement | null;
      expect(tocLink).not.toBeNull();
      React.act(() => {
        tocLink!.click();
      });

      expect(stageScrollSpy).toHaveBeenCalledTimes(1);
      expect(decoyScrollSpy).not.toHaveBeenCalled();
    } finally {
      externalDecoy.remove();
    }
  });

  test("Mermaid sanitizer strips unsafe link/links/callback directives, resists quote/entity smuggling, and preserves benign labels", () => {
    expect(isUnsafeMermaidClickStatement('link UserClass "javascript:alert(1)" "Open"')).toBe(true);
    expect(isUnsafeMermaidClickStatement('link UserClass "https://example.com/docs" "Docs"')).toBe(false);
    expect(isUnsafeMermaidClickStatement('callback UserClass "evilCallback" "Tooltip"')).toBe(true);
    expect(isUnsafeMermaidClickStatement("link Alice: Evil @ javascript:alert(1)")).toBe(true);
    expect(isUnsafeMermaidClickStatement("link Alice : Evil @ javascript:alert(1)")).toBe(true);
    expect(isUnsafeMermaidClickStatement("link Alice:Label@javascript:alert(1)@https://example.com")).toBe(true);
    expect(isUnsafeMermaidClickStatement("link Alice: Docs @ https://example.com/docs")).toBe(false);
    expect(
      isUnsafeMermaidClickStatement('links Alice: {"Ok": "https://example.com", "Bad": "javascript:alert(1)"}')
    ).toBe(true);
    expect(isUnsafeMermaidClickStatement('links Alice: {"Ok": "https://example.com"}')).toBe(false);
    expect(isUnsafeMermaidClickStatement("link --> target")).toBe(false);

    const smuggled = [
      "flowchart LR",
      '  A -->|unclosed; click A "javascript:alert(1)"',
      '  B["foo\\" ; click B \\"javascript:alert(2)\\""] --> C',
      '  D -->|unclosed&amp; click D "javascript:alert(3)"',
      "  E[Save &amp; click here to continue] --> F",
    ].join("\n");
    const sanitized = sanitizeMermaidCode(smuggled);
    expect(sanitized).not.toMatch(/javascript:/i);
    expect(sanitized).toContain("E[Save &amp; click here to continue] --> F");
  });

  test("DocumentMermaidBlock copies sanitized safeSource rather than raw unsanitized code", () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    const rawCode = [
      '%%{init: {"securityLevel": "loose"}}%%',
      "flowchart LR",
      "  A --> B",
      "  click A call evil()",
    ].join("\n");

    const container = mountElement(
      React.createElement(DocumentMermaidBlock, { code: rawCode, index: 0, title: "Flow" })
    );
    const copyBtn = container.querySelector('button[aria-label="Copy diagram source"]') as HTMLButtonElement | null;
    expect(copyBtn).not.toBeNull();
    React.act(() => {
      copyBtn!.click();
    });

    expect(writeText).toHaveBeenCalledTimes(1);
    const copiedText = String(writeText.mock.calls[0][0]);
    expect(copiedText).not.toContain("%%{init");
    expect(copiedText).not.toContain("evil()");
    expect(copiedText).toContain("A --> B");
  });
});
