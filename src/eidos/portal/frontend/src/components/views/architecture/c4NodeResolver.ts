import {
  applyC4BlastRadiusEdges,
  resolveSvgNodeId,
  type ParsedMermaidEdge,
} from "@/lib/c4Highlight";
import {
  formatDisplayTitle,
  humanizeToken,
} from "@/lib/presentation";
import type { PortalData, SpecComponent, SpecContract } from "@/types";

export const getTierStyle = (tierId?: string) => {
  switch (tierId) {
    case "tier_presentation":
      return { bg: "bg-sky-500/15", text: "text-sky-400", border: "border-sky-500/30", dot: "bg-sky-400" };
    case "tier_service":
      return { bg: "bg-amber-500/15", text: "text-amber-400", border: "border-amber-500/30", dot: "bg-amber-400" };
    case "tier_extensibility":
      return { bg: "bg-purple-500/15", text: "text-purple-400", border: "border-purple-500/30", dot: "bg-purple-400" };
    case "tier_core":
      return { bg: "bg-indigo-500/15", text: "text-indigo-400", border: "border-indigo-500/30", dot: "bg-indigo-400" };
    case "tier_persistence":
      return { bg: "bg-teal-500/15", text: "text-teal-400", border: "border-teal-500/30", dot: "bg-teal-400" };
    default:
      return { bg: "bg-slate-500/15", text: "text-slate-400", border: "border-slate-500/30", dot: "bg-slate-400" };
  }
};

const FLOWCHART_MERMAID_RESERVED_IDS = new Set<string>([
  "callback",
  "call",
  "class",
  "classdef",
  "click",
  "default",
  "direction",
  "end",
  "flowchart",
  "graph",
  "href",
  "link",
  "links",
  "linkstyle",
  "style",
  "subgraph",
]);

export function sanitizeNodeSlug(id: string): string {
  const cleaned = String(id ?? "")
    .trim()
    .replace(/[^A-Za-z0-9_]+/g, "_")
    .replace(/^_+|_+$/g, "");
  if (!cleaned) {
    return "node";
  }
  if (/^[0-9]/.test(cleaned) || FLOWCHART_MERMAID_RESERVED_IDS.has(cleaned.toLowerCase())) {
    return `n_${cleaned}`;
  }
  return cleaned;
}

export function extractContainerDepIds(
  list?: Array<string | { container?: string; id?: string; relationship?: string }>
): string[] {
  return (list || [])
    .map((item) => (typeof item === "string" ? item : item?.container || item?.id || ""))
    .filter(Boolean);
}

export type C4ResolvedNodeMatch =
  | { kind: "system"; entityId: string; label: string }
  | { kind: "container"; entityId: string; label: string; component: SpecComponent; isPeer?: boolean }
  | { kind: "contract"; entityId: string; label: string; contract: SpecContract }
  | {
      kind: "subcomponent";
      entityId: string;
      label: string;
      parentContainer: SpecComponent;
      subcomponent: NonNullable<SpecComponent["internal_components"]>[number];
    }
  | { kind: "persona"; entityId: string; label: string };

export const C4_DIAGRAM_NODE_SELECTOR = "g.node, .node, [data-c4-entity]";

export function isExcludedC4Element(el: Element): boolean {
  const tag = el.tagName.toLowerCase();
  return (
    tag === "path" ||
    el.classList.contains("cluster") ||
    el.classList.contains("flowchart-link") ||
    el.classList.contains("edgePath") ||
    el.classList.contains("edgeLabel") ||
    el.getAttribute("data-edge") === "true"
  );
}

export function queryC4DiagramNodes(root: Element): Element[] {
  const seen = new Set<Element>();
  const out: Element[] = [];
  root.querySelectorAll(C4_DIAGRAM_NODE_SELECTOR).forEach((el) => {
    if (!seen.has(el) && !isExcludedC4Element(el)) {
      seen.add(el);
      out.push(el);
    }
  });
  return out;
}

