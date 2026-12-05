"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { ProgressBar } from "@/components/ProgressBar";
import { ReviewBadge, StatusBadge } from "@/components/StatusBadge";
import { api, errorMessage } from "@/lib/api";
import { formatBytes, formatDateTime } from "@/lib/format";
import type { DocumentList } from "@/lib/types";
import { usePolling } from "@/lib/usePolling";
import styles from "./documents.module.css";

const PAGE_SIZE = 20;
const FILE_TYPES = ["pdf", "jpeg", "png", "tiff", "xlsx", "xls", "csv"];

interface Filters {
  status: string;
  needs_review: string;
  file_type: string;
  supplier: string;
}

const EMPTY: Filters = { status: "", needs_review: "", file_type: "", supplier: "" };

/** Documents table with status badges and progress bars, refreshed every 2 s while anything is
 * queued or processing. Filters map directly to GET /documents query parameters. */
export default function DocumentsPage() {
  const [filters, setFilters] = useState<Filters>(EMPTY);
  const [applied, setApplied] = useState<Filters>(EMPTY);
  const [page, setPage] = useState(1);
  const [data, setData] = useState<DocumentList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const load = async () => {
    try {
      setData(await api.listDocuments({ ...applied, page, page_size: PAGE_SIZE }));
      setError(null);
    } catch (err) {
      setError(errorMessage(err));
    }
  };

  useEffect(() => {
    void load();
  }, [applied, page]);

  const active = data?.items.some((d) => d.status === "QUEUED" || d.status === "PROCESSING") ?? false;
  usePolling(load, 2000, active);

  const reprocessFailed = async () => {
    try {
      const res = await api.reprocessFailed();
      setMessage(res.count ? `Queued ${res.count} failed document(s) again.` : "No failed documents to reprocess.");
      await load();
    } catch (err) {
      setError(errorMessage(err));
    }
  };

  const totalPages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1;

  return (
    <>
      <div className={styles.titleRow}>
        <h1>Documents</h1>
        <button type="button" onClick={reprocessFailed}>
          Reprocess failed
        </button>
      </div>

      {data && (
        <div className={styles.summary} aria-label="Document counts">
          <div className={styles.stat}>
            <span className={styles.statValue}>{data.total}</span>
            <span className={styles.statLabel}>Total</span>
          </div>
          <div className={`${styles.stat} ${styles.statOk}`}>
            <span className={styles.statValue}>{data.items.filter((d) => d.status === "COMPLETED").length}</span>
            <span className={styles.statLabel}>Completed</span>
          </div>
          <div className={`${styles.stat} ${styles.statWarn}`}>
            <span className={styles.statValue}>{data.items.filter((d) => d.needs_review).length}</span>
            <span className={styles.statLabel}>Needs review</span>
          </div>
          <div className={`${styles.stat} ${styles.statBad}`}>
            <span className={styles.statValue}>{data.items.filter((d) => d.status === "FAILED").length}</span>
            <span className={styles.statLabel}>Failed</span>
          </div>
          {data.total > data.items.length && (
            <p className={styles.summaryNote}>Completed, needs review and failed count the documents on this page.</p>
          )}
        </div>
      )}

      <form
        className={styles.filters}
        onSubmit={(e) => {
          e.preventDefault();
          setPage(1);
          setApplied(filters);
        }}
      >
        <div>
          <label htmlFor="f-status">Status</label>
          <select id="f-status" value={filters.status} onChange={(e) => setFilters({ ...filters, status: e.target.value })}>
            <option value="">Any</option>
            {["QUEUED", "PROCESSING", "COMPLETED", "FAILED"].map((s) => (
              <option key={s}>{s}</option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="f-review">Review</label>
          <select id="f-review" value={filters.needs_review} onChange={(e) => setFilters({ ...filters, needs_review: e.target.value })}>
            <option value="">Any</option>
            <option value="true">Needs review</option>
            <option value="false">OK</option>
          </select>
        </div>
        <div>
          <label htmlFor="f-type">File type</label>
          <select id="f-type" value={filters.file_type} onChange={(e) => setFilters({ ...filters, file_type: e.target.value })}>
            <option value="">Any</option>
            {FILE_TYPES.map((t) => (
              <option key={t}>{t}</option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="f-supplier">Supplier</label>
          <input id="f-supplier" value={filters.supplier} onChange={(e) => setFilters({ ...filters, supplier: e.target.value })} placeholder="contains…" />
        </div>
        <div className={styles.filterButtons}>
          <button type="submit" className="primary">
            Apply
          </button>
          <button
            type="button"
            onClick={() => {
              setFilters(EMPTY);
              setApplied(EMPTY);
              setPage(1);
            }}
          >
            Reset
          </button>
        </div>
      </form>

      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {message && <div className="alert alert-info" role="status">{message}</div>}

      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>File</th>
              <th>Type</th>
              <th className="num">Size</th>
              <th>Status</th>
              <th>Progress</th>
              <th className="num">Pages</th>
              <th className="num">Invoices</th>
              <th>Review</th>
              <th>Uploaded</th>
            </tr>
          </thead>
          <tbody>
            {data?.items.map((d) => (
              <tr key={d.id}>
                <td>
                  <Link href={`/documents/${d.id}`}>{d.filename}</Link>
                  {d.error_message && <div className={styles.error}>{d.error_message}</div>}
                </td>
                <td>{d.file_type ?? "—"}</td>
                <td className="num">{formatBytes(d.size_bytes)}</td>
                <td>
                  <StatusBadge status={d.status} />
                </td>
                <td>
                  <ProgressBar value={d.progress} label={`Progress of ${d.filename}`} />
                </td>
                <td className="num">{d.page_count ?? "—"}</td>
                <td className="num">{d.invoice_count}</td>
                <td>
                  <ReviewBadge needsReview={d.needs_review} />
                </td>
                <td className={styles.nowrap}>{formatDateTime(d.created_at)}</td>
              </tr>
            ))}
            {!data && !error && (
              <tr>
                <td colSpan={9} className={styles.empty}>
                  Loading…
                </td>
              </tr>
            )}
            {data && data.items.length === 0 && (
              <tr>
                <td colSpan={9} className={styles.empty}>
                  No documents match. <Link href="/">Upload some</Link>.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {data && (
        <nav className={styles.pager} aria-label="Pagination">
          <button type="button" disabled={page <= 1} onClick={() => setPage(page - 1)}>
            Previous
          </button>
          <span>
            Page {page} of {totalPages} · {data.total} document{data.total === 1 ? "" : "s"}
            {active && " · refreshing every 2 s"}
          </span>
          <button type="button" disabled={page >= totalPages} onClick={() => setPage(page + 1)}>
            Next
          </button>
        </nav>
      )}
    </>
  );
}
