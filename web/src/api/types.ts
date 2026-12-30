// Response shapes of the OmniOCR HTTP API used by the workbench. Unknown fields are ignored; null means
// "not provided by the server", never zero.

export type Point = [number, number];

export interface Me {
  principal_id: string;
  tenant_id: string;
  workspace_id: string;
  roles: string[];
  permissions: string[];
  credential: "api_key" | "sso";
}

export interface BatchStep {
  node_id: string;
  stage: string;
  status: string;
  attempt: number;
  run_ms: number | null;
}

type RouteReason = "NO_SIGNAL" | "AMBIGUOUS" | "FAILED_PAGE" | "MIXED_DOCUMENT" | "MULTIPLE_RECORDS";
type TemplateDecision = {label:string|null; reason:RouteReason|null};
export type PageComparison = Record<"agree"|"conflict"|"single_lineage"|"no_comparable_text"|"optional_missing"|"pages"|"multiple_lineages",number> & {read_gaps?:number};
export interface StopDetail {
  stage:string;
  attempt:number;
  category:"call_limit"|"cost_limit"|"grant_changed"|"target_scope"|"tool_unavailable"
    |"invalid_parameters"|"duplicate_retry"|"approval_required";
}
export const readFailures = ["memory", "timeout", "limited", "unavailable", "config", "invalid", "truncated", "unsupported", "rejected"] as const;
export type ReadFailure = typeof readFailures[number];
export interface FirstRead {
  failure_pages?: Partial<Record<ReadFailure,number>>;
  pages: number;
  dual_ocr_pages: number;
  issues?: {affected:number; failed:number; empty:number; unread:number};
  engine_pages: Record<string, number>;
}

export interface JobSummary {
  rerun_base?:{revision:number;status:"partial"|"succeeded"};
  stop_detail?: StopDetail;
  language_summary?:Record<LanguageChoice,number> & {"eng+chi_sim"?:number};
  deskew_summary?:{checked:number;corrected:number;recovered?:number};
  orientation_summary?:{checked:number;corrected:number;unresolved:number};
  current_result?:{job_id:string;revision:number};
  record_summary?:{source_revision:number;records:number;skipped:number;fields:number};
  template_result?:TemplateDecision;
  batch_id?: string | null;
  stop_reason?: string | null;
  progress?: {first_read?: FirstRead; comparison?:PageComparison; steps?: BatchStep[]; finished: number; total: number; stages: Partial<Record<"running" | "failed" | "partial" | "blocked" | "ready", string[]>>} | null;
  filename?: string;
  review_snapshot?: string;
  pending_reviews?: number | null;
  pending_ocr_pages?: number | null;
  amount_review?: {pending: number; second: number; closed: number} | null;
  job_id: string;
  document_id: string;
  status: string;
  profile: string;
  error_code: string | null;
  result_revision: number | null;
  created_at: string;
  updated_at: string;
}

export interface JobDetail extends JobSummary {
  nodes: {
    stage?: string;
    node_id: string;
    status: string;
    attempt: number;
    error_code: string | null;
  }[];
  budget: { limit_units: number; used_units: number };
  last_event_id: number;
}

export interface JobList {
  jobs: JobSummary[];
  next_cursor: string | null;
}

export interface Evidence {
  document_id: string;
  revision: number;
  page_index: number;
  atom_id: string;
  artifact_id?: string | null;
  candidate_id?: string | null;
  transform_chain_id?: string | null;
  text_span: [number, number] | null;
  polygon: Point[] | null;
  coordinate_space: string;
  granularity: string;
  localization: string;
  error_bound_px: number | null;
}