export function extractMermaidNodeCoreId(nid: string): string {
  return (nid || "").trim().replace(/^(?:flowchart-|.*?-flowchart-)/, "").replace(/-\d+$/, "");
}

export function matchesEntityToken(text: string, entityId: string): boolean {
  if (!text || !entityId) return false;
  const escaped = entityId.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`(?<![A-Za-z0-9_-])${escaped}(?![A-Za-z0-9_-])`).test(text);
}

export function isActorOrExternalCoreId(
  coreId: string,
  personas?: Pick<PortalData, "personas">["personas"]
): boolean {
  if (!coreId) return false;
  if (
    coreId === "PER" ||
    coreId.startsWith("PER_") ||
    coreId.startsWith("PER-") ||
    coreId === "EXT" ||
    coreId.startsWith("EXT_") ||
    coreId.startsWith("EXT-") ||
    coreId === "ACTOR_USERS"
  ) {
    return true;
  }
  return Boolean(
    personas?.some((p) => coreId === sanitizeNodeSlug(p.id) || coreId === p.id)
  );
}

/**
 * Resolve a Mermaid node ID or rendered C4 SVG `<g class="node">` element to its governing
 * architecture entity across C4 Levels 1, 2, and 3 (or exact parsed Mermaid node tokens).
 */
