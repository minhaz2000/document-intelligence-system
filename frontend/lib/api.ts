/** Thin typed client for the FastAPI backend. All calls go through `request`, which turns the
 * backend's error envelope `{"error": {code, message, details}}` into an `ApiError`. */

import type {
  DocumentHistory,
  DocumentList,
  DocumentOut,
  DocumentResults,
  DocumentText,
  Invoice,
  ReprocessResponse,
  SearchResponse,
  UploadResponse,
} from "./types";

export const API_URL = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000/api/v1").replace(/\/$/, "");
const API_KEY = process.env.NEXT_PUBLIC_API_KEY || "";

/** An HTTP error returned by the API (or a network failure, with status 0). */
export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: unknown,
  ) {
    super(message);
  }
}

function headers(extra?: HeadersInit): Headers {
  const h = new Headers(extra);
  if (API_KEY) h.set("X-API-Key", API_KEY);
  return h;
}

/** Build a query string, skipping empty values. */
export function query(params: Record<string, string | number | boolean | null | undefined>): string {
  const q = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") q.set(key, String(value));
  }
  const s = q.toString();
  return s ? `?${s}` : "";
}

/** Turn a 422 `details` list from FastAPI into one readable line. */
function describeDetails(details: unknown): string {
  if (!Array.isArray(details)) return "";
  return details
    .map((d) => {
      const item = d as { loc?: unknown[]; msg?: string };
      const field = Array.isArray(item.loc) ? item.loc.filter((p) => p !== "body").join(".") : "";
      return field ? `${field}: ${item.msg}` : item.msg;
    })
    .filter(Boolean)
    .join("; ");
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_URL}${path}`, { ...init, headers: headers(init.headers) });
  } catch {
    throw new ApiError(0, "NETWORK_ERROR", `Cannot reach the API at ${API_URL}. Is the backend running?`);
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const err = body?.error;
    const extra = describeDetails(err?.details);
    throw new ApiError(
      response.status,
      err?.code ?? "HTTP_ERROR",
      `${err?.message ?? response.statusText}${extra ? ` (${extra})` : ""}`,
      err?.details,
    );
  }
  return body as T;
}

function json(method: string, data: unknown): RequestInit {
  return { method, body: JSON.stringify(data), headers: { "Content-Type": "application/json" } };
}

export const api = {
  upload(files: File[]): Promise<UploadResponse> {
    const form = new FormData();
    for (const f of files) form.append("files", f, f.name);
    return request("/documents", { method: "POST", body: form });
  },
  listDocuments(params: Record<string, string | number | boolean | undefined>): Promise<DocumentList> {
    return request(`/documents${query(params)}`);
  },
  getDocument: (id: string): Promise<DocumentOut> => request(`/documents/${id}`),
  getResults: (id: string): Promise<DocumentResults> => request(`/documents/${id}/results`),
  getText: (id: string, offset = 0, limit = 20): Promise<DocumentText> =>
    request(`/documents/${id}/text${query({ offset, limit })}`),
  getHistory: (id: string): Promise<DocumentHistory> => request(`/documents/${id}/history`),
  reprocess: (id: string): Promise<ReprocessResponse> => request(`/documents/${id}/reprocess`, { method: "POST" }),
  reprocessFailed: (): Promise<{ items: ReprocessResponse[]; count: number }> => request("/jobs/reprocess-failed", { method: "POST" }),
  correctInvoice: (id: string, changes: Record<string, unknown>): Promise<Invoice> =>
    request(`/invoices/${id}`, json("PATCH", changes)),
  search(params: Record<string, string | number | boolean | undefined>): Promise<SearchResponse> {
    return request(`/search${query(params)}`);
  },
};

/** Message to show for any thrown value. */
export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error) return err.message;
  return String(err);
}