export interface Field {
  name: string;
  path: string;
  schema_path: string | null;
  raw: string | null;
  normalized: string | null;
  type: string;
  critical: boolean;
  unit: string | null;
  role: string | null;
  evidence: Evidence[];
  p_correct: number | null;
  disposition: string;
  reasons: string[];
  provenance: {
    kind: string;
    label?: string | null;
    normalizer?: string | null;
    precision?: string | null;
    provider?: string | null;
  } | null;
  sources: string[];
  cny_check?: {
    version: number;
    status: "match" | "mismatch" | "unreadable";
    raw: string;
    computed: string | null;
    continuation?: {raw:string;citation:Evidence};
    header?: {raw:string;citation:Evidence};
    tax_marker?: {raw:string;citation:Evidence};
    citation: Evidence;
  };
  alternatives: {
    party_only?: boolean;
    invoice_reference?: boolean;
    citation?: Evidence;
    value: string | null;
    raw?: string | null;
    atom_id: string;
    provider?: string | null;
  }[];
  derivation?: { kind: "sum" | "difference" | "product" | "percent"; inputs: string[]; computed: string };
  review?: { gross_clause?:Evidence; gross_selection?:GrossDraft; amount_pair?:AmountPair & {words_citation:Evidence}; visual_region?: VisualRegion | (Omit<VisualRegion,"gap_index"> & {atom_id:string}); decision_id: string; decision: "accept" | "correct" | "reject"; by: string; source_raw: string | null; source_normalized: string | null; source_evidence?: Evidence[]; source_provenance?: Field["provenance"] };
  unsupported_value?: string;
  item?: { index: number } | null;
}

export interface Reading {
  parent_candidate_id?:string|null;
  attempt_id?:string;
  raw_artifact_id?:string|null;
  native_scores?:{engine_id:string; name:string; value:number; scale:string}[];
  candidate_id:string;
  engine_id:string;
  page_index:number;
  granularity:string;
  text:string;
  polygon:Point[]|null;
  localization:"native"|"aligned"|"estimated"|"unavailable";
}

export interface Atom {
  candidate_ids?:string[];
  text_span?: [number, number] | null;
  atom_id: string;
  parent_id: string | null;
  page_index: number;
  kind: string;
  reading_order: number | null;
  text?: string | null;
  polygon: Point[] | null;
  localization: string;
  granularity: string;
  disposition?: string;
  attributes?: Record<string, unknown>;
}

export interface DeskewReport {
  recovery_artifact_id?:string|null;
  recovery?:{method?:"scan-recovery-v1"|"scan-recovery-v2"|"scan-recovery-v3"|"scan-recovery-v4"|"scan-recovery-v5";partial_ink?:boolean;reason:"aligned_horizontal"|"aligned_vertical"|"red_stamp"|"horizontal"|"vertical"|"clear"|"weak"|"ringing"|"color"|"limit"|"excluded";
    contrast?:{x:number;y:number;width:number;height:number;changed:number;opacity:number;residual:number};
    support:number|null;length:number|null;ringing:number|null;red_pixels:number}|null;
  width:number; height:number; grids:number; angle_ccw:number;
  residual:number|null; source_to_render?:number[][]|null; render_to_source:number[][]|null;
  reason:"corrected"|"straight"|"weak"|"sparse"|"limit"|"residual"|"text_layer"|"alpha";
  original_artifact_id?:string|null;
}
export interface Page {
  deskew?:DeskewReport|null;
  orientation?: {
    method:"cv01-numeric-v1";
    probe_width:number; probe_height:number;
    bands:number;
    clockwise:0|90|180|270|null;
    votes:[number,number,number,number];
    reason:"consensus"|"insufficient"|"conflict"|"complex";
  }|null;
  applied_turn?: 0 | 90 | 180 | 270;
  render_dpi?: number | null;
  page_index: number;
  width_px: number;
  height_px: number;
  render_artifact_id: string | null;
  outcome: string | null;
  failure_reason: string | null;
  printed_label: string | null;
  atoms: Atom[];
}

export interface ReviewNeed {
  source_atoms?: string[] | null;
  target: string;
  atom_id: string | null;
  reasons: string[];
}

export interface RecordRange {
  start:number;
  end:number;
  template:string|null;
}

export type LanguageChoice="eng"|"chi_sim"|"chi_sim+eng";
export type PageLanguageRecord={language:LanguageChoice|"eng+chi_sim";source:"fixed"|"manual"|"auto"};
export interface JobResult {
  table_crossings?:Record<string,{reported:number;incomplete:boolean;lines:{line_id:string;cells:string[]}[]}>;
  office_pdf?: {sha256:string; media_type:string; converter:string};
  local_ocr?:{configured:string;targets:{id:string;name:string}[]};
  scan_options?: boolean;
  page_languages?:Record<string,PageLanguageRecord>;
  split?: {
    method:"page-ranges-v1";
    source_revision:number;
    source_revision_sha256:string;
    ranges:(RecordRange & {index:number; digest:string|null; fields:number; chunks:number; failures:number})[];
  };
  body_route?:TemplateDecision & {repeated_header:boolean;version:number|null; pages:{page_index:number;rules:number[]}[];atoms:string[]};
  template_route?:TemplateDecision & {
    method:string; digest:string|null;
    pages:(TemplateDecision & {page_index:number; continuation:boolean; link_basis?:"cover"|"same_number"|"pagination"|"footer"|"invoice_table"|"invoice_reconciled"|null; matches:Record<string,number>})[];
  };
  job_id: string;
  status: string;
  partial: boolean;
  document_id: string;
  revision: number;
  revision_sha256: string;
  document: { pages: Page[]; candidates?: Reading[] };
  fields: Field[];
  verification: {
    reviews: ReviewNeed[];
    auto_accept: boolean;
    auto_accept_reason: string | null;
    drift?: { features?: { language?: string } };
    coverage?: Record<string, {
      status: string;
      gap_regions: [number, number, number, number][];
      truncated?: boolean | null;
    }>;
  };
  warnings: string[];
}

