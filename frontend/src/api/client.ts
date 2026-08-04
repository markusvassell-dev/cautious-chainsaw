/**
 * API client.
 *
 * Authentication is an HttpOnly session cookie, so there is no token for this code to
 * hold — every request just sets `credentials: 'include'`. That is deliberate: a token
 * in localStorage is readable by any script that gets injected into the page, and this
 * app handles client financial data.
 */

const BASE_URL = import.meta.env.VITE_API_BASE_URL ?? '';

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = 'ApiError';
  }

  /** True when the user is not (or is no longer) logged in. */
  get isUnauthenticated(): boolean {
    return this.status === 401;
  }

  get isForbidden(): boolean {
    return this.status === 403;
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${BASE_URL}${path}`, {
      ...init,
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        ...(init.headers ?? {}),
      },
    });
  } catch {
    throw new ApiError('Could not reach the server. Check your connection.', 0);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  const text = await response.text();
  const payload = text ? safeParse(text) : null;

  if (!response.ok) {
    throw new ApiError(errorMessage(payload, response.status), response.status);
  }
  return payload as T;
}

function safeParse(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

/** Field names as a person would write them, for validation messages. */
const FIELD_LABEL: Record<string, string> = {
  email: 'Email',
  password: 'Password',
  new_password: 'New password',
  current_password: 'Current password',
};

/**
 * Turn one FastAPI validation error into a sentence.
 *
 * Pydantic writes for developers: "value is not a valid email address: An email address
 * must have an @-sign." The leading "value" is the field it was handed, not a word anyone
 * reading a login screen has any use for. Name the field instead, and start with a capital.
 */
function readableValidationError(error: { loc?: unknown[]; msg?: string }): string {
  const message = (error.msg ?? '').replace(/^Value error,\s*/i, '').trim();
  if (!message) return '';

  // `loc` is ["body", "email"] — the field is the last element.
  const field = Array.isArray(error.loc) ? String(error.loc[error.loc.length - 1] ?? '') : '';
  const label = FIELD_LABEL[field];

  // Pydantic starts several messages with the literal word "value".
  const withoutValue = message.replace(/^value\s+/i, '');
  const body = label ? withoutValue : message;
  const sentence = label ? `${label} ${body}` : body.charAt(0).toUpperCase() + body.slice(1);
  return sentence.endsWith('.') ? sentence : `${sentence}.`;
}

function errorMessage(payload: unknown, status: number): string {
  if (payload && typeof payload === 'object' && 'detail' in payload) {
    const detail = (payload as { detail: unknown }).detail;
    if (typeof detail === 'string') return detail;
    // FastAPI validation errors arrive as a list of objects.
    if (Array.isArray(detail) && detail.length > 0) {
      const readable = detail
        .map((entry) => readableValidationError(entry as { loc?: unknown[]; msg?: string }))
        .filter(Boolean);
      if (readable.length > 0) return readable.join(' ');
    }
  }
  return `Request failed (HTTP ${status})`;
}

export const api = {
  get: <T,>(path: string) => request<T>(path),
  post: <T,>(path: string, body?: unknown) =>
    request<T>(path, { method: 'POST', body: body ? JSON.stringify(body) : undefined }),
  patch: <T,>(path: string, body: unknown) =>
    request<T>(path, { method: 'PATCH', body: JSON.stringify(body) }),
  put: <T,>(path: string, body: unknown) =>
    request<T>(path, { method: 'PUT', body: JSON.stringify(body) }),
  delete: <T,>(path: string, body?: unknown) =>
    request<T>(path, { method: 'DELETE', body: body ? JSON.stringify(body) : undefined }),

  /** Multipart upload. The browser sets its own Content-Type boundary, so we must not. */
  upload: async <T,>(path: string, form: FormData): Promise<T> => {
    const response = await fetch(`${BASE_URL}${path}`, {
      method: 'POST',
      credentials: 'include',
      body: form,
    });
    const text = await response.text();
    const payload = text ? safeParse(text) : null;
    if (!response.ok) {
      throw new ApiError(errorMessage(payload, response.status), response.status);
    }
    return payload as T;
  },

  /** Trigger a browser download for an authenticated endpoint. */
  download: async (path: string, filename: string): Promise<void> => {
    const response = await fetch(`${BASE_URL}${path}`, { credentials: 'include' });
    if (!response.ok) {
      // Read the body: the server explains itself here ("The stored workbook has
      // been deleted. Regenerate the package."), and a bare status code sends the
      // user to look for a problem that has already been described to them.
      const text = await response.text().catch(() => '');
      throw new ApiError(
        errorMessage(text ? safeParse(text) : null, response.status),
        response.status,
      );
    }

    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = filename;
    anchor.style.display = 'none';

    // Two browser requirements that are easy to miss and fail silently:
    //   * Firefox only acts on `.click()` for an anchor that is in the document.
    //   * Revoking the object URL in the same tick can cancel the transfer before
    //     the browser has finished reading the blob, producing a 0-byte file.
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30_000);
  },
};

// --- Types mirroring the backend schemas ----------------------------------

export type Role = 'viewer' | 'staff' | 'reviewer' | 'admin';

export interface User {
  id: number;
  email: string;
  full_name: string;
  role: Role;
  is_active: boolean;
  must_change_password: boolean;
  created_at: string;
  last_login_at: string | null;
}

export interface Capability {
  key: string;
  question: string;
  status: 'supported' | 'unsupported' | 'unknown' | 'not_configured';
  detail: string;
  consequence: string;
}

export interface CapabilityReport {
  configured: boolean;
  checked_at: string | null;
  capabilities: Capability[];
  blocking: string[];
}

export interface AuditEvent {
  id: number;
  occurred_at: string;
  action: string;
  actor_email: string;
  target_type: string;
  target_id: string;
  summary: string;
  detail: Record<string, unknown>;
}

export interface Document {
  id: number;
  filename: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  source: string;
  kind: string;
  client_ref: string;
  work_item_ref: string;
  tax_year: string;
  received_at: string;
  is_deleted: boolean;
  deleted_at: string | null;
  deletion_reason: string;
}

export interface StorageUsage {
  backend: string;
  object_count: number;
  total_bytes: number;
  total_megabytes: number;
  live_documents: number;
  deleted_documents: number;
  capacity_target: number;
  percent_of_target: number;
  detail: string;
}

export interface MissingItem {
  description: string;
  period?: string;
}

export interface ClientRequest {
  id: number;
  client_ref: string;
  client_name: string;
  work_item_ref: string;
  work_item_title: string;
  status: 'draft' | 'sent_to_staff' | 'marked_sent_to_client' | 'resolved' | 'cancelled';
  missing_items: MissingItem[];
  draft_subject: string;
  draft_body: string;
  assigned_to_email: string | null;
  assignment_reason: string;
  delivered_via: string[];
  created_at: string;
  quiet_period_ends_at: string | null;
  sent_to_staff_at: string | null;
  marked_sent_at: string | null;
}

export interface WorkItem {
  id: number;
  karbon_key: string;
  title: string;
  client_ref: string;
  client_name: string;
  assignee_email: string;
  karbon_status: string;
  in_scope: boolean;
  scope_is_pinned: boolean;
  matched_pattern: string;
  /** Null means inherit from the client, then the firm. */
  review_mode: ReviewMode | null;
  sync_state: 'never_synced' | 'ok' | 'failed';
  last_synced_at: string | null;
  last_sync_error: string;
  documents_ingested: number;
  first_seen_at: string;
}

export interface SyncResult {
  skipped: number;
  synced: number;
  failed: number;
  documents: number;
  error: string;
}

export interface RuntimeSettings {
  environment: string;
  karbon_base_url: string;
  karbon_configured: boolean;
  karbon_work_item_patterns: string[];
  ai_model: string;
  ai_configured: boolean;
  session_lifetime_minutes: number;
}

export const ROLE_RANK: Record<Role, number> = {
  viewer: 0,
  staff: 1,
  reviewer: 2,
  admin: 3,
};

export function hasRole(user: User | null, minimum: Role): boolean {
  return user !== null && ROLE_RANK[user.role] >= ROLE_RANK[minimum];
}

// --- Phase 3: clients and prior-year baselines ----------------------------

export type ReviewMode = 'auto_upload' | 'human_review_required' | 'human_review_when_flags';

export const REVIEW_MODE_LABEL: Record<ReviewMode, string> = {
  auto_upload: 'Auto review / auto upload',
  human_review_required: 'Human review required before upload',
  human_review_when_flags: 'Human review only when flags exist',
};

export interface ClientSettings {
  id: number;
  client_ref: string;
  name: string;
  country: string;
  tax_type: string;
  client_type: string;
  bookkeeping_workflow: string;
  fiscal_year_end: string;
  review_mode: ReviewMode | null;
  confidence_threshold: number | null;
  automation_paused: boolean;
  pause_reason: string;
  notes: string;
  created_at: string;
  updated_at: string;
}

export interface EffectiveSettings {
  review_mode: ReviewMode;
  review_mode_source: string;
  confidence_threshold: number;
  confidence_threshold_source: string;
  automation_paused: boolean;
  paused_reason: string;
}

export interface PriorYearPackage {
  id: number;
  client_ref: string;
  label: string;
  tax_year: string;
  source: 'discovered' | 'manual_upload';
  source_work_item_ref: string;
  source_work_item_title: string;
  is_pinned: boolean;
  pinned_by_email: string | null;
  pinned_at: string | null;
  period_end: string | null;
  notes: string;
  created_at: string;
  document_count: number;
}

export interface PriorYearDocument {
  document_id: number;
  filename: string;
  content_type: string;
  size_bytes: number;
  role: string;
  readable: boolean;
  reason: string;
}

export interface PackageReadiness {
  document_count: number;
  readable: number;
  unreadable: number;
  usable: boolean;
  problems: string[];
}

export interface BaselineSelection {
  package: PriorYearPackage | null;
  reason: string;
  readiness: PackageReadiness | Record<string, never>;
}

// --- Phase 4: AI bookkeeping runs -----------------------------------------

export type RunStatus = 'queued' | 'running' | 'needs_review' | 'ready' | 'failed' | 'cancelled';

export interface ValidationCheck {
  check: string;
  passed: boolean;
  detail: string;
}

export interface RunValidation {
  checks?: ValidationCheck[];
  passed?: boolean;
  evaluated_at?: string;
}

export interface BookkeepingRun {
  id: number;
  work_item_ref: string;
  work_item_title: string;
  client_ref: string;
  client_name: string;
  status: RunStatus;
  prior_year_package_id: number | null;
  baseline_reason: string;
  documents_considered: number;
  documents_unreadable: number;
  prior_year_documents: number;
  model: string;
  confidence_threshold: string | null;
  average_confidence: string | null;
  review_mode: string;
  validation: RunValidation;
  summary: string;
  error: string;
  started_at: string;
  finished_at: string | null;
  duration_seconds: number | null;
  triggered_by_email: string | null;
  approved_by_email: string | null;
  approved_at: string | null;
  entry_count: number;
  decision_count: number;
  open_flag_count: number;
  blocking_flag_count: number;
}

export interface JournalLine {
  id: number;
  account_name: string;
  account_code: string;
  debit: string;
  credit: string;
  description: string;
}

export interface JournalEntry {
  /** Set once a person has corrected the entry; null while it is the model's own work. */
  was_edited: boolean;
  edited_at: string | null;
  edited_by_email: string | null;
  edit_note: string;
  /** What the model proposed before anyone touched it. Null if never corrected. */
  original_proposal: {
    entry_date?: string;
    memo?: string;
    lines?: { account_code: string; account_name: string; debit: string; credit: string }[];
  } | null;
  id: number;
  run_id: number;
  entry_date: string;
  memo: string;
  source_document_id: number | null;
  source_document_name: string;
  confidence: string;
  review_status: 'pending' | 'approved' | 'rejected';
  review_note: string;
  reviewed_at: string | null;
  lines: JournalLine[];
  total_debit: string;
  total_credit: string;
  balances: boolean;
}

export interface AIDecision {
  id: number;
  run_id: number;
  subject: string;
  decision: string;
  reasoning: string;
  basis: string;
  source_document_id: number | null;
  source_document_name: string;
  confidence: string;
  origin: 'automatic' | 'human_approved' | 'human_corrected';
  reviewed_at: string | null;
}

export type FlagKind =
  | 'missing_document'
  | 'unreadable_file'
  | 'unknown_account'
  | 'uncertain_entry'
  | 'unbalanced_entry'
  | 'low_confidence'
  | 'prior_year_variance';

export const FLAG_LABEL: Record<FlagKind, string> = {
  missing_document: 'Missing document',
  unreadable_file: 'Unreadable file',
  unknown_account: 'Unknown account',
  uncertain_entry: 'Uncertain entry',
  unbalanced_entry: 'Entry does not balance',
  low_confidence: 'Low confidence',
  prior_year_variance: 'Prior-year variance',
};

export interface ReviewFlag {
  id: number;
  run_id: number;
  kind: FlagKind;
  status: 'open' | 'resolved' | 'dismissed';
  is_blocking: boolean;
  title: string;
  detail: string;
  suggestion: string;
  confidence: string | null;
  source_document_id: number | null;
  source_document_name: string;
  resolution: string;
  resolved_by_email: string | null;
  resolved_at: string | null;
  created_at: string;
}

/** Formats a 0-1 confidence as a percentage, tolerating the backend's string decimals. */
export function formatConfidence(value: string | number | null): string {
  if (value === null || value === '') return '—';
  const numeric = typeof value === 'string' ? Number.parseFloat(value) : value;
  if (Number.isNaN(numeric)) return '—';
  return `${Math.round(numeric * 100)}%`;
}

/** Money arrives as a decimal string so it never passes through a float. */
export function formatMoney(value: string): string {
  const numeric = Number.parseFloat(value);
  if (Number.isNaN(numeric) || numeric === 0) return '';
  return numeric.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

// --- Phase 5: generated Excel packages ------------------------------------

export type OutputState = 'generated' | 'approved' | 'rejected' | 'superseded';
export type UploadState = 'not_attempted' | 'uploaded' | 'failed' | 'unsupported';

export interface OutputPackage {
  id: number;
  run_id: number;
  work_item_ref: string;
  client_ref: string;
  client_name: string;
  document_id: number | null;
  filename: string;
  size_bytes: number;
  sha256: string;
  state: OutputState;
  validation: RunValidation;
  validation_passed: boolean;
  upload_state: UploadState;
  karbon_document_id: string;
  upload_error: string;
  uploaded_at: string | null;
  uploaded_by_email: string | null;
  generated_at: string;
  generated_by_email: string | null;
  decided_at: string | null;
  decided_by_email: string | null;
  decision_note: string;
  /** Why this cannot go to Karbon right now. Empty means nothing is stopping it. */
  blocked_reasons: string[];
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

// --- Phase 6: rules and operator settings ---------------------------------

export type RuleScope = 'work_item' | 'client' | 'firm_wide';
export type RuleStatus = 'proposed' | 'active' | 'rejected' | 'superseded' | 'retired';
export type MatchField = 'description' | 'account_name';

export const RULE_SCOPE_LABEL: Record<RuleScope, string> = {
  work_item: 'This work item only',
  client: 'This client going forward',
  firm_wide: 'All clients (needs admin approval)',
};

export interface Rule {
  /** Optional refinements. A rule with neither behaves as it always did. */
  min_amount?: string | null;
  max_amount?: string | null;
  condition_label?: string;
  allocations?: RuleAllocation[];
  is_split?: boolean;
  id: number;
  scope: RuleScope;
  scope_label: string;
  client_ref: string;
  work_item_ref: string;
  match_field: MatchField;
  match_text: string;
  account_name: string;
  account_code: string;
  note: string;
  status: RuleStatus;
  version: number;
  supersedes_id: number | null;
  source_run_id: number | null;
  source_flag_id: number | null;
  source_entry_id: number | null;
  created_at: string;
  created_by_email: string | null;
  decided_at: string | null;
  decided_by_email: string | null;
  decision_note: string;
  times_applied: number;
  last_applied_at: string | null;
}

/** The optional "save this as a rule" payload on any correction. */
export interface RuleFromCorrection {
  scope: RuleScope;
  match_text: string;
  account_name: string;
  account_code?: string;
  match_field?: MatchField;
  note?: string;
}

export interface OperatorSetting {
  key: string;
  label: string;
  kind: 'review_mode' | 'fraction' | 'minutes' | 'patterns' | 'flag' | 'money' | 'percent';
  description: string;
  value: unknown;
  default: unknown;
  source: 'dashboard' | 'environment';
  env_var: string;
  updated_at: string | null;
  updated_by_email: string | null;
  note: string;
}

export interface AutomationStatus {
  paused: boolean;
  checked_at: string;
}

// --- Phase 7: deletion and privacy ----------------------------------------

export type DeletionScope = 'document' | 'run' | 'work_item' | 'client';

export const DELETION_SCOPE_LABEL: Record<DeletionScope, string> = {
  document: 'One document',
  run: 'One bookkeeping run and everything it produced',
  work_item: 'One work item: its documents, runs and outputs',
  client: 'Everything held for one client',
};

export interface FirmWideRuleRef {
  id: number;
  match_text: string;
  account_name: string;
  status: string;
}

export interface DeletionPlan {
  scope: DeletionScope;
  target: string;
  target_label: string;
  documents: number;
  document_bytes: number;
  runs: number;
  journal_entries: number;
  decisions: number;
  flags: number;
  outputs: number;
  client_requests: number;
  rules: number;
  firm_wide_rules: FirmWideRuleRef[];
  already_deleted: number;
  notes: string[];
  is_empty: boolean;
}

export interface DeletionRecord {
  id: number;
  scope: DeletionScope;
  target: string;
  target_label: string;
  reason: string;
  documents_purged: number;
  bytes_purged: number;
  runs_deleted: number;
  journal_entries_deleted: number;
  decisions_deleted: number;
  flags_deleted: number;
  outputs_deleted: number;
  client_requests_deleted: number;
  rules_deleted: number;
  rules_retained: number;
  warnings: string[];
  requested_at: string;
  requested_by_email: string;
}

// --- The books: periods, chart of accounts, trial balance -----------------

export interface FiscalPeriod {
  id: number;
  client_ref: string;
  label: string;
  start_date: string;
  end_date: string;
  status: 'open' | 'locked';
  days: number;
  is_short_year: boolean;
  locked_at: string | null;
  locked_by_email: string | null;
  lock_note: string;
  notes: string;
}

export interface ProposedPeriod {
  start_date: string | null;
  end_date: string | null;
  label: string;
  reason: string;
}

export type AccountType = 'asset' | 'liability' | 'equity' | 'revenue' | 'expense';

export const ACCOUNT_TYPE_LABEL: Record<AccountType, string> = {
  asset: 'Asset',
  liability: 'Liability',
  equity: 'Equity',
  revenue: 'Revenue',
  expense: 'Expense',
};

export interface Account {
  id: number;
  client_ref: string;
  code: string;
  name: string;
  type: AccountType;
  gifi_code: string;
  tax_role: TaxRole;
  is_active: boolean;
  notes: string;
}

export interface ChartImportResult {
  created: number;
  updated: number;
  unchanged: number;
  total: number;
  skipped: string[];
  warnings: string[];
}

export interface TrialBalanceLine {
  account_code: string;
  account_name: string;
  debit: string;
  credit: string;
}

export interface TrialBalance {
  id: number;
  client_ref: string;
  period_id: number | null;
  kind: 'client' | 'opening';
  label: string;
  source_filename: string;
  imported_at: string;
  imported_by_email: string | null;
  line_count: number;
  total_debit: string;
  total_credit: string;
  balances: boolean;
  out_by: string;
  lines: TrialBalanceLine[];
}

export interface TrialBalanceImportResult {
  trial_balance: TrialBalance;
  warnings: string[];
}

export interface TieOutLine {
  account_code: string;
  account_name: string;
  opening: string;
  prior_closing: string;
  difference: string;
}

export interface TieOut {
  checked: boolean;
  agrees: boolean;
  summary: string;
  reason: string;
  prior_label: string;
  total_difference: string;
  differences: TieOutLine[];
}

/** One line as the accountant wants it, on the way back to the server. */
export interface JournalLineInput {
  account_code: string;
  account_name: string;
  debit: string;
  credit: string;
  description: string;
}

export interface JournalEntryEditResult {
  entry: JournalEntry;
  warnings: string[];
  rule_id: number | null;
}

// --- Year-end: variance, standard entries, sign-off -----------------------

export interface VarianceLine {
  account_code: string;
  account_name: string;
  current: string;
  prior: string;
  change: string;
  percent: string | null;
  is_new_account: boolean;
  disappeared: boolean;
}

export interface VarianceReport {
  checked: boolean;
  reason: string;
  summary: string;
  prior_label: string;
  threshold_amount: string;
  threshold_percent: string;
  compared: number;
  flagged: VarianceLine[];
}

export type TemplateScope = 'client' | 'firm_wide';

export interface TemplateLine {
  account_code: string;
  account_name: string;
  /** Null means "the accountant fills this in when the template is applied". */
  debit: string | null;
  credit: string | null;
  description: string;
}

export interface EntryTemplate {
  id: number;
  scope: TemplateScope;
  client_ref: string;
  name: string;
  description: string;
  memo: string;
  is_active: boolean;
  is_complete: boolean;
  balances: boolean;
  times_applied: number;
  last_applied_at: string | null;
  created_by_email: string | null;
  lines: TemplateLine[];
}

export interface TemplateApplyResult {
  entry: JournalEntry;
  warnings: string[];
}

export type SignOffRole = 'preparer' | 'reviewer' | 'partner';

export const SIGN_OFF_LABEL: Record<SignOffRole, string> = {
  preparer: 'Preparer',
  reviewer: 'Reviewer',
  partner: 'Partner',
};

/** The order a file lists them, which is not alphabetical. */
export const SIGN_OFF_ORDER: SignOffRole[] = ['preparer', 'reviewer', 'partner'];

export interface SignOff {
  role: SignOffRole;
  signed_by_email: string;
  signed_at: string;
  note: string;
}

export interface RuleAllocation {
  account_code: string;
  account_name: string;
  percent: string;
}

// --- The T2 layer ---------------------------------------------------------

export type TaxRole =
  | 'none'
  | 'shareholder_loan'
  | 'hst_collected'
  | 'hst_input_tax_credit'
  | 'amortization'
  | 'meals_and_entertainment'
  | 'non_deductible';

/** Every role, in the order they are offered. Derived from one place so a role added to
 *  the union cannot be silently missing from the picker. */
export const TAX_ROLES: TaxRole[] = [
  'none',
  'shareholder_loan',
  'hst_collected',
  'hst_input_tax_credit',
  'amortization',
  'meals_and_entertainment',
  'non_deductible',
];

export const TAX_ROLE_LABEL: Record<TaxRole, string> = {
  none: '—',
  shareholder_loan: 'Shareholder loan',
  hst_collected: 'HST collected',
  hst_input_tax_credit: 'HST input tax credits',
  amortization: 'Amortization',
  meals_and_entertainment: 'Meals & entertainment',
  non_deductible: 'Non-deductible',
};

export interface GifiSuggestion {
  account_id: number;
  account_code: string;
  account_name: string;
  current_code: string;
  suggested_code: string;
  suggested_label: string;
}

export interface GifiGroup {
  code: string;
  label: string;
  schedule: string;
  debit: string;
  credit: string;
  accounts: string[];
}

export interface GifiTrialBalance {
  groups: GifiGroup[];
  unmapped: string[];
  total_debit: string;
  total_credit: string;
  balances: boolean;
  is_complete: boolean;
}

export interface CcaPool {
  id: number;
  class_code: string;
  description: string;
  opening_ucc: string;
  additions: string;
  disposals: string;
  rate_percent: string;
  first_year_factor: string;
  claim_override: string | null;
  net_additions: string;
  first_year_adjustment: string;
  ucc_before_cca: string;
  maximum_cca: string;
  cca_claimed: string;
  closing_ucc: string;
  is_negative: boolean;
  notes: string;
}

/** One line of the year-end working paper: unadjusted, adjustments, adjusted. */
export interface WorkingLine {
  account_code: string;
  account_name: string;
  account_type: string | null;
  unadjusted_debit: string;
  unadjusted_credit: string;
  adjustment_debit: string;
  adjustment_credit: string;
  adjusted_debit: string;
  adjusted_credit: string;
  was_adjusted: boolean;
}

export interface WorkingTrialBalance {
  lines: WorkingLine[];
  has_unadjusted: boolean;
  notes: string[];
  unadjusted_debit: string;
  unadjusted_credit: string;
  adjustment_debit: string;
  adjustment_credit: string;
  adjusted_debit: string;
  adjusted_credit: string;
  balances: boolean;
  out_by: string;
}

/** A class and its usual rate, offered as a default when a pool is created. */
export interface CcaClass {
  class_code: string;
  rate_percent: number;
  description: string;
}

export interface ScheduleEight {
  pools: CcaPool[];
  opening_ucc: string;
  additions: string;
  disposals: string;
  maximum_cca: string;
  cca_claimed: string;
  closing_ucc: string;
  claimed_less_than_maximum: boolean;
  negative_pool_classes: string[];
  first_year_note: string;
}

export interface ScheduleOneItem {
  id: number;
  line_key: string;
  label: string;
  is_addition: boolean;
  amount: string;
  basis: string;
  proposed_amount: string | null;
  is_overridden: boolean;
  is_confirmed: boolean;
  confirmed_by_email: string | null;
  confirmed_at: string | null;
  note: string;
  guidance: string;
}

export interface ScheduleOne {
  accounting_income: string;
  additions: string;
  deductions: string;
  income_for_tax: string;
  is_complete: boolean;
  status: string;
  unconfirmed_count: number;
  items: ScheduleOneItem[];
}

export interface ShareholderLoanWatch {
  checked: boolean;
  reason: string;
  summary: string;
  has_debit_balance: boolean;
  accounts: [string, string][];
}

/** One return as filed. A record of what was reported, not a computed liability. */
export interface HstReturn {
  id: number;
  label: string;
  period_start: string | null;
  period_end: string | null;
  collected_filed: string;
  itc_filed: string;
  net_filed: string;
  notes: string;
}

export interface HstReconciliation {
  checked: boolean;
  reason: string;
  summary: string;
  agrees: boolean;
  collected_filed: string;
  itc_filed: string;
  net_filed: string;
  collected_books: string;
  itc_books: string;
  net_books: string;
  difference: string;
  returns: number;
}

export interface TaxRate {
  id: number;
  jurisdiction: string;
  tax_year: number;
  kind: 'general' | 'small_business';
  rate_percent: string;
  notes: string;
  updated_at: string;
}
