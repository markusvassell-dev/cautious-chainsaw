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

function errorMessage(payload: unknown, status: number): string {
  if (payload && typeof payload === 'object' && 'detail' in payload) {
    const detail = (payload as { detail: unknown }).detail;
    if (typeof detail === 'string') return detail;
    // FastAPI validation errors arrive as a list of objects.
    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0] as { msg?: string };
      if (first?.msg) return first.msg;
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
      throw new ApiError(`Download failed (HTTP ${response.status})`, response.status);
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = filename;
    anchor.click();
    URL.revokeObjectURL(url);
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
