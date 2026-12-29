/**
 * Pure client-side Mermaid v12 SVG connection highlighting and full-page zoom helpers
 * (DEC-PORTAL-C4-FULLPAGE-AND-CONNECTION-FOCUS, INV-PORTAL-C4-FULLPAGE-AND-CONNECTION-HIGHLIGHT).
 *
 * Operates strictly on post-render SVG DOM under Mermaid `securityLevel: "strict"`, matching
 * nodes and edges against known Mermaid diagram node IDs so underscore-containing Eidos IDs
 * (`CNT_EIDOS_CLI`, `mod_CMP_PORTAL_ASSETS`, `peer_CNT_EIDOS_CORE`, `PER_*`, `EXT_*`) are
 * never mis-split.
 */

export type HighlightDirection = "all" | "incoming" | "outgoing";

function splitMermaidLineStatements(line: string): string[] {
  const parts: string[] = [];
  let cur = "";
  let inQuote = false;
  let inPipe = false;
  let bracketDepth = 0;
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i];
    if (inQuote) {
      cur += ch;
      if (ch === '"') {
        inQuote = false;
      }
      continue;
    }
    if (ch === '"') {
      inQuote = true;
      cur += ch;
    } else if (ch === "|" && bracketDepth === 0) {
      inPipe = !inPipe;
      cur += ch;
    } else if (ch === "[" || ch === "(" || ch === "{") {
      bracketDepth += 1;
      cur += ch;
    } else if (ch === "]" || ch === ")" || ch === "}") {
      if (bracketDepth > 0) bracketDepth -= 1;
      cur += ch;
    } else if (ch === ";") {
      const inLabel = bracketDepth > 0 || inPipe;
      const isHtmlEntity = inLabel && /&(?:[A-Za-z][A-Za-z0-9]*|#[0-9]+|#x[0-9a-fA-F]+)$/.test(cur);
      const isMermaidNumEntity =
        inLabel &&
        /#[0-9]+$/.test(cur) &&
        !/^\s*(?:style|classDef|linkStyle)\b/i.test(cur) &&
        !/(?:fill|stroke|color|background)\s*:\s*#[0-9]+$/i.test(cur);
      if (isHtmlEntity || isMermaidNumEntity) {
        cur += ch;
      } else {
        parts.push(cur);
        cur = "";
        inPipe = false;
        bracketDepth = 0;
      }
    } else {
      cur += ch;
    }
  }
  parts.push(cur);
  return parts;
}

export interface ParsedMermaidEdge {
  source: string;
  target: string;
  label?: string;
}

export interface ParsedMermaidDiagram {
  edges: ParsedMermaidEdge[];
  nodeIds: Set<string>;
}

export interface C4ConnectionHighlightOptions {
  selectedNodeId: string | null;
  direction: HighlightDirection;
  parsedEdges: ParsedMermaidEdge[];
  knownNodeIds: Set<string>;
}

export interface C4ConnectionHighlightResult {
  selectedNodeId: string | null;
  incomingCount: number;
  outgoingCount: number;
  incomingNodeIds: string[];
  outgoingNodeIds: string[];
  connectedNodeIds: string[];
}

export interface Size2D {
  width: number;
  height: number;
}

const MERMAID_KEYWORD_RE =
  /^(?:graph|flowchart|subgraph|end|direction|classDef|class|style|linkStyle|click|accTitle|accDescr)\b/i;

// Allow hyphens inside node IDs (e.g. `CNT-API-1`, `L-CACHE`) without consuming Mermaid edge operators
// (`-->`, `-- text -->`, `-.->`, `-. text .->`) when no whitespace separates the node ID from the operator.
const NODE_ID_PATTERN = "[A-Za-z_](?:[A-Za-z0-9_]|-(?![-.>]))*";

const NODE_ID_RE = new RegExp(`^(${NODE_ID_PATTERN})`);
const CLASS_SUFFIX_RE = new RegExp(`^:::${NODE_ID_PATTERN}`);

// Matches a directed Mermaid flowchart edge operator starting at index 0:
//   --> , -->|label| , -->|"label | with pipe"| , -- "label" --> , -- label --> ,
//   ==> , ==>|label| , == "label" ==> , -.-> , -.->|label| , -. "label" .->
const EDGE_OP_RE =
  /^(?:--\s*(?:"([^"]*)"|([^>-]+?))\s*-->|==\s*(?:"([^"]*)"|([^>=]+?))\s*==>|-\.\s*(?:"([^"]*)"|([^>.]+?))\s*\.->|(?:-->|==>|-.->)(?:\s*\|\s*(?:"([^"]*)"|([^|]*))\s*\|)?)/;

