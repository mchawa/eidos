import { describe, expect, test } from "vitest";
import fc from "fast-check";
import { matchSvgEdgeEndpoints, parseMermaidEdges } from "@/lib/c4Highlight";
import { buildHighlightOptions } from "@/components/views/architecture/c4NodeResolver";
import type { PortalData } from "@/types";

const FC_OPTS = { seed: 20260412, numRuns: 100 } as const;

// Node IDs with letters, digits, underscores, and safe internal hyphens (avoiding `-->` / `-.->`).
const nodeIdArb = fc
  .tuple(
    fc.constantFrom("SVC", "API", "L", "MOD", "DB", "GW"),
    fc.constantFrom("_", "-"),
    fc.stringMatching(/^[A-Z0-9]{1,6}$/),
    fc.option(fc.stringMatching(/^[A-Z0-9]{1,4}$/), { nil: undefined })
  )
  .map(([prefix, sep, mid, tail]) => (tail ? `${prefix}${sep}${mid}${sep}${tail}` : `${prefix}${sep}${mid}`));

const arrowArb = fc.constantFrom("-->", "==>", "-.->");

const labelArb = fc
  .stringMatching(/^[A-Za-z0-9 _.:/+,-]{1,18}$/)
  .filter((s) => s.trim().length > 0);

const EMPTY_DATA: Pick<PortalData, "overview" | "components" | "contracts" | "personas"> = {
  overview: {
    system_id: "SYS-DEMO",
    system_title: "Demo System",
    stats: {},
  },
  components: [],
  contracts: [],
  personas: [],
};

describe("fast-check property tests for Mermaid edge parsing, SVG endpoint matching, and highlight option decoding", () => {
  test("parseMermaidEdges parses compact and spaced directed arrows with hyphenated node IDs and quoted semicolon labels", () => {
    fc.assert(
      fc.property(
        nodeIdArb,
        nodeIdArb,
        nodeIdArb,
        arrowArb,
        fc.boolean(),
        fc.option(labelArb, { nil: undefined }),
        (a, b, c, arrow, compact, label) => {
          const sp = compact ? "" : " ";
          const edgeLabel = label ? `|"${label}; &amp; ok"|` : "";
          const line1 = `${a}${sp}${arrow}${edgeLabel}${sp}${b}`;
          const line2 = `${b}${sp}${arrow}${sp}${c}`;
          const source = `flowchart TD\n  ${line1}\n  ${line2}\n`;

          const parsed = parseMermaidEdges(source);
          expect(parsed.nodeIds.has(a)).toBe(true);
          expect(parsed.nodeIds.has(b)).toBe(true);
          expect(parsed.nodeIds.has(c)).toBe(true);
          expect(parsed.edges.length).toBe(2);
          expect(parsed.edges[0].source).toBe(a);
          expect(parsed.edges[0].target).toBe(b);
          expect(parsed.edges[1].source).toBe(b);
          expect(parsed.edges[1].target).toBe(c);
        }
      ),
      FC_OPTS
    );
  });

  test("parseMermaidEdges never crashes on adversarial arbitrary flowchart text", () => {
    fc.assert(
      fc.property(
        fc.string({ minLength: 0, maxLength: 180 }),
        (raw) => {
          const parsed = parseMermaidEdges(raw);
          expect(Array.isArray(parsed.edges)).toBe(true);
          expect(parsed.nodeIds instanceof Set).toBe(true);
          for (const edge of parsed.edges) {
            expect(parsed.nodeIds.has(edge.source)).toBe(true);
            expect(parsed.nodeIds.has(edge.target)).toBe(true);
          }
        }
      ),
      FC_OPTS
    );
  });

  test("matchSvgEdgeEndpoints resolves L_ / L- and prefixed -L- Mermaid v12 edge IDs across hyphenated and underscored nodes", () => {
    fc.assert(
      fc.property(
        nodeIdArb,
        nodeIdArb,
        fc.constantFrom("_", "-"),
        fc.option(fc.stringMatching(/^m[0-9]{1,4}$/), { nil: undefined }),
        fc.integer({ min: 0, max: 12 }),
        (src, dst, sep, diagPrefix, idx) => {
          const known = new Set<string>([src, dst]);
          // Pass a decoy parsedEdges[0] so fallback cannot mask broken data-id parsing.
          const decoyEdges = [{ source: "DECOY_SRC", target: "DECOY_DST" }];
          const idValue = diagPrefix
            ? `${diagPrefix}-L${sep}${src}${sep}${dst}${sep}${idx}`
            : `L${sep}${src}${sep}${dst}${sep}${idx}`;

          const pathEl = document.createElementNS("http://www.w3.org/2000/svg", "path");
          pathEl.setAttribute("data-id", idValue);

          const matched = matchSvgEdgeEndpoints(pathEl, known, decoyEdges, 0);
          expect(matched).toEqual({ source: src, target: dst });
        }
      ),
      FC_OPTS
    );
  });

  test("buildHighlightOptions safely decodes valid entities and never throws on out-of-range numeric HTML entities", () => {
    const validEntities: ReadonlyArray<readonly [string, string]> = [
      ["&#65;", "A"],
      ["&#x26;", "&"],
      ["&amp;", "&"],
      ["&lt;tag&gt;", "<tag>"],
      ["&quot;hi&quot;", '"hi"'],
      ["&apos;ok&apos;", "'ok'"],
    ];
    fc.assert(
      fc.property(
        nodeIdArb,
        fc.oneof(
          fc.integer({ min: 0x110000, max: 0x7fffffff }).map((cp) => [`&#${cp};`, null] as const),
          fc.integer({ min: 0x110000, max: 0x7fffffff }).map((cp) => [`&#x${cp.toString(16)};`, null] as const),
          fc.constantFrom(...validEntities)
        ),
        labelArb,
        (nid, [entityToken, expectedDecoded], plainText) => {
          const diagram = `flowchart TD\n  ${nid}["${plainText} ${entityToken}"]\n`;
          const opts = buildHighlightOptions([nid, nid], diagram, EMPTY_DATA);

          expect(opts.length).toBe(1);
          expect(opts[0].nodeId).toBe(nid);
          expect(typeof opts[0].label).toBe("string");
          expect(opts[0].label.length).toBeGreaterThan(0);
          if (expectedDecoded !== null) {
            expect(opts[0].label).toContain(plainText.trim().replace(/\s+/g, " "));
            expect(opts[0].label).toContain(expectedDecoded);
            expect(opts[0].label).not.toContain(entityToken);
          }
        }
      ),
      FC_OPTS
    );
  });
});
