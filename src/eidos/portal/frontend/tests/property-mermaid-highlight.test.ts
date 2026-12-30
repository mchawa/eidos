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

const shapeStyleArb = fc.constantFrom("none", "rectQuoted", "stadium", "hex", "subroutine", "cylinder");

function formatNodeWithShape(id: string, style: string, label: string, withClass: boolean): string {
  const cls = withClass ? ":::modCls" : "";
  switch (style) {
    case "rectQuoted":
      return `${id}["${label}; &amp; ok"]${cls}`;
    case "stadium":
      return `${id}(["${label}"])${cls}`;
    case "hex":
      return `${id}{{"${label}"}}${cls}`;
    case "subroutine":
      return `${id}[[${label}]]${cls}`;
    case "cylinder":
      return `${id}[(${label})]${cls}`;
    default:
      return `${id}${cls}`;
  }
}

function formatDirectedOp(
  arrow: string,
  compact: boolean,
  labelStyle: "none" | "pipe" | "inline",
  label: string,
): { op: string; expectedLabel?: string } {
  const sp = compact ? "" : " ";
  if (labelStyle === "none") {
    return { op: `${sp}${arrow}${sp}` };
  }
  if (labelStyle === "pipe") {
    const raw = `${label}; &amp; ok`;
    return { op: `${sp}${arrow}|"${raw}"|${sp}`, expectedLabel: raw.trim() };
  }
  const raw = label.trim();
  if (arrow === "-->") {
    return { op: `${sp}-- "${raw}" -->${sp}`, expectedLabel: raw };
  }
  if (arrow === "==>") {
    return { op: `${sp}== "${raw}" ==>${sp}`, expectedLabel: raw };
  }
  return { op: `${sp}-. "${raw}" .->${sp}`, expectedLabel: raw };
}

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
  test("parseMermaidEdges handles chained edges, semicolon-split statements, shapes, %% comments, subgraphs, and <--> safely", () => {
    const chainNodeArb = fc.tuple(nodeIdArb, shapeStyleArb, labelArb, fc.boolean());
    const edgeSpecArb = fc.tuple(
      arrowArb,
      fc.boolean(),
      fc.constantFrom<"none" | "pipe" | "inline">("none", "pipe", "inline"),
      labelArb,
    );

    fc.assert(
      fc.property(
        fc.array(chainNodeArb, { minLength: 3, maxLength: 5 }),
        fc.array(edgeSpecArb, { minLength: 4, maxLength: 4 }),
        nodeIdArb,
        nodeIdArb,
        nodeIdArb,
        labelArb,
        fc.boolean(),
        (chainNodes, edgeSpecs, soloId, semiSrc, semiDst, soloLabel, inlineHeaderSemi) => {
          // Build chained statement: N0[shape] op0 N1[shape] op1 N2[shape] ...
          const expectedEdges: Array<{ source: string; target: string; label?: string }> = [];
          let chainStmt = formatNodeWithShape(
            chainNodes[0][0],
            chainNodes[0][1],
            chainNodes[0][2],
            chainNodes[0][3],
          );
          for (let i = 1; i < chainNodes.length; i += 1) {
            const [arrow, compact, labelStyle, edgeLabel] = edgeSpecs[i - 1];
            const { op, expectedLabel } = formatDirectedOp(arrow, compact, labelStyle, edgeLabel);
            const [nextId, nextShape, nextLbl, nextCls] = chainNodes[i];
            chainStmt += `${op}${formatNodeWithShape(nextId, nextShape, nextLbl, nextCls)}`;
            expectedEdges.push({
              source: chainNodes[i - 1][0],
              target: nextId,
              ...(expectedLabel ? { label: expectedLabel } : {}),
            });
          }

          // Distinct prefixed IDs for standalone shape, %% comment, and <--> probes
          const soloNode = `SOLO_${soloId}`;
          const bidirA = `BIDIR_A_${soloId}`;
          const bidirB = `BIDIR_B_${soloId}`;
          const semiEdgeLine = `${bidirA} <--> ${bidirB}; ${semiSrc}["${soloLabel}"] --> ${semiDst}`;
          expectedEdges.push({ source: semiSrc, target: semiDst });

          const header = inlineHeaderSemi ? `flowchart TD; ${chainStmt}` : `flowchart TD\n  ${chainStmt}`;
          const source = [
            header,
            "  %% COMMENT_SRC --> COMMENT_DST",
            '  subgraph SG_CLUSTER ["Logical Tier"]',
            "    %% NESTED_COMMENT_A ==> NESTED_COMMENT_B",
            `    ${soloNode}["${soloLabel}; &amp; solo"]:::modCls`,
            `    ${semiEdgeLine}`,
            "  end",
          ].join("\n");

          const parsed = parseMermaidEdges(source);

          expect(parsed.edges).toEqual(expectedEdges);
          for (const [nid] of chainNodes) {
            expect(parsed.nodeIds.has(nid)).toBe(true);
          }
          expect(parsed.nodeIds.has(soloNode)).toBe(true);
          expect(parsed.nodeIds.has(semiSrc)).toBe(true);
          expect(parsed.nodeIds.has(semiDst)).toBe(true);

          // Comments, subgraph keywords, and bare <--> endpoints must not leak into edges/nodeIds
          expect(parsed.nodeIds.has("COMMENT_SRC")).toBe(false);
          expect(parsed.nodeIds.has("COMMENT_DST")).toBe(false);
          expect(parsed.nodeIds.has("NESTED_COMMENT_A")).toBe(false);
          expect(parsed.nodeIds.has("NESTED_COMMENT_B")).toBe(false);
          expect(parsed.nodeIds.has("SG_CLUSTER")).toBe(false);
          expect(parsed.nodeIds.has(bidirA)).toBe(false);
          expect(parsed.nodeIds.has(bidirB)).toBe(false);
        }
      ),
      FC_OPTS
    );
  });

  test("parseMermaidEdges preserves invariants and exercises arrow parsing on Mermaid-token-biased and arbitrary text", () => {
    const mermaidTokenArb = fc.oneof(
      { weight: 5, arbitrary: nodeIdArb },
      {
        weight: 4,
        arbitrary: fc.constantFrom(
          "-->",
          "==>",
          "-.->",
          "<-->",
          '-->|"x; &amp; y"|',
          '== "lbl" ==>',
          "-. txt .->",
          "-- ok -->",
        ),
      },
      {
        weight: 3,
        arbitrary: fc.constantFrom(
          " ",
          "\n",
          "\r\n",
          ";",
          '["node; &amp; 1"]',
          "([pill])",
          "{{hex}}",
          ":::cls",
          "%% comment --> ignored\n",
          'subgraph SG_1 ["Group"]\n',
          "\nend\n",
          "flowchart TD\n",
          "graph LR\n",
        ),
      },
      { weight: 2, arbitrary: fc.constantFrom("|", '"', "[", "]", "(", ")", "{", "}", "&amp;", "&#65;") },
      { weight: 1, arbitrary: fc.string({ minLength: 0, maxLength: 16 }) },
    );

    const mixedSourceArb = fc.oneof(
      { weight: 3, arbitrary: fc.array(mermaidTokenArb, { minLength: 2, maxLength: 40 }).map((parts) => parts.join("")) },
      { weight: 1, arbitrary: fc.string({ minLength: 0, maxLength: 180 }) },
    );

    let totalEdgesParsed = 0;

    fc.assert(
      fc.property(mixedSourceArb, (raw) => {
        const parsed = parseMermaidEdges(raw);
        totalEdgesParsed += parsed.edges.length;

        expect(Array.isArray(parsed.edges)).toBe(true);
        expect(parsed.nodeIds instanceof Set).toBe(true);
        for (const edge of parsed.edges) {
          expect(parsed.nodeIds.has(edge.source)).toBe(true);
          expect(parsed.nodeIds.has(edge.target)).toBe(true);
          expect(edge.source).toMatch(/^[A-Za-z_][A-Za-z0-9_-]*$/);
          expect(edge.target).toMatch(/^[A-Za-z_][A-Za-z0-9_-]*$/);
          if (edge.label !== undefined) {
            expect(typeof edge.label).toBe("string");
            expect(edge.label.length).toBeGreaterThan(0);
          }
        }

        // Determinism
        const again = parseMermaidEdges(raw);
        expect(again.edges).toEqual(parsed.edges);
        expect(Array.from(again.nodeIds)).toEqual(Array.from(parsed.nodeIds));

        // Comment line isolation
        const withComment = parseMermaidEdges(`%% IGNORE_A --> IGNORE_B\n${raw}`);
        expect(withComment.edges).toEqual(parsed.edges);
        expect(Array.from(withComment.nodeIds)).toEqual(Array.from(parsed.nodeIds));

        // LF vs CRLF line-ending invariance
        const lf = raw.replace(/\r\n|\r/g, "\n");
        const crlf = lf.replace(/\n/g, "\r\n");
        const parsedLf = parseMermaidEdges(lf);
        const parsedCrlf = parseMermaidEdges(crlf);
        expect(parsedCrlf.edges).toEqual(parsedLf.edges);
        expect(Array.from(parsedCrlf.nodeIds)).toEqual(Array.from(parsedLf.nodeIds));
      }),
      FC_OPTS
    );

    // Non-vacuity check: token-biased fuzzing must genuinely exercise arrow parsing
    expect(totalEdgesParsed).toBeGreaterThan(0);
  });

  test("matchSvgEdgeEndpoints resolves L_ / L- / -L- IDs with prefix-overlapping known sets (SVC-1 vs SVC-1-A) and ambiguity disambiguation", () => {
    const extSuffixArb = fc.constantFrom("A", "B", "SUB", "V2", "EXT");
    const variantArb = fc.constantFrom(
      "short-short",
      "long-short",
      "short-long",
      "long-long",
      "prefix-to-ext",
      "ext-to-prefix",
    );

    fc.assert(
      fc.property(
        nodeIdArb,
        nodeIdArb,
        fc.constantFrom("_", "-"),
        extSuffixArb,
        extSuffixArb,
        variantArb,
        fc.option(fc.stringMatching(/^m[0-9]{1,4}$/), { nil: undefined }),
        fc.integer({ min: 0, max: 12 }),
        fc.constantFrom<"data-id" | "id">("data-id", "id"),
        (baseSrc, baseDst, sep, suffixA, suffixB, variant, diagPrefix, idx, attrName) => {
          const extSrc = `${baseSrc}${sep}${suffixA}`;
          const deeperSrc = `${extSrc}${sep}2`;
          const extDst = `${baseDst}${sep}${suffixB}`;

          // Expanded known set (>2) always containing prefix-overlapping IDs like SVC-1 vs SVC-1-A
          const known = new Set<string>([
            baseSrc,
            extSrc,
            deeperSrc,
            baseDst,
            extDst,
            "SVC-1",
            "SVC-1-A",
            "SVC_1",
            "SVC_1_A",
            "AUX-1",
            "AUX_2",
          ]);

          let src: string;
          let dst: string;
          switch (variant) {
            case "short-short":
              src = baseSrc;
              dst = baseDst;
              break;
            case "long-short":
              src = extSrc;
              dst = baseDst;
              break;
            case "short-long":
              src = baseSrc;
              dst = extDst;
              break;
            case "long-long":
              src = extSrc;
              dst = extDst;
              break;
            case "prefix-to-ext":
              src = baseSrc;
              dst = extSrc;
              break;
            case "ext-to-prefix":
              src = extSrc;
              dst = baseSrc;
              break;
          }

          // Pass a decoy parsedEdges[0] so fallback cannot mask broken data-id / id parsing.
          const decoyEdges = [{ source: "DECOY_SRC", target: "DECOY_DST" }];
          const idValue = diagPrefix
            ? `${diagPrefix}-L${sep}${src}${sep}${dst}${sep}${idx}`
            : `L${sep}${src}${sep}${dst}${sep}${idx}`;

          const pathEl = document.createElementNS("http://www.w3.org/2000/svg", "path");
          pathEl.setAttribute(attrName, idValue);

          const matched = matchSvgEdgeEndpoints(pathEl, known, decoyEdges, 0);
          expect(matched).toEqual({ source: src, target: dst });

          // Truly ambiguous prefix split (e.g. A + sep + X + sep + B where both (A, X-B) and (A-X, B) exist)
          // must disambiguate using declared parsedEdges rather than falling back blindly.
          const ambigA = baseSrc;
          const ambigAX = `${baseSrc}${sep}MID`;
          const ambigXB = `MID${sep}${baseDst}`;
          const ambigB = baseDst;
          const ambigKnown = new Set<string>([ambigA, ambigAX, ambigXB, ambigB]);
          const ambigEl = document.createElementNS("http://www.w3.org/2000/svg", "path");
          ambigEl.setAttribute("data-id", `L${sep}${ambigA}${sep}MID${sep}${ambigB}${sep}${idx}`);

          expect(
            matchSvgEdgeEndpoints(
              ambigEl,
              ambigKnown,
              [
                { source: "DECOY_SRC", target: "DECOY_DST" },
                { source: ambigA, target: ambigXB },
              ],
              0,
            ),
          ).toEqual({ source: ambigA, target: ambigXB });
          expect(
            matchSvgEdgeEndpoints(
              ambigEl,
              ambigKnown,
              [
                { source: "DECOY_SRC", target: "DECOY_DST" },
                { source: ambigAX, target: ambigB },
              ],
              0,
            ),
          ).toEqual({ source: ambigAX, target: ambigB });
        }
      ),
      FC_OPTS
    );
  });

  test("buildHighlightOptions decodes arbitrary valid Unicode scalar entities and handles surrogates (0xD800..0xDFFF), &#0;, and out-of-range entities safely", () => {
    type EntityCase =
      | { kind: "validScalar"; token: string; decoded: string }
      | { kind: "named"; token: string; decoded: string }
      | { kind: "surrogate"; token: string }
      | { kind: "nul"; token: string }
      | { kind: "outOfRange"; token: string };

    const formatNumericEntity = (cp: number, mode: "dec" | "hexLower" | "hexUpper"): string => {
      if (mode === "dec") return `&#${cp};`;
      const hex = cp.toString(16);
      return `&#x${mode === "hexUpper" ? hex.toUpperCase() : hex};`;
    };

    const numModeArb = fc.constantFrom<"dec" | "hexLower" | "hexUpper">("dec", "hexLower", "hexUpper");

    const validScalarCpArb = fc.oneof(
      fc.integer({ min: 0x0001, max: 0x007f }),
      fc.integer({ min: 0x0080, max: 0xd7ff }),
      fc.integer({ min: 0xe000, max: 0xffff }),
      fc.integer({ min: 0x10000, max: 0x10ffff }),
    );

    const entityCaseArb: fc.Arbitrary<EntityCase> = fc.oneof(
      {
        weight: 4,
        arbitrary: fc.tuple(validScalarCpArb, numModeArb).map(([cp, mode]) => ({
          kind: "validScalar" as const,
          token: formatNumericEntity(cp, mode),
          decoded: String.fromCodePoint(cp),
        })),
      },
      {
        weight: 1,
        arbitrary: fc
          .constantFrom<readonly [string, string]>(
            ["&amp;", "&"],
            ["&lt;tag&gt;", "<tag>"],
            ["&quot;hi&quot;", '"hi"'],
            ["&apos;ok&apos;", "'ok'"],
          )
          .map(([token, decoded]) => ({ kind: "named" as const, token, decoded })),
      },
      {
        weight: 2,
        arbitrary: fc
          .tuple(fc.integer({ min: 0xd800, max: 0xdfff }), numModeArb)
          .map(([cp, mode]) => ({ kind: "surrogate" as const, token: formatNumericEntity(cp, mode) })),
      },
      {
        weight: 1,
        arbitrary: fc.constantFrom("&#0;", "&#x0;", "&#00;", "&#x00;").map((token) => ({
          kind: "nul" as const,
          token,
        })),
      },
      {
        weight: 2,
        arbitrary: fc
          .tuple(fc.integer({ min: 0x110000, max: 0x7fffffff }), numModeArb)
          .map(([cp, mode]) => ({ kind: "outOfRange" as const, token: formatNumericEntity(cp, mode) })),
      },
    );

    const seenKinds = new Set<EntityCase["kind"]>();

    fc.assert(
      fc.property(nodeIdArb, entityCaseArb, labelArb, (nid, entityCase, plainText) => {
        seenKinds.add(entityCase.kind);
        const diagram = `flowchart TD\n  ${nid}["${plainText} ${entityCase.token}"]\n`;
        const opts = buildHighlightOptions([nid, nid], diagram, EMPTY_DATA);

        const expectedPlain = plainText.trim().replace(/\s+/g, " ");
        expect(opts.length).toBe(1);
        expect(opts[0].nodeId).toBe(nid);
        expect(typeof opts[0].label).toBe("string");
        expect(opts[0].label.length).toBeGreaterThan(0);
        expect(opts[0].label).toContain(expectedPlain);

        if (entityCase.kind === "validScalar" || entityCase.kind === "named") {
          expect(opts[0].label).not.toContain(entityCase.token);
          if (!/^\s+$/.test(entityCase.decoded)) {
            expect(opts[0].label).toContain(entityCase.decoded);
          }
        } else if (entityCase.kind === "outOfRange") {
          // Out-of-range numeric entities (> 0x10FFFF) must not throw and are preserved verbatim
          expect(opts[0].label).toContain(entityCase.token);
        } else {
          // Surrogates (0xD800..0xDFFF) and &#0; must never throw or corrupt the surrounding label
          expect(opts[0].label).not.toContain(entityCase.token);
        }
      }),
      FC_OPTS
    );

    expect(seenKinds).toEqual(new Set(["validScalar", "named", "surrogate", "nul", "outOfRange"]));
  });
});