function consumeNodeToken(
  stmt: string,
  startPos: number
): { id: string; hasShape: boolean; nextPos: number } | null {
  let pos = startPos;
  while (pos < stmt.length && /\s/.test(stmt[pos])) pos += 1;
  const idMatch = NODE_ID_RE.exec(stmt.slice(pos));
  if (!idMatch) return null;
  const id = idMatch[1];
  pos += id.length;

  let afterWs = pos;
  while (afterWs < stmt.length && /\s/.test(stmt[afterWs])) afterWs += 1;

  let hasShape = false;
  const openCh = stmt[afterWs];
  if (openCh === "[" || openCh === "(" || openCh === "{") {
    const closeMap: Record<string, string> = { "[": "]", "(": ")", "{": "}" };
    const stack: string[] = [closeMap[openCh]];
    let i = afterWs + 1;
    let inQuote = false;
    while (i < stmt.length && stack.length > 0) {
      const ch = stmt[i];
      if (inQuote) {
        if (ch === '"') inQuote = false;
        i += 1;
        continue;
      }
      if (ch === '"') {
        inQuote = true;
      } else if (ch === "[" || ch === "(" || ch === "{") {
        // Only push nested opening delimiters immediately after an opener (e.g. `[[`, `([`, `((`, `{{`, `[(`)
        if (i === afterWs + 1 || stmt[i - 1] === "[" || stmt[i - 1] === "(" || stmt[i - 1] === "{") {
          stack.push(closeMap[ch]);
        }
      } else if (ch === stack[stack.length - 1]) {
        stack.pop();
      }
      i += 1;
    }
    if (stack.length === 0) {
      hasShape = true;
      pos = i;
    }
  }

  const clsMatch = CLASS_SUFFIX_RE.exec(stmt.slice(pos));
  if (clsMatch) {
    pos += clsMatch[0].length;
  }

  return { id, hasShape, nextPos: pos };
}

/**
 * Parse directed Mermaid flowchart edges (`-->`, `==>`, `-.->`, including chained edges) and declared node IDs from source.
 */
export function parseMermaidEdges(source: string): ParsedMermaidDiagram {
  const edges: ParsedMermaidEdge[] = [];
  const nodeIds = new Set<string>();
  if (!source) return { edges, nodeIds };

  const lines = source.split(/\r?\n/);
  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (!trimmed || trimmed.startsWith("%%")) continue;

    // Support semicolon-separated statements on a single line (quote- and entity-aware) BEFORE keyword skipping
    const statements = splitMermaidLineStatements(trimmed)
      .map((s) => s.trim())
      .filter(Boolean);
    for (const stmt of statements) {
      if (MERMAID_KEYWORD_RE.test(stmt)) continue;

      const first = consumeNodeToken(stmt, 0);
      if (!first) continue;

      let prevId = first.id;
      let pos = first.nextPos;
      let foundEdge = false;

      while (pos < stmt.length) {
        while (pos < stmt.length && /\s/.test(stmt[pos])) pos += 1;
        const opMatch = EDGE_OP_RE.exec(stmt.slice(pos));
        if (!opMatch) break;
        pos += opMatch[0].length;
        const nextNode = consumeNodeToken(stmt, pos);
        if (!nextNode) break;
        const rawLabel =
          opMatch[1] ??
          opMatch[2] ??
          opMatch[3] ??
          opMatch[4] ??
          opMatch[5] ??
          opMatch[6] ??
          opMatch[7] ??
          opMatch[8];
        const label = rawLabel ? rawLabel.trim().replace(/^"(.*)"$/, "$1") : undefined;
        nodeIds.add(prevId);
        nodeIds.add(nextNode.id);
        edges.push({ source: prevId, target: nextNode.id, ...(label ? { label } : {}) });
        prevId = nextNode.id;
        pos = nextNode.nextPos;
        foundEdge = true;
      }

      if (!foundEdge && first.hasShape) {
        nodeIds.add(first.id);
      }
    }
  }

  return { edges, nodeIds };
}

/**
 * Resolve the canonical Mermaid diagram node ID from a rendered SVG `g.node` element without
 * breaking on underscores inside Eidos node IDs (e.g. `flowchart-mod_CMP_PORTAL_ASSETS-14`).
 */
export function resolveSvgNodeId(nodeEl: Element, knownNodeIds: Set<string>): string | null {
  const dataId = (nodeEl.getAttribute("data-id") || "").trim();
  if (dataId && (knownNodeIds.size === 0 || knownNodeIds.has(dataId))) {
    return dataId;
  }

  const rawId = (nodeEl.getAttribute("id") || "").trim();
  if (rawId) {
    if (knownNodeIds.has(rawId)) {
      return rawId;
    }
    // Strip Mermaid v11/v12 prefix `<uniqueId>-flowchart-` or `flowchart-` and trailing instance suffix `-<digits>`
    const stripped = rawId.replace(/^(?:flowchart-|.*?-flowchart-)/, "").replace(/-\d+$/, "");
    if (stripped && (knownNodeIds.size === 0 || knownNodeIds.has(stripped))) {
      return stripped;
    }
    // Longest known node ID boundary match fallback
    const candidates = Array.from(knownNodeIds).sort((a, b) => b.length - a.length);
    for (const candidate of candidates) {
      if (
        rawId === candidate ||
        rawId.startsWith(`${candidate}-`) ||
        rawId.includes(`-${candidate}-`) ||
        rawId.endsWith(`-${candidate}`)
      ) {
        return candidate;
      }
    }
    if (stripped) return stripped;
  }

  if (dataId) return dataId;
  return null;
}

/**
 * Resolve `(source, target)` Mermaid node IDs for an SVG edge path without naive `split("_")`.
 * Handles Mermaid v12 `data-id="L_<src>_<dst>_<idx>"` / `id="L_<src>_<dst>_<idx>"`,
 * `LS-<src>`/`LE-<dst>` class pairs, and deterministic parsed-edge-order fallback.
 */
