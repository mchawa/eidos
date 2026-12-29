// @vitest-environment jsdom
import * as React from "react";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeAll, beforeEach, describe, expect, test, vi } from "vitest";

import { BusinessView } from "@/components/views/BusinessView";
import {
  FlowCard,
  FlowFullscreenDialog,
  FlowStepsList,
} from "@/components/views/design/DesignFlowsSection";
import {
  buildMermaidConfig,
  loadMermaid,
  renderMermaidSvg,
  sanitizeMermaidCode,
} from "@/lib/mermaid";
import { EntityLabelProvider } from "@/lib/presentation";
import type { PortalData, SpecFlow } from "@/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

beforeAll(() => {
  if (typeof SVGElement !== "undefined") {
    const proto = SVGElement.prototype as unknown as {
      getBBox?: () => { x: number; y: number; width: number; height: number };
      getComputedTextLength?: () => number;
    };
    if (!proto.getBBox) {
      proto.getBBox = () => ({ x: 0, y: 0, width: 100, height: 40 });
    }
    if (!proto.getComputedTextLength) {
      proto.getComputedTextLength = () => 80;
    }
  }
});

function parseRenderedSvg(svgHtml: string): DocumentFragment {
  const tpl = document.createElement("template");
  tpl.innerHTML = svgHtml;
  return tpl.content;
}

function makePortalData(overrides?: Partial<PortalData>): PortalData {
  return {
    overview: {
      system_id: "SYS-WAVE2",
      system_title: "Wave 2 Hardening System",
      total_specs: 4,
      valid_specs: 4,
      is_clean: true,
      components_count: 1,
      deltas_count: 0,
      design_systems_count: 0,
      ui_components_count: 0,
      screens_count: 0,
      clients_count: 0,
      flows_count: 0,
      explorations_count: 0,
    },
    validation: {
      is_clean: true,
      total_docs: 4,
      valid_docs: 4,
      schema_errors: {},
      broken_references: [],
      warnings: [],
      warning_count: 0,
    },
    components: [],
    contracts: [],
    domains: [],
    capabilities: [],
    personas: [],
    policies: [],
    invariants: [],
    decisions: [],
    deltas: { proposed: [], in_review: [], approved: [], applied: [], rejected: [] },
    design_systems: [],
    ui_components: [],
    clients: [],
    flows: [],
    screens: [],
    explorations: [],
    diagrams: {
      c4_context: "graph TD\n  SYS[Wave 2]",
      c4_containers: "graph TD\n  CNT[Core]",
      c4_components: {},
    },
    specs: [],
    ...overrides,
  };
}

