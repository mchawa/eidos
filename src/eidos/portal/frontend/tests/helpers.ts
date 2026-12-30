import * as React from "react";
import { createRoot, type Root } from "react-dom/client";
import { vi } from "vitest";
import type {
  GovernanceHealth,
  PortalData,
  PortalMemoryAudit,
  SpecItem,
  SpecOverview,
  SpecValidationSummary,
} from "@/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

/** Matches raw canonical specification IDs that must not leak into visible portal UI text. */
export const RAW_ENTITY_ID_RE =
  /\b(?:SYS|ARCH|DOM|CAP|POL|PER|INV|DEC|CNT|CMP|CTR|DS|CLT|SCR|UIC|FLOW|DLT|EXP|MEM)-[A-Z0-9_-]+\b/i;

export const DEFAULT_MOCK_MERMAID_SVG =
  '<svg data-mock-mermaid="true" viewBox="0 0 200 100"><g class="node"></g></svg>';

export type GovernanceHealthOverrides = Omit<
  Partial<GovernanceHealth>,
  | "source_ownership"
  | "public_surface"
  | "contracts"
  | "capabilities"
  | "validation"
  | "ratchet_debt"
> & {
  source_ownership?: Partial<GovernanceHealth["source_ownership"]>;
  public_surface?: Partial<GovernanceHealth["public_surface"]>;
  contracts?: Partial<GovernanceHealth["contracts"]>;
  capabilities?: Partial<GovernanceHealth["capabilities"]>;
  validation?: Partial<GovernanceHealth["validation"]>;
  ratchet_debt?: Partial<GovernanceHealth["ratchet_debt"]>;
};

export type PortalDataOverrides = Omit<
  Partial<PortalData>,
  "overview" | "validation" | "governance_health" | "diagrams" | "deltas" | "memory_audit"
> & {
  overview?: Partial<SpecOverview>;
  validation?: Partial<SpecValidationSummary> | undefined;
  governance_health?: GovernanceHealthOverrides | undefined;
  diagrams?: Partial<PortalData["diagrams"]>;
  deltas?: Partial<PortalData["deltas"]>;
  memory_audit?: Partial<PortalMemoryAudit> | undefined;
};

export interface MountedHandle {
  container: HTMLDivElement;
  root: Root;
  rerender: (el: React.ReactElement) => Promise<void>;
  unmount: () => Promise<void>;
}

export interface MermaidMockOptions {
  /** Static SVG returned by `renderMermaidSvg` (and `getConfiguredMermaid` unless overridden). */
  svg?: string;
  /** Custom SVG renderer invoked on each `renderMermaidSvg(id, rawCode, dark)` call. */
  renderSvg?: (
    id: string,
    rawCode: string,
    dark: boolean,
  ) => Promise<{ svg: string }> | { svg: string };
  /** Optional static SVG returned by `getConfiguredMermaid().render()`. */
  configuredSvg?: string;
  /** Optional original module exports (from `await importOriginal()`) to preserve. */
  actual?: Record<string, unknown>;
}

/**
 * Factory for a valid `SpecItem` with sensible defaults derived from `id` and `path`.
 */
export function makeSpecItem(overrides: Partial<SpecItem> = {}): SpecItem {
  const id = overrides.id ?? "SPEC-DEMO";
  const type = overrides.type ?? "product/domain";
  const path = overrides.path ?? `specs/${id.toLowerCase()}.md`;
  const filename = overrides.filename ?? (path.split("/").pop() || `${id.toLowerCase()}.md`);
  return {
    id,
    title: overrides.title ?? id,
    type,
    schema: overrides.schema ?? type,
    path,
    filename,
    frontmatter: overrides.frontmatter ?? {},
    body: overrides.body ?? "",
    is_valid: overrides.is_valid ?? true,
    ...(overrides.body_chunk !== undefined ? { body_chunk: overrides.body_chunk } : {}),
    ...(overrides.errors !== undefined ? { errors: overrides.errors } : {}),
  };
}

/**
 * Factory for a complete, valid `PortalData` object with fresh defaults and clean
 * section-level merging across `overview`, `validation`, `governance_health`,
 * `diagrams`, `deltas`, and `memory_audit`.
 */