export function matchSvgEdgeEndpoints(
  edgeEl: Element,
  knownNodeIds: Set<string>,
  parsedEdges: ParsedMermaidEdge[],
  edgeIndex: number
): { source: string; target: string } | null {
  // 1. Mermaid LS-<src> / LE-<dst> classes (present in several Mermaid flowchart versions)
  const classList = Array.from(edgeEl.classList || []);
  const lsClass = classList.find((c) => c.startsWith("LS-"));
  const leClass = classList.find((c) => c.startsWith("LE-"));
  if (lsClass && leClass) {
    const src = lsClass.slice(3);
    const dst = leClass.slice(3);
    if (
      src &&
      dst &&
      (knownNodeIds.size === 0 || (knownNodeIds.has(src) && knownNodeIds.has(dst)))
    ) {
      return { source: src, target: dst };
    }
  }

  // 2. Mermaid v12 `data-id` / `id`: `L_<src>_<dst>_<n>`, `L-<src>-<dst>-<n>`, or `<uniqueId>-L[_-]<src>[_-]<dst>[_-]<n>`
  const rawId = (edgeEl.getAttribute("data-id") || edgeEl.getAttribute("id") || "").trim();
  const suffixStripped = rawId.replace(/[_-]\d+$/, "");
  if (suffixStripped !== rawId) {
    const sortedKnown = Array.from(knownNodeIds).sort((a, b) => b.length - a.length);
    const candidateBodies: Array<{ sep: string; body: string }> = [];
    if (suffixStripped.startsWith("L_") || suffixStripped.startsWith("L-")) {
      candidateBodies.push({ sep: suffixStripped[1], body: suffixStripped.slice(2) });
    }
    const markerRe = /-(L[_-])/g;
    let markerMatch: RegExpExecArray | null;
    while ((markerMatch = markerRe.exec(suffixStripped)) !== null) {
      const sep = markerMatch[1][1];
      const body = suffixStripped.slice(markerMatch.index + markerMatch[0].length);
      if (body) {
        candidateBodies.push({ sep, body });
      }
    }
    for (const { sep, body } of candidateBodies) {
      const matches: Array<{ source: string; target: string }> = [];
      for (const src of sortedKnown) {
        const prefix = `${src}${sep}`;
        if (body.startsWith(prefix)) {
          const dst = body.slice(prefix.length);
          if (knownNodeIds.has(dst)) {
            matches.push({ source: src, target: dst });
          }
        }
      }
      if (matches.length === 1) {
        return matches[0];
      }
      if (matches.length > 1) {
        const declared = matches.find((m) =>
          parsedEdges.some((pe) => pe.source === m.source && pe.target === m.target)
        );
        return declared ?? matches[0];
      }
    }
  }

  // 3. Deterministic parsed-edge-order fallback
  if (edgeIndex >= 0 && edgeIndex < parsedEdges.length) {
    const pe = parsedEdges[edgeIndex];
    return { source: pe.source, target: pe.target };
  }

  return null;
}

const C4_HIGHLIGHT_CLASSES = [
  "c4-node-selected",
  "c4-node-connected",
  "c4-node-incoming",
  "c4-node-outgoing",
  "c4-node-dimmed",
  "c4-edge-incoming",
  "c4-edge-outgoing",
  "c4-edge-dimmed",
  "c4-edge-label-connected",
  "c4-edge-label-dimmed",
  "blast-radius-target",
  "blast-radius-1-hop",
  "blast-radius-2-hop",
  "blast-radius-dimmed",
];

function queryEdgePaths(svgRoot: Element): Element[] {
  const seen = new Set<Element>();
  const ordered: Element[] = [];
  svgRoot
    .querySelectorAll('path[data-edge="true"], .edgePaths path.flowchart-link, path.flowchart-link')
    .forEach((el) => {
      if (!seen.has(el)) {
        seen.add(el);
        ordered.push(el);
      }
    });
  return ordered;
}

function queryEdgeLabels(svgRoot: Element): Element[] {
  const seen = new Set<Element>();
  const ordered: Element[] = [];
  svgRoot.querySelectorAll(".edgeLabels > g.edgeLabel, g.edgeLabel").forEach((el) => {
    if (!seen.has(el) && !el.parentElement?.closest("g.edgeLabel")) {
      seen.add(el);
      ordered.push(el);
    }
  });
  return ordered;
}

function resolveEdgeLabelDataId(labelEl: Element): string {
  return (
    labelEl.getAttribute("data-id") ||
    labelEl.querySelector("g.label[data-id]")?.getAttribute("data-id") ||
    labelEl.querySelector("[data-id]")?.getAttribute("data-id") ||
    ""
  ).trim();
}

function buildEdgeStateByDataId<T extends string>(
  edgePaths: Element[],
  edgeStates: T[]
): Map<string, T> {
  const map = new Map<string, T>();
  edgePaths.forEach((edgeEl, idx) => {
    const state = edgeStates[idx];
    const dataId = (edgeEl.getAttribute("data-id") || "").trim();
    const rawId = (edgeEl.getAttribute("id") || "").trim();
    if (dataId) map.set(dataId, state);
    if (rawId && rawId !== dataId) map.set(rawId, state);
  });
  return map;
}

/**
 * Restore all prior C4 connection-highlight and Blast Radius classes, attributes, and inline
 * shape styles cleanly so switching modes never corrupts `data-orig-*` snapshots.
 */