export function resolveC4DiagramNode(
  input: { nodeId?: string; text?: string; entityAttr?: string },
  data: Pick<PortalData, "overview" | "components" | "contracts" | "personas">,
  options?: { level?: 1 | 2 | 3; selectedContainerId?: string }
): C4ResolvedNodeMatch | null {
  const nid = input.nodeId || "";
  const coreId = extractMermaidNodeCoreId(nid);
  const text = input.text || "";
  const entityAttr = input.entityAttr || "";
  const sysId = data.overview?.system_id || "SYS";
  const sysTitle = data.overview?.system_title || "";
  const sysSlug = sanitizeNodeSlug(sysId);
  const level = options?.level;
  const selectedContainerId = options?.selectedContainerId || "";

  if (level === 1) {
    if (
      entityAttr === sysId ||
      nid === sysId ||
      coreId === "SYS" ||
      coreId === sysSlug ||
      coreId === sysId
    ) {
      return { kind: "system", entityId: sysId, label: sysTitle || "System" };
    }
    if (isActorOrExternalCoreId(coreId, data.personas)) {
      return null;
    }
    if ((sysId && matchesEntityToken(text, sysId)) || (sysTitle && text.includes(sysTitle))) {
      return { kind: "system", entityId: sysId, label: sysTitle || "System" };
    }
    return null;
  }

  if (level === 2) {
    const components = data.components || [];
    const exactMatch = components.find((c) => {
      const slug = sanitizeNodeSlug(c.id);
      return entityAttr === c.id || nid === c.id || coreId === slug || coreId === c.id;
    });
    if (exactMatch) {
      return {
        kind: "container",
        entityId: exactMatch.id,
        label: formatDisplayTitle(exactMatch.title, exactMatch.id),
        component: exactMatch,
      };
    }
    if (isActorOrExternalCoreId(coreId, data.personas)) {
      return null;
    }
    const tokenMatch = components.find((c) => matchesEntityToken(text, c.id));
    if (tokenMatch) {
      return {
        kind: "container",
        entityId: tokenMatch.id,
        label: formatDisplayTitle(tokenMatch.title, tokenMatch.id),
        component: tokenMatch,
      };
    }
    let bestTitleMatch: SpecComponent | undefined;
    let bestTitleLen = 0;
    for (const c of components) {
      if (c.title && text.includes(c.title) && c.title.length > bestTitleLen) {
        bestTitleMatch = c;
        bestTitleLen = c.title.length;
      }
    }
    if (bestTitleMatch) {
      return {
        kind: "container",
        entityId: bestTitleMatch.id,
        label: formatDisplayTitle(bestTitleMatch.title, bestTitleMatch.id),
        component: bestTitleMatch,
      };
    }
    return null;
  }

  if (level === 3) {
    const components = data.components || [];
    const contracts = data.contracts || [];
    const currentComp = components.find((c) => c.id === selectedContainerId);

    const exactPeer = components.find((c) => {
      const slug = sanitizeNodeSlug(c.id);
      return (
        ((entityAttr === c.id || nid === c.id) && c.id !== selectedContainerId) ||
        coreId === `peer_${slug}`
      );
    });
    if (exactPeer) {
      return {
        kind: "container",
        entityId: exactPeer.id,
        label: formatDisplayTitle(exactPeer.title, exactPeer.id),
        component: exactPeer,
        isPeer: true,
      };
    }

    const exactCtr = contracts.find((ct) => {
      const slug = sanitizeNodeSlug(ct.id);
      return (
        entityAttr === ct.id ||
        nid === ct.id ||
        coreId === `ctr_${slug}` ||
        coreId === slug ||
        coreId === ct.id
      );
    });
    if (exactCtr) {
      return {
        kind: "contract",
        entityId: exactCtr.id,
        label: formatDisplayTitle(exactCtr.title, exactCtr.id),
        contract: exactCtr,
      };
    }

    if (currentComp) {
      const cntSlug = sanitizeNodeSlug(selectedContainerId);
      const exactSub = (currentComp.internal_components || []).find((sub, idx) => {
        const subSlug = sub.id ? sanitizeNodeSlug(sub.id) : "";
        return Boolean(
          (sub.id &&
            (entityAttr === sub.id ||
              nid === sub.id ||
              coreId === `mod_${subSlug}` ||
              coreId === subSlug ||
              coreId === sub.id)) ||
            (selectedContainerId && coreId === `mod_${cntSlug}_${idx}`)
        );
      });
      if (exactSub) {
        return {
          kind: "subcomponent",
          entityId: exactSub.id || "",
          label: formatDisplayTitle(exactSub.title, exactSub.id),
          parentContainer: currentComp,
          subcomponent: exactSub,
        };
      }
    }

    if (!coreId.startsWith("ctr_") && !coreId.startsWith("mod_")) {
      const textPeer = components.find(
        (c) =>
          c.id !== selectedContainerId &&
          matchesEntityToken(text, c.id) &&
          (text.includes("Related Container") || coreId.startsWith("peer_"))
      );
      if (textPeer) {
        return {
          kind: "container",
          entityId: textPeer.id,
          label: formatDisplayTitle(textPeer.title, textPeer.id),
          component: textPeer,
          isPeer: true,
        };
      }
    }

    if (!coreId.startsWith("peer_") && !coreId.startsWith("mod_")) {
      const textCtr = contracts.find((ct) => matchesEntityToken(text, ct.id));
      if (textCtr) {
        return {
          kind: "contract",
          entityId: textCtr.id,
          label: formatDisplayTitle(textCtr.title, textCtr.id),
          contract: textCtr,
        };
      }
    }

    if (currentComp && !coreId.startsWith("peer_") && !coreId.startsWith("ctr_")) {
      const internals = currentComp.internal_components || [];
      const tokenSub = internals.find((sub) => sub.id && matchesEntityToken(text, sub.id));
      if (tokenSub) {
        return {
          kind: "subcomponent",
          entityId: tokenSub.id || "",
          label: formatDisplayTitle(tokenSub.title, tokenSub.id),
          parentContainer: currentComp,
          subcomponent: tokenSub,
        };
      }
      let bestSub: NonNullable<SpecComponent["internal_components"]>[number] | undefined;
      let bestSubLen = 0;
      for (const sub of internals) {
        if (!sub.title) continue;
        const displayTitle = formatDisplayTitle(sub.title, sub.id);
        let matchedLen = 0;
        if (displayTitle && text.includes(displayTitle)) {
          matchedLen = Math.max(matchedLen, displayTitle.length);
        }
        if (text.includes(sub.title)) {
          matchedLen = Math.max(matchedLen, sub.title.length);
        }
        if (matchedLen > bestSubLen) {
          bestSub = sub;
          bestSubLen = matchedLen;
        }
      }
      if (bestSub) {
        return {
          kind: "subcomponent",
          entityId: bestSub.id || "",
          label: formatDisplayTitle(bestSub.title, bestSub.id),
          parentContainer: currentComp,
          subcomponent: bestSub,
        };
      }
    }
    return null;
  }

  if (
    nid === "SYS" ||
    nid === sysSlug ||
    nid === sysId ||
    coreId === "SYS" ||
    coreId === sysSlug ||
    coreId === sysId
  ) {
    return { kind: "system", entityId: sysId, label: sysTitle || "System" };
  }

  const cntMatch = (data.components || []).find((c) => {
    const slug = sanitizeNodeSlug(c.id);
    return (
      nid === slug ||
      nid === c.id ||
      nid === `peer_${slug}` ||
      coreId === slug ||
      coreId === c.id ||
      coreId === `peer_${slug}`
    );
  });
  if (cntMatch) {
    return {
      kind: "container",
      entityId: cntMatch.id,
      label: formatDisplayTitle(cntMatch.title, cntMatch.id),
      component: cntMatch,
      isPeer: nid.startsWith("peer_") || coreId.startsWith("peer_"),
    };
  }

  const ctrMatch = (data.contracts || []).find((ct) => {
    const slug = sanitizeNodeSlug(ct.id);
    return (
      nid === `ctr_${slug}` ||
      nid === slug ||
      nid === ct.id ||
      coreId === `ctr_${slug}` ||
      coreId === slug ||
      coreId === ct.id
    );
  });
  if (ctrMatch) {
    return {
      kind: "contract",
      entityId: ctrMatch.id,
      label: formatDisplayTitle(ctrMatch.title, ctrMatch.id),
      contract: ctrMatch,
    };
  }

  for (const comp of data.components || []) {
    const subMatch = (comp.internal_components || []).find((sub) => {
      if (!sub.id) return false;
      const slug = sanitizeNodeSlug(sub.id);
      return (
        nid === `mod_${slug}` ||
        nid === slug ||
        nid === sub.id ||
        coreId === `mod_${slug}` ||
        coreId === slug ||
        coreId === sub.id
      );
    });
    if (subMatch) {
      return {
        kind: "subcomponent",
        entityId: subMatch.id!,
        label: formatDisplayTitle(subMatch.title, subMatch.id),
        parentContainer: comp,
        subcomponent: subMatch,
      };
    }
  }

  const perMatch = (data.personas || []).find((p) => {
    const slug = sanitizeNodeSlug(p.id);
    return nid === slug || nid === p.id || coreId === slug || coreId === p.id;
  });
  if (perMatch) {
    return {
      kind: "persona",
      entityId: perMatch.id,
      label: formatDisplayTitle(perMatch.title, perMatch.id),
    };
  }

  return null;
}

