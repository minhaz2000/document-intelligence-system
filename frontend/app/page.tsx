"use client";

import Link from "next/link";
import { useRef, useState } from "react";
import { ProgressBar } from "@/components/ProgressBar";
import { StatusBadge } from "@/components/StatusBadge";
import { api, errorMessage } from "@/lib/api";
import { formatBytes } from "@/lib/format";
import type { DocumentOut } from "@/lib/types";
import { usePolling } from "@/lib/usePolling";
import styles from "./upload.module.css";

const ACCEPT = ".pdf,.jpg,.jpeg,.png,.tif,.tiff,.xlsx,.xls,.csv";

type UploadState = "READY" | "UPLOADING" | "QUEUED" | "FAILED" | "REJECTED";

interface Entry {
  key: string;
  file: File;
  state: UploadState;
  error?: string;
  documentId?: string;
  document?: DocumentOut;
}

/** Upload page: drag-and-drop or pick several files; each file is sent in its own request so it gets
 * its own upload state, then its processing status is polled every 2 s until it finishes. */
export default function UploadPage() {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  const update = (key: string, patch: Partial<Entry>) =>
    setEntries((prev) => prev.map((e) => (e.key === key ? { ...e, ...patch } : e)));

  const addFiles = (list: FileList | null) => {
    if (!list) return;
    const added = Array.from(list).map((file, i) => ({ key: `${Date.now()}-${i}-${file.name}`, file, state: "READY" as const }));
    setEntries((prev) => [...prev, ...added]);
  };

  const uploadAll = async () => {
    setBusy(true);
    const ready = entries.filter((e) => e.state === "READY");
    await Promise.all(
      ready.map(async (entry) => {
        update(entry.key, { state: "UPLOADING", error: undefined });
        try {
          const res = await api.upload([entry.file]);
          const item = res.items[0];
          update(entry.key, { state: item.status, documentId: item.document_id ?? undefined, error: item.error?.message });
        } catch (err) {
          update(entry.key, { state: "FAILED", error: errorMessage(err) });
        }
      }),
    );
    setBusy(false);
  };

  // Poll processing status of uploaded documents until they complete or fail.
  const tracking = entries.filter((e) => e.documentId && (!e.document || e.document.status === "QUEUED" || e.document.status === "PROCESSING"));
  const poll = async () => {
    await Promise.all(
      tracking.map(async (e) => {
        try {
          update(e.key, { document: await api.getDocument(e.documentId!) });
        } catch {
          /* transient; try again on the next tick */
        }
      }),
    );
  };
  usePolling(poll, 2000, tracking.length > 0);

  const readyCount = entries.filter((e) => e.state === "READY").length;

  return (
    <>
      <h1>Upload documents</h1>
      <div
        className={`${styles.drop} ${dragging ? styles.dragging : ""}`}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          addFiles(e.dataTransfer.files);
        }}
      >
        <p className={styles.dropTitle}>Drag and drop invoices here</p>
        <p className={styles.hint}>PDF, JPG, PNG, TIFF, XLSX, XLS or CSV. Several files at once.</p>
        <button type="button" onClick={() => inputRef.current?.click()}>
          Choose files
        </button>
        <input
          ref={inputRef}
          type="file"
          multiple
          accept={ACCEPT}
          className="sr-only"
          aria-label="Choose files to upload"
          onChange={(e) => {
            addFiles(e.target.files);
            e.target.value = "";
          }}
        />
      </div>

      {entries.length > 0 && (
        <>
          <div className={styles.actions}>
            <button type="button" className="primary" disabled={busy || readyCount === 0} onClick={uploadAll}>
              {busy ? "Uploading…" : readyCount ? `Upload ${readyCount} file${readyCount === 1 ? "" : "s"}` : "Upload"}
            </button>
            <button type="button" disabled={busy} onClick={() => setEntries((prev) => prev.filter((e) => e.state === "UPLOADING"))}>
              Clear list
            </button>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>File</th>
                  <th className="num">Size</th>
                  <th>Upload</th>
                  <th>Processing</th>
                  <th>Details</th>
                </tr>
              </thead>
              <tbody>
                {entries.map((e) => (
                  <tr key={e.key}>
                    <td>{e.file.name}</td>
                    <td className="num">{formatBytes(e.file.size)}</td>
                    <td>
                      <StatusBadge status={e.state === "QUEUED" ? "UPLOADED" : e.state} />
                    </td>
                    <td>
                      {e.document ? (
                        e.document.status === "PROCESSING" || e.document.status === "QUEUED" ? (
                          <ProgressBar value={e.document.progress} label={`Processing ${e.file.name}`} />
                        ) : (
                          <StatusBadge status={e.document.status} />
                        )
                      ) : (
                        <span className={styles.hint}>—</span>
                      )}
                    </td>
                    <td>
                      {e.error && <span className={styles.error}>{e.error}</span>}
                      {e.document?.error_message && <span className={styles.error}>{e.document.error_message}</span>}
                      {e.documentId && (
                        <Link href={`/documents/${e.documentId}`} className={styles.link}>
                          Open
                        </Link>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </>
  );
}
