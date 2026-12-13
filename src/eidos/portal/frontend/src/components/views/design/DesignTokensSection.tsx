import * as React from "react";
import {
  Palette,
  Box,
  Copy,
  Check,
  Code2,
  FileText,
  Sliders,
  Sparkles,
} from "lucide-react";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import {
  formatDisplayTitle,
  humanizeToken,
  humanizeTokenPath,
  resolveEntityTitle,
} from "@/lib/presentation";
import { cn } from "@/lib/utils";
import type { SpecDesignSystem } from "@/types";
import {
  flattenDesignTokenTree,
  formatDesignTokenValue,
  parseSpacingPx,
} from "./designHelpers";

export interface DesignTokensSectionProps {
  designSystems: SpecDesignSystem[];
  activeDS: SpecDesignSystem | undefined;
  onSelectDS: (id: string) => void;
  copiedToken: string | null;
  onCopy: (text: string, label: string) => void;
  labelIndex: Map<string, string>;
}

export function DesignTokensSection({
  designSystems,
  activeDS,
  onSelectDS,
  copiedToken,
  onCopy,
  labelIndex,
}: DesignTokensSectionProps) {
  const flattenedTokenTree = React.useMemo(
    () => flattenDesignTokenTree(activeDS?.tokens),
    [activeDS]
  );

  const formatTokenValue = formatDesignTokenValue;

  const brandColors = [
    { label: "Primary Brand", hex: formatTokenValue(activeDS?.tokens?.color?.brand?.primary?.$value, "#3b82f6"), path: "color.brand.primary", desc: formatTokenValue(activeDS?.tokens?.color?.brand?.primary?.$description) },
    { label: "Primary Hover", hex: formatTokenValue(activeDS?.tokens?.color?.brand?.primary_hover?.$value, "#2563eb"), path: "color.brand.primary_hover", desc: formatTokenValue(activeDS?.tokens?.color?.brand?.primary_hover?.$description) },
    { label: "Accent Highlight", hex: formatTokenValue(activeDS?.tokens?.color?.brand?.accent?.$value, "#8b5cf6"), path: "color.brand.accent", desc: formatTokenValue(activeDS?.tokens?.color?.brand?.accent?.$description) },
  ];

  const feedbackColors = [
    { label: "Success", hex: formatTokenValue(activeDS?.tokens?.color?.feedback?.success?.$value, "#10b981"), path: "color.feedback.success", desc: formatTokenValue(activeDS?.tokens?.color?.feedback?.success?.$description) },
    { label: "Warning", hex: formatTokenValue(activeDS?.tokens?.color?.feedback?.warning?.$value, "#f59e0b"), path: "color.feedback.warning", desc: formatTokenValue(activeDS?.tokens?.color?.feedback?.warning?.$description) },
    { label: "Danger", hex: formatTokenValue(activeDS?.tokens?.color?.feedback?.danger?.$value, "#ef4444"), path: "color.feedback.danger", desc: formatTokenValue(activeDS?.tokens?.color?.feedback?.danger?.$description) },
  ];

  const surfaceColors = [
    { label: "Dark Background", hex: formatTokenValue(activeDS?.tokens?.color?.surface?.dark_bg?.$value, "#090d16"), path: "color.surface.dark_bg", desc: formatTokenValue(activeDS?.tokens?.color?.surface?.dark_bg?.$description) },
    { label: "Dark Surface", hex: formatTokenValue(activeDS?.tokens?.color?.surface?.dark_card?.$value, "#111827"), path: "color.surface.dark_card", desc: formatTokenValue(activeDS?.tokens?.color?.surface?.dark_card?.$description) },
    { label: "Dark Hover", hex: formatTokenValue(activeDS?.tokens?.color?.surface?.dark_card_hover?.$value, "#1f2937"), path: "color.surface.dark_card_hover", desc: formatTokenValue(activeDS?.tokens?.color?.surface?.dark_card_hover?.$description) },
    { label: "Light Background", hex: formatTokenValue(activeDS?.tokens?.color?.surface?.light_bg?.$value, "#f8fafc"), path: "color.surface.light_bg", desc: formatTokenValue(activeDS?.tokens?.color?.surface?.light_bg?.$description) },
    { label: "Light Surface", hex: formatTokenValue(activeDS?.tokens?.color?.surface?.light_card?.$value, "#ffffff"), path: "color.surface.light_card", desc: formatTokenValue(activeDS?.tokens?.color?.surface?.light_card?.$description) },
    { label: "Light Hover", hex: formatTokenValue(activeDS?.tokens?.color?.surface?.light_card_hover?.$value, "#f1f5f9"), path: "color.surface.light_card_hover", desc: formatTokenValue(activeDS?.tokens?.color?.surface?.light_card_hover?.$description) },
  ];

  const allColorSwatches = [...brandColors, ...feedbackColors, surfaceColors[0], surfaceColors[1]];

  const spacingTokens = (
    [
      { name: "Extra Small", raw: activeDS?.tokens?.spacing?.xs?.$value, def: "4px", fallbackPx: 4 },
      { name: "Small", raw: activeDS?.tokens?.spacing?.sm?.$value, def: "8px", fallbackPx: 8 },
      { name: "Medium", raw: activeDS?.tokens?.spacing?.md?.$value, def: "16px", fallbackPx: 16 },
      { name: "Large", raw: activeDS?.tokens?.spacing?.lg?.$value, def: "24px", fallbackPx: 24 },
      { name: "Extra Large", raw: activeDS?.tokens?.spacing?.xl?.$value, def: "32px", fallbackPx: 32 },
    ] as const
  ).map((item) => {
    const val = formatTokenValue(item.raw, item.def);
    return { name: item.name, val, px: parseSpacingPx(val, item.fallbackPx) };
  });

  const radiusTokens = [
    { name: "Small", val: formatTokenValue(activeDS?.tokens?.border?.radius?.sm?.$value, "4px"), cls: "rounded-xs" },
    { name: "Medium", val: formatTokenValue(activeDS?.tokens?.border?.radius?.md?.$value, "8px"), cls: "rounded-md" },
    { name: "Large", val: formatTokenValue(activeDS?.tokens?.border?.radius?.lg?.$value, "12px"), cls: "rounded-xl" },
    { name: "Pill", val: formatTokenValue(activeDS?.tokens?.border?.radius?.full?.$value, "9999px"), cls: "rounded-full" },
  ];

  const typographyTokens = {
    sans: formatTokenValue(
      activeDS?.tokens?.typography?.font_family?.sans?.$value,
      "'Inter', system-ui, -apple-system, sans-serif"
    ),
    mono: formatTokenValue(
      activeDS?.tokens?.typography?.font_family?.mono?.$value,
      "'JetBrains Mono', monospace"
    ),
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="text-sm font-bold text-foreground tracking-tight flex items-center gap-2">
          <Palette className="h-4 w-4 text-primary" />
          Design Tokens Studio
        </h3>
        {designSystems.length > 0 ? (
          <div className="flex flex-wrap items-center gap-2 text-xs">
            {designSystems.map((ds) => {
              const isSel = activeDS?.id === ds.id;
              const dsTitle = formatDisplayTitle(ds.title || ds.brand_name, ds.id);
              return (
                <button
                  key={ds.id}
                  type="button"
                  aria-pressed={isSel}
                  onClick={() => onSelectDS(ds.id)}
                  className={cn(
                    "inline-flex items-center gap-1.5 px-3 py-1 rounded-xl text-xs border transition-colors cursor-pointer",
                    isSel
                      ? "bg-primary/15 text-primary border-primary/40 font-bold"
                      : "bg-card text-muted-foreground border-border/70 hover:text-foreground"
                  )}
                >
                  <span>{dsTitle}</span>
                  {ds.extends && (
                    <span className="text-[10px] text-muted-foreground">
                      extends {resolveEntityTitle(ds.extends, labelIndex)}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        ) : (
          <Badge variant="outline" className="text-xs text-muted-foreground">
            No Design System
          </Badge>
        )}
      </div>

      {!activeDS ? (
        <Card className="p-8 sm:p-12 text-center border border-dashed border-border/80 bg-card/50 rounded-2xl space-y-4">
          <div className="h-12 w-12 rounded-2xl bg-muted/60 border border-border flex items-center justify-center mx-auto text-muted-foreground">
            <Palette className="h-6 w-6 text-muted-foreground" />
          </div>
          <div className="space-y-1.5 max-w-md mx-auto">
            <h4 className="text-base sm:text-lg font-bold text-foreground">No Design Systems Configured</h4>
            <p className="text-xs sm:text-sm text-muted-foreground leading-relaxed">
              No design systems or color, spacing, and typography tokens have been configured yet.
            </p>
          </div>
        </Card>
      ) : (
        <Card className="p-5 space-y-6">
          {/* Preserved id="tokenSwatchesGrid" */}
          <div>
            <div className="flex items-center justify-between mb-3">
              <h4 className="text-xs font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
                <Sparkles className="h-3.5 w-3.5 text-primary" />
                Brand &amp; Status Colors
              </h4>
              <span className="text-[11px] text-muted-foreground">Click any swatch to copy</span>
            </div>
            <div
              id="tokenSwatchesGrid"
              className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-3"
            >
              {allColorSwatches.map((t, idx) => (
                <div
                  key={idx}
                  onClick={() => onCopy(t.hex, t.path)}
                  className="group space-y-2 p-2.5 rounded-xl border border-border/70 bg-muted/20 hover:bg-muted/50 hover:border-primary/50 transition-all flex flex-col items-center text-center cursor-pointer relative"
                  title={t.desc || t.label}
                >
                  <div
                    className="h-10 w-full rounded-lg md-elevation-1 border border-white/10 group-hover:scale-105 transition-transform"
                    style={{ backgroundColor: t.hex }}
                  />
                  <div className="flex items-center gap-1">
                    <span className="font-mono text-[10px] font-bold text-foreground">
                      {t.hex}
                    </span>
                    {copiedToken === t.path ? (
                      <Check className="h-3 w-3 text-emerald-500" />
                    ) : (
                      <Copy className="h-2.5 w-2.5 opacity-0 group-hover:opacity-60 transition-opacity" />
                    )}
                  </div>
                  <span className="text-[10px] text-muted-foreground line-clamp-1">
                    {t.label}
                  </span>
                </div>
              ))}
            </div>
          </div>

          {/* Extended Surface Colors */}
          <div className="pt-4 border-t border-border/60">
            <h4 className="text-xs font-bold text-foreground uppercase tracking-wider mb-3">
              Surfaces &amp; Themes
            </h4>
            <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
              {surfaceColors.map((s, idx) => (
                <div
                  key={idx}
                  onClick={() => onCopy(s.hex, s.path)}
                  className="p-3 rounded-xl border border-border/70 bg-card hover:border-primary/40 transition-all flex flex-col items-center text-center cursor-pointer group"
                  title={s.desc || s.label}
                >
                  <div
                    className="h-8 w-full rounded-md border border-border/60 mb-2"
                    style={{ backgroundColor: s.hex }}
                  />
                  <span className="font-mono text-[10px] font-semibold text-foreground">
                    {s.hex}
                  </span>
                  <span className="text-[10px] text-muted-foreground line-clamp-1 mt-0.5">
                    {s.label}
                  </span>
                </div>
              ))}
            </div>
          </div>

          {/* Spacing & Corner Radius */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 pt-4 border-t border-border/60">
            <div className="space-y-3">
              <h4 className="text-xs font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
                <Sliders className="h-3.5 w-3.5 text-primary" />
                Spacing Scale
              </h4>
              <div className="space-y-2">
                {spacingTokens.map((sp) => (
                  <div
                    key={sp.name}
                    onClick={() => onCopy(sp.val, `spacing.${sp.name}`)}
                    className="flex items-center justify-between p-2 rounded-xl bg-muted/20 border border-border/60 hover:bg-muted/40 transition-colors cursor-pointer text-xs"
                  >
                    <div className="flex items-center gap-2">
                      <span className="font-semibold text-foreground w-24">{sp.name}</span>
                      <span className="font-mono text-[11px] text-muted-foreground w-12">{sp.val}</span>
                    </div>
                    <div className="flex-1 max-w-[160px] flex items-center justify-start px-2">
                      <div
                        className="h-3 bg-primary/60 rounded-xs"
                        style={{ width: `${Math.max(4, Math.min(140, sp.px * 3.5))}px` }}
                      />
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div className="space-y-3">
              <h4 className="text-xs font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
                <Box className="h-3.5 w-3.5 text-indigo-400" />
                Corner Radius
              </h4>
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                {radiusTokens.map((rad) => (
                  <div
                    key={rad.name}
                    onClick={() => onCopy(rad.val, `border.radius.${rad.name}`)}
                    className="p-3 rounded-xl bg-muted/20 border border-border/60 hover:bg-muted/40 transition-colors cursor-pointer flex flex-col items-center text-center gap-2"
                  >
                    <div
                      className={cn(
                        "h-12 w-12 border-2 border-primary bg-primary/10 flex items-center justify-center text-[10px] font-mono font-bold text-primary",
                        rad.cls
                      )}
                    >
                      {rad.val}
                    </div>
                    <span className="text-xs font-semibold text-foreground">
                      {rad.name}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          </div>

          {/* Typography */}
          <div className="pt-4 border-t border-border/60 space-y-3">
            <h4 className="text-xs font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
              <FileText className="h-3.5 w-3.5 text-emerald-400" />
              Typography
            </h4>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div className="p-3.5 rounded-xl bg-muted/20 border border-border/60 space-y-1.5">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-bold text-foreground">Sans-Serif Font Family</span>
                  <Badge variant="outline" className="text-[10px]">Body &amp; UI</Badge>
                </div>
                <p className="text-[11px] text-primary">{typographyTokens.sans}</p>
                <p className="text-xs text-muted-foreground pt-1" style={{ fontFamily: typographyTokens.sans }}>
                  The quick brown fox jumps over the lazy dog. 0123456789
                </p>
              </div>
              <div className="p-3.5 rounded-xl bg-muted/20 border border-border/60 space-y-1.5">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-bold text-foreground">Monospace Font Family</span>
                  <Badge variant="outline" className="text-[10px]">Code</Badge>
                </div>
                <p className="text-[11px] text-primary">{typographyTokens.mono}</p>
                <p className="text-xs text-muted-foreground font-mono pt-1" style={{ fontFamily: typographyTokens.mono }}>
                  0123456789 — ABCDEF abcdef &#123;&#125; [] =&gt;
                </p>
              </div>
            </div>
          </div>

          {/* All Design Tokens Explorer */}
          {flattenedTokenTree.length > 0 && (
            <div className="pt-4 border-t border-border/60 space-y-3">
              <div className="flex items-center justify-between">
                <h4 className="text-xs font-bold text-foreground uppercase tracking-wider flex items-center gap-1.5">
                  <Code2 className="h-3.5 w-3.5 text-primary" />
                  All Design Tokens ({flattenedTokenTree.length})
                </h4>
                <span className="text-[11px] text-muted-foreground">
                  Click any row to copy value
                </span>
              </div>
              <div className="max-h-72 overflow-y-auto rounded-xl border border-border/70 divide-y divide-border/50 bg-muted/10">
                {flattenedTokenTree.map((tk) => (
                  <div
                    key={tk.path}
                    onClick={() => onCopy(tk.value, tk.path)}
                    className="px-3 py-2 flex items-center justify-between gap-3 text-xs hover:bg-muted/40 transition-colors cursor-pointer"
                  >
                    <div className="flex items-center gap-2 min-w-0">
                      {(tk.value.startsWith("#") ||
                        tk.value.startsWith("rgb") ||
                        tk.value.startsWith("color(")) && (
                        <span
                          className="h-3.5 w-3.5 rounded border border-border shrink-0"
                          style={{ backgroundColor: tk.value }}
                        />
                      )}
                      <span className="font-semibold text-foreground truncate">
                        {humanizeTokenPath(tk.path)}
                      </span>
                      {tk.type && (
                        <Badge variant="outline" className="text-[10px]">
                          {humanizeToken(tk.type)}
                        </Badge>
                      )}
                      {tk.description && (
                        <span className="text-[11px] text-muted-foreground truncate hidden md:inline">
                          — {tk.description}
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0 font-mono text-[11px] text-foreground">
                      <span className="truncate max-w-[220px]">{tk.value}</span>
                      {copiedToken === tk.path ? (
                        <Check className="h-3 w-3 text-emerald-500" />
                      ) : (
                        <Copy className="h-3 w-3 text-muted-foreground" />
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </Card>
      )}
    </div>
  );
}