export interface BlastRadiusReport {
  targetId: string;
  upstream1: string[];
  downstream1: string[];
  upstream2: string[];
  downstream2: string[];
  hop1: Set<string>;
  hop2: Set<string>;
  allImpacted: Set<string>;
}

export function computeBlastRadiusReport(
  blastTargetId: string,
  edges?: PortalData["edges"]
): BlastRadiusReport | null {
  if (!blastTargetId) return null;
  const list = edges || [];
  const upstream1 = new Set<string>();
  const downstream1 = new Set<string>();
  const upstream2 = new Set<string>();
  const downstream2 = new Set<string>();

  list.forEach((e) => {
    if (e.target === blastTargetId && e.source !== blastTargetId) {
      upstream1.add(e.source);
    }
    if (e.source === blastTargetId && e.target !== blastTargetId) {
      downstream1.add(e.target);
    }
  });

  const hop1 = new Set<string>([...upstream1, ...downstream1]);

  list.forEach((e) => {
    if (upstream1.has(e.target) && e.source !== blastTargetId && !hop1.has(e.source)) {
      upstream2.add(e.source);
    }
    if (downstream1.has(e.source) && e.target !== blastTargetId && !hop1.has(e.target)) {
      downstream2.add(e.target);
    }
  });

  const hop2 = new Set<string>([...upstream2, ...downstream2]);
  const allImpacted = new Set<string>([blastTargetId, ...hop1, ...hop2]);

  return {
    targetId: blastTargetId,
    upstream1: Array.from(upstream1),
    downstream1: Array.from(downstream1),
    upstream2: Array.from(upstream2),
    downstream2: Array.from(downstream2),
    hop1,
    hop2,
    allImpacted,
  };
}