// Direct field specifications predate schema paths and provider metadata.
type TemplateFieldKeys = "path" | "schema_path" | "unit" | "role" | "provenance" | "sources" | "alternatives";
type ResultField = Omit<Field, TemplateFieldKeys> & Partial<Pick<Field, TemplateFieldKeys>>;
export type JobResultResponse = Omit<JobResult, "fields"> & {fields: ResultField[]};

export interface PageRoute {
  peer_page?: number;
  local_route?:{
    reason:"table"|"chinese"|"detail"|"english"|"parallel"|"limited";
    scheduled:number;limit:number;
    recovery?:{cause:"failed"|"empty";engine:"E09"|"E10";outcome:"failed"|"empty"|"read"};
  };
  skipped?:{engine:string;reason:"regional"|"scope_inactive"|"outside_input_scope"|"native_text_layer"|"budget"|"mode"|"health"|"missing_capability"}[];
  deskew?:DeskewReport|null;
  language?:LanguageChoice|"eng+chi_sim"|null; manual_language?:boolean;
  script?:{method:string;components:number;wide:number;votes:number;bands:number;distinct:number;reason:"latin"|"mixed"|"complex"|"insufficient"}|null;
  page_index:number; page_class:"native"|"scanned"|"hybrid"|"unknown"; layer:"trusted"|"untrusted"|"absent"|null;
  width_px:number; height_px:number; dpi:number|null; requested_dpi:number; layer_enabled:boolean; layer_truncated?:boolean; hidden_text?:boolean;
  controls:boolean; content:"blank"|"sparse"|"content"; strategy:"native"|"table"|"detail"|"hybrid"|"standard";
  selected:string[]; capability_fallback?:boolean; stats:{grid_count:number|null; ink_count:number|null; ink:number|null;
    contrast:number|null;edge_variance:number|null; median_ink_height:number|null};
}
export type ContractKey = "contract_no" | "amount" | "sign_date";
export interface TraceNode {
  lease_expires_at?: string;
  takeover?: {
    from_attempt: number; late_ignored: number; reused: number; sent: number; blocked: number;
    pages: {page_index: number; engine: string; action: "reused"|"sent"|"uncertain"|"unavailable"}[];
  };
  retry?: {dispatches:number;reserved_units:number;targets:{
    page_index:number;engine:string;reason:"ENGINE_TIMEOUT"|"ENGINE_RATE_LIMITED"|"ENGINE_UNAVAILABLE";
    outcome:"pending"|"recovered"|"unresolved"
  }[]};
  first_read_pages?: {page_index:number; dual:boolean; readings:string[]; failed:string[]; empty:string[]; failure_reasons?:Record<string,ReadFailure>}[];
  page_routes?:PageRoute[];
  quality_summary?:{
    contract_coverage?:Partial<Record<ContractKey,{
      proposed:number; grounded:number; normalized:number; selected:boolean; conflict:boolean
    }>>;
    gap_coverage?: {pages: {page_index:number;total:number;tried:number;recovered:number;retried:number;recovered_on_retry:number}[]};
    limited?: Record<"agent"|"job"|"page"|"region"|"deadline",number>;
    price_engine?:"E10";date_engine?:"E10";regional_stops?:{engine?:"E10";page_index:number;role:"amount"|"sign_date";
      reason:"region_memory"|"region_size"|"region_disabled"|"region_budget"|"region_uncertain"|"region_unavailable"}[];
    exit_reason?:string;price_pages?:number[];date_pages?:number[];attempts?:number;accepted?:number;diagnoses?:number;review_candidates?:number}|null;
  recognition_sources?: {page_index:number; has_receipt?:boolean; engine:string; status:"ok"|"failed"; observations:number|null;
    scope:"mock"|"offline_real"|"authorized_live"|null; cache:"hit"|"miss"|null}[];
  assignment?: {agent: string; plan_revision: number; required: boolean; budget_units: number;
    output_port: string; successor_of: string | null; commit_owner: boolean} | null;
  page_outcomes?: {page_index: number;
    read_gap?: "page_missing"|"reader_failed"|"scope_inactive"|"reader_unavailable"|"empty_peer"; required?: boolean; received?: boolean | null; sources?: number;
    comparison?: "agree" | "single_lineage" | "conflict" | "optional_missing" | "no_comparable_text"}[];
  context_manifest_ids?: string[];
  stage?: string;
  depends_on?: string[];
  node_id: string;
  attempt: number;
  status: string;
  error_code: string | null;
  queued_ms: number | null;
  run_ms: number | null;
}

