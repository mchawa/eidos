import { describe, expect, test } from "vitest";
import fc from "fast-check";
import {
  resolveRelativeSpecPath,
  resolveSpecTarget,
  specPathSegmentsMatchResolved,
  type SpecLike,
} from "@/lib/specNav";
import { buildEntityLabelIndex, resolveEntityTitle } from "@/lib/presentation";
import type { PortalData } from "@/types";

const FC_OPTS = { seed: 20260410, numRuns: 100 } as const;

const segArb = fc.stringMatching(/^[a-z][a-z0-9_-]{0,10}$/);
const stemArb = fc.stringMatching(/^[a-z][a-z0-9_-]{1,12}$/);
const extArb = fc.constantFrom(".adoc", ".html");

describe("INV-PORTAL-CANONICAL-SPEC-PATH-RESOLUTION: fast-check property tests for specNav & presentation", () => {
  test("resolveRelativeSpecPath normalizes separators, strips fragments, converts .html -> .adoc, and never emits ..", () => {
    fc.assert(
      fc.property(
        fc.array(segArb, { minLength: 1, maxLength: 3 }),
        stemArb,
        stemArb,
        extArb,
        fc.option(segArb, { nil: undefined }),
        fc.boolean(),
        (dirs, srcStem, targetStem, ext, frag, useBackslash) => {
          const sourcePosix = `eidos/${dirs.join("/")}/${srcStem}.adoc`;
          const targetPosix = `./${targetStem}${ext}${frag ? `#${frag}` : ""}`;
          const sourceInput = useBackslash ? sourcePosix.replaceAll("/", "\\") : sourcePosix;
          const targetInput = useBackslash ? targetPosix.replaceAll("/", "\\") : targetPosix;

          const resolved = resolveRelativeSpecPath(targetInput, sourceInput);
          const resolvedPosix = resolveRelativeSpecPath(targetPosix, sourcePosix);

          expect(resolved).toBe(resolvedPosix);
          expect(resolved).toBe(`eidos/${dirs.join("/")}/${targetStem}.adoc`);
          expect(resolved).not.toContain("..");
          expect(resolved).not.toContain("\\");
          expect(resolved).not.toContain("#");
        }
      ),
      FC_OPTS
    );
  });

  test("resolveRelativeSpecPath fails closed (returns null) when escaping root, rooted, or external URL", () => {
    fc.assert(
      fc.property(
        fc.array(segArb, { minLength: 1, maxLength: 3 }),
        stemArb,
        stemArb,
        fc.integer({ min: 1, max: 3 }),
        (dirs, srcStem, targetStem, extraUps) => {
          const source = `eidos/${dirs.join("/")}/${srcStem}.adoc`;
          // Number of parent directory segments is dirs.length + 1 (including "eidos")
          const ups = "../".repeat(dirs.length + 1 + extraUps);
          expect(resolveRelativeSpecPath(`${ups}${targetStem}.adoc`, source)).toBeNull();
          expect(resolveRelativeSpecPath(`/${targetStem}.adoc`, source)).toBeNull();
          expect(resolveRelativeSpecPath(`https://example.com/${targetStem}.adoc`, source)).toBeNull();
          expect(resolveRelativeSpecPath(`./${targetStem}.adoc`, "")).toBeNull();
        }
      ),
      FC_OPTS
    );
  });

  test("specPathSegmentsMatchResolved preserves eidos/ prefix equivalence and case-insensitive superset", () => {
    fc.assert(
      fc.property(
        fc.array(segArb, { minLength: 1, maxLength: 3 }),
        stemArb,
        (dirs, stem) => {
          const bare = [...dirs, `${stem}.adoc`];
          const withEidos = ["eidos", ...bare];
          const upperBare = bare.map((s) => s.toUpperCase());

          expect(specPathSegmentsMatchResolved(bare, withEidos, true, false)).toBe(true);
          expect(specPathSegmentsMatchResolved(withEidos, bare, false, false)).toBe(true);
          expect(specPathSegmentsMatchResolved(withEidos, withEidos, true, false)).toBe(true);
          expect(specPathSegmentsMatchResolved(bare, bare, false, false)).toBe(true);
          // Case-insensitive match is a superset of case-sensitive match
          expect(specPathSegmentsMatchResolved(upperBare, withEidos, true, true)).toBe(true);
        }
      ),
      FC_OPTS
    );
  });

  test("resolveSpecTarget resolves direct IDs and source-relative paths while rejecting escaping explicit relatives", () => {
    fc.assert(
      fc.property(
        segArb,
        segArb,
        stemArb,
        stemArb,
        (d1, d2, s1, s2) => {
          const f1 = `a_${d1}`;
          const f2 = `b_${d2}`;
          const specs: SpecLike[] = [
            { id: "CAP-ONE", path: `eidos/domains/${f1}/${s1}.adoc` },
            { id: "CAP-TWO", path: `eidos/domains/${f2}/${s2}.adoc` },
          ];

          // Direct ID lookup is invariant to sourcePath
          expect(resolveSpecTarget(specs, "CAP-ONE", specs[1].path)?.id).toBe("CAP-ONE");
          expect(resolveSpecTarget(specs, "cap-two")?.id).toBe("CAP-TWO");

          // Valid relative traversal from CAP-ONE -> CAP-TWO
          expect(resolveSpecTarget(specs, `../${f2}/${s2}.adoc`, specs[0].path)?.id).toBe("CAP-TWO");

          // Explicit relative path that escapes root must never fall back to suffix match
          expect(resolveSpecTarget(specs, `../../../../../../${s2}.adoc`, specs[0].path)).toBeUndefined();
        }
      ),
      FC_OPTS
    );
  });

  test("resolveEntityTitle resolves source-relative .adoc paths to human titles via buildEntityLabelIndex", () => {
    fc.assert(
      fc.property(segArb, stemArb, (dir, stem) => {
        const capPath = `eidos/domains/${dir}/${stem}.adoc`;
        const srcPath = `eidos/domains/${dir}/index.adoc`;
        const data = {
          specs: [{ id: "CAP-DEMO", type: "domain/capability", title: "Demo Capability", path: capPath }],
        } as unknown as PortalData;
        const index = buildEntityLabelIndex(data);

        expect(resolveEntityTitle(`./${stem}.adoc`, index, undefined, srcPath)).toBe("Demo Capability");
        expect(resolveEntityTitle("CAP-DEMO", index)).toBe("Demo Capability");
      }),
      FC_OPTS
    );
  });
});
