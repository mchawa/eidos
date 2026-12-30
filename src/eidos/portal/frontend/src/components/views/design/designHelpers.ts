import { humanizeToken, resolveEntityTitle } from "@/lib/presentation";

export type DesignSubTab = "all" | "tokens" | "clients" | "components" | "screens" | "flows";

export function normalizeNamedItem(
  entry: { name?: string; description?: string } | string
): { name: string; description?: string } {
  if (typeof entry === "string") return { name: entry };
  return {
    name: String(entry?.name ?? "default"),
    description: entry?.description ? String(entry.description) : undefined,
  };
}

function safeJsonStringify(value: unknown): string | undefined {
  if (value === undefined) return undefined;
  try {
    return JSON.stringify(value);
  } catch {
    return undefined;
  }
}

export function formatSlotValue(val: unknown, labelIndex: Map<string, string>): string {
  if (typeof val === "string") return resolveEntityTitle(val, labelIndex, humanizeToken(val));
  if (Array.isArray(val)) {
    const parts: string[] = [];
    for (const item of val) {
      if (item === undefined) continue;
      const formatted =
        typeof item === "string"
          ? resolveEntityTitle(item, labelIndex, humanizeToken(item))
          : safeJsonStringify(item);
      if (formatted !== undefined) parts.push(formatted);
    }
    return parts.join(", ");
  }
  if (val && typeof val === "object") {
    const parts: string[] = [];
    for (const [k, v] of Object.entries(val as Record<string, unknown>)) {
      if (v === undefined) continue;
      const formatted =
        typeof v === "string"
          ? resolveEntityTitle(v, labelIndex, humanizeToken(v))
          : safeJsonStringify(v);
      if (formatted !== undefined) {
        parts.push(`${humanizeToken(k)}: ${formatted}`);
      }
    }
    return parts.join(", ");
  }
  return String(val ?? "");
}

export function formatDesignTokenValue(raw: unknown, fallback = ""): string {
  if (raw === null || raw === undefined) return fallback;
  if (typeof raw === "string") return raw || fallback;
  if (typeof raw === "number") return Number.isFinite(raw) ? String(raw) : fallback;
  if (typeof raw === "boolean") return String(raw);
  if (Array.isArray(raw)) {
    const parts: string[] = [];
    for (const item of raw) {
      if (typeof item === "string") {
        parts.push(item);
      } else if (typeof item === "number") {
        if (Number.isFinite(item)) parts.push(String(item));
      } else {
        const serialized = safeJsonStringify(item);
        if (serialized !== undefined) parts.push(serialized);
      }
    }
    const joined = parts.join(", ");
    return joined || fallback;
  }
  if (typeof raw === "object") {
    const obj = raw as Record<string, unknown>;
    const clampedAlpha =
      typeof obj.alpha === "number" && Number.isFinite(obj.alpha)
        ? Math.max(0, Math.min(1, obj.alpha))
        : null;
    const hasAlpha = clampedAlpha !== null && clampedAlpha < 1;
    const colorSpace = typeof obj.colorSpace === "string" ? obj.colorSpace.trim() : "";
    const isColorObject = Boolean(colorSpace) && Array.isArray(obj.components);
    if (
      isColorObject &&
      (obj.components as unknown[]).length >= 3 &&
      (obj.components as unknown[]).every((c) => typeof c === "number" && Number.isFinite(c))
    ) {
      if (colorSpace.toLowerCase() === "srgb") {
        const [r, g, b] = (obj.components as number[]).map((c) =>
          Math.max(0, Math.min(255, Math.round(c * 255)))
        );
        if (hasAlpha) {
          return `rgba(${r}, ${g}, ${b}, ${clampedAlpha})`;
        }
        if (typeof obj.hex === "string" && obj.hex.trim()) {
          return obj.hex.trim();
        }
        return `#${[r, g, b].map((v) => v.toString(16).padStart(2, "0")).join("")}`;
      }
      const comps = (obj.components as number[]).join(" ");
      return hasAlpha
        ? `color(${colorSpace} ${comps} / ${clampedAlpha})`
        : `color(${colorSpace} ${comps})`;
    }
    if (typeof obj.hex === "string" && obj.hex.trim()) {
      const trimmedHex = obj.hex.trim();
      if (hasAlpha) {
        const m6 = /^#([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})$/.exec(trimmedHex);
        if (m6) {
          return `rgba(${Number.parseInt(m6[1], 16)}, ${Number.parseInt(m6[2], 16)}, ${Number.parseInt(m6[3], 16)}, ${clampedAlpha})`;
        }
        const m3 = /^#([0-9a-fA-F])([0-9a-fA-F])([0-9a-fA-F])$/.exec(trimmedHex);
        if (m3) {
          return `rgba(${Number.parseInt(m3[1] + m3[1], 16)}, ${Number.parseInt(m3[2] + m3[2], 16)}, ${Number.parseInt(m3[3] + m3[3], 16)}, ${clampedAlpha})`;
        }
      }
      return trimmedHex;
    }
    if (isColorObject) {
      return fallback;
    }
    if (typeof obj.value === "number" && typeof obj.unit === "string") {
      return Number.isFinite(obj.value) ? `${obj.value}${obj.unit}` : fallback;
    }
    try {
      return JSON.stringify(raw) || fallback;
    } catch {
      return fallback;
    }
  }
  return fallback;
}

export function parseSpacingPx(val: string, fallbackPx: number): number {
  const trimmed = val.trim();
  const pxMatch = /^(-?\d+(?:\.\d+)?)\s*px$/i.exec(trimmed);
  if (pxMatch) return Math.max(0, Number.parseFloat(pxMatch[1]));
  const remMatch = /^(-?\d+(?:\.\d+)?)\s*(?:rem|em)$/i.exec(trimmed);
  if (remMatch) return Math.max(0, Number.parseFloat(remMatch[1]) * 16);
  const numMatch = /^(-?\d+(?:\.\d+)?)$/.exec(trimmed);
  if (numMatch) return Math.max(0, Number.parseFloat(numMatch[1]));
  return fallbackPx;
}

export interface FlattenedToken {
  path: string;
  value: string;
  type?: string;
  description?: string;
}

export function flattenDesignTokenTree(tokens: unknown): FlattenedToken[] {
  const out: FlattenedToken[] = [];
  const walk = (node: any, prefix: string) => {
    if (!node || typeof node !== "object") return;
    if ("$value" in node) {
      out.push({
        path: prefix,
        value: formatDesignTokenValue(node.$value),
        type: node.$type ? String(node.$type) : undefined,
        description: node.$description ? String(node.$description) : undefined,
      });
      return;
    }
    for (const [k, v] of Object.entries(node)) {
      if (k.startsWith("$")) continue;
      walk(v, prefix ? `${prefix}.${k}` : k);
    }
  };
  if (tokens) {
    walk(tokens, "");
  }
  return out;
}
