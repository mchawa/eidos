import { describe, expect, test } from "vitest";
import fc from "fast-check";
import {
  isSpecDocumentPath,
  resolveRelativeSpecPath,
  resolveSpecTarget,
  specPathSegmentsMatchResolved,
  type SpecLike,
} from "@/lib/specNav";
import { buildEntityLabelIndex, humanizeToken, resolveEntityTitle } from "@/lib/presentation";
import type { PortalData } from "@/types";

const FC_OPTS = { seed: 20260410, numRuns: 100 } as const;

const segArb = fc.stringMatching(/^[a-z][a-z0-9_-]{0,10}$/);
const nonEidosSegArb = segArb.filter((s) => s !== "eidos");
const stemArb = fc.stringMatching(/^[a-z][a-z0-9_-]{1,12}$/);
const extArb = fc.constantFrom(".md", ".MD", ".Md", ".mD");

describe("INV-PORTAL-CANONICAL-SPEC-PATH-RESOLUTION: fast-check property tests for specNav & presentation", () => {
  test("resolveRelativeSpecPath normalizes separators, ../ traversals, nested subdirs, extensions, and fragments without emitting ..", () => {
    const dirsWithUpsArb = fc
      .array(nonEidosSegArb, { minLength: 1, maxLength: 4 })
      .chain((dirs) =>
        fc.tuple(
          fc.constant(dirs),
          fc.integer({ min: 0, max: dirs.length }),
        ),
      );

    fc.assert(
      fc.property(
        dirsWithUpsArb,
        fc.array(nonEidosSegArb, { minLength: 0, maxLength: 3 }),
        stemArb,
        stemArb,
        extArb,
        fc.option(segArb, { nil: undefined }),
        fc.boolean(),
        fc.boolean(),
        fc.boolean(),
        ([dirs, upCount], targetSubdirs, srcStem, targetStem, ext, frag, useBackslash, useLeadingDot, absSource) => {
          const sourceRel = `eidos/${dirs.join("/")}/${srcStem}.md`;
          const sourcePosix = absSource ? `/work/repo/${sourceRel}` : sourceRel;

          const relPrefix =
            upCount > 0
              ? `${"../".repeat(upCount)}${useLeadingDot ? "./" : ""}`
              : useLeadingDot
                ? "./"
                : "";
          const subPath = targetSubdirs.length > 0 ? `${targetSubdirs.join("/")}/` : "";
          const targetPosix = `${relPrefix}${subPath}${targetStem}${ext}${frag ? `#${frag}` : ""}`;
          const sourceInput = useBackslash ? sourcePosix.replaceAll("/", "\\") : sourcePosix;
          const targetInput = useBackslash ? targetPosix.replaceAll("/", "\\") : targetPosix;

          const resolved = resolveRelativeSpecPath(targetInput, sourceInput);
          const resolvedPosix = resolveRelativeSpecPath(targetPosix, sourcePosix);

          const keptDirs = dirs.slice(0, dirs.length - upCount);
          const expected = ["eidos", ...keptDirs, ...targetSubdirs, `${targetStem}${ext}`].join("/");

          expect(resolved).toBe(resolvedPosix);
          expect(resolved).toBe(expected);
          expect(resolved).not.toContain("..");
          expect(resolved).not.toContain("\\");
          expect(resolved).not.toContain("#");
          expect(resolved).not.toContain("./");
          expect(resolved?.endsWith(ext)).toBe(true);

          // Self-reference identity
          expect(resolveRelativeSpecPath(`./${srcStem}.md`, sourceInput)).toBe(sourceRel);
        }
      ),
      FC_OPTS
    );
  });

  test("resolveRelativeSpecPath and isSpecDocumentPath fail closed on escapes, schemes, protocol-relative, backslash-rooted, mid-path, and %2e%2e/ inputs", () => {
    const schemeArb = fc.constantFrom(
      "javascript:",
      "JAVASCRIPT:",
      "data:",
      "mailto:",
      "file:",
      "https:",
      "http:",
      "vbscript:",
    );
    const pctDotDotSlashArb = fc.constantFrom(
      "%2e%2e/",
      "%2E%2E/",
      "%2e%2E/",
      "%2E%2e/",
      "%2e%2e%2f",
      "%2E%2E%2F",
    );

    fc.assert(
      fc.property(
        fc.array(nonEidosSegArb, { minLength: 0, maxLength: 3 }),
        fc.array(nonEidosSegArb, { minLength: 1, maxLength: 2 }),
        stemArb,
        stemArb,
        extArb,
        fc.integer({ min: 1, max: 3 }),
        schemeArb,
        pctDotDotSlashArb,
        nonEidosSegArb,
        (dirs, midDirs, srcStem, targetStem, ext, extraUps, scheme, pctDotDotSlash, host) => {
          const source = dirs.length > 0 ? `eidos/${dirs.join("/")}/${srcStem}.md` : `eidos/${srcStem}.md`;
          // Parent directory segments = dirs.length + 1 (including "eidos")
          const totalParentDepth = dirs.length + 1;
          const ups = "../".repeat(totalParentDepth + extraUps);
          const pctUps = pctDotDotSlash.repeat(totalParentDepth + extraUps);
          const midUps = "../".repeat(totalParentDepth + midDirs.length + extraUps);

          // Direct and percent-encoded root escapes
          expect(resolveRelativeSpecPath(`${ups}${targetStem}${ext}`, source)).toBeNull();
          expect(resolveRelativeSpecPath(`${pctUps}${targetStem}${ext}`, source)).toBeNull();

          // Mid-path escapes (e.g. a/../../.. and escaping then re-descending into eidos/)
          expect(resolveRelativeSpecPath(`${midDirs.join("/")}/${midUps}${targetStem}${ext}`, source)).toBeNull();
          expect(resolveRelativeSpecPath(`${midDirs.join("/")}/${midUps}eidos/${targetStem}${ext}`, source)).toBeNull();
          expect(resolveRelativeSpecPath("a/../../..", `eidos/${srcStem}.md`)).toBeNull();

          // Rooted POSIX, backslash-rooted, and protocol-relative targets
          const rootedPosix = `/${targetStem}${ext}`;
          const rootedBackslash = `\\${targetStem}${ext}`;
          const protoRel = `//${host}/${targetStem}${ext}`;
          expect(resolveRelativeSpecPath(rootedPosix, source)).toBeNull();
          expect(resolveRelativeSpecPath(rootedBackslash, source)).toBeNull();
          expect(resolveRelativeSpecPath(protoRel, source)).toBeNull();
          expect(isSpecDocumentPath(rootedBackslash)).toBe(false);
          expect(isSpecDocumentPath(protoRel)).toBe(false);

          // External / dangerous URI schemes
          const schemeTarget = `${scheme}${host}/${targetStem}${ext}`;
          const jsPayload = `javascript:alert(1)/${targetStem}${ext}`;
          const dataPayload = `data:text/markdown,${targetStem}${ext}`;
          const mailtoPayload = `mailto:user@${host}.example/${targetStem}${ext}`;
          const filePayload = `file:///etc/${targetStem}${ext}`;
          for (const dangerous of [schemeTarget, jsPayload, dataPayload, mailtoPayload, filePayload]) {
            expect(resolveRelativeSpecPath(dangerous, source)).toBeNull();
            expect(isSpecDocumentPath(dangerous)).toBe(false);
          }

          // Missing / empty source path
          expect(resolveRelativeSpecPath(`./${targetStem}${ext}`, "")).toBeNull();
          expect(resolveRelativeSpecPath(`./${targetStem}${ext}`, null)).toBeNull();
        }
      ),
      FC_OPTS
    );
  });

  test("specPathSegmentsMatchResolved enforces eidos/ prefix equivalence, case rules, and rejects mismatched segments, lengths, and sourceHasEidos flags", () => {
    fc.assert(
      fc.property(
        fc.array(nonEidosSegArb, { minLength: 1, maxLength: 3 }),
        stemArb,
        extArb,
        nonEidosSegArb,
        (dirs, stem, ext, extraSeg) => {
          const bare = [...dirs, `${stem}${ext}`];
          const withEidos = ["eidos", ...bare];
          const upperBare = bare.map((s) => s.toUpperCase());
          const upperWithEidos = withEidos.map((s) => s.toUpperCase());

          // Positive equivalence cases
          expect(specPathSegmentsMatchResolved(bare, withEidos, true, false)).toBe(true);
          expect(specPathSegmentsMatchResolved(withEidos, bare, false, false)).toBe(true);
          expect(specPathSegmentsMatchResolved(withEidos, withEidos, true, false)).toBe(true);
          expect(specPathSegmentsMatchResolved(bare, bare, false, false)).toBe(true);
          // Case-insensitive match is a superset of case-sensitive match
          expect(specPathSegmentsMatchResolved(upperBare, withEidos, true, true)).toBe(true);
          expect(specPathSegmentsMatchResolved(upperWithEidos, bare, false, true)).toBe(true);

          // Negative: mismatched filename or directory segment (both case-sensitive and case-insensitive)
          const diffFileBare = [...dirs, `${stem}_other${ext}`];
          const diffDirBare = [`${dirs[0]}_alt`, ...dirs.slice(1), `${stem}${ext}`];
          expect(specPathSegmentsMatchResolved(diffFileBare, withEidos, true, false)).toBe(false);
          expect(specPathSegmentsMatchResolved(diffFileBare, withEidos, true, true)).toBe(false);
          expect(specPathSegmentsMatchResolved(diffDirBare, withEidos, true, false)).toBe(false);
          expect(specPathSegmentsMatchResolved(diffDirBare, withEidos, true, true)).toBe(false);
          expect(specPathSegmentsMatchResolved(["eidos", ...diffFileBare], bare, false, false)).toBe(false);

          // Negative: case mismatch when caseInsensitive is false
          expect(specPathSegmentsMatchResolved(upperBare, withEidos, true, false)).toBe(false);
          expect(specPathSegmentsMatchResolved(upperBare, bare, false, false)).toBe(false);
          expect(specPathSegmentsMatchResolved(upperWithEidos, withEidos, true, false)).toBe(false);

          // Negative: wrong length (extra segment, truncated segment, double eidos/, empty arrays)
          expect(specPathSegmentsMatchResolved([...bare, `${extraSeg}.md`], withEidos, true, false)).toBe(false);
          expect(specPathSegmentsMatchResolved(bare.slice(1), withEidos, true, false)).toBe(false);
          expect(specPathSegmentsMatchResolved(withEidos, ["eidos", ...withEidos], true, false)).toBe(false);
          expect(specPathSegmentsMatchResolved([], withEidos, true, false)).toBe(false);
          expect(specPathSegmentsMatchResolved(bare, [], true, false)).toBe(false);

          // Negative: sourceHasEidos=false mismatch (cannot strip eidos/ from resolvedSegs when source lacked it)
          expect(specPathSegmentsMatchResolved(bare, withEidos, false, false)).toBe(false);
          expect(specPathSegmentsMatchResolved(bare, withEidos, false, true)).toBe(false);
          expect(specPathSegmentsMatchResolved(withEidos, withEidos, false, false)).toBe(false);

          // Negative: sourceHasEidos=true mismatch when traversal escaped above eidos/ (resolvedSegs lacks eidos/)
          expect(specPathSegmentsMatchResolved(bare, bare, true, false)).toBe(false);
          expect(specPathSegmentsMatchResolved(bare, bare, true, true)).toBe(false);
        }
      ),
      FC_OPTS
    );
  });

  test("resolveSpecTarget disambiguates colliding basenames via source-relative paths while rejecting escapes, schemes, and unknown targets", () => {
    fc.assert(
      fc.property(
        nonEidosSegArb,
        nonEidosSegArb,
        nonEidosSegArb,
        stemArb,
        extArb,
        fc.option(segArb, { nil: undefined }),
        (d1, d2, d3, sharedStem, ext, frag) => {
          const f1 = `a_${d1}`;
          const f2 = `b_${d2}`;
          const sub = `sub_${d3}`;
          const uniqueStem = `${sharedStem}_uniq`;
          const fragSuffix = frag ? `#${frag}` : "";
          const specs: SpecLike[] = [
            { id: "CAP-ONE", path: `eidos/domains/${f1}/${sharedStem}.md` },
            { id: "CAP-TWO", path: `eidos/domains/${f2}/${sharedStem}.md` },
            { id: "CAP-NESTED", path: `eidos/domains/${f1}/${sub}/${sharedStem}.md` },
            { id: "CAP-UNIQUE", path: `eidos/domains/${f2}/${uniqueStem}.md` },
          ];

          // Direct ID lookup (exact, lowercase, #-prefixed) is invariant to sourcePath
          expect(resolveSpecTarget(specs, "CAP-ONE", specs[1].path)?.id).toBe("CAP-ONE");
          expect(resolveSpecTarget(specs, "cap-two")?.id).toBe("CAP-TWO");
          expect(resolveSpecTarget(specs, "#CAP-NESTED", specs[3].path)?.id).toBe("CAP-NESTED");

          // Source-relative resolution disambiguates colliding basenames across ../, nested subdirs, and ext variants
          expect(resolveSpecTarget(specs, `./${sharedStem}${ext}${fragSuffix}`, specs[0].path)?.id).toBe("CAP-ONE");
          expect(resolveSpecTarget(specs, `../${f2}/${sharedStem}${ext}${fragSuffix}`, specs[0].path)?.id).toBe("CAP-TWO");
          expect(resolveSpecTarget(specs, `./${sub}/${sharedStem}${ext}${fragSuffix}`, specs[0].path)?.id).toBe("CAP-NESTED");
          expect(resolveSpecTarget(specs, `../${sharedStem}${ext}`, specs[2].path)?.id).toBe("CAP-ONE");
          expect(resolveSpecTarget(specs, `../../${f2}/${sharedStem}${ext}`, specs[2].path)?.id).toBe("CAP-TWO");
          expect(resolveSpecTarget(specs, `../../${f2}/${uniqueStem}${ext}`, specs[2].path)?.id).toBe("CAP-UNIQUE");

          // Without sourcePath, bare colliding basename prefers a shortest path (never the deeper CAP-NESTED)
          const bareResolved = resolveSpecTarget(specs, `${sharedStem}.md`);
          expect(bareResolved?.id).not.toBe("CAP-NESTED");
          expect(["CAP-ONE", "CAP-TWO"]).toContain(bareResolved?.id);

          // Explicit escaping relative paths (plain, %2e%2e/, mid-path, backslash, rooted, and /eidos/ subtree escape) must fail closed and never fall back to suffix match
          expect(resolveSpecTarget(specs, `../../../../../../${sharedStem}${ext}`, specs[0].path)).toBeUndefined();
          expect(resolveSpecTarget(specs, `%2e%2e/%2e%2e/%2e%2e/%2e%2e/${sharedStem}${ext}`, specs[0].path)).toBeUndefined();
          expect(resolveSpecTarget(specs, `a/../../../../${sharedStem}${ext}`, specs[0].path)).toBeUndefined();
          expect(resolveSpecTarget(specs, `a/../../../../../${sharedStem}${ext}`, specs[0].path)).toBeUndefined();
          expect(resolveSpecTarget(specs, `${sub}/../../../../../../eidos/domains/${f1}/${sharedStem}${ext}`, specs[0].path)).toBeUndefined();
          expect(resolveSpecTarget(specs, `a/%2e%2e/%2e%2e/%2e%2e/%2e%2e/${sharedStem}${ext}`, specs[0].path)).toBeUndefined();
          expect(resolveSpecTarget(specs, `a\\..\\..\\..\\..\\${sharedStem}${ext}`, specs[0].path)).toBeUndefined();
          expect(resolveSpecTarget(specs, `/a/../../../../${sharedStem}${ext}`, specs[0].path)).toBeUndefined();
          expect(resolveSpecTarget(specs, `/work/repo/eidos/../../${uniqueStem}${ext}`, specs[0].path)).toBeUndefined();
          expect(resolveSpecTarget(specs, `/a/eidos/../../domains/${f2}/${uniqueStem}${ext}`, specs[0].path)).toBeUndefined();
          expect(resolveSpecTarget(specs, `/work/repo/eidos/../${uniqueStem}${ext}`, specs[0].path)).toBeUndefined();

          // Dangerous URI schemes, protocol-relative, and backslash-rooted paths fail closed to undefined
          for (const bad of [
            `javascript:alert(1)/${sharedStem}${ext}`,
            `data:text/markdown,${sharedStem}${ext}`,
            `mailto:dev@example.com/${sharedStem}${ext}`,
            `file:///eidos/domains/${f1}/${sharedStem}${ext}`,
            `//evil.example/${sharedStem}${ext}`,
            `\\${sharedStem}${ext}`,
          ]) {
            expect(resolveSpecTarget(specs, bad, specs[0].path)).toBeUndefined();
          }

          // Unknown-target fallback returns undefined
          expect(resolveSpecTarget(specs, "CAP-DOES-NOT-EXIST", specs[0].path)).toBeUndefined();
          expect(resolveSpecTarget(specs, `./missing_${uniqueStem}.md`, specs[0].path)).toBeUndefined();
          expect(resolveSpecTarget(specs, `domains/${f1}/missing_${uniqueStem}.md`)).toBeUndefined();
          expect(resolveSpecTarget(specs, "")).toBeUndefined();
        }
      ),
      FC_OPTS
    );
  });

  test("resolveEntityTitle disambiguates colliding basenames via source-relative paths and falls back safely on ambiguous or unknown targets", () => {
    fc.assert(
      fc.property(
        nonEidosSegArb,
        nonEidosSegArb,
        nonEidosSegArb,
        stemArb,
        extArb,
        (d1, d2, d3, sharedStem, ext) => {
          const f1 = `a_${d1}`;
          const f2 = `b_${d2}`;
          const sub = `sub_${d3}`;
          const uniqueStem = `uniq_${sharedStem}`;
          const alphaPath = `eidos/domains/${f1}/${sharedStem}.md`;
          const betaPath = `eidos/domains/${f2}/${sharedStem}.md`;
          const nestedPath = `eidos/domains/${f1}/${sub}/${sharedStem}.md`;
          const uniquePath = `eidos/domains/${f2}/${uniqueStem}.md`;
          const srcAlpha = `eidos/domains/${f1}/index.md`;
          const srcBeta = `eidos/domains/${f2}/index.md`;
          const srcNested = `eidos/domains/${f1}/${sub}/index.md`;

          const data = {
            specs: [
              { id: "CAP-ALPHA", type: "product/capability", title: "Alpha Capability", path: alphaPath },
              { id: "CAP-BETA", type: "product/capability", title: "Beta Capability", path: betaPath },
              { id: "CAP-NESTED", type: "product/capability", title: "Nested Capability", path: nestedPath },
              { id: "CAP-UNIQUE", type: "product/capability", title: "Unique Capability", path: uniquePath },
            ],
          } as unknown as PortalData;
          const index = buildEntityLabelIndex(data);

          // Source-relative resolution picks the exact colliding sibling / parent / nested spec
          expect(resolveEntityTitle(`./${sharedStem}${ext}`, index, undefined, srcAlpha)).toBe("Alpha Capability");
          expect(resolveEntityTitle(`../${f2}/${sharedStem}${ext}`, index, undefined, srcAlpha)).toBe("Beta Capability");
          expect(resolveEntityTitle(`./${sub}/${sharedStem}${ext}`, index, undefined, srcAlpha)).toBe("Nested Capability");
          expect(resolveEntityTitle(`./${sharedStem}${ext}`, index, undefined, srcBeta)).toBe("Beta Capability");
          expect(resolveEntityTitle(`../${f1}/${sharedStem}${ext}`, index, undefined, srcBeta)).toBe("Alpha Capability");
          expect(resolveEntityTitle(`../${sharedStem}${ext}`, index, undefined, srcNested)).toBe("Alpha Capability");
          expect(resolveEntityTitle(`../../${f2}/${sharedStem}${ext}`, index, undefined, srcNested)).toBe("Beta Capability");

          // Direct ID lookup
          expect(resolveEntityTitle("CAP-ALPHA", index)).toBe("Alpha Capability");
          expect(resolveEntityTitle("CAP-BETA", index)).toBe("Beta Capability");
          expect(resolveEntityTitle("CAP-NESTED", index)).toBe("Nested Capability");

          // Colliding bare basename without sourcePath must not arbitrarily pick one colliding title
          const expectedHumanized = humanizeToken(sharedStem);
          expect(resolveEntityTitle(`${sharedStem}.md`, index)).toBe(expectedHumanized);
          expect(resolveEntityTitle(`${sharedStem}.md`, index)).not.toBe("Alpha Capability");
          expect(resolveEntityTitle(`${sharedStem}.md`, index)).not.toBe("Beta Capability");

          // Escaping explicit, mid-path, and rooted paths fail closed instead of matching a catalog spec (even unique basenames)
          const expectedUniqueHumanized = humanizeToken(uniqueStem);
          expect(resolveEntityTitle(`../../../../../../${sharedStem}${ext}`, index, undefined, srcAlpha)).toBe(expectedHumanized);
          expect(resolveEntityTitle(`a/../../../../${sharedStem}${ext}`, index, undefined, srcAlpha)).toBe(expectedHumanized);
          expect(resolveEntityTitle(`a/../../../../../eidos/domains/${f1}/${sharedStem}${ext}`, index, undefined, srcAlpha)).toBe(expectedHumanized);
          expect(resolveEntityTitle(`/../${uniqueStem}${ext}`, index, undefined, srcAlpha)).toBe(expectedUniqueHumanized);
          expect(resolveEntityTitle(`/a/../../../../${uniqueStem}${ext}`, index, undefined, srcAlpha)).toBe(expectedUniqueHumanized);
          expect(resolveEntityTitle(`/work/repo/eidos/../../${uniqueStem}${ext}`, index, undefined, srcAlpha)).toBe(expectedUniqueHumanized);
          expect(resolveEntityTitle(`/a/eidos/../../domains/${f2}/${uniqueStem}${ext}`, index, undefined, srcAlpha)).toBe(expectedUniqueHumanized);

          // Unknown target and empty/N/A fallbacks
          const missingStem = `missing_${sharedStem}`;
          expect(resolveEntityTitle(`./${missingStem}.md`, index, undefined, srcAlpha)).toBe(humanizeToken(missingStem));
          expect(resolveEntityTitle("CAP-UNKNOWN-TARGET", index)).toBe("Unknown Target");
          expect(resolveEntityTitle("", index, "Fallback Label")).toBe("Fallback Label");
          expect(resolveEntityTitle("N/A", index, "Fallback Label")).toBe("Fallback Label");
          expect(resolveEntityTitle(undefined, index, "Fallback Label")).toBe("Fallback Label");
          expect(resolveEntityTitle("", index, undefined)).toBe("");
        }
      ),
      FC_OPTS
    );
  });
});
