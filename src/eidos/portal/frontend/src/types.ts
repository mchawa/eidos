/**
 * Data contracts for the Eidos Living Web Portal.
 */

export interface SpecOverview {
  total_specs: number;
  valid_specs: number;
  is_clean: boolean;
  components_count: number;
  deltas_count: number;
  design_systems_count: number;
  ui_components_count: number;
  screens_count: number;
  clients_count: number;
  flows_count: number;
  explorations_count: number;
  memories_count?: number;
  active_memories_count?: number;
  domains_count?: number;
  capabilities_count?: number;
  policies_count?: number;
  personas_count?: number;
  invariants_count?: number;
  decisions_count?: number;
  system_id: string;
  system_title: string;
  repo_status?: string;
  active_branch?: string;
}

export interface SpecDecision {
  id: string;
  title: string;
  decision: string;
  rationale: string;
  rejected_alternatives?: Array<{
    option: string;
    reason_rejected: string;
  }>;
  graduated_from?: string;
  source_entity?: string;
  source_id?: string;
  source_type?: string;
}

export interface SpecComponent {
  id: string;
  title: string;
  container_type: string;
  runtime: string;
  source_path: string;
  domain?: string;
  tier?: string;
  tier_name?: string;
  responsibility?: string;
  summary?: string;
  internal_components: Array<{
    id: string;
    title: string;
    responsibility: string;
    source_path?: string | string[];
    spec_path?: string;
    file_path?: string;
    status?: string;
    description?: string;
    consumes_components?: string[];
    invariants?: Array<{
      id: string;
      rule: string;
      test_binding?: string;
    }>;
    decisions?: SpecDecision[];
  }>;
  dependencies: {
    internal_containers?: string[];
    internal_components?: string[];
    external_services?: string[];
  };
  contracts: {
    provides?: string[];
    consumes?: string[];
  };
  decisions?: SpecDecision[];
  invariants?: Array<{
    id: string;
    rule: string;
    test_binding?: string;
  }>;
  description?: string;
}

export interface SpecContract {
  id: string;
  title: string;
  protocol: string;
  custom_protocol?: string | null;
  container: string;
  specification_file: string;
  description?: string;
}

export interface SpecDomain {
  id: string;
  title: string;
  mission: string;
  classification?: string;
  capabilities?: string[];
  boundaries?: {
    responsibilities?: string[];
    out_of_scope?: string[];
  };
  body?: string;
  path?: string;
}

export interface SpecCapability {
  id: string;
  title: string;
  domain: string;
  summary: string;
  status?: string;
  version?: string;
  business?: {
    jtbd?: string;
    personas?: string[];
    policies?: string[];
  };
  technical?: {
    containers?: string[];
    components?: string[];
    contracts?: string[];
    invariants?: Array<{
      id: string;
      rule: string;
      test_binding?: string;
    }>;
  };
  invariants?: Array<{
    id: string;
    rule: string;
    test_binding?: string;
  }>;
  body?: string;
  path?: string;
}

export interface SpecPersona {
  id: string;
  title: string;
  role: string;
  role_type?: string;
  archetype: string;
  goals?: string[];
  pain_points?: string[];
  interaction_modes?: string[];
  body?: string;
  path?: string;
}

export interface SpecPolicy {
  id: string;
  title: string;
  category: string;
  severity: string;
  status?: string;
  invariants?: Array<{
    id: string;
    rule: string;
    test_binding?: string;
  }>;
  decisions?: SpecDecision[];
  body?: string;
  path?: string;
}

export interface SpecInvariant {
  id: string;
  title?: string;
  rule: string;
  category: string;
  severity?: string;
  source_type: "policy" | "capability" | "container" | "component" | string;
  source_title?: string;
  test_binding?: string;
  path?: string;
}

export interface SpecMutation {
  operation: string;
  target: string;
  title?: string;
  details?: string;
  expect?: Record<string, any>;
}

export interface SpecDelta {
  id: string;
  title: string;
  kind: string;
  status: "proposed" | "in_review" | "approved" | "applied" | "rejected" | "archived" | string;
  is_archived?: boolean;
  motivation?: string;
  mutations?: SpecMutation[];
  affects?: {
    containers?: string[];
    components?: string[];
    capabilities?: string[];
    contracts?: string[];
    domains?: string[];
    policies?: string[];
  };
  blast_radius?: {
    impacted_personas?: string[];
    impacted_components?: string[];
    impacted_containers?: string[];
    impacted_design_systems?: string[];
    impacted_screens?: string[];
    invariants_to_enforce?: string[];
    impact_level?: string;
    domains?: string[];
    components?: string[];
    [key: string]: any;
  };
  vcs?: { branch?: string };
  body?: string;
  path?: string;
}