export function restoreC4SvgStyles(svgRoot: Element | null): void {
  if (!svgRoot) return;

  const styledNodes = svgRoot.querySelectorAll(
    '.node, [data-c4-entity], [data-c4-highlight], [data-blast-hop], path[data-edge="true"], .edgePaths path.flowchart-link, path.flowchart-link, .edgeLabels > g.edgeLabel, g.edgeLabel, [data-c4-edge-state]'
  );

  styledNodes.forEach((node) => {
    const el = node as HTMLElement | SVGElement;
    el.classList.remove(...C4_HIGHLIGHT_CLASSES);
    el.removeAttribute("data-c4-highlight");
    el.removeAttribute("data-c4-edge-state");
    el.removeAttribute("data-blast-hop");
    el.style.opacity = "";
    el.style.filter = "";

    const shape = el.querySelector<SVGElement>("rect, polygon, path, circle");
    if (shape) {
      const origStroke = shape.getAttribute("data-orig-stroke");
      const origStrokeW = shape.getAttribute("data-orig-stroke-width");
      const origDash = shape.getAttribute("data-orig-dasharray");
      if (origStroke !== null) {
        shape.style.stroke = origStroke;
        shape.removeAttribute("data-orig-stroke");
      }
      if (origStrokeW !== null) {
        shape.style.strokeWidth = origStrokeW;
        shape.removeAttribute("data-orig-stroke-width");
      }
      if (origDash !== null) {
        shape.style.strokeDasharray = origDash;
        shape.removeAttribute("data-orig-dasharray");
      }
    }
  });
}

/**
 * Apply interactive component-and-connection highlighting across all nodes, edge paths, and
 * `.edgeLabel` elements in a rendered Mermaid v12 SVG.
 */
export function applyC4ConnectionHighlight(
  svgRoot: Element | null,
  options: C4ConnectionHighlightOptions
): C4ConnectionHighlightResult {
  restoreC4SvgStyles(svgRoot);

  const empty: C4ConnectionHighlightResult = {
    selectedNodeId: null,
    incomingCount: 0,
    outgoingCount: 0,
    incomingNodeIds: [],
    outgoingNodeIds: [],
    connectedNodeIds: [],
  };

  const { selectedNodeId, direction, parsedEdges, knownNodeIds } = options;
  if (!svgRoot || !selectedNodeId) {
    return empty;
  }

  // Augment known node IDs with any rendered SVG node IDs so matching is exhaustive
  const effectiveNodeIds = new Set<string>(knownNodeIds);
  const nodeEls = Array.from(svgRoot.querySelectorAll("g.node, .node"));
  const resolvedNodeMap = new Map<Element, string>();
  nodeEls.forEach((nodeEl) => {
    const nid = resolveSvgNodeId(nodeEl, effectiveNodeIds);
    if (nid) {
      effectiveNodeIds.add(nid);
      resolvedNodeMap.set(nodeEl, nid);
    }
  });

  // Collect edge relationships from both parsed source edges and rendered SVG edges
  const incomingNodes = new Set<string>();
  const outgoingNodes = new Set<string>();

  parsedEdges.forEach((edge) => {
    if (edge.target === selectedNodeId && edge.source !== selectedNodeId) {
      incomingNodes.add(edge.source);
    }
    if (edge.source === selectedNodeId && edge.target !== selectedNodeId) {
      outgoingNodes.add(edge.target);
    }
  });

  const edgePaths = queryEdgePaths(svgRoot);
  const edgeEndpoints = edgePaths.map((edgeEl, idx) =>
    matchSvgEdgeEndpoints(edgeEl, effectiveNodeIds, parsedEdges, idx)
  );

  edgeEndpoints.forEach((ep) => {
    if (!ep) return;
    if (ep.target === selectedNodeId && ep.source !== selectedNodeId) {
      incomingNodes.add(ep.source);
    }
    if (ep.source === selectedNodeId && ep.target !== selectedNodeId) {
      outgoingNodes.add(ep.target);
    }
  });

  const includeIncoming = direction === "all" || direction === "incoming";
  const includeOutgoing = direction === "all" || direction === "outgoing";

  const activeIncomingNodes = includeIncoming ? incomingNodes : new Set<string>();
  const activeOutgoingNodes = includeOutgoing ? outgoingNodes : new Set<string>();

  // 1. Style nodes
  nodeEls.forEach((nodeEl) => {
    const nid = resolvedNodeMap.get(nodeEl) ?? resolveSvgNodeId(nodeEl, effectiveNodeIds);
    if (nid === selectedNodeId) {
      nodeEl.setAttribute("data-c4-highlight", "selected");
      nodeEl.classList.add("c4-node-selected");
      return;
    }

    const isIn = Boolean(nid && activeIncomingNodes.has(nid));
    const isOut = Boolean(nid && activeOutgoingNodes.has(nid));

    if (isIn && isOut) {
      nodeEl.setAttribute("data-c4-highlight", "connected");
      nodeEl.classList.add("c4-node-connected");
    } else if (isIn) {
      nodeEl.setAttribute("data-c4-highlight", "incoming");
      nodeEl.classList.add("c4-node-connected", "c4-node-incoming");
    } else if (isOut) {
      nodeEl.setAttribute("data-c4-highlight", "outgoing");
      nodeEl.classList.add("c4-node-connected", "c4-node-outgoing");
    } else {
      nodeEl.setAttribute("data-c4-highlight", "dimmed");
      nodeEl.classList.add("c4-node-dimmed");
    }
  });

  // 2. Style edge paths & record active state by index for edge labels
  const edgeStates: Array<"incoming" | "outgoing" | "dimmed"> = [];
  edgePaths.forEach((edgeEl, idx) => {
    const ep = edgeEndpoints[idx];
    let state: "incoming" | "outgoing" | "dimmed" = "dimmed";
    if (ep) {
      if (includeOutgoing && ep.source === selectedNodeId) {
        state = "outgoing";
      } else if (includeIncoming && ep.target === selectedNodeId) {
        state = "incoming";
      }
    }
    edgeStates.push(state);
    edgeEl.setAttribute("data-c4-edge-state", state);
    if (state === "incoming") {
      edgeEl.classList.add("c4-edge-incoming");
    } else if (state === "outgoing") {
      edgeEl.classList.add("c4-edge-outgoing");
    } else {
      edgeEl.classList.add("c4-edge-dimmed");
    }
  });

  // 3. Style edge labels matching edge data-id (including Mermaid v12 child g.label[data-id]) or edge order
  const edgeLabels = queryEdgeLabels(svgRoot);
  const edgeStateByDataId = buildEdgeStateByDataId(edgePaths, edgeStates);

  edgeLabels.forEach((labelEl, idx) => {
    const labelDataId = resolveEdgeLabelDataId(labelEl);
    const state =
      (labelDataId && edgeStateByDataId.get(labelDataId)) ||
      edgeStates[idx] ||
      "dimmed";
    labelEl.setAttribute("data-c4-edge-state", state);
    if (state === "dimmed") {
      labelEl.classList.add("c4-edge-label-dimmed");
    } else {
      labelEl.classList.add("c4-edge-label-connected");
    }
  });

  const connectedSet = new Set<string>([...activeIncomingNodes, ...activeOutgoingNodes]);

  return {
    selectedNodeId,
    incomingCount: incomingNodes.size,
    outgoingCount: outgoingNodes.size,
    incomingNodeIds: Array.from(incomingNodes),
    outgoingNodeIds: Array.from(outgoingNodes),
    connectedNodeIds: Array.from(connectedSet),
  };
}