export interface Trace {
  job: {
    job_id: string;
    status: string;
    error_code: string | null;
    stop_reason: string | null;
    stop_detail?: StopDetail;
  };
  plans: {
    revision: number;
    pattern: string;
    nodes: number;
    reason_code: string | null;
  }[];
  nodes: TraceNode[];
  budget: Record<string, unknown>;
  events: { seq: number; kind: string; at: string; reason?:string|null }[];
}

export interface ReviewRow {
  target?: string | null;
  id: string;
  job_id: string;
  document_id: string;
  revision: number;
  atom_id: string | null;
  reason_codes: string[];
  status: string;
}

export type ReviewQueue="pending"|"available"|"mine"|"second"|"arbitration"|"resolved";
export const reviewFocuses=["amount","contract_no","sign_date","parties","signer","invoice_no","invoice_code","issue_date","pre_tax","tax","trader","field_conflict","format_issue","ocr_numbers","ocr_overlap","quantity_overlap"] as const;
export type ReviewFocus=typeof reviewFocuses[number];
export type ReviewKind="missing"|"amount"|"conflict"|"field"|"page"|"other";
export interface BatchReviewRow extends ReviewRow {
  indexed_number_conflict?:boolean;
  filename:string; kind:ReviewKind;
  stage:"initial"|"second"|"arbitration"|"resolved";
  access:"available"|"mine"|"other"|"submitter"|"independent"|"reclaim"|"resolved"|"read_only";
}
export interface BatchReviewPage {
  number_index?:{pending_files:number;next_document:string|null;unavailable_groups:number};
  reviews:BatchReviewRow[];
  kinds:Record<ReviewKind,number>;
  focuses:Record<ReviewFocus,number>;
  counts:Record<ReviewQueue|"files",number>;
  matched:number;
  next_cursor:string|null;
  batch_id:string;
}

export interface ReviewItem extends ReviewRow {
  missing_source?: boolean;
  source_scan?: {pages:number;located_pages:number;signal_pages:number;limited:boolean};
  page_clues?: {page_index:number;term:string;currency_hint?:boolean;pricing_basis?:boolean;signing_hint?:"slot"|"mark"|"role"|"seal"|"clause";context_atom?:string;engine?:"E10";split_check?:boolean;price_hint?:boolean;price_band?:boolean;date_context?:"signature"|"reference";date_lines?:{term:string;context_atom:string}[];signature_lines?:{term:string;context_atom:string}[];date_warning?:boolean;number_warning?:boolean;service_fee?:boolean;price_limit?:boolean;price_warning?:"mismatch"|"unreadable";wrapped_digits?:boolean;date_band?:boolean}[];
  field_type?: string | null;
  source_field?: { raw: string | null; normalized: string | null; unit: string | null } | null;
  latest_revision: number;
  latest_job_id?: string;
  latest_review_id?: string;
  target: string;
  assigned_to: string | null;
  claim_expires_at: string | null;
  requires_second_review: boolean;
  requires_arbitration?: boolean;
  conflict_parties?: string[];
  version: number;
  etag: string;
  decisions: {
    id: string;
    note?: string;
    decision: "accept" | "correct" | "reject";
    value: string | null;
    decided_by: string;
    stage: string;
    revision: number;
    effective: boolean;
    stale_reason: string | null;
  }[];
}

export interface VisualRegion {
  page_index: number;
  gap_index: number;
  polygon: Point[];
  artifact_id: string;
  coordinate_space: "original_render_px";
}