export interface HighlightOption {
  nodeId: string;
  label: string;
  entityId?: string;
}

export function buildHighlightOptions(
  nodeIds: Iterable<string>,
  currentDiagramSource: string,
  data: Pick<PortalData, "overview" | "components" | "contracts" | "personas">
): HighlightOption[] {
  const options: HighlightOption[] = [];
  const seen = new Set<string>();

  const decodeBasicHtmlEntities = (raw: string): string =>
    raw
      .replace(/&#x([0-9a-fA-F]+);/g, (_m, hex) => {
        const cp = Number.parseInt(hex, 16);
        return Number.isFinite(cp) && cp >= 0 && cp <= 0x10ffff ? String.fromCodePoint(cp) : _m;
      })
      .replace(/&#([0-9]+);/g, (_m, dec) => {
        const cp = Number.parseInt(dec, 10);
        return Number.isFinite(cp) && cp >= 0 && cp <= 0x10ffff ? String.fromCodePoint(cp) : _m;
      })
      .replace(/&quot;/g, '"')
      .replace(/&apos;/g, "'")
      .replace(/&lt;/g, "<")
      .replace(/&gt;/g, ">")
      .replace(/&amp;/g, "&");

  const extractInlineLabel = (nid: string): string | null => {
    const escaped = nid.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const quotedMatch = new RegExp(
      `(?<![A-Za-z0-9_-])${escaped}(?![A-Za-z0-9_-])\\s*(?:\\[|\\(|\\{)+\\s*"([^"]*)"`,
      "m"
    ).exec(currentDiagramSource);
    const rawBody = quotedMatch
      ? quotedMatch[1]
      : new RegExp(
          `(?<![A-Za-z0-9_-])${escaped}(?![A-Za-z0-9_-])\\s*(?:\\[|\\(|\\{)+\\s*([^"\\]\\)\\}]+)`,
          "m"
        ).exec(currentDiagramSource)?.[1];
    if (!rawBody) return null;
    const firstChunk = rawBody.split(/<br\s*\/?>|\\n|\n/i)[0] ?? "";
    const firstLine = decodeBasicHtmlEntities(firstChunk.replace(/<[^>]+>/g, " "))
      .replace(/\s+/g, " ")
      .trim();
    return firstLine || null;
  };

  const resolveOption = (nid: string): HighlightOption => {
    const matched = resolveC4DiagramNode({ nodeId: nid }, data);
    if (matched) {
      return { nodeId: nid, label: matched.label, entityId: matched.entityId };
    }
    const inlineLabel = extractInlineLabel(nid);
    if (inlineLabel) {
      return { nodeId: nid, label: inlineLabel };
    }
    return {
      nodeId: nid,
      label: humanizeToken(nid.replace(/^(?:CNT|CMP|CTR|PER|EXT|mod|peer|ctr)_/i, "")),
    };
  };

  for (const nid of nodeIds) {
    if (seen.has(nid)) continue;
    seen.add(nid);
    options.push(resolveOption(nid));
  }

  return options.sort((a, b) => a.label.localeCompare(b.label));
}