export interface SpecUIVariant {
  name: string;
  description?: string;
}

export interface SpecUIComponent {
  id: string;
  title?: string;
  design_system: string;
  category?: string;
  component_type?: string;
  status?: string;
  variants?: Array<SpecUIVariant | string>;
  states?: Array<SpecScreenState | string>;
  invariants?: Array<{
    id: string;
    rule: string;
    test_binding?: string;
  }>;
  tokens_used?: string[];
  description?: string;
  body?: string;
}

export interface SpecClient {
  id: string;
  title?: string;
  platform?: string;
  client_type?: string;
  target_audience?: string;
  design_system?: string;
  container?: string;
  capabilities?: string[];
  screens?: string[];
  flows?: string[];
  description?: string;
  body?: string;
}

export interface SpecFlowStep {
  step: number;
  title?: string;
  action: string;
  outcome?: string;
  screen?: string;
  client?: string;
  target_screen?: string;
}

export interface SpecFlow {
  id: string;
  title?: string;
  client?: string | null;
  clients?: string[];
  trigger?: string;
  status?: string;
  flow_type?: string;
  steps?: SpecFlowStep[];
  capabilities?: string[];
  mermaid?: string;
  description?: string;
  body?: string;
}

export interface SpecScreenState {
  name: string;
  description?: string;
}

export interface SpecScreen {
  id: string;
  title?: string;
  client?: string;
  route?: string;
  layout?: string;
  system_ref?: string;
  components?: string[];
  states?: SpecScreenState[] | string[];
  slots?: Record<string, string | string[] | Record<string, unknown>>;
  capabilities?: string[];
  mermaid?: string;
  description?: string;
  body?: string;
  path?: string;
}

export interface SpecDesignSystemTokenItem {
  $value: string;
  $type?: string;
  $description?: string;
}

export interface SpecDesignSystemTokens {
  color?: {
    brand?: Record<string, SpecDesignSystemTokenItem>;
    surface?: Record<string, SpecDesignSystemTokenItem>;
    border?: Record<string, SpecDesignSystemTokenItem>;
    feedback?: Record<string, SpecDesignSystemTokenItem>;
    [key: string]: any;
  };
  spacing?: Record<string, SpecDesignSystemTokenItem>;
  border?: {
    radius?: Record<string, SpecDesignSystemTokenItem>;
    [key: string]: any;
  };
  typography?: {
    font_family?: Record<string, SpecDesignSystemTokenItem>;
    [key: string]: any;
  };
  [key: string]: any;
}

export interface SpecDesignSystem {
  id: string;
  title?: string;
  client?: string;
  brand_name?: string;
  extends?: string | null;
  version?: string;
  tokens_file?: string;
  tokens_warning?: string;
  tokens?: SpecDesignSystemTokens;
}

export interface SpecExploration {
  id: string;
  title: string;
  status: "proposed" | "in_progress" | "adopted" | "discarded" | "archived" | string;
  is_archived?: boolean;
  hypothesis: string;
  exit_criteria?:
    | {
        max_duration?: string;
        benchmark?: string;
        [key: string]: any;
      }
    | string[];
  findings?: string;
  recommendation?: string;
  resulting_deltas?: string[];
  decision?: {
    outcome?: string;
    resulting_deltas?: string[];
    learnings?: string;
    findings?: string;
    recommendation?: string;
  };
  body?: string;
  path?: string;
}

export interface PortalMemory {
  id: string;
  title: string;
  category: "feedback" | "project" | "reference" | string;
  status: "draft" | "active" | "promoted" | "archived" | string;
  summary: string;
  targets?: {
    entities?: string[];
    paths?: string[];
  };
  verified_at?: string;
  verified_commit?: string | null;
  expires_at?: string | null;
  promoted_to?: string | null;
  freshness: "fresh" | "stale" | "expired" | "unverifiable" | "archived" | string;
  freshness_reason?: string;
  is_archived?: boolean;
  path?: string;
  relative_path?: string;
  body?: string;
}

export interface PortalMemoryAuditItem {
  id: string;
  title: string;
  reason: string;
  relative_path?: string;
}

export interface PortalMemoryDuplicatePair {
  memory_a: string;
  memory_b: string;
  score: number;
  method?: string;
}

export interface PortalMemorySpecOverlap {
  memory_id: string;
  spec_id: string;
  spec_type?: string;
  spec_title?: string;
  score: number;
  method?: string;
}