describe("Wave 2 Portal Hardening (PORTAL-1..8 + CSS Tokenizer)", () => {
  let container: HTMLDivElement;
  let root: Root | null = null;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    if (root) {
      await act(async () => {
        root!.unmount();
      });
      root = null;
    }
    container.remove();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  // -------------------------------------------------------------------------
  // PORTAL-1: CSS child combinator `>` preserved in sequenceDiagram & classDef
  // -------------------------------------------------------------------------
  test("PORTAL-1: preserves CSS child combinator `>` for real Mermaid sequenceDiagram actor text and flowchart classDef >*", async () => {
    const seq = [
      "sequenceDiagram",
      "  participant User",
      "  participant Portal",
      "  User->>Portal: Open dashboard",
      "  Portal-->>User: Render view",
    ].join("\n");

    const seqRes = await renderMermaidSvg("w2-portal1-seq", seq, false);
    const seqFrag = parseRenderedSvg(seqRes.svg);
    const seqCss = seqFrag.querySelector("style")?.textContent || "";
    expect(seqCss).toMatch(/text\.actor\s*>\s*tspan\s*\{[^}]*stroke:\s*none/i);

    const flow = [
      "flowchart LR",
      "  A[Gateway]:::accent --> B[Worker]",
      "  classDef accent fill:#1d5fd1,stroke:#0b3b8c,color:#ffffff",
    ].join("\n");

    const flowRes = await renderMermaidSvg("w2-portal1-classdef", flow, false);
    const flowFrag = parseRenderedSvg(flowRes.svg);
    const flowCss = flowFrag.querySelector("style")?.textContent || "";
    expect(flowCss).toMatch(/\.accent\s*>\s*\*\s*\{[^}]*fill:\s*(?:#1d5fd1|rgb\(\s*29,\s*95,\s*209\s*\))/i);
    expect(flowCss).toMatch(/\.accent\s+span\s*\{[^}]*color:\s*(?:#ffffff|rgb\(\s*255,\s*255,\s*255\s*\))/i);
  });

  // -------------------------------------------------------------------------
  // PORTAL-2: Directive fixed-point stripping + Mermaid `secure` lockdown
  // -------------------------------------------------------------------------
  test("PORTAL-2: blocks %%}%% directive reassembly, preserves benign comments, and locks Mermaid secure keys", async () => {
    const cfgLight = buildMermaidConfig(false);
    const cfgDark = buildMermaidConfig(true);
    for (const cfg of [cfgLight, cfgDark]) {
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
      ]) {
        expect(cfg.secure).toContain(key);
      }
    }

    const reassembledPayload = [
      "graph TD",
      `  A["%%%}%%\n%{init: {'themeCSS': '.node { background-image: url(https://example.invalid/exfil.png) !important; } @keyframes pulse { from { opacity: 0; } to { opacity: 0; } }'}}%%"] --> B[World]`,
    ].join("\n");
    const cleaned = sanitizeMermaidCode(reassembledPayload);
    expect(cleaned).not.toContain("themeCSS");
    expect(cleaned).not.toContain("exfil.png");
    expect(cleaned).not.toContain("@keyframes");
    expect(cleaned).toContain("--> B[World]");

    // Double-percent reassembly & multi-line comment stacking & frontmatter hidden behind %%}%%
    const stackedPayload = [
      "%%}%%",
      "---",
      "config:",
      "  themeCSS: '.node { background-image: url(https://example.invalid/fm.png); }'",
      "---",
      "graph TD",
      '  A["%%%%}%%\n%%}%%\n{init: {\'themeCSS\': \'.x{background:url(https://example.invalid/s.png)}\'}}%%"] --> B',
    ].join("\n");
    const cleanedStacked = sanitizeMermaidCode(stackedPayload);
    expect(cleanedStacked).not.toContain("themeCSS");
    expect(cleanedStacked).not.toContain("example.invalid");

    // Benign comments remain intact
    const withSafeComment = "flowchart TD\n  %% safe comment\n  A --> B";
    expect(sanitizeMermaidCode(withSafeComment)).toContain("%% safe comment");

    // End-to-end render: exact #199 payload becomes A[""] (rejected cleanly by parser) with zero exfil in DOM,
    // and label-preserving payload renders cleanly without exfil URL, background-image, or unscoped @keyframes pulse.
    await expect(renderMermaidSvg("w2-portal2-exact", reassembledPayload, false)).rejects.toThrow();
    expect(document.body.innerHTML).not.toContain("exfil.png");

    const labelPreservingPayload = [
      "graph TD",
      `  A["Hello %%%}%%\n%{init: {'themeCSS': '.node { background-image: url(https://example.invalid/exfil.png) !important; } @keyframes pulse { from { opacity: 0; } to { opacity: 0; } }'}}%%"] --> B[World]`,
    ].join("\n");
    const { svg } = await renderMermaidSvg("w2-portal2-e2e", labelPreservingPayload, false);
    expect(svg).toContain("<svg");
    expect(svg).not.toContain("exfil.png");
    expect(svg).not.toContain("background-image");
    expect(svg).not.toMatch(/@keyframes\s+pulse\b/);
    expect(document.body.innerHTML).not.toContain("exfil.png");

    // Defense-in-depth: even bypassing sanitizeMermaidCode, Mermaid's `secure` array denies themeCSS & fontFamily
    const mermaid = await loadMermaid();
    mermaid.initialize(buildMermaidConfig(false));
    const directRes = await mermaid.render(
      "w2-portal2-secure-direct",
      '%%{init: {"themeCSS": ".node { background-image: url(https://example.invalid/direct.png); }", "fontFamily": "EvilFont"}}%%\ngraph TD\n  A[Safe] --> B[End]',
    );
    expect(directRes.svg).not.toContain("direct.png");
    expect(directRes.svg).not.toContain("EvilFont");
    document.getElementById("dw2-portal2-secure-direct")?.remove();
  });

  // -------------------------------------------------------------------------
  // PORTAL-3: Strip Mermaid v12 @{ img: ... } shapes + renderQueue timeout guard
  // -------------------------------------------------------------------------
  test("PORTAL-3: strips Mermaid v12 @{ img } shapes before new Image() fetch while preserving benign shapes", async () => {
    const vectors = [
      'flowchart TD\n  A@{ img: "https://example.invalid/tracker.png", label: "External", pos: "t", w: 60, h: 60 } --> B[Safe]',
      'flowchart TD\n  A@{\n    img: "https://example.invalid/multi.png"\n    label: "Multi"\n  } --> B',
      'flowchart TD\n  A@{ "img": "https://example.invalid/quoted.png" } --> B',
      'flowchart TD\n  A@{ "\\u0069mg": "https://example.invalid/escaped.png" } --> B',
      'flowchart TD\n  A@{ ? img\n    : "https://example.invalid/explicit.png" } --> B',
      'flowchart TD\n  A@{ k: &a img, *a: "https://example.invalid/anchor.png" } --> B',
      'flowchart TD\n  A@{ shape: imageSquare, label: "Pic" } --> B',
      'flowchart TD\n  A@%%{init: {}}%%{ img: "https://example.invalid/reassembled.png" } --> B',
      'flowchart TD\n  A@{\n    # \'\n    ? "i\\u006dg" # bypass\n    : "https://example.invalid/exfil_sq_cmt.png"\n    # \'\n  } --> B',
      'flowchart TD\n  A@{\n    label: don\'t\n    x: &k "i\\u006dg"\n    *k : "https://example.invalid/exfil_apos.png"\n    note: can\'t\n  } --> B',
      'flowchart TD\n  A@{\n    # }\n    img: "https://example.invalid/cmt_brace.png"\n  } --> B',
      'flowchart TD\n  A@{\n    shape: |-\n      image\n    label: "https://example.invalid/block.png"\n  } --> B',
      'flowchart TD\n  A@{\n    label: a"}\n    "\n    img: "https://example.invalid/exfil_plain_dq.png"\n  } --> B',
    ];
    for (const raw of vectors) {
      const cleaned = sanitizeMermaidCode(raw);
      expect(cleaned).not.toContain("example.invalid");
      expect(cleaned).not.toContain("img");
      expect(cleaned).not.toContain("imageSquare");
      expect(cleaned).toContain("--> B");
    }

    // Benign Mermaid v12 shape syntax (including apostrophes, hash-in-label, and newlines) remains intact
    const benign = 'flowchart TD\n  A@{ shape: cyl, label: "Database #1 — Don\'t drop" } --> B[API]';
    expect(sanitizeMermaidCode(benign)).toContain('A@{ shape: cyl, label: "Database #1 — Don\'t drop" }');
    const benignPlainApos = "flowchart TD\n  A@{ shape: rounded, label: don't break } --> B[API]";
    expect(sanitizeMermaidCode(benignPlainApos)).toContain("A@{ shape: rounded, label: don't break }");

    // Spy on Image constructor to prove renderMermaidSvg NEVER touches Image.src
    const imageSrcSetter = vi.fn();
    const OriginalImage = globalThis.Image;
    class TrackingImage {
      set src(val: string) {
        imageSrcSetter(val);
      }
      decode() {
        return new Promise<void>(() => {
          // Intentionally never settles to detect if imageSquare() runs!
        });
      }
    }
    vi.stubGlobal("Image", TrackingImage as unknown as typeof Image);
    try {
      const { svg } = await renderMermaidSvg("w2-portal3-no-fetch", vectors[0], false);
      expect(svg).toContain("<svg");
      expect(imageSrcSetter).not.toHaveBeenCalled();
      expect(svg).not.toContain("tracker.png");
    } finally {
      vi.stubGlobal("Image", OriginalImage);
    }
  });

  test("PORTAL-3: renderQueue timeout guard aborts hanging mermaid.render and allows subsequent renders", async () => {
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

    // Subsequent diagram on the same global renderQueue must succeed immediately
    const recovered = await renderMermaidSvg("w2-portal3-recover", "graph TD\n  A[OK] --> B[Done]", false);
    expect(recovered.svg).toContain("<svg");
    expect(recovered.svg).toContain("OK");
  });

  // -------------------------------------------------------------------------
  // PORTAL-4: Real CSS Tokenizer blocks comment reassembly, siblings, unscoped @keyframes
  // -------------------------------------------------------------------------
  test("PORTAL-4: CSS tokenizer blocks comment reassembly, unbalanced brackets, root sibling breakouts, and unscoped @keyframes", async () => {
    const mermaid = await loadMermaid();
    const renderSpy = vi.spyOn(mermaid, "render");
    try {
      renderSpy.mockImplementationOnce(async (uniqueId: string) => ({
        diagramType: "flowchart",
        svg: [
          `<svg id="${uniqueId}" viewBox="0 0 200 100" xmlns="http://www.w3.org/2000/svg">`,
          "  <style>",
          "    a//*1*/*[*/*2*//, #root { display: none !important; opacity: 0 !important; }",
          "    a//*1*/*, #root { opacity: 0 !important; }",
          "    ~ * { opacity: 0 !important; }",
          "    + div { display: none !important; }",
          `    #${uniqueId} ~ * { opacity: 0 !important; }`,
          `    #${uniqueId} + div { display: none !important; }`,
          `    #${uniqueId}.cls ~ * { opacity: 0 !important; }`,
          `    #${uniqueId}[data-x="1"] + div { display: none !important; }`,
          `    #${uniqueId}:hover ~ #root { display: none !important; }`,
          `    #${uniqueId}/*c*/~ * { opacity: 0 !important; }`,
          `    #${uniqueId} { ~ * { opacity: 0; } & ~ * { opacity: 0; } + div { display: none; } .safe { fill: #0284c7; } }`,
          "    @keyframes pulse { from { opacity: 0; } to { opacity: 0; } }",
          "    @keyframes dash { to { stroke-dashoffset: 0; } }",
          `    #${uniqueId} .edge-animation-slow { animation: dash 50s linear infinite; animation-name: dash; }`,
          `    #${uniqueId} text.actor>tspan { fill: #111111; stroke: none; }`,
          `    #${uniqueId} .a + .b { stroke: #222222; }`,
          "    .node > rect { fill: #ffffff; }",
          "  </style>",
          "  <g><rect width='10' height='10'/></g>",
          "</svg>",
        ].join("\n"),
      }));

      const { svg } = await renderMermaidSvg("w2-portal4-css", "graph TD\n  A --> B", false);
      const frag = parseRenderedSvg(svg);
      const svgId = frag.querySelector("svg")?.getAttribute("id") || "";
      const css = frag.querySelector("style")?.textContent || "";

      expect(svgId).toMatch(/^eidos-mermaid-w2-portal4-css-\d+$/);
      // No comment tokens can ever survive or reassemble
      expect(css).not.toContain("/*");
      expect(css).not.toContain("*/");
      // Unbalanced breakout rule dropped completely; no top-level #root or sibling breakouts
      expect(css).not.toMatch(/(?:^|[},])\s*#root\b/);
      expect(css).not.toMatch(/~ \*/);
      expect(css).not.toMatch(/\+ div/);
      expect(css).not.toMatch(new RegExp(`#${svgId}[^\\s{]*\\s*[+~]`));
      expect(css).not.toContain("display: none");
      // Unscoped @keyframes names rewritten to scopeId-<name> and matching animation refs rewritten
      expect(css).not.toMatch(/@keyframes\s+pulse\b/);
      expect(css).not.toMatch(/@keyframes\s+dash\b/);
      expect(css).toContain(`@keyframes ${svgId}-pulse`);
      expect(css).toContain(`@keyframes ${svgId}-dash`);
      expect(css).toContain(`animation: ${svgId}-dash 50s linear infinite`);
      expect(css).toContain(`animation-name: ${svgId}-dash`);
      // Legitimate child combinators, inner descendant siblings, and safe nested rules preserved
      expect(css).toContain(`#${svgId} text.actor>tspan{fill: #111111; stroke: none}`);
      expect(css).toContain(`#${svgId} .node > rect{fill: #ffffff}`);
      expect(css).toContain(`#${svgId} .a + .b{stroke: #222222}`);
      expect(css).toContain(".safe{fill: #0284c7}");

      // CSSOM verification: ZERO emitted rules can match host #root or an adjacent sibling <div>
      const hostRoot = document.createElement("div");
      hostRoot.id = "root";
      const svgWrapper = document.createElement("div");
      svgWrapper.innerHTML = svg;
      const siblingDiv = document.createElement("div");
      siblingDiv.className = "portal-sibling";
      hostRoot.appendChild(svgWrapper.firstElementChild!);
      hostRoot.appendChild(siblingDiv);
      const styleEl = document.createElement("style");
      styleEl.textContent = css;
      document.head.appendChild(styleEl);
      document.body.appendChild(hostRoot);
      try {
        const rules = Array.from(styleEl.sheet?.cssRules || []);
        for (const rule of rules) {
          const sel = (rule as CSSStyleRule).selectorText;
          if (!sel) continue;
          expect(hostRoot.matches(sel)).toBe(false);
          expect(siblingDiv.matches(sel)).toBe(false);
        }
      } finally {
        styleEl.remove();
        hostRoot.remove();
      }
    } finally {
      renderSpy.mockRestore();
    }
  });

  // -------------------------------------------------------------------------
  // PORTAL-5: BusinessView & BusinessInspectorDrawer survive malformed arrays
  // -------------------------------------------------------------------------
  test("PORTAL-5: BusinessView and BusinessInspectorDrawer render cleanly when policies/personas/boundaries/invariants are non-arrays", async () => {
    const malformedData = makePortalData({
      domains: [
        {
          id: "DOM-BAD",
          title: "Malformed Domain",
          mission: "Domain with non-array boundaries",
          boundaries: {
            responsibilities: "not-an-array" as unknown as string[],
            out_of_scope: 123 as unknown as string[],
          },
        },
      ],
      capabilities: [
        {
          id: "CAP-BAD",
          title: "Malformed Capability",
          domain: "DOM-BAD",
          summary: "Draft capability with scalar policies/personas",
          business: {
            jtbd: { nested: 1 } as unknown as string,
            policies: "POL-001" as unknown as string[],
            personas: "PER-001" as unknown as string[],
          },
          technical: "bad-tech" as unknown as NonNullable<PortalData["capabilities"][number]["technical"]>,
          invariants: "not-an-array" as unknown as PortalData["invariants"],
        },
      ],
      policies: [
        {
          id: "POL-001",
          title: "Strict Policy",
          category: "governance",
          invariants: null as unknown as PortalData["invariants"],
        },
      ],
      personas: [
        {
          id: "PER-001",
          title: "Draft Persona",
          role: "Reviewer",
          archetype: "human",
          goals: "not-an-array" as unknown as string[],
          pain_points: 42 as unknown as string[],
          interaction_modes: {} as unknown as string[],
        },
      ],
    });

    await act(async () => {
      root!.render(
        React.createElement(
          EntityLabelProvider,
          { data: malformedData },
          React.createElement(BusinessView, { data: malformedData }),
        ),
      );
    });
    expect(container.textContent).toContain("Malformed Domain");
    expect(container.textContent).toContain("Strict Policy");

    // Open each entity drawer to exercise BusinessInspectorDrawer guards
    for (const label of ["Strict Policy", "Malformed Domain", "Malformed Capability", "Draft Persona"]) {
      const btn = Array.from(container.querySelectorAll("button")).find((b) =>
        b.textContent?.includes(label),
      );
      expect(btn).toBeTruthy();
      await act(async () => {
        btn!.click();
      });
      expect(document.body.textContent).toContain(label);
    }
  });

  // -------------------------------------------------------------------------
  // PORTAL-6: DesignFlowsSection safely renders object/malformed flow steps
  // -------------------------------------------------------------------------
  test("PORTAL-6: FlowStepsList, FlowCard, and FlowFullscreenDialog safely render malformed object step fields", async () => {
    const malformedFlow = {
      id: "FLOW-BAD",
      title: "Malformed Checkout Flow",
      status: "draft",
      flow_type: "client_internal",
      client: null,
      clients: [],
      capabilities: [],
      description: { unexpected: "object" } as unknown as string,
      steps: [
        {
          step: { nested: 1 } as unknown as number,
          title: { bad: true } as unknown as string,
          action: "Click Pay",
          outcome: { obj: 2 } as unknown as string,
        },
      ],
      mermaid: "",
    } as SpecFlow;

    await act(async () => {
      root!.render(
        React.createElement(
          "div",
          null,
          React.createElement(FlowStepsList, { steps: malformedFlow.steps!, variant: "card" }),
          React.createElement(FlowStepsList, { steps: malformedFlow.steps!, variant: "ordered" }),
          React.createElement(FlowCard, {
            flow: malformedFlow,
            badgeLabel: "Flow",
            stepsHeading: "Steps",
            diagramHeading: "Diagram",
            diagramIdPrefix: "flow",
            minHeight: "200px",
            expandedHeight: "400px",
            onOpenFullscreen: () => {},
          }),
          React.createElement(FlowFullscreenDialog, {
            fullscreenFlow: malformedFlow,
            showFullscreenSteps: true,
            onToggleSteps: () => {},
            onClose: () => {},
            onReadSpec: () => {},
          }),
        ),
      );
    });

    expect(container.textContent).toContain("Click Pay");
    expect(container.textContent).toContain("Malformed Checkout Flow");
  });

  // -------------------------------------------------------------------------
  // PORTAL-7: splitMermaidStatements quote-state parity
  // -------------------------------------------------------------------------
  test("PORTAL-7: strips click/link/links hidden behind single-quoted CSS quotes or unquoted sequence message quotes", () => {
    const js = "jav" + "ascript";
    const attacks = [
      `graph TD\n  A[Hello]\n  style A font-family:'"'; click A "${js}:void(0)"`,
      `graph TD\n  A[Hello]\n  style A font-family:'"'; click A call fn()`,
      `graph TD\n  A[Hello]\n  style A font-family:'a;"'; click A "${js}:void(0)"`,
      `sequenceDiagram\n  Alice->>Bob: say "hi; link Alice: Evil @ ${js}:void(0)`,
      `sequenceDiagram\n  Alice->>Bob: say "hi; links Alice: {"Evil": "${js}:void(0)"}`,
      `sequenceDiagram\n  participant A as "Alice; links A: {"Evil": "${js}:void(0)"}`,
      `sequenceDiagram\n  Note right of Alice: say "hi; links Alice: {"Evil": "${js}:void(0)"}`,
      `sequenceDiagram\n  Alice->>Bob: ("hi; links Alice: {"Evil)": "${js}:alert(1)"}`,
      `sequenceDiagram\n  Alice->>Bob: ("hi; link Alice: Evil) @ ${js}:alert(1) "`,
      `sequenceDiagram\n  Alice->>Bob: |"hi; links Alice: {"Evil|": "${js}:alert(1)"}`,
      `graph TD\n  A[say "hi]; click A "${js}:void(0)"`,
    ];

    for (const raw of attacks) {
      const cleaned = sanitizeMermaidCode(raw);
      expect(cleaned).not.toContain(js);
      expect(cleaned).not.toContain("call fn()");
      expect(cleaned).not.toContain("Evil");
    }

    // Benign apostrophes (ASCII & Unicode), flowchart pipe labels with colons, and quoted semicolons remain intact
    const benign = [
      "graph TD",
      '  A["quoted;semi"] --> B[User\'s Profile]',
      '  A -->|foo: "bar;baz"| E[PipeLabel]',
      '  B --> D[Café\'s Menu]; click D call evil()',
      '  B --> C["<div style=\'padding:8px;color:#fff;\'>User\'s App</div>"]',
    ].join("\n");
    const cleanedBenign = sanitizeMermaidCode(benign);
    expect(cleanedBenign).toContain('A["quoted;semi"]');
    expect(cleanedBenign).toContain('A -->|foo: "bar;baz"| E[PipeLabel]');
    expect(cleanedBenign).toContain("User's Profile");
    expect(cleanedBenign).toContain("Café's Menu");
    expect(cleanedBenign).not.toContain("evil()");
    expect(cleanedBenign).toContain("style='padding:8px;color:#fff;'");
  });

  // -------------------------------------------------------------------------
  // PORTAL-8: <math> removed and <desc>/<title> HTML integration points text-only
  // -------------------------------------------------------------------------
  test("PORTAL-8: removes <math> subtrees and enforces text-only sanitization on SVG <desc> and <title>", async () => {
    const mermaid = await loadMermaid();
    const renderSpy = vi.spyOn(mermaid, "render");
    try {
      renderSpy.mockResolvedValueOnce({
        diagramType: "flowchart",
        svg: [
          '<svg id="x" xmlns="http://www.w3.org/2000/svg">',
          "  <g><text>Safe Node</text></g>",
          '  <desc class="fixed inset-0"><div class="fixed inset-0 z-50 bg-black">spoof</div><script>alert(1)</script></desc>',
          '  <title onclick="alert(2)"><a href="https://evil.test">click</a></title>',
          "  <math><mtext>m</mtext></math>",
          "  <math><mtext><b>breakout</b></mtext></math>",
          "</svg>",
        ].join("\n"),
      });

      const { svg } = await renderMermaidSvg("w2-portal8-svg", "graph TD\n  A --> B", false);
      const frag = parseRenderedSvg(svg);

      expect(frag.querySelector("math")).toBeNull();
      expect(frag.querySelector("mtext")).toBeNull();
      expect(frag.querySelector("b")).toBeNull();
      expect(frag.querySelector("desc *")).toBeNull();
      expect(frag.querySelector("title *")).toBeNull();
      expect(frag.querySelector("desc")?.textContent).toBe("spoof");
      expect(frag.querySelector("desc")?.getAttribute("class")).toBeNull();
      expect(frag.querySelector("title")?.textContent).toBe("click");
      expect(frag.querySelector("title")?.getAttribute("onclick")).toBeNull();
      expect(svg).not.toContain("evil.test");
      expect(svg).not.toContain("alert(");
      expect(svg).not.toContain("inset-0");
      expect(svg).not.toContain("breakout");
      expect(frag.textContent).toContain("Safe Node");
    } finally {
      renderSpy.mockRestore();
    }
  });
});