export interface AmountPair {
  verification?:"native"|"cross_checked";
  head:string;
  tail:string;
  words:string;
  value:string;
  atoms:[string,string];
  engines:string[];
}

export interface GrossDraft {atoms:[string,string];raw:string;value:string}

export interface GrossComparison {
  atom_id:string;
  crop_line:number;
  status:"different"|"punctuation"|"same_digits"|"incomplete"|"boundary";
  readings:{
    engine:"E09"|"E10";regional?:boolean;symbol:string;digits:string;words:string;
    ambiguous:boolean;marker_unclear:boolean;words_unreadable:boolean;words_conflict:boolean;section_unclear?:boolean;prefix_missing?:boolean;
    tax_boundary?:"detached"|"open";damaged_label?:string;extra_bracket?:string;
  }[];
}

export interface EvidenceReceipt {
  source_rows?: {row_index:number; members:{atom_id:string; column_index:number}[]}[];
  cost_scope_hold?: boolean;
  signing_hold?: "separator"|"party"|"different"|"multiple"|"unverified";
  gross_selection?:GrossDraft;
  amount_pair?:AmountPair;
  wrapped_selection?: boolean;
  page_view?:{page_index:number;artifact_id:string;offset:number;end:number;count:number};
  cny_check?: {
    status: "match" | "mismatch" | "unreadable";
    raw: string;
    computed: string | null;
    continuation?: {raw:string;atom:string};
    header_atom?: string;
    tax_marker?: {raw:string;atom:string};
    digits_atom: string;
    words_atom: string;
    ending_atom?: string;
    ending_raw?: string;
    visual?: {method:string;candidate_id:string;raw:string;computed:string;
      status:"match"|"mismatch"|"unreadable";polygon:Point[]};
  };
  regions?: VisualRegion[];
  receipt_id: string;
  revision: number;
  alternatives?: {invoice_reference?: boolean; atom_id: string; value: string | null; raw: string | null}[];
  coverage?: {complete: boolean};
  hits: {
    signing_spans?: [number,number][];
    signing_roles?: {span:[number,number];primary:boolean;party_only:boolean}[];
    date_band?: {markers?:CropMarker[];options?:{line:number;label:string;raw:string;normalized:string}[];engine:"E02"|"E10";region:Point[];status:"day"|"month"|"image"|"multiple";label?:string;raw?:string;normalized?:string;comparison?:"match"|"mismatch"};
    gross_draft?: GrossDraft;
    price_band?: {corroborated_atom?:string;comparison_rows?:GrossComparison;markers?:CropMarker[];engine:"E02"|"E10";region:Point[];role?:"gross";aligned?:"tax_suffix";words_layout?:"wrapped";digit_layout?:"wrapped";tax_status?:"match"|"mismatch";net?:string;tax?:string;tax_sum?:string;first_read?:{engine?:"E10";atom_id:string;words_status?:"match"|"mismatch";start_atom?:string;digit_layout?:"wrapped"|"uncertain";digits:string;uncertain_marker?:string;section_status?:"unclear";sequence_status?:"same"|"different";status:"match"|"mismatch"|"unclear"}} & ({status:"match"|"mismatch"|"ambiguous";words:string;digits:string;computed:string}|{status:"unpaired"|"unclear_digits";digits:string}|{status:"region_only";boundary?:undefined}|{status:"region_only";boundary:"open"|"detached";words:string;digits:string;computed:string});
    printed_tax?: {gross:string;net:string;tax:string;tax_sum:string;tax_status:"match"|"mismatch"};
    split_check?: {page_sources?:("PDF_TEXT"|"E09"|"E10")[];selectable?:boolean;tax_status?:"match"|"mismatch";net?:string;tax?:string;tax_sum?:string;head:string;tail:string;words:string;computed:string;status:"match"|"mismatch"|"ambiguous";next_atom:string};
    contract_number?: {party:"party_a"|"party_b";label:string;raw:string;page_index:number};
    wrapped_digits?: {words:string; head:string; tail:string; tail_atom:string} & ({computed:string;status:"agree"|"separator"|"mismatch"}|{status:"unreadable"});
    date_warning?:boolean;number_warning?:boolean;
    service_fee?:{words:string;digits:string;check:"match"|"mismatch"|"unreadable"};
    price_limit?:boolean;
    price_warning?:"mismatch"|"unreadable";
    price_label_atom?:string;
    price_hint?: {raw:string;value:string;label_atom:string};
    gap_index?: number;
    quantity_engine?:"E04"|"E09";
    review_required?: boolean;
    matched_by?: string[];
    format_reread?: {engine:string; candidate_id:string; original:string; reading:string; value:string; index:number; polygon:Point[]};
    name_reread?: {engine:string; candidate_id:string; original:string; value:string; index:number; polygon:Point[]};
    name_words?: {text: string; polygon: Point[]}[];
    amount_reread?: {inserted_mark?:string;summary_checked?:boolean; engine: string; candidate_id: string; raw: string; value: string; polygon: Point[]};
    ocr_overlap?:"number"|"text";
    readings?: {engine: string; text: string; scope?:"multiple_regions"; polygon?:Point[]; number_spans?:[number,number][]}[];
    atom_id: string;
    page_index: number;
    kind: string;
    text: string;
    polygon: Point[] | null;
  }[];
  truncated: boolean;
}

