/** Types mirroring the backend's Pydantic response models (backend/app/schemas.py).
 * Decimals arrive as strings and are kept as strings so money is never rounded by a float. */

export type DocumentStatus = "QUEUED" | "PROCESSING" | "COMPLETED" | "FAILED";
export type JobStatus = "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED";
export type SearchMode = "keyword" | "semantic" | "hybrid";

export interface ErrorBody {
  code: string;
  message: string;
  details?: unknown;
}

export interface Job {
  id: string;
  document_id: string;
  kind: string;
  status: JobStatus;
  attempts: number;
  max_attempts: number;
  progress: number;
  worker_id: string | null;
  last_error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface DocumentOut {
  id: string;
  filename: string;
  file_type: string | null;
  mime_type: string | null;
  size_bytes: number;
  sha256: string;
  status: DocumentStatus;
  error_message: string | null;
  needs_review: boolean;
  page_count: number | null;
  progress: number;
  invoice_count: number;
  created_at: string;
  updated_at: string;
  latest_job: Job | null;
}

export interface DocumentList {
  items: DocumentOut[];
  total: number;
  page: number;
  page_size: number;
}

export interface UploadItem {
  filename: string;
  status: "QUEUED" | "FAILED" | "REJECTED";
  document_id: string | null;
  job_id: string | null;
  error: ErrorBody | null;
}

export interface UploadResponse {
  items: UploadItem[];
  queued: number;
  failed: number;
  rejected: number;
}

export interface LineItem {
  description: string | null;
  quantity: string | null;
  unit_price: string | null;
  amount: string | null;
  position?: number;
}

export interface Issue {
  id: number;
  invoice_id: string | null;
  code: string;
  severity: "error" | "warning";
  stage: string;
  field: string | null;
  message: string;
  expected: string | null;
  actual: string | null;
}

export interface Correction {
  id: number;
  invoice_id: string | null;
  field: string;
  old_value: string | null;
  new_value: string | null;
  created_at: string;
}

export interface Invoice {
  id: string;
  document_id: string;
  segment_index: number;
  page_start: number | null;
  page_end: number | null;
  source_ref: string | null;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  subtotal: string | null;
  tax: string | null;
  total: string | null;
  currency: string | null;
  line_items: LineItem[];
  field_confidence: Record<string, number>;
  field_source: Record<string, string>;
  extraction_method: string | null;
  needs_review: boolean;
  issues: Issue[];
  corrections: Correction[];
  updated_at: string;
}

export interface DocumentResults {
  document_id: string;
  status: DocumentStatus;
  needs_review: boolean;
  invoices: Invoice[];
  document_issues: Issue[];
}

export interface Page {
  page_number: number;
  method: string;
  ocr_confidence: number | null;
  char_count: number;
  text: string;
}

export interface DocumentText {
  document_id: string;
  page_count: number | null;
  total_pages: number;
  offset: number;
  limit: number;
  pages: Page[];
}

export interface ProcessingEvent {
  id: number;
  job_id: string | null;
  event_type: string;
  message: string;
  data: Record<string, unknown> | null;
  created_at: string;
}

export interface DocumentHistory {
  document_id: string;
  events: ProcessingEvent[];
}

export interface ReprocessResponse {
  document_id: string;
  job_id: string;
  status: DocumentStatus;
}

export interface SearchHit {
  invoice_id: string;
  document_id: string;
  filename: string;
  document_status: DocumentStatus;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  total: string | null;
  currency: string | null;
  needs_review: boolean;
  score: number;
  keyword_rank: number | null;
  semantic_rank: number | null;
  snippet: string | null;
}

export interface SearchResponse {
  query: string;
  mode: SearchMode;
  semantic_model: string | null;
  total: number;
  items: SearchHit[];
}

/** The scalar invoice fields a reviewer can correct. */
export const EDITABLE_FIELDS = [
  "invoice_number",
  "invoice_date",
  "supplier_name",
  "customer_name",
  "subtotal",
  "tax",
  "total",
  "currency",
] as const;
export type EditableField = (typeof EDITABLE_FIELDS)[number];
