/**
 * In-portal specification navigation.
 *
 * Markdown bodies reference other living specifications through relative `.md` links
 * (`[label](./spec.md)`) and `#ID` links. The portal is a single-page app, so such
 * targets must never trigger a browser navigation: the reader marks them and publishes the raw target
 * on this tiny event bus; the App shell resolves it against the loaded spec catalog.
 */

import { safeDecodeURIComponent } from "@/lib/utils";

export const SPEC_NAV_EVENT = "eidos:navigate-spec";

export interface SpecNavDetail {
  /** Raw target as written in the document: a spec ID (`CAP-USAGE-BILLING`) or a relative `.md` path. */
  target: string;
  /** Navigation mode: `"entity"` routes to the domain/architecture view; `"reader"` opens SpecReader in CatalogView. */
  mode?: "entity" | "reader";
  /** Optional repo-relative path of the originating spec document, used to resolve `./` and `../` links. */
  sourcePath?: string;
}

export interface SpecLike {
  id: string;
  path: string;
}

const SPEC_ID_RE = /^[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9_]+)+$/;

export function looksLikeSpecId(value: string): boolean {
  return SPEC_ID_RE.test(value);
}

/** True for `foo/bar.md`, `../x.md#frag`, and `/eidos/x.md`. */
export function isSpecDocumentPath(href: string): boolean {
  const normalized = href.replace(/[\u0000-\u001F]+/g, "").trim();
  const decoded = safeDecodeURIComponent(normalized).replace(/[\u0000-\u001F]+/g, "").trim();
  for (const candidate of [normalized, decoded]) {
    if (
      !candidate ||
      /^[a-z][a-z0-9+.-]*:/i.test(candidate) ||
      candidate.startsWith("#") ||
      candidate.startsWith("\\") ||
      /^[\/\\]{2}/.test(candidate)
    ) {
      return false;
    }
  }
  const path = normalized.split("#")[0];
  return /\.md$/i.test(path);
}

export function requestSpecNavigation(
  target: string,
  options?: { mode?: "entity" | "reader"; sourcePath?: string }
): void {
  const detail: SpecNavDetail = { target };
  if (options?.mode) detail.mode = options.mode;
  if (options?.sourcePath) detail.sourcePath = options.sourcePath;
  window.dispatchEvent(new CustomEvent<SpecNavDetail>(SPEC_NAV_EVENT, { detail }));
}

function pathSegments(path: string): string[] {
  const stack: string[] = [];
  for (const seg of path.split("/")) {
    if (!seg || seg === ".") continue;
    if (seg === "..") {
      if (stack.length > 0) stack.pop();
    } else {
      stack.push(seg);
    }
  }
  return stack;
}