export interface Engine {
  id: string;
  name: string;
  kind: string;
  status: string;
  dispatchable: boolean;
  enabled_in_profile: boolean;
  provider_loaded: boolean;
  memory_ready?: boolean;
  scan_options?: boolean;
  page_parallelism?: 2;
  input_scope?: "pinned_pdf_pages" | "local_raster";
  pinned_dpi?:200|250|300;
  mixed_pages?:boolean;
  price_bands?:boolean;
  date_bands?:boolean;
  default: boolean;
}

export interface SchemaRow {
  id: string;
  name: string;
  version: number;
  status: string;
  digest: string;
  diff: unknown;
  created_by: string | null;
  created_at: string;
  published_at: string | null;
  document?: Record<string, unknown>;
}

export interface SchemaValidation {
  digest: string;
  fields: {
    path: string;
    type: string;
    required: boolean;
    nullable: boolean;
  }[];
}

export interface GraphNode {
  node_id: string;
  kind: string;
  ref: string;
  page_index: number | null;
  label: string | null;
  attrs: Record<string, unknown>;
}

export interface GraphEdge {
  edge_id: string;
  kind: string;
  src: string;
  dst: string;
  rule: string;
  status: string;
  evidence: string[];
  features: Record<string, unknown>;
  reasons: string[];
}

export interface GraphView {
  document_id: string;
  revision: number;
  graph_revision: number;
  parent_graph_revision: number | null;
  digest: string;
  redacted_nodes: number;
  graph: { nodes: GraphNode[]; edges: GraphEdge[] };
}

export type CrossState = "same"|"same_engine"|"different"|"spacing"|"digits"|"missing"|"unverified";
interface CrossNumber {stamp_context?:boolean;atom_id:string;localization:string;before:string;number:string;after:string;clipped:boolean}
interface CrossAnchor {atom_id:string; excerpt:string; localization:string}
export interface TableCounts {context_count?:number;matched:number;changed:number;unverified:number;unpaired:number}
interface CellReading {atom_id:string;table_id:string;text:string;clipped:boolean;start?:number;trailing?:boolean;localization:string}
export interface TableReview extends TableCounts {
  context_diffs?:{
    row:number;col:number;row_span:number;col_span:number;
    base:CellReading;other:CellReading;
    header_path?:{row:number;col:number;base:CellReading|null;other:CellReading|null}[];
    sources:{kind:"column"|"row"|"unit";row:number;col:number;base:CellReading|null;other:CellReading|null}[];
  }[];
  diffs:{row:number;col:number;row_span:number;col_span:number;base:CellReading;other:CellReading}[];
}
interface MoneyQuote {
  atom_id: string;
  context: string;
  quote: string;
  span: [number, number];
  digits: string;
  words: string;
  check: "unreadable" | "match" | "mismatch";
}
interface MoneyReview {
  limited: boolean;
  rows: {
    cue: "net" | "fee" | "percentage" | "total" | "equivalent" | "other";
    base: MoneyQuote | null;
    other: MoneyQuote | null;
    status: "single" | "both" | "unverified" | "conflict" | "unpaired";
  }[];
}