export function makePortalData(overrides: PortalDataOverrides = {}): PortalData {
  const {
    overview,
    validation,
    governance_health,
    diagrams,
    deltas,
    memory_audit,
    ...rest
  } = overrides;

  const hasValidation = "validation" in overrides;
  const resolvedValidation: SpecValidationSummary | undefined =
    hasValidation && validation === undefined
      ? undefined
      : {
          is_clean: true,
          total_docs: 0,
          valid_docs: 0,
          schema_errors: {},
          broken_references: [],
          warnings: [],
          warning_count: 0,
          ...validation,
        };

  const hasGovernanceHealth = "governance_health" in overrides;
  const resolvedGovernanceHealth: GovernanceHealth | undefined =
    hasGovernanceHealth && governance_health === undefined
      ? undefined
      : {
          source_ownership: {
            total_code_files: 0,
            owned_code_files: 0,
            coverage_pct: 100,
            unowned_files: [],
            ...governance_health?.source_ownership,
          },
          public_surface: {
            total_components: 0,
            documented_components: 0,
            total_containers: 0,
            documented_containers: 0,
            total_entities: 0,
            documented_entities: 0,
            coverage_pct: 100,
            ...governance_health?.public_surface,
          },
          contracts: {
            total_active: 0,
            verified_with_spec_file: 0,
            coverage_pct: 100,
            ...governance_health?.contracts,
          },
          capabilities: {
            total_active: 0,
            with_bound_invariants: 0,
            total_invariants: 0,
            bound_invariants: 0,
            coverage_pct: 100,
            ...governance_health?.capabilities,
          },
          validation: {
            is_clean: true,
            error_count: 0,
            warning_count: 0,
            ...governance_health?.validation,
          },
          ratchet_debt: {
            entry_count: 0,
            total_max_imports: 0,
            ...governance_health?.ratchet_debt,
          },
          hotspots: governance_health?.hotspots ?? [],
          shadow_boundary_violations: governance_health?.shadow_boundary_violations ?? [],
        };

  const hasMemoryAudit = "memory_audit" in overrides;
  const resolvedMemoryAudit: PortalMemoryAudit | undefined =
    hasMemoryAudit && memory_audit === undefined
      ? undefined
      : {
          total: 0,
          active: 0,
          draft: 0,
          promoted: 0,
          archived: 0,
          fresh: 0,
          stale: 0,
          expired: 0,
          unverifiable: 0,
          untargeted: 0,
          stale_memories: [],
          expired_memories: [],
          unverifiable_memories: [],
          untargeted_memories: [],
          duplicate_pairs: [],
          spec_overlaps: [],
          ...memory_audit,
        };

  return {
    overview: {
      system_id: "SYS-DEMO",
      system_title: "Demo System",
      total_specs: 0,
      valid_specs: 0,
      is_clean: true,
      components_count: 0,
      deltas_count: 0,
      design_systems_count: 0,
      ui_components_count: 0,
      screens_count: 0,
      clients_count: 0,
      flows_count: 0,
      explorations_count: 0,
      memories_count: 0,
      active_memories_count: 0,
      domains_count: 0,
      capabilities_count: 0,
      policies_count: 0,
      personas_count: 0,
      invariants_count: 0,
      decisions_count: 0,
      ...overview,
    },
    ...(resolvedValidation !== undefined ? { validation: resolvedValidation } : {}),
    ...(resolvedGovernanceHealth !== undefined
      ? { governance_health: resolvedGovernanceHealth }
      : {}),
    edges: [],
    components: [],
    contracts: [],
    domains: [],
    capabilities: [],
    personas: [],
    policies: [],
    invariants: [],
    decisions: [],
    design_systems: [],
    ui_components: [],
    clients: [],
    flows: [],
    screens: [],
    explorations: [],
    memories: [],
    ...(resolvedMemoryAudit !== undefined ? { memory_audit: resolvedMemoryAudit } : {}),
    specs: [],
    ...rest,
    deltas: {
      proposed: [],
      in_review: [],
      approved: [],
      applied: [],
      ...deltas,
    },
    diagrams: {
      c4_context: "",
      c4_containers: "",
      c4_components: {},
      ...diagrams,
    },
  };
}

const mountedHandles = new Set<MountedHandle>();

/**
 * Mount a React element into a fresh `document.body` container wrapped in `React.act`,
 * tracked in the shared cleanup registry so `unmountAllMounted()` cleans up in `afterEach`.
 */
export async function mountElement(element: React.ReactElement): Promise<MountedHandle> {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  let unmounted = false;

  const handle: MountedHandle = {
    container,
    root,
    rerender: async (nextElement: React.ReactElement) => {
      if (unmounted) {
        throw new Error("Cannot rerender an unmounted test root.");
      }
      await React.act(async () => {
        root.render(nextElement);
      });
    },
    unmount: async () => {
      if (unmounted) return;
      unmounted = true;
      mountedHandles.delete(handle);
      try {
        await React.act(async () => {
          root.unmount();
        });
      } finally {
        container.remove();
      }
    },
  };

  mountedHandles.add(handle);
  try {
    await React.act(async () => {
      root.render(element);
    });
  } catch (err) {
    await handle.unmount();
    throw err;
  }

  return handle;
}