/**
 * Shared edge-highlighting helper for Blast Radius simulation: highlights edges connecting two
 * impacted nodes and dims unrelated edges and edge labels.
 */
export function applyC4BlastRadiusEdges(
  svgRoot: Element | null,
  options: {
    impactedNodeIds: Set<string>;
    parsedEdges: ParsedMermaidEdge[];
    knownNodeIds: Set<string>;
  }
): void {
  if (!svgRoot) return;
  const { impactedNodeIds, parsedEdges, knownNodeIds } = options;
  const edgePaths = queryEdgePaths(svgRoot);
  const edgeStates: Array<"outgoing" | "dimmed"> = [];

  edgePaths.forEach((edgeEl, idx) => {
    const ep = matchSvgEdgeEndpoints(edgeEl, knownNodeIds, parsedEdges, idx);
    const active = Boolean(ep && impactedNodeIds.has(ep.source) && impactedNodeIds.has(ep.target));
    const state: "outgoing" | "dimmed" = active ? "outgoing" : "dimmed";
    edgeStates.push(state);
    edgeEl.setAttribute("data-c4-edge-state", state);
    if (active) {
      edgeEl.classList.add("c4-edge-outgoing");
    } else {
      edgeEl.classList.add("c4-edge-dimmed");
    }
  });

  const edgeLabels = queryEdgeLabels(svgRoot);
  const edgeStateByDataId = buildEdgeStateByDataId(edgePaths, edgeStates);
  edgeLabels.forEach((labelEl, idx) => {
    const labelDataId = resolveEdgeLabelDataId(labelEl);
    const state =
      (labelDataId && edgeStateByDataId.get(labelDataId)) ||
      edgeStates[idx] ||
      "dimmed";
    labelEl.setAttribute("data-c4-edge-state", state);
    if (state === "dimmed") {
      labelEl.classList.add("c4-edge-label-dimmed");
    } else {
      labelEl.classList.add("c4-edge-label-connected");
    }
  });
}

/**
 * Compute the readable zoomed-in entry scale when entering Full-Page C4 Diagram mode:
 * always `>= 1.0x` (never shrinking into unreadable 40% text) and capped at `1.5x`.
 */
export function computeFullPageZoom(svgSize: Size2D, viewportSize: Size2D): number {
  if (
    !Number.isFinite(svgSize.width) ||
    !Number.isFinite(svgSize.height) ||
    svgSize.width <= 0 ||
    svgSize.height <= 0 ||
    !Number.isFinite(viewportSize.width) ||
    !Number.isFinite(viewportSize.height) ||
    viewportSize.width <= 0 ||
    viewportSize.height <= 0
  ) {
    return 1.15;
  }

  const usableWidth = Math.max(200, viewportSize.width - 96);
  const usableHeight = Math.max(200, viewportSize.height - 140);
  const optimalScale = Math.min(usableWidth / svgSize.width, usableHeight / svgSize.height);
  return Number(Math.min(1.5, Math.max(optimalScale, 1.0)).toFixed(2));
}

export interface RectBox2D {
  x: number;
  y: number;
  width: number;
  height: number;
}

interface AffineMatrix2D {
  a: number;
  b: number;
  c: number;
  d: number;
  e: number;
  f: number;
}

const IDENTITY_MATRIX: AffineMatrix2D = { a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 };

function multiplyAffine(m1: AffineMatrix2D, m2: AffineMatrix2D): AffineMatrix2D {
  return {
    a: m1.a * m2.a + m1.c * m2.b,
    b: m1.b * m2.a + m1.d * m2.b,
    c: m1.a * m2.c + m1.c * m2.d,
    d: m1.b * m2.c + m1.d * m2.d,
    e: m1.a * m2.e + m1.c * m2.f + m1.e,
    f: m1.b * m2.e + m1.d * m2.f + m1.f,
  };
}