export interface RevisionCompare {
  readings?:{
    unresolved?: {base:string; other:string; reason:"withheld"|"conflict"}[];
    field_review?: {base:string; other:string; status:"dual"|"engine"|"page"|"render"|"unit"|"role"|"unknown"}[];
    crosscheck?: {
      status:"source_mismatch"|"compared";
      counts:Partial<Record<CrossState,number>>;
      table_counts?:TableCounts;
      table_issue_pages?:number;unconfirmed_changes?:number;
      pages:{page_index:number;status:CrossState;source_issue?:"unknown_family"|"shared_family";
        issues?:Partial<Record<"base"|"other",{kind:"grid_mismatch"|"table_stream"|"cell_conflict"|"cell_unlinked"|"stamp_no_text"|"chart_no_text";count:number;atom_id:string|null}[]>>;
        region_gaps?:{side:"base"|"other";atom_id:string;excerpt:string;clipped:boolean}[];
        region_limited?:boolean;
        cny_review?:MoneyReview;table_review?:TableReview;engines:[string[],string[]];base:CrossAnchor|null;other:CrossAnchor|null;number_diffs?:{alignment?:"region"|"order"|"single";money?:boolean;symbols?:("sign"|"rate"|"separator"|"scale"|"currency"|"basis")[];base:CrossNumber|null;other:CrossNumber|null}[];number_limited?:boolean}[];
      omitted:number;
    };
    base:{id:string;version:string|null}[];
    other:{id:string;version:string|null}[];
    counts:Record<"same"|"different"|"only_base"|"only_other"|"empty",number>;
  };
  records?: {base:RecordRange[];other:RecordRange[]};
  document_id: string;
  base: { revision: number; ir_sha256: string };
  other: { revision: number; ir_sha256: string };
  identical: boolean;
  pages: [number, number];
  field_changes: {
    field: string;
    other_field?:string;
    change: "added" | "removed" | "value" | "disposition";
    disposition?: [string | null, string | null];
    values: [string | null, string | null];
  }[];
}

export interface BenchmarkMeta {
  ocr_metric?: string;
  micro_cer?: number | null;
  benchmark_id: string;
  dataset: string;
  generated_at: string | null;
  scope: string | null;
  conditions: string[];
}

export type QualityAxis = "field_em" | "critical_em" | "teds" | "grounded_f1";
export type CostAxis = "latency_p50" | "latency_p95" | "invocations";

export interface ArenaRow {
  condition: string;
  documents: number;
  pages: number | null;
  has_ground_truth: boolean;
  accuracy_note: string | null;
  critical_test_fields?: {
    path: string;
    strict_match: number;
    normalized_only_match: number;
    wrong: number;
    missing: number;
    inserted: number;
  }[];
  quality: Record<QualityAxis | "cer", number | null>;
  cost: Record<CostAxis, number | null>;
  critical_auto_accepted_wrong: number | null;
  pareto: boolean;
}

export interface ArenaComparison {
  id: string;
  a: string | null;
  b: string | null;
  metric: string | null;
  absolute_change: number | null;
  ci95: [number, number] | null;
  n_clusters: number | null;
  status: string | null;
}

export interface BatchArenaView {
  benchmark_id: string;
  dataset: string;
  scope: string;
  batch: {
    ocr?: {metric: string; errors: number; reference_chars: number; micro_cer: number | null} | null;
    critical: { documents: number; truth_fields: number; correct: number; strict_correct: number };
    files: {
      sample: string;
      template: string;
      status: string;
      pages: number;
      source_digest_matched: boolean;
      ocr_pages?: {page: number; reference_chars: number; substitutions: number; deletions: number; insertions: number}[] | null;
      rerun?: { from_revision: number; to_revision: number; same_field_values: boolean } | null;
      critical_fields: {
        path: string;
        status: "correct" | "wrong" | "missing" | "inserted" | "absent";
        strict_match: boolean;
        evidence_refs: number;
        verified_refs: number;
        evidence_pages: number[];
        location?: {status: "matched" | "low_overlap" | "no_box" | "unmapped" | "occluded" | "unannotated"; best_iou: number | null} | null;
        cited_granularities?: string[] | null;
        reasons: string[];
      }[];
    }[];
  };
}

export interface ArenaView {
  benchmark_id: string;
  dataset: string;
  scope: string | null;
  generated_at: string | null;
  axes: { quality: QualityAxis; cost: CostAxis };
  conditions: ArenaRow[];
  pareto: string[];
  comparisons: ArenaComparison[];
  comparison_note: string | null;
  not_run: Record<string, unknown>;
  rerun: {
    command: string;
    commit: string;
    dirty: boolean | null;
    seed: number | null;
  };
}

export type CropMarker = {line:number;polygon:Point[]};
