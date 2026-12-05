"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { ProgressBar } from "@/components/ProgressBar";
import { ReviewBadge, StatusBadge } from "@/components/StatusBadge";
import { api, errorMessage } from "@/lib/api";
import { formatBytes, formatDateTime, formatPercent } from "@/lib/format";
import type { DocumentHistory, DocumentOut, DocumentResults, DocumentText, Invoice } from "@/lib/types";
import { usePolling } from "@/lib/usePolling";
import styles from "./detail.module.css";
import { InvoiceCard } from "./InvoiceCard";

type Tab = "results" | "text" | "history";
const TEXT_PAGE_SIZE = 20;

/** Document detail: metadata and progress (polled every 2 s while processing), a reprocess button,
 * and tabs for extracted invoices (with inline correction), page text and processing history. */
export default function DocumentDetailPage() {
  const { id } = useParams<{ id: string }>();
  const [doc, setDoc] = useState<DocumentOut | null>(null);
  const [results, setResults] = useState<DocumentResults | null>(null);
  const [text, setText] = useState<DocumentText | null>(null);
  const [textOffset, setTextOffset] = useState(0);
  const [history, setHistory] = useState<DocumentHistory | null>(null);
  const [tab, setTab] = useState<Tab>("results");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [reprocessing, setReprocessing] = useState(false);

  const active = doc?.status === "QUEUED" || doc?.status === "PROCESSING";

  const loadDoc = async (): Promise<DocumentOut | null> => {
    try {
      const d = await api.getDocument(id);
      setDoc(d);
      setError(null);
      return d;
    } catch (err) {
      setError(errorMessage(err));
      return null;
    }
  };

  const loadTab = async (which: Tab, offset = textOffset) => {
    try {
      if (which === "results") setResults(await api.getResults(id));
      if (which === "text") setText(await api.getText(id, offset, TEXT_PAGE_SIZE));
      if (which === "history") setHistory(await api.getHistory(id));
    } catch (err) {
      setError(errorMessage(err));
    }
  };

  useEffect(() => {
    void loadDoc();
  }, [id]);

  useEffect(() => {
    void loadTab(tab);
  }, [id, tab, textOffset]);

  // While processing: refresh status and the open tab (pages and events appear as they are committed).
  usePolling(
    async () => {
      const d = await loadDoc();
      await loadTab(tab);
      if (d && d.status !== "QUEUED" && d.status !== "PROCESSING") setNotice(`Processing finished: ${d.status}.`);
    },
    2000,
    active,
  );

  const reprocess = async () => {
    setReprocessing(true);
    setNotice(null);
    try {
      await api.reprocess(id);
      setNotice("Reprocessing queued. Manual corrections are kept and re-applied.");
      await loadDoc();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setReprocessing(false);
    }
  };

  const onSaved = (updated: Invoice) => {
    setResults((prev) => (prev ? { ...prev, invoices: prev.invoices.map((i) => (i.id === updated.id ? updated : i)) } : prev));
    void loadDoc(); // needs_review of the document may have changed
  };

  if (!doc) {
    return error ? (
      <div className="alert alert-error" role="alert">
        {error} <Link href="/documents">Back to documents</Link>
      </div>
    ) : (
      <p>Loading…</p>
    );
  }

  return (
    <>
      <p className={styles.back}>
        <Link href="/documents">← Documents</Link>
      </p>
      <div className={styles.head}>
        <div>
          <h1>{doc.filename}</h1>
          <div className={styles.meta}>
            <StatusBadge status={doc.status} />
            <ReviewBadge needsReview={doc.needs_review} />
            <span>{doc.file_type ?? "unknown type"}</span>
            <span>{formatBytes(doc.size_bytes)}</span>
            <span>{doc.page_count ?? "—"} page(s)</span>
            <span>{doc.invoice_count} invoice(s)</span>
            <span>uploaded {formatDateTime(doc.created_at)}</span>
          </div>
        </div>
        <button type="button" onClick={reprocess} disabled={reprocessing || active}>
          {reprocessing ? "Queuing…" : "Reprocess"}
        </button>
      </div>

      {active && (
        <div className={styles.progressRow}>
          <ProgressBar value={doc.progress} label="Processing progress" />
          <span className={styles.sub}>
            {doc.status === "QUEUED" ? "Waiting for the worker…" : "Processing…"}
            {doc.latest_job && doc.latest_job.attempts > 0 && ` attempt ${doc.latest_job.attempts} of ${doc.latest_job.max_attempts}`}
          </span>
        </div>
      )}
      {doc.error_message && (
        <div className="alert alert-error" role="alert">
          <strong>Processing failed:</strong> {doc.error_message}
        </div>
      )}
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {notice && <div className="alert alert-info" role="status">{notice}</div>}

      <div className={styles.tabs} role="tablist" aria-label="Document views">
        {(["results", "text", "history"] as Tab[]).map((t) => (
          <button key={t} type="button" role="tab" id={`tab-${t}`} aria-selected={tab === t} aria-controls={`panel-${t}`} className={styles.tab} onClick={() => setTab(t)}>
            {t === "results" ? "Extracted data" : t === "text" ? "Extracted text" : "History"}
          </button>
        ))}
      </div>

      <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`}>
        {tab === "results" && results && (
          <>
            {results.document_issues.length > 0 && (
              <ul className={styles.issueList}>
                {results.document_issues.map((i) => (
                  <li key={i.id} className={i.severity === "error" ? styles.issueError : styles.issueWarning}>
                    <code>{i.code}</code> {i.message}
                  </li>
                ))}
              </ul>
            )}
            {results.invoices.length === 0 ? (
              <p className={styles.sub}>{active ? "No invoices yet; they appear as segments finish." : "No invoices were extracted."}</p>
            ) : (
              results.invoices.map((inv) => <InvoiceCard key={inv.id} invoice={inv} locked={active} onSaved={onSaved} />)
            )}
          </>
        )}

        {tab === "text" && text && (
          <>
            <p className={styles.sub}>
              {text.total_pages} page(s) read
              {text.total_pages > TEXT_PAGE_SIZE && ` · showing ${text.offset + 1}–${Math.min(text.offset + TEXT_PAGE_SIZE, text.total_pages)}`}
            </p>
            {text.pages.map((p) => (
              <section key={p.page_number} className={`card ${styles.page}`}>
                <h3>
                  Page {p.page_number}{" "}
                  <span className={styles.sub}>
                    · {p.method === "ocr" ? `OCR, confidence ${formatPercent(p.ocr_confidence)}` : p.method} · {p.char_count} chars
                  </span>
                </h3>
                <pre className={styles.pre}>{p.text || "(no text)"}</pre>
              </section>
            ))}
            {text.total_pages > TEXT_PAGE_SIZE && (
              <nav className={styles.pager} aria-label="Text pages">
                <button type="button" disabled={textOffset === 0} onClick={() => setTextOffset(Math.max(0, textOffset - TEXT_PAGE_SIZE))}>
                  Previous
                </button>
                <button type="button" disabled={textOffset + TEXT_PAGE_SIZE >= text.total_pages} onClick={() => setTextOffset(textOffset + TEXT_PAGE_SIZE)}>
                  Next
                </button>
              </nav>
            )}
          </>
        )}

        {tab === "history" && history && (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Event</th>
                  <th>Message</th>
                </tr>
              </thead>
              <tbody>
                {history.events.map((e) => (
                  <tr key={e.id}>
                    <td className={styles.nowrap}>{formatDateTime(e.created_at)}</td>
                    <td>
                      <code>{e.event_type}</code>
                    </td>
                    <td>
                      {e.message}
                      {e.data && Object.keys(e.data).length > 0 && (
                        <details>
                          <summary className={styles.sub}>data</summary>
                          <pre className={styles.pre}>{JSON.stringify(e.data, null, 2)}</pre>
                        </details>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
  );
}