export function applyBlastRadiusSvgHighlight(
  svgRoot: Element,
  blastRadiusReport: BlastRadiusReport,
  parsedDiagram: { edges: ParsedMermaidEdge[]; nodeIds: Set<string> }
): void {
  const nodes = queryC4DiagramNodes(svgRoot);
  const nodeMatchesEntity = (el: Element, entityId: string): boolean => {
    if (!entityId) return false;
    const explicit = el.getAttribute("data-c4-entity") || "";
    if (explicit === entityId) return true;
    const txt = el.textContent || "";
    const rawId = el.getAttribute("data-id") || el.id || "";
    const coreId = extractMermaidNodeCoreId(rawId);
    const slug = sanitizeNodeSlug(entityId);
    return (
      rawId === entityId ||
      coreId === slug ||
      coreId === entityId ||
      coreId === `peer_${slug}` ||
      coreId === `mod_${slug}` ||
      coreId === `ctr_${slug}` ||
      matchesEntityToken(txt, entityId)
    );
  };

  const impactedMermaidNodeIds = new Set<string>();

  nodes.forEach((n) => {
    const el = n as HTMLElement;
    const shape = el.querySelector<SVGElement>("rect, polygon, path, circle");
    const saveOrigShapeStyle = () => {
      if (!shape) return;
      if (shape.getAttribute("data-orig-stroke") === null) {
        shape.setAttribute("data-orig-stroke", shape.style.stroke || "");
        shape.setAttribute("data-orig-stroke-width", shape.style.strokeWidth || "");
        shape.setAttribute("data-orig-dasharray", shape.style.strokeDasharray || "");
      }
    };

    const isTarget = nodeMatchesEntity(el, blastRadiusReport.targetId);
    let isHop1 = false;
    let isHop2 = false;
    if (!isTarget) {
      blastRadiusReport.hop1.forEach((id) => {
        if (nodeMatchesEntity(el, id)) isHop1 = true;
      });
      if (!isHop1) {
        blastRadiusReport.hop2.forEach((id) => {
          if (nodeMatchesEntity(el, id)) isHop2 = true;
        });
      }
    }

    const resolvedNid = resolveSvgNodeId(el, parsedDiagram.nodeIds);
    if ((isTarget || isHop1 || isHop2) && resolvedNid) {
      impactedMermaidNodeIds.add(resolvedNid);
    }

    if (isTarget) {
      el.classList.add("blast-radius-target");
      el.setAttribute("data-blast-hop", "target");
      el.style.opacity = "1";
      el.style.filter = "drop-shadow(0 0 12px rgba(59, 130, 246, 0.95))";
      saveOrigShapeStyle();
      if (shape) {
        shape.style.stroke = "#3b82f6";
        shape.style.strokeWidth = "3.5px";
        shape.style.strokeDasharray = "";
      }
    } else if (isHop1) {
      el.classList.add("blast-radius-1-hop");
      el.setAttribute("data-blast-hop", "1-hop");
      el.style.opacity = "1";
      el.style.filter = "drop-shadow(0 0 10px rgba(244, 63, 94, 0.88))";
      saveOrigShapeStyle();
      if (shape) {
        shape.style.stroke = "#f43f5e";
        shape.style.strokeWidth = "3px";
        shape.style.strokeDasharray = "";
      }
    } else if (isHop2) {
      el.classList.add("blast-radius-2-hop");
      el.setAttribute("data-blast-hop", "2-hop");
      el.style.opacity = "0.94";
      el.style.filter = "drop-shadow(0 0 7px rgba(245, 158, 11, 0.78))";
      saveOrigShapeStyle();
      if (shape) {
        shape.style.stroke = "#f59e0b";
        shape.style.strokeWidth = "2.5px";
        shape.style.strokeDasharray = "5 3";
      }
    } else {
      el.classList.add("blast-radius-dimmed");
      el.setAttribute("data-blast-hop", "dimmed");
      el.style.opacity = "0.22";
      el.style.filter = "grayscale(0.45)";
    }
  });

  applyC4BlastRadiusEdges(svgRoot, {
    impactedNodeIds: impactedMermaidNodeIds,
    parsedEdges: parsedDiagram.edges,
    knownNodeIds: parsedDiagram.nodeIds,
  });
}
