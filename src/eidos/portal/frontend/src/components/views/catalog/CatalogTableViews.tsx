import * as React from "react";
import {
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  FileText,
  Folder,
  FolderOpen,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { formatDisplayTitle, formatSpecType } from "@/lib/presentation";
import { cn } from "@/lib/utils";
import type { HierarchyBranch } from "./catalogTree";
import type { SpecItem } from "@/types";

function SpecValidityLabel({
  isValid,
  iconSizeClassName = "h-3 w-3",
}: {
  isValid?: boolean;
  iconSizeClassName?: string;
}) {
  return isValid ? (
    <span className="inline-flex items-center gap-1 text-emerald-500 font-semibold text-[11px]">
      <CheckCircle2 className={iconSizeClassName} aria-hidden="true" />
      Valid
    </span>
  ) : (
    <span className="inline-flex items-center gap-1 text-red-500 font-semibold text-[11px]">
      <AlertCircle className={iconSizeClassName} aria-hidden="true" />
      Needs Attention
    </span>
  );
}

export interface CatalogTableViewsProps {
  viewMode: "hierarchy" | "flat";
  searchQuery: string;
  filteredSpecs: SpecItem[];
  hierarchicalBranches: HierarchyBranch[];
  expandedNodes: Record<string, boolean>;
  onToggleRow: (nodeKey: string, defaultExpanded?: boolean) => void;
  onSelectDoc: (specRef: string, sourcePath?: string) => void;
  resolveSpecSection: (spec: SpecItem) => string;
}

export function CatalogTableViews({
  viewMode,
  searchQuery,
  filteredSpecs,
  hierarchicalBranches,
  expandedNodes,
  onToggleRow,
  onSelectDoc,
  resolveSpecSection,
}: CatalogTableViewsProps) {
  return (
    <div
      tabIndex={0}
      role="region"
      aria-label="Living specifications directory table"
      className="table-wrapper border-y border-border/70 max-h-[70vh]"
    >
      <table id="specsTreeGridTable" className="w-full text-left text-xs">
        <thead className="bg-background/95 backdrop-blur-xs border-b border-border text-muted-foreground font-semibold uppercase tracking-wider text-[10px]">
          <tr>
            <th className="py-3 px-4 w-5/12">Document</th>
            <th className="py-3 px-4 w-2/12">Category</th>
            <th className="py-3 px-4 w-3/12">Section</th>
            <th className="py-3 px-4 w-2/12">Status</th>
          </tr>
        </thead>
        <tbody id="specsTreeGridBody" className="divide-y divide-border/60">
          {filteredSpecs.length === 0 ? (
            <tr>
              <td colSpan={4} className="py-12 text-center text-muted-foreground">
                No documents match "{searchQuery}".
              </td>
            </tr>
          ) : viewMode === "hierarchy" ? (
            hierarchicalBranches.map((branch) => {
              if (branch.total === 0) return null;
              const isCatExpanded = Boolean(expandedNodes[branch.id]);

              return (
                <React.Fragment key={branch.id}>
                  {/* LEVEL 1: Category Header Row */}
                  <tr
                    onClick={() => onToggleRow(branch.id)}
                    className="bg-muted/25 hover:bg-muted/50 cursor-pointer select-none transition-colors border-t border-border/80"
                  >
                    <td colSpan={3} className="py-2.5 px-4">
                      <button
                        type="button"
                        aria-expanded={isCatExpanded}
                        onClick={(e) => {
                          e.stopPropagation();
                          onToggleRow(branch.id);
                        }}
                        className="flex items-center gap-2.5 w-full text-left cursor-pointer"
                      >
                        <span className="p-1 rounded-md text-muted-foreground hover:text-foreground transition-colors">
                          {isCatExpanded ? (
                            <ChevronDown className="h-4 w-4" aria-hidden="true" />
                          ) : (
                            <ChevronRight className="h-4 w-4" aria-hidden="true" />
                          )}
                        </span>
                        <div className={cn("p-1.5 rounded-lg shrink-0", branch.badgeBg)}>
                          {isCatExpanded ? (
                            <FolderOpen className="h-4 w-4" aria-hidden="true" />
                          ) : (
                            <Folder className="h-4 w-4" aria-hidden="true" />
                          )}
                        </div>
                        <div className="flex items-center gap-2 min-w-0">
                          <span className="font-bold text-xs text-foreground tracking-tight">
                            {branch.name}
                          </span>
                          <span className="text-[11px] text-muted-foreground hidden sm:inline truncate">
                            • {branch.description}
                          </span>
                        </div>
                      </button>
                    </td>
                    <td className="py-2.5 px-4">
                      <div className="flex items-center gap-2">
                        <span className="text-[11px] px-2 py-0.5 rounded-full bg-primary/10 text-primary font-semibold">
                          {branch.total} {branch.total === 1 ? "item" : "items"}
                        </span>
                        <span className="text-emerald-500 text-[11px] font-semibold">
                          {branch.validCount}/{branch.total} Valid
                        </span>
                      </div>
                    </td>
                  </tr>

                  {/* LEVEL 2 & 3: Subgroups and Child Documents */}
                  {isCatExpanded &&
                    branch.subgroups.map((subgroup) => {
                      const isSgExpanded = expandedNodes[subgroup.id] !== false;
                      const hasChildren = subgroup.specs.length > 0;
                      const SgIcon = subgroup.icon || Folder;

                      return (
                        <React.Fragment key={subgroup.id}>
                          {/* LEVEL 2: SubGroup / Parent Entity Row */}
                          <tr
                            onClick={
                              !subgroup.parentSpec && hasChildren
                                ? () => onToggleRow(subgroup.id, true)
                                : undefined
                            }
                            className={cn(
                              "hover:bg-muted/30 transition-colors border-t border-border/40 group",
                              !subgroup.parentSpec && hasChildren && "cursor-pointer"
                            )}
                          >
                            <td className="py-2 px-4 pl-9">
                              <div className="flex items-center gap-2">
                                {hasChildren ? (
                                  <button
                                    type="button"
                                    aria-label={`Toggle ${subgroup.name}`}
                                    aria-expanded={isSgExpanded}
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      onToggleRow(subgroup.id, true);
                                    }}
                                    className="p-0.5 rounded text-muted-foreground hover:text-foreground cursor-pointer"
                                  >
                                    {isSgExpanded ? (
                                      <ChevronDown className="h-3.5 w-3.5" />
                                    ) : (
                                      <ChevronRight className="h-3.5 w-3.5" />
                                    )}
                                  </button>
                                ) : (
                                  <span className="w-4" />
                                )}
                                <SgIcon className="h-3.5 w-3.5 text-muted-foreground shrink-0" />
                                {subgroup.parentSpec ? (
                                  <button
                                    type="button"
                                    onClick={() => onSelectDoc(subgroup.parentSpec!.id)}
                                    className="flex items-center gap-2 cursor-pointer hover:underline min-w-0 text-left"
                                  >
                                    <span className="text-foreground font-semibold truncate max-w-md group-hover:text-primary transition-colors">
                                      {formatDisplayTitle(subgroup.parentSpec.title, subgroup.parentSpec.id)}
                                    </span>
                                  </button>
                                ) : (
                                  <span className="font-semibold text-foreground text-xs">
                                    {subgroup.name}
                                  </span>
                                )}
                                {hasChildren && (
                                  <span className="text-[11px] text-muted-foreground">
                                    ({subgroup.specs.length})
                                  </span>
                                )}
                              </div>
                            </td>
                            <td className="py-2 px-4">
                              {subgroup.parentSpec ? (
                                <Badge variant="outline" className="text-[10px]">
                                  {formatSpecType(subgroup.parentSpec.type)}
                                </Badge>
                              ) : (
                                <span className="text-[11px] text-muted-foreground">
                                  {subgroup.badge || "Group"}
                                </span>
                              )}
                            </td>
                            <td className="py-2 px-4 text-muted-foreground text-[11px] truncate max-w-xs">
                              {subgroup.parentSpec
                                ? branch.name
                                : `${subgroup.specs.length} ${subgroup.specs.length === 1 ? "document" : "documents"}`}
                            </td>
                            <td className="py-2 px-4">
                              {subgroup.parentSpec ? (
                                <SpecValidityLabel isValid={subgroup.parentSpec.is_valid} />
                              ) : (
                                <span className="text-muted-foreground text-[11px]">
                                  {subgroup.specs.filter((s) => s.is_valid).length}/{subgroup.specs.length} Valid
                                </span>
                              )}
                            </td>
                          </tr>

                          {/* LEVEL 3: Leaf Documents under Subgroup */}
                          {isSgExpanded &&
                            hasChildren &&
                            subgroup.specs.map((spec) => (
                              <tr
                                key={spec.id}
                                onClick={() => onSelectDoc(spec.id)}
                                className="hover:bg-muted/40 cursor-pointer transition-colors group"
                              >
                                <td className="py-2 px-4 pl-16">
                                  <button
                                    type="button"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      onSelectDoc(spec.id);
                                    }}
                                    className="flex items-center gap-2 min-w-0 text-left cursor-pointer"
                                  >
                                    <FileText className="h-3.5 w-3.5 text-muted-foreground shrink-0 group-hover:text-primary transition-colors" aria-hidden="true" />
                                    <span className="text-foreground font-medium truncate max-w-md group-hover:text-primary transition-colors">
                                      {formatDisplayTitle(spec.title, spec.id)}
                                    </span>
                                  </button>
                                </td>
                                <td className="py-2 px-4">
                                  <Badge variant="outline" className="text-[10px]">
                                    {formatSpecType(spec.type)}
                                  </Badge>
                                </td>
                                <td className="py-2 px-4 text-muted-foreground text-[11px] truncate max-w-xs">
                                  {subgroup.name}
                                </td>
                                <td className="py-2 px-4">
                                  <SpecValidityLabel isValid={spec.is_valid} />
                                </td>
                              </tr>
                            ))}
                        </React.Fragment>
                      );
                    })}
                </React.Fragment>
              );
            })
          ) : (
            // List View
            filteredSpecs.map((spec) => (
              <tr
                key={spec.id}
                onClick={() => onSelectDoc(spec.id)}
                className="hover:bg-muted/30 cursor-pointer transition-colors group"
              >
                <td className="py-2.5 px-4">
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      onSelectDoc(spec.id);
                    }}
                    className="flex items-center gap-2 min-w-0 text-left cursor-pointer"
                  >
                    <FileText className="h-3.5 w-3.5 text-muted-foreground shrink-0 group-hover:text-primary transition-colors" aria-hidden="true" />
                    <span className="text-foreground font-medium truncate max-w-md group-hover:text-primary transition-colors">
                      {formatDisplayTitle(spec.title, spec.id)}
                    </span>
                  </button>
                </td>
                <td className="py-2.5 px-4">
                  <Badge variant="outline" className="text-[10px]">
                    {formatSpecType(spec.type)}
                  </Badge>
                </td>
                <td className="py-2.5 px-4 text-muted-foreground text-[11px] truncate max-w-sm">
                  {resolveSpecSection(spec)}
                </td>
                <td className="py-2.5 px-4">
                  <SpecValidityLabel isValid={spec.is_valid} iconSizeClassName="h-3.5 w-3.5" />
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}
