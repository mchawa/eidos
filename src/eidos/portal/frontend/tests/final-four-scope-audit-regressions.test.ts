// @vitest-environment jsdom
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
import * as React from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, test, vi } from "vitest";
import mermaid from "mermaid";
import { App } from "@/App";
import { AsciiDocRenderer } from "@/components/ui/AsciiDocRenderer";
import { ArchitectureView } from "@/components/views/ArchitectureView";
import { DeltasView } from "@/components/views/DeltasView";
import { ExplorationsView } from "@/components/views/ExplorationsView";
import { sanitizeMermaidCode } from "@/lib/mermaid";
import {
  buildEntityLabelIndex,
  formatHumanProse,
  looksLikeRawEntityId,
} from "@/lib/presentation";
import { registerSpecChunks } from "@/lib/specChunks";
import { SPEC_NAV_EVENT } from "@/lib/specNav";
import type { PortalData } from "@/types";

let mountedContainer: HTMLDivElement | null = null;
let mountedRoot: Root | null = null;

async function mountElement(node: React.ReactElement): Promise<HTMLDivElement> {
  mountedContainer = document.createElement("div");
  document.body.appendChild(mountedContainer);
  mountedRoot = createRoot(mountedContainer);
  await React.act(async () => {
    mountedRoot!.render(node);
  });
  return mountedContainer;
}

async function rerenderElement(node: React.ReactElement): Promise<void> {
  await React.act(async () => {
    mountedRoot!.render(node);
  });
}