/**
 * Unmount and remove every root created by `mountElement()` during the current test.
 * Call from `afterEach(async () => { await unmountAllMounted(); })`.
 */
export async function unmountAllMounted(): Promise<void> {
  const handles = Array.from(mountedHandles);
  for (const handle of handles) {
    await handle.unmount();
  }
}

/**
 * Flush pending React `act` microtasks and macrotask turns cleanly.
 */
export async function flushUi(ticks = 4): Promise<void> {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const count = Math.max(1, ticks);
  for (let i = 0; i < count; i += 1) {
    await React.act(async () => {
      await Promise.resolve();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

/**
 * Wait for an explicit timer duration (e.g. `requestAnimationFrame` or component `setTimeout`)
 * wrapped inside `React.act`.
 */
export async function waitUi(ms = 40): Promise<void> {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  await React.act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });
}

/**
 * Reusable mock module factory for `vi.mock("@/lib/mermaid", ...)`.
 *
 * Respecting Vitest hoisting: invoke inside an async mock factory so `./helpers`
 * is imported cleanly without TDZ issues:
 *
 * ```ts
 * vi.mock("@/lib/mermaid", async () => {
 *   const { createMermaidMockModule } = await import("./helpers");
 *   return createMermaidMockModule({ renderSvg: (_id, rawCode) => ({ svg: ... }) });
 * });
 * ```
 */
export function createMermaidMockModule(options: MermaidMockOptions | string = {}) {
  const opts: MermaidMockOptions = typeof options === "string" ? { svg: options } : options;
  const fallbackSvg = opts.svg ?? DEFAULT_MOCK_MERMAID_SVG;
  const configuredSvg = opts.configuredSvg ?? fallbackSvg;

  const renderMermaidSvg = vi.fn(
    async (id: string, rawCode: string, dark = false): Promise<{ svg: string }> => {
      if (opts.renderSvg) {
        return await opts.renderSvg(id, rawCode, dark);
      }
      return { svg: fallbackSvg };
    },
  );

  const getConfiguredMermaid = vi.fn(async () => ({
    render: vi.fn(async (uid: string, rawCode = "") => {
      if (opts.renderSvg && opts.configuredSvg === undefined && opts.svg === undefined) {
        return await opts.renderSvg(uid, rawCode, false);
      }
      return { svg: configuredSvg };
    }),
  }));

  return {
    ...(opts.actual ?? {}),
    getConfiguredMermaid,
    renderMermaidSvg,
  };
}

/**
 * Update a controlled React `<input>` element value and dispatch a bubbling `input` event.
 */
export function setInputValue(input: HTMLInputElement, value: string): void {
  const nativeSetter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
  nativeSetter?.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

/**
 * Update a controlled React `<select>` element value and dispatch a bubbling `change` event.
 */
export function setSelectValue(select: HTMLSelectElement, value: string): void {
  const nativeSetter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set;
  nativeSetter?.call(select, value);
  select.dispatchEvent(new Event("change", { bubbles: true }));
}

/**
 * Parse an SVG or HTML string into a detached `DocumentFragment` for DOM inspection.
 */
export function parseRenderedSvg(svgHtml: string): DocumentFragment {
  const tpl = document.createElement("template");
  tpl.innerHTML = svgHtml;
  return tpl.content;
}

/**
 * Install minimal jsdom SVG geometry & CSSStyleSheet polyfills required by real `mermaid@12.x`
 * rendering and return a restore callback.
 */
export function installMermaidJsdomPolyfills(): () => void {
  const g = globalThis as Record<string, unknown>;
  const origCSSStyleSheet = g.CSSStyleSheet;
  const svgProto = (typeof SVGElement !== "undefined" ? SVGElement.prototype : {}) as {
    getBBox?: () => { x: number; y: number; width: number; height: number };
    getComputedTextLength?: () => number;
  };
  const origGetBBox = svgProto.getBBox;
  const origGetComputedTextLength = svgProto.getComputedTextLength;

  if (!origCSSStyleSheet) {
    g.CSSStyleSheet = class {
      cssRules: Array<{ cssText: string }> = [];
      insertRule(rule: string) {
        this.cssRules.push({ cssText: rule });
      }
      replaceSync() {}
    };
  }
  if (typeof SVGElement !== "undefined") {
    svgProto.getBBox = () => ({ x: 0, y: 0, width: 120, height: 48 });
    svgProto.getComputedTextLength = () => 60;
  }

  return () => {
    if (!origCSSStyleSheet) {
      delete g.CSSStyleSheet;
    } else {
      g.CSSStyleSheet = origCSSStyleSheet;
    }
    if (typeof SVGElement !== "undefined") {
      svgProto.getBBox = origGetBBox;
      svgProto.getComputedTextLength = origGetComputedTextLength;
    }
  };
}