function normalizeSourcePath(sourcePath: string): string {
  const withoutFrag = String(sourcePath || "")
    .trim()
    .replace(/(\.md)#.*$/i, "$1");
  const clean = safeDecodeURIComponent(withoutFrag)
    .trim()
    .replace(/\\/g, "/");
  if (!clean) return "";
  const eidosIdx = clean.startsWith("/") ? clean.lastIndexOf("/eidos/") : -1;
  if (eidosIdx >= 0) return clean.slice(eidosIdx + 1);
  return clean.replace(/^\/+/, "");
}

function resolveRelativeSpecSegmentsNormalized(
  normalizedTarget: string,
  normalizedSource: string
): { segments: string[]; sourceHasEidos: boolean } | null {
  const targetPath = normalizedTarget.trim();
  if (
    !normalizedSource ||
    !targetPath ||
    targetPath.startsWith("/") ||
    /^[a-z][a-z0-9+.-]*:/i.test(targetPath)
  ) {
    return null;
  }

  const stack: string[] = [];
  for (const seg of normalizedSource.split("/").slice(0, -1)) {
    if (!seg || seg === ".") continue;
    if (seg === "..") {
      if (stack.length > 0) stack.pop();
    } else {
      stack.push(seg);
    }
  }
  const sourceHasEidos = stack[0]?.toLowerCase() === "eidos";

  for (const seg of targetPath.split("/")) {
    if (!seg || seg === ".") continue;
    if (seg === "..") {
      if (stack.length === 0) return null;
      stack.pop();
    } else {
      stack.push(seg);
    }
  }

  return stack.length > 0 ? { segments: stack, sourceHasEidos } : null;
}

/**
 * Resolve a relative `.md` target against an originating spec's directory using POSIX
 * path semantics (stripping `#fragment` and normalizing `\` to `/`).
 * Returns `null` if `sourcePath` is missing, the target is rooted/external, or `..` escapes root.
 */
export function resolveRelativeSpecPath(
  rawTarget: string,
  sourcePath?: string | null
): string | null {
  const normSource = normalizeSourcePath(String(sourcePath || ""));
  if (!normSource) return null;
  const rawWithoutFrag = String(rawTarget || "").trim().split("#")[0];
  const normTarget = safeDecodeURIComponent(rawWithoutFrag)
    .trim()
    .replace(/\\/g, "/");
  const resolved = resolveRelativeSpecSegmentsNormalized(normTarget, normSource);
  return resolved ? resolved.segments.join("/") : null;
}

function equalSegments(a: string[], b: string[], caseInsensitive: boolean): boolean {
  if (a.length !== b.length) return false;
  return a.every((seg, i) =>
    caseInsensitive ? seg.toLowerCase() === b[i].toLowerCase() : seg === b[i]
  );
}

/**
 * Compare a candidate spec's segments against a source-resolved path while honoring leading
 * `eidos/` prefix equivalence only when the two paths disagree on including `eidos/` and the
 * relative traversal did not escape above `eidos/`.
 */
export function specPathSegmentsMatchResolved(
  specSegs: string[],
  resolvedSegs: string[],
  sourceHasEidos: boolean,
  caseInsensitive = false
): boolean {
  if (specSegs.length === 0 || resolvedSegs.length === 0) return false;
  const specHasEidos = specSegs[0]?.toLowerCase() === "eidos";
  if (sourceHasEidos === specHasEidos) {
    return equalSegments(specSegs, resolvedSegs, caseInsensitive);
  }
  if (sourceHasEidos && !specHasEidos) {
    return (
      resolvedSegs[0]?.toLowerCase() === "eidos" &&
      equalSegments(specSegs, resolvedSegs.slice(1), caseInsensitive)
    );
  }
  return equalSegments(specSegs.slice(1), resolvedSegs, caseInsensitive);
}

function normalizeRootedPathStrict(rootedPath: string): string | null {
  const stack: string[] = [];
  for (const seg of rootedPath.split("/")) {
    if (!seg || seg === ".") continue;
    if (seg === "..") {
      if (stack.length === 0) return null;
      stack.pop();
    } else {
      stack.push(seg);
    }
  }
  return "/" + stack.join("/");
}

/** Resolve a raw xref target to a spec of the catalog (by ID first, then source-relative path, then suffix). */
export function resolveSpecTarget<T extends SpecLike>(
  specs: T[],
  rawTarget: string,
  sourcePath?: string
): T | undefined {
  const rawClean = String(rawTarget || "").replace(/[\u0000-\u001F]+/g, "").trim();
  if (!rawClean) return undefined;

  const rawDecoded = safeDecodeURIComponent(rawClean).replace(/[\u0000-\u001F]+/g, "").trim();
  const idCandidate = rawDecoded.replace(/^#/, "").replace(/\\/g, "/");
  if (!idCandidate) return undefined;

  const byId =
    specs.find((s) => s.id === idCandidate) ??
    specs.find((s) => s.id.toLowerCase() === idCandidate.toLowerCase());
  if (byId) return byId;

  if (
    rawClean.startsWith("//") ||
    rawClean.startsWith("\\") ||
    rawDecoded.startsWith("//") ||
    rawDecoded.startsWith("\\")
  ) {
    return undefined;
  }

  // Split #fragment BEFORE percent-decoding so filenames containing encoded `%23` (e.g. `cap%20%231.md`) resolve cleanly.
  const rawPathOnly = rawClean.split("#")[0].trim();
  if (!isSpecDocumentPath(rawPathOnly)) return undefined;

  const decodedPath = safeDecodeURIComponent(rawPathOnly)
    .replace(/[\u0000-\u001F]+/g, "")
    .trim()
    .replace(/\\/g, "/");
  if (!decodedPath || decodedPath.startsWith("//")) return undefined;

  const isRootedTarget = decodedPath.startsWith("/");
  let normalizedDocTarget = decodedPath;
  if (isRootedTarget) {
    const normalizedRooted = normalizeRootedPathStrict(decodedPath);
    if (normalizedRooted === null) return undefined;
    const rawEidosIdx = decodedPath.lastIndexOf("/eidos/");
    if (rawEidosIdx >= 0) {
      const afterEidos = decodedPath.slice(rawEidosIdx + "/eidos/".length);
      if (normalizeRootedPathStrict("/" + afterEidos) === null) return undefined;
    }
    const eidosIdx = normalizedRooted.lastIndexOf("/eidos/");
    normalizedDocTarget =
      eidosIdx >= 0
        ? normalizedRooted.slice(eidosIdx + 1)
        : normalizedRooted.replace(/^\/+/, "");
  }

  const normSource = sourcePath ? normalizeSourcePath(sourcePath) : "";
  const hasParentTraversal = normalizedDocTarget.split("/").includes("..");
  const isExplicitRelative =
    !isRootedTarget &&
    (normalizedDocTarget.startsWith("./") ||
      normalizedDocTarget.startsWith("../") ||
      hasParentTraversal);

  if (normSource && !isRootedTarget) {
    const resolved = resolveRelativeSpecSegmentsNormalized(normalizedDocTarget, normSource);
    if (resolved) {
      let ciMatch: T | undefined;
      for (const s of specs) {
        const have = pathSegments(s.path.replace(/\\/g, "/"));
        if (specPathSegmentsMatchResolved(have, resolved.segments, resolved.sourceHasEidos, false)) {
          return s;
        }
        if (
          !ciMatch &&
          specPathSegmentsMatchResolved(have, resolved.segments, resolved.sourceHasEidos, true)
        ) {
          ciMatch = s;
        }
      }
      if (ciMatch) return ciMatch;
    }
    if (isExplicitRelative) {
      return undefined;
    }
  }

  const wanted = pathSegments(normalizedDocTarget);
  if (wanted.length === 0) return undefined;

  const matches = specs.filter((s) => {
    const have = pathSegments(s.path.replace(/\\/g, "/"));
    if (have.length < wanted.length) return false;
    return wanted.every((seg, i) => have[have.length - wanted.length + i] === seg);
  });
  if (matches.length === 0) return undefined;
  // Prefer the most specific (shortest) path when a bare filename is ambiguous.
  return matches.sort((a, b) => a.path.length - b.path.length)[0];
}
