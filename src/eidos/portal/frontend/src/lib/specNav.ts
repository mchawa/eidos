/**
 * In-portal specification navigation.
 *
 * AsciiDoc bodies reference other living specifications through `xref:` macros, `<<ID>>` cross
 * references and relative `link:path/to/spec.adoc[]` macros. The portal is a single-page app, so such
 * targets must never trigger a browser navigation: the reader marks them and publishes the raw target
 * on this tiny event bus; the App shell resolves it against the loaded spec catalog.
 */

import { safeDecodeURIComponent } from "@/lib/utils";

export const SPEC_NAV_EVENT = "eidos:navigate-spec";

export interface SpecNavDetail {
  /** Raw target as written in the document: a spec ID (`CAP-USAGE-BILLING`) or a relative `.adoc`/`.html` path. */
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

/** True for `foo/bar.adoc`, `../x.adoc#frag`, `/eidos/x.adoc`, and the `.html` form Asciidoctor emits for `xref:x.adoc[]`. */
export function isSpecDocumentPath(href: string): boolean {
  const normalized = href.replace(/[\u0000-\u001F]+/g, "").trim();
  if (
    !normalized ||
    /^[a-z][a-z0-9+.-]*:/i.test(normalized) ||
    normalized.startsWith("#") ||
    normalized.startsWith("\\") ||
    /^[\/\\]{2}/.test(normalized)
  ) {
    return false;
  }
  const path = normalized.split("#")[0];
  return /\.(adoc|html)$/i.test(path);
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
  for (const seg of path
    .split("#")[0]
    .replace(/\.html$/i, ".adoc")
    .split("/")) {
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
  const clean = safeDecodeURIComponent(sourcePath)
    .trim()
    .split("#")[0]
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
  const targetPath = normalizedTarget
    .split("#")[0]
    .replace(/\.html$/i, ".adoc")
    .trim();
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
 * Resolve a relative `.adoc`/`.html` target against an originating spec's directory using POSIX
 * path semantics (stripping `#fragment`, normalizing `\` to `/` and `.html` to `.adoc`).
 * Returns `null` if `sourcePath` is missing, the target is rooted/external, or `..` escapes root.
 */
export function resolveRelativeSpecPath(
  rawTarget: string,
  sourcePath?: string | null
): string | null {
  const normSource = normalizeSourcePath(String(sourcePath || ""));
  if (!normSource) return null;
  const normTarget = safeDecodeURIComponent(String(rawTarget || ""))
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

/** Resolve a raw xref target to a spec of the catalog (by ID first, then source-relative path, then suffix). */
export function resolveSpecTarget<T extends SpecLike>(
  specs: T[],
  rawTarget: string,
  sourcePath?: string
): T | undefined {
  const rawNormalized = safeDecodeURIComponent(rawTarget).replace(/[\u0000-\u001F]+/g, "").trim();
  const target = rawNormalized.replace(/^#/, "").replace(/\\/g, "/");
  if (!target) return undefined;

  const byId = specs.find((s) => s.id === target) ?? specs.find((s) => s.id.toLowerCase() === target.toLowerCase());
  if (byId) return byId;

  if (target.startsWith("//") || rawNormalized.startsWith("\\")) {
    return undefined;
  }

  const isRootedTarget = target.startsWith("/");
  const eidosIdx = isRootedTarget ? target.lastIndexOf("/eidos/") : -1;
  const normalizedDocTarget =
    eidosIdx >= 0
      ? target.slice(eidosIdx + 1)
      : isRootedTarget
      ? target.replace(/^\/+/, "")
      : target;
  if (!isSpecDocumentPath(normalizedDocTarget)) return undefined;

  const normSource = sourcePath ? normalizeSourcePath(sourcePath) : "";
  const isExplicitRelative =
    !isRootedTarget &&
    (normalizedDocTarget.startsWith("./") || normalizedDocTarget.startsWith("../"));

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