afterEach(async () => {
  if (mountedRoot) {
    await React.act(async () => {
      mountedRoot!.unmount();
    });
    mountedRoot = null;
  }
  if (mountedContainer) {
    mountedContainer.remove();
    mountedContainer = null;
  }
  window.location.hash = "";
  delete window.__EIDOS_DATA__;
  registerSpecChunks([]);
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function buildGenericPortalData(overrides: Partial<PortalData> = {}): PortalData {
  const base: PortalData = {
    overview: {
      system_id: "SYS-ACME",
      system_title: "Acme Ledger Suite",
      total_specs: 4,
      valid_specs: 4,
      is_clean: true,
      components_count: 1,
      deltas_count: 2,
      design_systems_count: 0,
      ui_components_count: 0,
      screens_count: 0,
      clients_count: 0,
      flows_count: 0,
      explorations_count: 1,
      memories_count: 0,
      active_memories_count: 0,
      domains_count: 1,
      capabilities_count: 1,
      policies_count: 0,
      personas_count: 1,
      invariants_count: 0,
      decisions_count: 0,
    },
    validation: {
      is_clean: true,
      schema_errors: {},
      broken_references: [],
      warnings: [],
    },
    system_architecture: {
      id: "ARCH-ACME",
      title: "Acme Architecture",
      status: "active",
      path: "eidos/architecture/system-architecture.adoc",
      body: "System architecture overview.",
      c4_context: {
        actors: [],
        external_systems: [],
        containers: ["CNT-BILLING"],
        relationships: [],
      },
    },
    components: [
      {
        id: "CNT-BILLING",
        title: "Billing Service",
        type: "tech/container",
        status: "active",
        path: "eidos/architecture/containers/billing.adoc",
        description: "Initial billing container description.",
        container_type: "service",
        runtime: "Python 3.13",
        source_paths: ["src/billing/"],
        invariants: [],
        decisions: [],
        internal_components: [
          {
            id: "CMP-LEDGER",
            title: "Ledger Engine",
            status: "active",
            path: "eidos/architecture/components/ledger.adoc",
            description: "Initial ledger engine description.",
            source_paths: ["src/billing/ledger.py"],
            invariants: [],
            decisions: [],
            dependencies: [],
          },
        ],
        dependencies: [],
        contracts: ["CTR-BILLING-API"],
        capabilities: ["CAP-AUTH"],
      },
    ],
    contracts: [
      {
        id: "CTR-BILLING-API",
        title: "Billing HTTP API",
        status: "active",
        path: "eidos/architecture/contracts/billing-api.adoc",
        protocol: "rest",
        owner_container: "CNT-BILLING",
        description: "Initial contract description.",
      },
    ],
    domains: [
      {
        id: "DOM-BILLING",
        title: "Billing Domain",
        status: "active",
        path: "eidos/domains/billing.adoc",
        body: "Billing domain.",
      },
    ],
    capabilities: [
      {
        id: "CAP-AUTH",
        title: "Tenant Authentication",
        status: "active",
        path: "eidos/domains/auth.adoc",
        domain: "DOM-BILLING",
        body: "Handles tenant authentication.",
      },
    ],
    personas: [
      {
        id: "PER-ADMIN",
        title: "Billing Administrator",
        status: "active",
        path: "eidos/personas/admin.adoc",
        body: "Manages billing accounts.",
      },
    ],
    policies: [],
    design_systems: [],
    ui_components: [],
    screens: [],
    clients: [],
    flows: [],
    deltas: {
      proposed: [],
      planned: [
        {
          id: "DLT-2026-001",
          title: "Initial Delta Title",
          status: "planned",
          path: "eidos/deltas/dlt-2026-001.adoc",
          intent: { summary: "Initial delta summary." },
          mutations: [],
          body: "Initial delta body.",
        },
      ],
      applied: [],
      rejected: [],
      archived: [
        {
          id: "DLT-2025-099",
          title: "Archived Ledger Migration",
          status: "applied",
          is_archived: true,
          path: "eidos/deltas/archive/dlt-2025-099.adoc",
          intent: { summary: "Archived historical migration." },
          mutations: [],
          body: "Archived migration body.",
        },
      ],
    },
    explorations: [
      {
        id: "EXP-2026-001",
        title: "Initial Exploration Title",
        status: "active",
        path: "eidos/explorations/exp-2026-001.adoc",
        body: "Initial exploration body.",
      },
    ],
    memories: [],
    specs: [
      {
        id: "SYS-ACME",
        title: "Acme Ledger Suite",
        type: "product/system",
        path: "eidos/system.adoc",
        is_valid: true,
        body: "= Acme Ledger Suite",
        frontmatter: { id: "SYS-ACME", type: "product/system", title: "Acme Ledger Suite", status: "active" },
      },
      {
        id: "CNT-BILLING",
        title: "Billing Service",
        type: "tech/container",
        path: "eidos/architecture/containers/billing.adoc",
        is_valid: true,
        body: "Initial billing container description.",
        frontmatter: { id: "CNT-BILLING", type: "tech/container", title: "Billing Service", status: "active" },
      },
      {
        id: "DLT-2026-001",
        title: "Initial Delta Title",
        type: "delta/mutation",
        path: "eidos/deltas/dlt-2026-001.adoc",
        is_valid: true,
        body: "Initial delta body.",
        frontmatter: { id: "DLT-2026-001", type: "delta/mutation", title: "Initial Delta Title", status: "planned" },
      },
      {
        id: "EXP-2026-001",
        title: "Initial Exploration Title",
        type: "exploration/rfc",
        path: "eidos/explorations/exp-2026-001.adoc",
        is_valid: true,
        body: "Initial exploration body.",
        frontmatter: { id: "EXP-2026-001", type: "exploration/rfc", title: "Initial Exploration Title", status: "active" },
      },
    ],
    diagrams: {
      c4_context: "graph LR\n  CNT_BILLING[Billing Service]\n",
      c4_containers: "graph LR\n  CNT_BILLING[Billing Service]\n",
      c4_components: {
        "CNT-BILLING": "graph TD\n  CMP_LEDGER[Ledger Engine]\n",
      },
    },
  };
  return { ...base, ...overrides };
}

describe("Scope D — Portal Frontend final 4-scope audit regressions (D-1 through D-14)", () => {
  test("D-1: presentation ID regex is case-sensitive with strict identifier boundaries", () => {
    const data = buildGenericPortalData();
    const index = buildEntityLabelIndex(data);

    // Lowercase hyphenated technical words must NEVER be detected or rewritten as entity IDs
    expect(looksLikeRawEntityId("per-thread")).toBe(false);
    expect(looksLikeRawEntityId("per-file")).toBe(false);
    expect(looksLikeRawEntityId("per-parse")).toBe(false);
    expect(looksLikeRawEntityId("flow-fullscreen")).toBe(false);
    expect(looksLikeRawEntityId("PER-ADMIN")).toBe(true);
    expect(looksLikeRawEntityId("CAP-AUTH")).toBe(true);

    const prose = "Uses per-thread locks, per-file caching, and data-flow-fullscreen mode for PER-ADMIN on CAP-AUTH.";
    const formatted = formatHumanProse(prose, index);
    expect(formatted).toContain("per-thread");
    expect(formatted).toContain("per-file");
    expect(formatted).toContain("data-flow-fullscreen");
    expect(formatted).toContain("Billing Administrator");
    expect(formatted).toContain("Tenant Authentication");
  });

  test("D-5 & D-6: sanitizeMermaidCode splits trailing-backslash labels and preserves benign click identifiers", () => {
    const jsProto = "jav" + "ascript";
    const malicious = `graph TD\n  A["C:\\"]; click A "${jsProto}:alert(1)"\n  A --> B[Safe]`;
    const cleanedMalicious = sanitizeMermaidCode(malicious);
    expect(cleanedMalicious).toContain('A["C:\\"]');
    expect(cleanedMalicious).toContain("A --> B[Safe]");
    expect(cleanedMalicious).not.toContain(jsProto);
    expect(cleanedMalicious).not.toContain("alert(1)");

    const benignFlow = "graph TD\n  click[Click Handler] --> call[Call Service]\n  call --> done[Done]";
    const cleanedFlow = sanitizeMermaidCode(benignFlow);
    expect(cleanedFlow).toContain("click[Click Handler] --> call[Call Service]");

    const benignSeq = "sequenceDiagram\n  participant click\n  click->>API: call auth";
    const cleanedSeq = sanitizeMermaidCode(benignSeq);
    expect(cleanedSeq).toContain("participant click");
    expect(cleanedSeq).toContain("click->>API: call auth");
  });

  test("D-3: App mounts cleanly when localStorage throws SecurityError", async () => {
    const throwingStorage = {
      getItem: vi.fn(() => {
        throw new DOMException("Storage disabled", "SecurityError");
      }),
      setItem: vi.fn(() => {
        throw new DOMException("Storage disabled", "SecurityError");
      }),
      removeItem: vi.fn(),
      clear: vi.fn(),
      key: vi.fn(),
      length: 0,
    };
    vi.stubGlobal("localStorage", throwingStorage);
    window.__EIDOS_DATA__ = buildGenericPortalData();

    const container = await mountElement(React.createElement(App));
    expect(container.textContent).toContain("Acme Ledger Suite");
  });

  test("D-4: App handles HTTP 500 JSON from initial /api/data and recovers on next version tick", async () => {
    vi.useFakeTimers();
    const portalData = buildGenericPortalData();
    let dataCallCount = 0;
    let allowVersionOk = false;

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/data")) {
        dataCallCount += 1;
        if (dataCallCount === 1) {
          return new Response(JSON.stringify({ error: "temporary backend error" }), {
            status: 500,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response(JSON.stringify(portalData), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/version")) {
        if (!allowVersionOk) {
          return new Response("service unavailable", { status: 503 });
        }
        return new Response(JSON.stringify({ version: 2 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("{}", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("EventSource", undefined);

    const container = await mountElement(React.createElement(App));
    await React.act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    // Must not crash on the 500 error JSON body
    expect(dataCallCount).toBe(1);
    expect(container.textContent).not.toContain("Acme Ledger Suite");

    // Enable /api/version and advance timer past the 3000ms poll interval to trigger recovery fetch of /api/data
    allowVersionOk = true;
    await React.act(async () => {
      await vi.advanceTimersByTimeAsync(3200);
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(dataCallCount).toBeGreaterThanOrEqual(2);
    expect(container.textContent).toContain("Acme Ledger Suite");
  });

  test("D-7: CMD+K search indexes archived and custom delta status buckets", async () => {
    window.__EIDOS_DATA__ = buildGenericPortalData({
      deltas: {
        proposed: [],
        planned: [],
        applied: [],
        rejected: [],
        archived: [
          {
            id: "DLT-2025-099",
            title: "Archived Ledger Migration",
            status: "applied",
            is_archived: true,
            path: "eidos/deltas/archive/dlt-2025-099.adoc",
            intent: { summary: "Archived historical migration." },
            mutations: [],
            body: "Archived migration body.",
          },
        ],
        superseded: [
          {
            id: "DLT-2025-088",
            title: "Superseded Billing Schema",
            status: "superseded",
            path: "eidos/deltas/dlt-2025-088.adoc",
            intent: { summary: "Custom status bucket." },
            mutations: [],
            body: "Custom status body.",
          },
        ],
      } as PortalData["deltas"],
    });

    await mountElement(React.createElement(App));
    await React.act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", ctrlKey: true, bubbles: true }));
    });

    const input = document.querySelector<HTMLInputElement>('input[placeholder*="Search"]');
    expect(input).not.toBeNull();
    await React.act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      setter?.call(input, "Archived Ledger");
      input!.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(document.body.textContent).toContain("Archived Ledger Migration");

    await React.act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      setter?.call(input, "Superseded Billing");
      input!.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(document.body.textContent).toContain("Superseded Billing Schema");
  });

  test("D-8 & D-9: AsciiDocRenderer copy double-click restores original label, catches clipboard errors, and scopes #anchors locally", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    const adoc = "[source,python]\n----\nprint(1)\n----\n\n[[spec-overview]]\n== Overview Section\n\nSee <<spec-overview,Jump to Overview>>.\n";

    const container = await mountElement(
      React.createElement(
        "div",
        null,
        React.createElement("div", { "data-testid": "doc-one" }, React.createElement(AsciiDocRenderer, { content: adoc })),
        React.createElement("div", { "data-testid": "doc-two" }, React.createElement(AsciiDocRenderer, { content: adoc })),
      ),
    );
    // Allow async AsciiDoc rendering to complete before enabling fake timers
    for (let i = 0; i < 20; i += 1) {
      if (container.querySelector(".adoc-copy-btn")) break;
      await React.act(async () => {
        await new Promise((r) => setTimeout(r, 10));
      });
    }
    vi.useFakeTimers();

    const docOne = container.querySelector('[data-testid="doc-one"]')!;
    const docTwo = container.querySelector('[data-testid="doc-two"]')!;

    // D-8: Double-clicking Copy within 2s must NOT trap the button text at "Copied"
    const copyBtn = docOne.querySelector<HTMLButtonElement>(".adoc-copy-btn")!;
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

    // D-8: Clipboard rejection must NOT falsely show "Copied" and must not cause unhandled rejection
    writeText.mockRejectedValueOnce(new Error("Clipboard blocked"));
    await React.act(async () => {
      copyBtn.click();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(copyBtn.textContent).toBe(initialLabel);
    expect(copyBtn.classList.contains("is-copied")).toBe(false);

    // D-8 (RD-6): Missing navigator.clipboard must NOT falsely show "Copied"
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

    // D-9: Clicking `#spec-overview` inside docTwo must scroll docTwo's heading, NOT docOne's
    const headingOne = docOne.querySelector<HTMLElement>("#spec-overview")!;
    const headingTwo = docTwo.querySelector<HTMLElement>("#spec-overview")!;
    expect(headingOne).not.toBeNull();
    expect(headingTwo).not.toBeNull();
    const scrollOne = vi.fn();
    const scrollTwo = vi.fn();
    headingOne.scrollIntoView = scrollOne;
    headingTwo.scrollIntoView = scrollTwo;

    const linkTwo = docTwo.querySelector<HTMLAnchorElement>('a[href="#spec-overview"]')!;
    expect(linkTwo).not.toBeNull();
    await React.act(async () => {
      linkTwo.click();
    });
    expect(scrollTwo).toHaveBeenCalledTimes(1);
    expect(scrollOne).not.toHaveBeenCalled();
  });

  test("D-2, D-10 & D-12: ArchitectureView resizes SVGs in full-page zoom, resyncs selectedContainerId, and live-refreshes open inspector drawers", async () => {
    vi.spyOn(mermaid, "initialize").mockImplementation(() => undefined);
    vi.spyOn(mermaid, "render").mockImplementation(async (_id: string, source: string) => {
      const isLevel3 = source.includes("CMP_LEDGER");
      const vb = isLevel3 ? "0 0 920 410" : "0 0 640 320";
      return {
        svg: `<svg viewBox="${vb}" width="100%" style="max-width: ${isLevel3 ? 920 : 640}px"><g class="node" id="flowchart-CNT_BILLING-0"><rect width="100" height="40"/></g></svg>`,
        bindFunctions: undefined,
      };
    });

    const dataV1 = buildGenericPortalData({ components: [], contracts: [] });
    const container = await mountElement(
      React.createElement(ArchitectureView, { data: dataV1 }),
    );

    // D-10: Empty -> populated live reload selects first container automatically
    const dataV2 = buildGenericPortalData();
    await rerenderElement(React.createElement(ArchitectureView, { data: dataV2 }));

    const level3Btn = container.querySelector<HTMLButtonElement>("#btnC4Level3");
    expect(level3Btn).not.toBeNull();
    await React.act(async () => {
      level3Btn!.click();
    });
    const containerSelect = container.querySelector<HTMLSelectElement>("#c4ContainerSelect");
    expect(containerSelect).not.toBeNull();
    expect(containerSelect!.value).toBe("CNT-BILLING");

    // D-2: Enter Full Page mode, then switch levels and verify applySvgNaturalSizing sets exact natural dimensions
    const fullPageBtn = container.querySelector<HTMLButtonElement>("#btnC4FullPage");
    expect(fullPageBtn).not.toBeNull();
    await React.act(async () => {
      fullPageBtn!.click();
      await new Promise((r) => setTimeout(r, 40));
    });
    const level2Btn = container.querySelector<HTMLButtonElement>("#btnC4Level2");
    expect(level2Btn).not.toBeNull();
    await React.act(async () => {
      level2Btn!.click();
      await new Promise((r) => setTimeout(r, 60));
    });
    const renderedSvg = container.querySelector<SVGSVGElement>("svg[viewBox='0 0 640 320']");
    expect(renderedSvg).not.toBeNull();
    expect(renderedSvg!.style.width).toBe("640px");
    expect(renderedSvg!.style.height).toBe("320px");

    // Exit full page so catalog cards are visible
    const exitFullPageBtn = container.querySelector<HTMLButtonElement>("#btnC4ExitFullPage");
    expect(exitFullPageBtn).not.toBeNull();
    await React.act(async () => {
      exitFullPageBtn!.click();
    });

    // D-12: Open Billing Service inspector drawer, then push live update to data.components
    const detailsBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "Details" && b.getAttribute("title")?.includes("Billing Service"),
    );
    expect(detailsBtn).toBeDefined();
    await React.act(async () => {
      detailsBtn!.click();
    });
    expect(document.body.textContent).toContain("Initial billing container description.");

    const dataV3 = buildGenericPortalData({
      components: [
        {
          ...dataV2.components[0],
          title: "Billing Service Updated",
          description: "Live-reloaded container description.",
        },
      ],
      contracts: [
        {
          ...dataV2.contracts[0],
          title: "Billing HTTP API v2",
          description: "Live-reloaded contract description.",
        },
      ],
      specs: dataV2.specs.map((s) =>
        s.id === "CNT-BILLING"
          ? { ...s, title: "Billing Service Updated", body: "Live-reloaded container description." }
          : s,
      ),
    });
    await rerenderElement(React.createElement(ArchitectureView, { data: dataV3 }));
    expect(document.body.textContent).toContain("Billing Service Updated");
    expect(document.body.textContent).toContain("Live-reloaded container description.");

    // Close container drawer, open contract drawer, and verify live update to data.contracts
    const closeBtn = Array.from(document.body.querySelectorAll("button")).find(
      (b) => b.getAttribute("aria-label")?.toLowerCase().includes("close") || b.textContent?.trim() === "Close",
    );
    if (closeBtn) {
      await React.act(async () => {
        closeBtn.click();
      });
    }
    const contractCard = Array.from(container.querySelectorAll("#architectureContractsSection h4")).find((h) =>
      h.textContent?.includes("Billing HTTP API v2"),
    );
    expect(contractCard).toBeDefined();
    await React.act(async () => {
      (contractCard!.closest("div[class*='cursor-pointer']") as HTMLElement).click();
    });
    expect(document.body.textContent).toContain("Live-reloaded contract description.");

    const dataV3b = buildGenericPortalData({
      ...dataV3,
      contracts: [
        {
          ...dataV3.contracts[0],
          title: "Billing HTTP API v3",
          description: "Live-reloaded contract v3 description.",
        },
      ],
    });
    await rerenderElement(React.createElement(ArchitectureView, { data: dataV3b }));
    expect(document.body.textContent).toContain("Billing HTTP API v3");
    expect(document.body.textContent).toContain("Live-reloaded contract v3 description.");

    // D-10: Removing currently selected container falls back cleanly to remaining container
    const dataV4 = buildGenericPortalData({
      components: [
        {
          id: "CNT-PAYOUTS",
          title: "Payouts Service",
          type: "tech/container",
          status: "active",
          path: "eidos/architecture/containers/payouts.adoc",
          description: "Payouts container.",
          container_type: "service",
          runtime: "Go 1.24",
          source_paths: ["src/payouts/"],
          invariants: [],
          decisions: [],
          internal_components: [],
          dependencies: [],
          contracts: [],
          capabilities: [],
        },
      ],
    });
    await rerenderElement(React.createElement(ArchitectureView, { data: dataV4 }));
    await React.act(async () => {
      container.querySelector<HTMLButtonElement>("#btnC4Level3")!.click();
    });
    expect(container.querySelector<HTMLSelectElement>("#c4ContainerSelect")!.value).toBe("CNT-PAYOUTS");
  });

  test("D-11 & D-13: DeltasView matches initialDeltaId case-insensitively and live-refreshes open delta sheet", async () => {
    const dataV1 = buildGenericPortalData();
    await mountElement(
      React.createElement(DeltasView, {
        data: dataV1,
        initialDeltaId: "dlt-2026-001",
      }),
    );

    // D-11: lowercase initialDeltaId opens DLT-2026-001
    expect(document.body.textContent).toContain("Initial Delta Title");
    expect(document.body.textContent).toContain("Initial delta body.");

    // D-13: Live data update refreshes the currently open delta sheet
    const dataV2 = buildGenericPortalData({
      deltas: {
        ...dataV1.deltas,
        planned: [
          {
            ...dataV1.deltas.planned[0],
            title: "Updated Delta Title",
            body: "Updated live delta body.",
          },
        ],
      },
      specs: dataV1.specs.map((s) =>
        s.id === "DLT-2026-001" ? { ...s, title: "Updated Delta Title", body: "Updated live delta body." } : s,
      ),
    });
    await rerenderElement(
      React.createElement(DeltasView, {
        data: dataV2,
        initialDeltaId: "dlt-2026-001",
      }),
    );
    expect(document.body.textContent).toContain("Updated Delta Title");
    expect(document.body.textContent).toContain("Updated live delta body.");
  });

  test("D-14: ExplorationsView live-refreshes open exploration sheet on data update", async () => {
    const dataV1 = buildGenericPortalData();
    const container = await mountElement(React.createElement(ExplorationsView, { data: dataV1 }));

    const card = Array.from(container.querySelectorAll("button, [role='button'], div")).find((el) =>
      el.textContent?.includes("Initial Exploration Title") && el.tagName.toLowerCase() === "button",
    ) as HTMLElement | undefined;
    const clickable =
      card ??
      (Array.from(container.querySelectorAll("*")).find(
        (el) => el.childElementCount === 0 && el.textContent?.trim() === "Initial Exploration Title",
      ) as HTMLElement | undefined);
    expect(clickable).toBeDefined();
    await React.act(async () => {
      clickable!.click();
    });
    expect(document.body.textContent).toContain("Initial exploration body.");

    const dataV2 = buildGenericPortalData({
      explorations: [
        {
          ...dataV1.explorations[0],
          title: "Updated Exploration Title",
          body: "Live-reloaded exploration body.",
        },
      ],
      specs: dataV1.specs.map((s) =>
        s.id === "EXP-2026-001"
          ? { ...s, title: "Updated Exploration Title", body: "Live-reloaded exploration body." }
          : s,
      ),
    });
    await rerenderElement(React.createElement(ExplorationsView, { data: dataV2 }));
    expect(document.body.textContent).toContain("Updated Exploration Title");
    expect(document.body.textContent).toContain("Live-reloaded exploration body.");
  });

  test("RD-1: App recovers from initial /api/data HTTP 500 even when SSE emits initial status frame first", async () => {
    vi.useFakeTimers();
    const portalData = buildGenericPortalData();
    let dataCallCount = 0;

    class MockEventSource {
      private listeners: Record<string, Array<(ev: MessageEvent) => void>> = {};
      constructor(_url: string) {
        queueMicrotask(() => {
          const payload = JSON.stringify({
            version: { count: 4, max_mtime_ns: 1000, total_size: 400 },
          });
          (this.listeners["status"] || []).forEach((fn) => fn(new MessageEvent("status", { data: payload })));
        });
      }
      addEventListener(type: string, cb: (ev: MessageEvent) => void) {
        this.listeners[type] = this.listeners[type] || [];
        this.listeners[type].push(cb);
      }
      close() {}
    }

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/data")) {
        dataCallCount += 1;
        if (dataCallCount === 1) {
          // Delay rejection slightly so SSE status frame arrives first (Race A)
          await Promise.resolve();
          await Promise.resolve();
          return new Response(JSON.stringify({ error: "boot error" }), { status: 500 });
        }
        return new Response(JSON.stringify(portalData), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("EventSource", MockEventSource);
    vi.stubGlobal("fetch", fetchMock);

    const container = await mountElement(React.createElement(App));
    await React.act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(dataCallCount).toBe(1);
    expect(container.textContent).not.toContain("Acme Ledger Suite");

    // Retry timer must recover /api/data without requiring any workspace file change
    await React.act(async () => {
      await vi.advanceTimersByTimeAsync(2200);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(dataCallCount).toBe(2);
    expect(container.textContent).toContain("Acme Ledger Suite");
  });

  test("RD-2, RD-3 & RD-4: sanitizeMermaidCode closes Gantt/callback/entity/split bypasses while preserving spaced edges", () => {
    const js = "jav" + "ascript";
    // RD-2: Gantt href + call, callback-without-call, control chars & entity-obfuscated schemes
    const gantt = `gantt\n  title Release\n  a1 :a1, 2024-01-01, 1d\n  click a1 href "https://example.com" call evilCallback()`;
    expect(sanitizeMermaidCode(gantt)).not.toContain("evilCallback");

    const noCallKw = `graph TD\n  A[Start]\n  click A evilCallback\n  click A evilCallback2 "tip"`;
    const cleanedNoCall = sanitizeMermaidCode(noCallKw);
    expect(cleanedNoCall).not.toContain("evilCallback");
    expect(cleanedNoCall).not.toContain("evilCallback2");

    const obfuscated = [
      "graph TD",
      "  A[Start]",
      `  click A "${"jav"}\t${"ascript"}:alert(1)"`,
      `  click A "${"java"}#115;${"cr" + "ipt"}:alert(1)"`,
      `  click A "${js}#58;alert(1)"`,
      `  click A "${"java"}&#x73;${"cr" + "ipt"}:alert(1)"`,
      `  click A "${js}&colon;alert(1)"`,
    ].join("\n");
    expect(sanitizeMermaidCode(obfuscated)).not.toContain("alert(1)");

    // Safe click link with tooltip mentioning "Call" stays intact
    const safeClick = 'graph TD\n  A[Start]\n  click A "https://example.com" "Call support"';
    expect(sanitizeMermaidCode(safeClick)).toContain('click A "https://example.com" "Call support"');

    // RD-3: `&a;` node ID must NOT suppress semicolon statement splitting
    const entitySplit = `graph TD\n  A[Start] --> B&a; click A "${js}:alert(1)"`;
    const cleanedSplit = sanitizeMermaidCode(entitySplit);
    expect(cleanedSplit).toContain("A[Start] --> B&a");
    expect(cleanedSplit).not.toContain("alert(1)");

    // RD-4: Benign spaced sequenceDiagram and erDiagram edges involving `click` survive
    const spacedSeq = "sequenceDiagram\n  participant click\n  participant call\n  click ->> call: ping\n  click ->> API: data: response";
    const cleanedSeq = sanitizeMermaidCode(spacedSeq);
    expect(cleanedSeq).toContain("click ->> call: ping");
    expect(cleanedSeq).toContain("click ->> API: data: response");

    const spacedEr = "erDiagram\n  click ||--o{ call : triggers";
    expect(sanitizeMermaidCode(spacedEr)).toContain("click ||--o{ call : triggers");
  });

  test("RD-5: ArchitectureView closes container inspector cleanly if container is removed on live reload", async () => {
    const dataV1 = buildGenericPortalData();
    const container = await mountElement(React.createElement(ArchitectureView, { data: dataV1 }));

    const detailsBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "Details" && b.getAttribute("title")?.includes("Billing Service"),
    );
    expect(detailsBtn).toBeDefined();
    await React.act(async () => {
      detailsBtn!.click();
    });
    expect(document.querySelector("#c4InspectorDrawer")).not.toBeNull();

    // Remove CNT-BILLING on live reload -> drawer must close (no empty zombie modal)
    const dataV2 = buildGenericPortalData({ components: [] });
    await rerenderElement(React.createElement(ArchitectureView, { data: dataV2 }));
    expect(document.querySelector("#c4InspectorDrawer")).toBeNull();
  });

  test("RD-7: App routes lowercase inline entity xrefs (inv-*/dec-*) via SPEC_NAV_EVENT", async () => {
    window.__EIDOS_DATA__ = buildGenericPortalData();
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    await mountElement(React.createElement(App));

    await React.act(async () => {
      window.dispatchEvent(
        new CustomEvent(SPEC_NAV_EVENT, {
          detail: { target: "dec-demo-1" },
        }),
      );
    });
    expect(warnSpy).not.toHaveBeenCalledWith(expect.stringContaining("dec-demo-1"));
    expect(window.location.hash.toUpperCase()).toContain("DEC-DEMO-1");
  });

  test("RD-8: DeltasView and ExplorationsView do not re-open closed sheets on live reload or hijack after delete", async () => {
    // DeltasView: close sheet opened by initialDeltaId, then live reload must NOT re-open it
    const dataV1 = buildGenericPortalData();
    await mountElement(React.createElement(DeltasView, { data: dataV1, initialDeltaId: "dlt-2026-001" }));
    expect(document.body.textContent).toContain("Initial delta body.");

    const closeBtn = Array.from(document.body.querySelectorAll("button")).find(
      (b) => b.getAttribute("aria-label")?.toLowerCase().includes("close") || b.textContent?.trim() === "Close",
    );
    expect(closeBtn).toBeDefined();
    await React.act(async () => {
      closeBtn!.click();
    });
    expect(document.body.textContent).not.toContain("Initial delta body.");

    const dataV2 = buildGenericPortalData({
      deltas: { ...dataV1.deltas, planned: [{ ...dataV1.deltas.planned[0] }] },
    });
    await rerenderElement(React.createElement(DeltasView, { data: dataV2, initialDeltaId: "dlt-2026-001" }));
    expect(document.body.textContent).not.toContain("Initial delta body.");

    // ExplorationsView: open sheet, remove item on live reload, restore item -> must NOT pop back open
    await rerenderElement(React.createElement(ExplorationsView, { data: dataV1, initialSelectedId: "exp-2026-001" }));
    expect(document.body.textContent).toContain("Initial exploration body.");

    await rerenderElement(
      React.createElement(ExplorationsView, {
        data: buildGenericPortalData({ explorations: [] }),
        initialSelectedId: "exp-2026-001",
      }),
    );
    expect(document.body.textContent).not.toContain("Initial exploration body.");

    await rerenderElement(
      React.createElement(ExplorationsView, {
        data: buildGenericPortalData(),
        initialSelectedId: "exp-2026-001",
      }),
    );
    expect(document.body.textContent).not.toContain("Initial exploration body.");
  });
});