function invertAffine(m: AffineMatrix2D): AffineMatrix2D | null {
  const det = m.a * m.d - m.b * m.c;
  if (!Number.isFinite(det) || Math.abs(det) < 1e-9) {
    return null;
  }
  return {
    a: m.d / det,
    b: -m.b / det,
    c: -m.c / det,
    d: m.a / det,
    e: (m.c * m.f - m.d * m.e) / det,
    f: (m.b * m.e - m.a * m.f) / det,
  };
}

function isFiniteAffine(m: unknown): m is AffineMatrix2D {
  if (!m || typeof m !== "object") return false;
  const candidate = m as Record<string, unknown>;
  return (
    typeof candidate.a === "number" &&
    typeof candidate.b === "number" &&
    typeof candidate.c === "number" &&
    typeof candidate.d === "number" &&
    typeof candidate.e === "number" &&
    typeof candidate.f === "number" &&
    Number.isFinite(candidate.a) &&
    Number.isFinite(candidate.b) &&
    Number.isFinite(candidate.c) &&
    Number.isFinite(candidate.d) &&
    Number.isFinite(candidate.e) &&
    Number.isFinite(candidate.f)
  );
}

function parseSvgTransformAttribute(raw: string | null | undefined): AffineMatrix2D {
  if (!raw || !raw.trim()) return IDENTITY_MATRIX;
  let result = IDENTITY_MATRIX;
  const fnRe = /([a-zA-Z]+)\s*\(([^)]*)\)/g;
  let match: RegExpExecArray | null;
  while ((match = fnRe.exec(raw)) !== null) {
    const op = match[1].toLowerCase();
    const nums = match[2]
      .trim()
      .split(/[\s,]+/)
      .filter(Boolean)
      .map((tok) => Number.parseFloat(tok));
    if (nums.some((n) => !Number.isFinite(n))) continue;

    if (op === "translate" && nums.length >= 1) {
      result = multiplyAffine(result, {
        a: 1,
        b: 0,
        c: 0,
        d: 1,
        e: nums[0],
        f: nums[1] ?? 0,
      });
    } else if (op === "translatex" && nums.length >= 1) {
      result = multiplyAffine(result, { a: 1, b: 0, c: 0, d: 1, e: nums[0], f: 0 });
    } else if (op === "translatey" && nums.length >= 1) {
      result = multiplyAffine(result, { a: 1, b: 0, c: 0, d: 1, e: 0, f: nums[0] });
    } else if (op === "scale" && nums.length >= 1) {
      const sx = nums[0];
      const sy = nums[1] ?? sx;
      result = multiplyAffine(result, { a: sx, b: 0, c: 0, d: sy, e: 0, f: 0 });
    } else if (op === "matrix" && nums.length >= 6) {
      result = multiplyAffine(result, {
        a: nums[0],
        b: nums[1],
        c: nums[2],
        d: nums[3],
        e: nums[4],
        f: nums[5],
      });
    } else if (op === "rotate" && nums.length >= 1) {
      const rad = (nums[0] * Math.PI) / 180;
      const cos = Math.cos(rad);
      const sin = Math.sin(rad);
      const rot: AffineMatrix2D = { a: cos, b: sin, c: -sin, d: cos, e: 0, f: 0 };
      if (nums.length >= 3) {
        const cx = nums[1];
        const cy = nums[2];
        result = multiplyAffine(
          result,
          multiplyAffine(
            { a: 1, b: 0, c: 0, d: 1, e: cx, f: cy },
            multiplyAffine(rot, { a: 1, b: 0, c: 0, d: 1, e: -cx, f: -cy })
          )
        );
      } else {
        result = multiplyAffine(result, rot);
      }
    } else if (op === "skewx" && nums.length >= 1) {
      const tan = Math.tan((nums[0] * Math.PI) / 180);
      result = multiplyAffine(result, { a: 1, b: 0, c: tan, d: 1, e: 0, f: 0 });
    } else if (op === "skewy" && nums.length >= 1) {
      const tan = Math.tan((nums[0] * Math.PI) / 180);
      result = multiplyAffine(result, { a: 1, b: tan, c: 0, d: 1, e: 0, f: 0 });
    }
  }
  return result;
}

function getSvgViewBoxOrigin(svgEl: SVGSVGElement): { x: number; y: number } {
  const vbAttr = svgEl.getAttribute("viewBox");
  if (vbAttr) {
    const parts = vbAttr
      .trim()
      .split(/[\s,]+/)
      .map(Number);
    if (parts.length >= 4 && Number.isFinite(parts[0]) && Number.isFinite(parts[1])) {
      return { x: parts[0], y: parts[1] };
    }
  }
  const bv = svgEl.viewBox?.baseVal;
  if (bv && Number.isFinite(bv.x) && Number.isFinite(bv.y)) {
    return { x: bv.x, y: bv.y };
  }
  return { x: 0, y: 0 };
}