export interface PortalMemoryAudit {
  total: number;
  active: number;
  draft: number;
  promoted: number;
  archived: number;
  fresh: number;
  stale: number;
  expired: number;
  unverifiable: number;
  untargeted?: number;
  stale_memories: PortalMemoryAuditItem[];
  expired_memories: PortalMemoryAuditItem[];
  unverifiable_memories: PortalMemoryAuditItem[];
  untargeted_memories?: PortalMemoryAuditItem[];
  duplicate_pairs: PortalMemoryDuplicatePair[];
  spec_overlaps: PortalMemorySpecOverlap[];
}

export interface SpecItem {
  id: string;
  title: string;
  type: string;
  schema: string;
  path: string;
  filename: string;
  frontmatter: Record<string, any>;
  body: string;
  body_chunk?: string;
  is_valid: boolean;
  errors?: string[];
}

export interface SpecEdge {
  source: string;
  target: string;
  type: string;
}

export interface SpecValidationSummary {
  is_clean: boolean;
  total_docs: number;
  valid_docs: number;
  schema_errors: Record<string, string[]>;
  broken_references: string[];
  warnings?: string[];
  warning_count?: number;
}

export interface GovernanceHotspot {
  entity_id: string;
  title: string;
  container_id: string;
  container_title: string;
  risk_score: number;
  risk_level: "low" | "medium" | "high" | string;
  commit_count: number;
  weighted_commits: number;
  incoming_fan_in: number;
  incoming_ref_count: number;
  invariant_count: number;
  ratchet_debt_count: number;
  file_count: number;
}

export interface ShadowBoundaryFilePair {
  file_a: string;
  file_b: string;
  cochange_count: number;
  confidence: number;
  lift: number;
}

export interface ShadowBoundaryViolation {
  container_a: string;
  container_b: string;
  container_a_title: string;
  container_b_title: string;
  rule_a_to_b: string;
  rule_b_to_a: string;
  support: number;
  confidence: number;
  lift: number;
  file_pair_count: number;
  sample_file_pairs?: ShadowBoundaryFilePair[];
}

export interface GovernanceHealth {
  source_ownership: {
    total_code_files: number;
    owned_code_files: number;
    coverage_pct: number;
    unowned_files: string[];
  };
  public_surface: {
    total_components?: number;
    documented_components?: number;
    total_containers?: number;
    documented_containers?: number;
    total_entities: number;
    documented_entities: number;
    coverage_pct: number;
  };
  contracts: {
    total_active: number;
    verified_with_spec_file: number;
    coverage_pct: number;
  };
  capabilities: {
    total_active: number;
    with_bound_invariants: number;
    total_invariants: number;
    bound_invariants: number;
    coverage_pct: number;
  };
  validation: {
    is_clean: boolean;
    error_count: number;
    warning_count: number;
  };
  ratchet_debt: {
    entry_count: number;
    total_max_imports: number;
  };
  hotspots?: GovernanceHotspot[];
  shadow_boundary_violations?: ShadowBoundaryViolation[];
}

export interface SpecDriftStatus {
  is_clean: boolean;
  drift_detected: boolean;
  workflow_mode?: string;
  touched_components?: string[];
  changed_files?: string[];
  unmapped_files?: string[];
  validation_passed?: boolean;
  validation_errors?: string[];
  validation_warnings?: string[];
  uncovered_invariants?: string[];
  orphan_invariants?: Array<{ test_id: string; invariant_id: string }>;
  remediation_suggestions?: string[];
  error?: string;
}

export interface PortalData {
  overview: SpecOverview;
  validation?: SpecValidationSummary;
  governance_health?: GovernanceHealth;
  edges?: SpecEdge[];
  components: SpecComponent[];
  contracts: SpecContract[];
  domains: SpecDomain[];
  capabilities: SpecCapability[];
  personas: SpecPersona[];
  policies: SpecPolicy[];
  invariants: SpecInvariant[];
  decisions?: SpecDecision[];
  deltas: {
    proposed: SpecDelta[];
    in_review: SpecDelta[];
    approved: SpecDelta[];
    applied: SpecDelta[];
    rejected?: SpecDelta[];
    [status: string]: SpecDelta[] | undefined;
  };
  design_systems: SpecDesignSystem[];
  ui_components: SpecUIComponent[];
  clients: SpecClient[];
  flows: SpecFlow[];
  screens: SpecScreen[];
  explorations: SpecExploration[];
  memories?: PortalMemory[];
  memory_audit?: PortalMemoryAudit;
  diagrams: {
    c4_context: string;
    c4_containers: string;
    c4_components: Record<string, string>;
  };
  specs: SpecItem[];
}

declare global {
  interface Window {
    __EIDOS_DATA__?: PortalData;
  }
}