function getElementToSvgMatrix(svgEl: SVGSVGElement, nodeEl: Element): AffineMatrix2D {
  const gfx = nodeEl as Partial<SVGGraphicsElement>;

  // 1. Prefer native getScreenCTM() / getCTM() in real browsers (cancels CSS zoom/pan & viewBox)
  for (const getter of ["getScreenCTM", "getCTM"] as const) {
    try {
      const svgFn = svgEl[getter];
      const nodeFn = gfx[getter];
      if (typeof svgFn === "function" && typeof nodeFn === "function") {
        const svgCtm = svgFn.call(svgEl);
        const nodeCtm = nodeFn.call(gfx);
        if (isFiniteAffine(svgCtm) && isFiniteAffine(nodeCtm)) {
          const invSvg = invertAffine(svgCtm);
          if (invSvg) {
            return multiplyAffine(invSvg, nodeCtm);
          }
        }
      }
    } catch {
      // Fall through to attribute-based matrix composition
    }
  }

  // 2. Fallback for jsdom / detached SVGs: compose ancestor `transform` attributes up to svgEl
  const chain: Element[] = [];
  let cur: Element | null = nodeEl;
  while (cur && cur !== svgEl) {
    chain.push(cur);
    cur = cur.parentElement;
  }
  chain.reverse();

  let matrix = IDENTITY_MATRIX;
  for (const el of chain) {
    const attrTransform = el.getAttribute("transform");
    if (attrTransform) {
      matrix = multiplyAffine(matrix, parseSvgTransformAttribute(attrTransform));
    } else {
      const styleTransform = (el as HTMLElement | SVGElement).style?.transform;
      if (styleTransform && styleTransform !== "none") {
        matrix = multiplyAffine(matrix, parseSvgTransformAttribute(styleTransform));
      }
    }
  }
  return matrix;
}

/**
 * Compute an SVG node's bounding box in SVG root viewBox-relative coordinates
 * (`[0..svgWidth, 0..svgHeight]`), accounting for `transform="translate(x, y)"`, ancestor group
 * transforms, and non-zero `viewBox` `(minX, minY)` origins.
 */
export function getSvgNodeBoxInRootSpace(
  svgEl: SVGSVGElement | null | undefined,
  nodeEl: Element | null | undefined
): RectBox2D | null {
  if (!svgEl || !nodeEl) return null;

  const gfx = nodeEl as Partial<SVGGraphicsElement>;
  let localBox: RectBox2D | null = null;
  if (typeof gfx.getBBox === "function") {
    try {
      const bbox = gfx.getBBox();
      if (
        bbox &&
        Number.isFinite(bbox.x) &&
        Number.isFinite(bbox.y) &&
        Number.isFinite(bbox.width) &&
        Number.isFinite(bbox.height)
      ) {
        localBox = { x: bbox.x, y: bbox.y, width: bbox.width, height: bbox.height };
      }
    } catch {
      localBox = null;
    }
  }

  // Fallback for jsdom SVGs without mocked getBBox: inspect direct shape geometry attributes
  if (!localBox) {
    const rect = nodeEl.querySelector("rect");
    if (rect) {
      const w = Number.parseFloat(rect.getAttribute("width") || "");
      const h = Number.parseFloat(rect.getAttribute("height") || "");
      if (Number.isFinite(w) && Number.isFinite(h) && w > 0 && h > 0) {
        const rx = Number.parseFloat(rect.getAttribute("x") || "0");
        const ry = Number.parseFloat(rect.getAttribute("y") || "0");
        localBox = {
          x: Number.isFinite(rx) ? rx : 0,
          y: Number.isFinite(ry) ? ry : 0,
          width: w,
          height: h,
        };
      }
    }
  }

  if (!localBox) return null;

  const matrix = getElementToSvgMatrix(svgEl, nodeEl);
  const corners = [
    { x: localBox.x, y: localBox.y },
    { x: localBox.x + localBox.width, y: localBox.y },
    { x: localBox.x, y: localBox.y + localBox.height },
    { x: localBox.x + localBox.width, y: localBox.y + localBox.height },
  ].map((pt) => ({
    x: matrix.a * pt.x + matrix.c * pt.y + matrix.e,
    y: matrix.b * pt.x + matrix.d * pt.y + matrix.f,
  }));

  const minX = Math.min(...corners.map((p) => p.x));
  const maxX = Math.max(...corners.map((p) => p.x));
  const minY = Math.min(...corners.map((p) => p.y));
  const maxY = Math.max(...corners.map((p) => p.y));
  if (![minX, maxX, minY, maxY].every(Number.isFinite)) {
    return null;
  }

  const origin = getSvgViewBoxOrigin(svgEl);
  return {
    x: minX - origin.x,
    y: minY - origin.y,
    width: maxX - minX,
    height: maxY - minY,
  };
}

/**
 * Compute pan offset `{ x, y }` to center a highlighted SVG node box inside the diagram stage.
 */
export function computeCenterPanForNode(
  svgSize: Size2D,
  nodeBox: RectBox2D,
  zoom: number
): { x: number; y: number } {
  if (
    !Number.isFinite(svgSize.width) ||
    !Number.isFinite(svgSize.height) ||
    svgSize.width <= 0 ||
    svgSize.height <= 0 ||
    !Number.isFinite(zoom) ||
    zoom <= 0
  ) {
    return { x: 0, y: 0 };
  }
  const svgCenterX = svgSize.width / 2;
  const svgCenterY = svgSize.height / 2;
  const nodeCenterX = nodeBox.x + nodeBox.width / 2;
  const nodeCenterY = nodeBox.y + nodeBox.height / 2;
  return {
    x: Math.round((svgCenterX - nodeCenterX) * zoom),
    y: Math.round((svgCenterY - nodeCenterY) * zoom),
  };
}

export type HeatmapRiskLevel = "low" | "medium" | "high";

export interface HeatmapScoreInput {
  entity_id: string;
  container_id?: string;
  risk_score: number;
  risk_level?: string;
}

export interface C4HeatmapOverlayOptions {
  enabled: boolean;
  level: 1 | 2 | 3;
  hotspots: HeatmapScoreInput[];
  knownNodeIds: Set<string>;
}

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

export function riskLevelForScore(score: number): HeatmapRiskLevel {
  if (score >= 65) return "high";
  if (score >= 35) return "medium";
  return "low";
}

/**
 * Aggregate component hotspot scores onto parent containers using `max(component.risk_score)`.
 */
export function aggregateContainerRiskScores(
  hotspots: HeatmapScoreInput[]
): Map<string, { score: number; level: HeatmapRiskLevel }> {
  const result = new Map<string, { score: number; level: HeatmapRiskLevel }>();
  for (const h of hotspots || []) {
    const cid = (h.container_id || "").trim();
    if (!cid || !Number.isFinite(h.risk_score)) continue;
    const prev = result.get(cid);
    if (!prev || h.risk_score > prev.score) {
      result.set(cid, {
        score: h.risk_score,
        level: riskLevelForScore(h.risk_score),
      });
    }
  }
  return result;
}

/**
 * Remove C4 heatmap classes and `data-risk-*` attributes orthogonally without touching
 * `data-orig-stroke`, inline shape styles, or Focus Connections / Blast Radius state.
 */
export function clearC4HeatmapOverlay(svgRoot: Element | null): void {
  if (!svgRoot) return;
  svgRoot
    .querySelectorAll(".c4-heatmap-node, [data-risk-level], [data-risk-score]")
    .forEach((node) => {
      node.classList.remove("c4-heatmap-node");
      node.removeAttribute("data-risk-level");
      node.removeAttribute("data-risk-score");
    });
}

/**
 * Apply orthogonal CSS-class C4 risk heatmap styling (`c4-heatmap-node` + `data-risk-level`):
 * - Level 1 (System Context): clears overlay and returns 0.
 * - Level 2 (Containers): aggregates `max(component.risk_score)` onto `CNT_*` nodes.
 * - Level 3 (Components): styles `mod_CMP_*` component nodes directly.
 *
 * Strictly orthogonal to `restoreC4SvgStyles` and `data-orig-stroke`.
 */
export function applyC4HeatmapOverlay(
  svgRoot: Element | null,
  options: C4HeatmapOverlayOptions
): number {
  clearC4HeatmapOverlay(svgRoot);
  const { enabled, level, hotspots, knownNodeIds } = options;
  if (!svgRoot || !enabled || level === 1 || !hotspots || hotspots.length === 0) {
    return 0;
  }

  let styledCount = 0;
  const nodeEls = Array.from(svgRoot.querySelectorAll("g.node, .node"));

  if (level === 2) {
    const containerRisk = aggregateContainerRiskScores(hotspots);
    if (containerRisk.size === 0) return 0;

    const slugToRisk = new Map<string, { score: number; level: HeatmapRiskLevel }>();
    containerRisk.forEach((risk, cid) => {
      slugToRisk.set(cid, risk);
      slugToRisk.set(sanitizeNodeSlug(cid), risk);
    });

    nodeEls.forEach((nodeEl) => {
      const entityAttr = (nodeEl.getAttribute("data-c4-entity") || "").trim();
      const resolvedId = resolveSvgNodeId(nodeEl, knownNodeIds) || "";
      const risk =
        (entityAttr ? slugToRisk.get(entityAttr) : undefined) ??
        (resolvedId ? slugToRisk.get(resolvedId) : undefined);
      if (!risk) return;
      nodeEl.classList.add("c4-heatmap-node");
      nodeEl.setAttribute("data-risk-level", risk.level);
      nodeEl.setAttribute("data-risk-score", String(risk.score));
      styledCount += 1;
    });
    return styledCount;
  }

  // Level 3: direct styling on mod_CMP_* / CMP_* internal component nodes
  const compSlugToRisk = new Map<string, { score: number; level: HeatmapRiskLevel }>();
  for (const h of hotspots) {
    const eid = (h.entity_id || "").trim();
    if (!eid || !Number.isFinite(h.risk_score)) continue;
    const entry = {
      score: h.risk_score,
      level: riskLevelForScore(h.risk_score),
    };
    const slug = sanitizeNodeSlug(eid);
    compSlugToRisk.set(eid, entry);
    compSlugToRisk.set(slug, entry);
    compSlugToRisk.set(`mod_${slug}`, entry);
  }

  nodeEls.forEach((nodeEl) => {
    const entityAttr = (nodeEl.getAttribute("data-c4-entity") || "").trim();
    const resolvedId = resolveSvgNodeId(nodeEl, knownNodeIds) || "";
    if (resolvedId.startsWith("peer_") || resolvedId.startsWith("ctr_")) {
      return;
    }
    const risk =
      (entityAttr ? compSlugToRisk.get(entityAttr) : undefined) ??
      (resolvedId ? compSlugToRisk.get(resolvedId) : undefined);
    if (!risk) return;
    nodeEl.classList.add("c4-heatmap-node");
    nodeEl.setAttribute("data-risk-level", risk.level);
    nodeEl.setAttribute("data-risk-score", String(risk.score));
    styledCount += 1;
  });

  return styledCount;
}
