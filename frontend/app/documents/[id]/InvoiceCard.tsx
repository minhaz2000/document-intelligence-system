"use client";

import { useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { fieldLabel, formatAmount, formatDateTime, formatPercent } from "@/lib/format";
import { EDITABLE_FIELDS, type EditableField, type Invoice, type Issue, type LineItem } from "@/lib/types";
import styles from "./detail.module.css";

const AMOUNT_FIELDS = new Set<EditableField>(["subtotal", "tax", "total"]);
const LINE_FIELDS = ["description", "quantity", "unit_price", "amount"] as const;
type LineField = (typeof LINE_FIELDS)[number];

type Draft = Record<EditableField, string>;
type LineDraft = Record<LineField, string>;

function toDraft(inv: Invoice): Draft {
  return Object.fromEntries(EDITABLE_FIELDS.map((f) => [f, inv[f] ?? ""])) as Draft;
}

function toLineDraft(items: LineItem[]): LineDraft[] {
  return items.map((li) => Object.fromEntries(LINE_FIELDS.map((f) => [f, li[f] ?? ""])) as LineDraft);
}

/** Empty input means "clear the value" (null). */
const orNull = (s: string): string | null => (s.trim() === "" ? null : s.trim());

/** One extracted invoice: fields with confidence and source, field-level issues highlighted,
 * line items, validation issues and the correction audit trail. "Edit" turns the fields and line
 * items into inputs; "Save" sends only the changed fields to PATCH /invoices/{id}. */
export function InvoiceCard({ invoice, locked, onSaved }: { invoice: Invoice; locked: boolean; onSaved: (inv: Invoice) => void }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<Draft>(() => toDraft(invoice));
  const [lines, setLines] = useState<LineDraft[]>(() => toLineDraft(invoice.line_items));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);

  // Field issues are keyed by field name; line-item issues use "line_items[N].amount" -> line N.
  const issuesByField = new Map<string, Issue[]>();
  const lineIssues = new Map<number, Issue[]>();
  for (const issue of invoice.issues) {
    if (!issue.field) continue;
    const line = /^line_items\[(\d+)\]/.exec(issue.field);
    if (line) lineIssues.set(Number(line[1]), [...(lineIssues.get(Number(line[1])) ?? []), issue]);
    else issuesByField.set(issue.field, [...(issuesByField.get(issue.field) ?? []), issue]);
  }

  const startEdit = () => {
    setDraft(toDraft(invoice));
    setLines(toLineDraft(invoice.line_items));
    setError(null);
    setSaved(null);
    setEditing(true);
  };

  const save = async () => {
    const changes: Record<string, unknown> = {};
    for (const f of EDITABLE_FIELDS) {
      const next = orNull(f === "currency" ? draft[f].toUpperCase() : draft[f]);
      if (next !== (invoice[f] ?? null)) changes[f] = next;
    }
    const original = JSON.stringify(toLineDraft(invoice.line_items));
    if (JSON.stringify(lines) !== original) {
      changes.line_items = lines
        .map((l) => Object.fromEntries(LINE_FIELDS.map((f) => [f, orNull(l[f])])))
        .filter((l) => Object.values(l).some((v) => v !== null));
    }
    if (Object.keys(changes).length === 0) {
      setEditing(false);
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const updated = await api.correctInvoice(invoice.id, changes);
      onSaved(updated);
      setEditing(false);
      setSaved(`Saved correction of ${Object.keys(changes).map(fieldLabel).join(", ")}; the invoice was re-validated.`);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  const setLine = (i: number, f: LineField, v: string) => setLines(lines.map((l, j) => (j === i ? { ...l, [f]: v } : l)));

  const pages =
    invoice.page_start !== null ? (invoice.page_end && invoice.page_end !== invoice.page_start ? `pages ${invoice.page_start}–${invoice.page_end}` : `page ${invoice.page_start}`) : invoice.source_ref;

  return (
    <section className={`card ${styles.invoice}`} aria-labelledby={`inv-${invoice.id}`}>
      <div className={styles.invoiceHead}>
        <div>
          <h3 id={`inv-${invoice.id}`}>
            Invoice {invoice.invoice_number ?? <em>no number</em>}
            {invoice.needs_review && <span className={styles.reviewTag}>Needs review</span>}
          </h3>
          <p className={styles.sub}>
            Segment {invoice.segment_index + 1}
            {pages ? ` · ${pages}` : ""} · extracted by {invoice.extraction_method ?? "—"}
          </p>
        </div>
        <div className={styles.buttons}>
          {editing ? (
            <>
              <button type="button" className="primary" onClick={save} disabled={saving}>
                {saving ? "Saving…" : "Save correction"}
              </button>
              <button type="button" onClick={() => setEditing(false)} disabled={saving}>
                Cancel
              </button>
            </>
          ) : (
            <button type="button" onClick={startEdit} disabled={locked} title={locked ? "Wait until processing has finished" : undefined}>
              Edit
            </button>
          )}
        </div>
      </div>

      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {saved && <div className="alert alert-info" role="status">{saved}</div>}

      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Field</th>
              <th>Value</th>
              <th className="num">Confidence</th>
              <th>Source</th>
              <th>Issues</th>
            </tr>
          </thead>
          <tbody>
            {EDITABLE_FIELDS.map((f) => {
              const issues = issuesByField.get(f) ?? [];
              const hasError = issues.some((i) => i.severity === "error");
              const conf = invoice.field_confidence[f];
              return (
                <tr key={f} className={hasError ? styles.rowError : issues.length ? styles.rowWarning : undefined}>
                  <th scope="row" className={styles.fieldName}>
                    <label htmlFor={editing ? `${invoice.id}-${f}` : undefined}>{fieldLabel(f)}</label>
                  </th>
                  <td>
                    {editing ? (
                      <input
                        id={`${invoice.id}-${f}`}
                        type={f === "invoice_date" ? "date" : "text"}
                        inputMode={AMOUNT_FIELDS.has(f) ? "decimal" : undefined}
                        maxLength={f === "currency" ? 3 : undefined}
                        value={draft[f]}
                        onChange={(e) => setDraft({ ...draft, [f]: e.target.value })}
                        className={styles.input}
                      />
                    ) : AMOUNT_FIELDS.has(f) ? (
                      <span className={styles.amount}>{formatAmount(invoice[f])}</span>
                    ) : (
                      invoice[f] ?? <span className={styles.null}>null</span>
                    )}
                  </td>
                  <td className="num">{formatPercent(conf)}</td>
                  <td>{invoice.field_source[f] ?? "—"}</td>
                  <td>
                    {issues.map((i) => (
                      <div key={i.id} className={i.severity === "error" ? styles.issueError : styles.issueWarning}>
                        <code>{i.code}</code> {i.message}
                      </div>
                    ))}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <h4>Line items</h4>
      {issuesByField.get("line_items")?.map((i) => (
        <div key={i.id} className={i.severity === "error" ? styles.issueError : styles.issueWarning}>
          <code>{i.code}</code> {i.message}
        </div>
      ))}
      {editing ? (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Description</th>
                <th className="num">Quantity</th>
                <th className="num">Unit price</th>
                <th className="num">Amount</th>
                <th>
                  <span className="sr-only">Remove</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {lines.map((l, i) => (
                <tr key={i}>
                  {LINE_FIELDS.map((f) => (
                    <td key={f}>
                      <input
                        aria-label={`Line ${i + 1} ${fieldLabel(f)}`}
                        value={l[f]}
                        inputMode={f === "description" ? undefined : "decimal"}
                        onChange={(e) => setLine(i, f, e.target.value)}
                        className={styles.input}
                      />
                    </td>
                  ))}
                  <td>
                    <button type="button" onClick={() => setLines(lines.filter((_, j) => j !== i))} aria-label={`Remove line ${i + 1}`}>
                      ✕
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <button type="button" className={styles.addLine} onClick={() => setLines([...lines, { description: "", quantity: "", unit_price: "", amount: "" }])}>
            Add line
          </button>
        </div>
      ) : invoice.line_items.length ? (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>#</th>
                <th>Description</th>
                <th className="num">Quantity</th>
                <th className="num">Unit price</th>
                <th className="num">Amount</th>
              </tr>
            </thead>
            <tbody>
              {invoice.line_items.map((li, i) => {
                const issues = lineIssues.get(li.position ?? i) ?? [];
                return (
                  <tr key={i} className={issues.length ? styles.rowError : undefined} title={issues.map((x) => x.message).join("; ") || undefined}>
                    <td>{i + 1}</td>
                    <td>{li.description ?? <span className={styles.null}>null</span>}</td>
                    <td className="num">{li.quantity ?? "—"}</td>
                    <td className="num">{formatAmount(li.unit_price)}</td>
                    <td className="num">{formatAmount(li.amount)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <p className={styles.sub}>No line items extracted.</p>
      )}

      <h4>Validation issues ({invoice.issues.length})</h4>
      {invoice.issues.length === 0 ? (
        <p className={styles.sub}>No issues.</p>
      ) : (
        <ul className={styles.issueList}>
          {invoice.issues.map((i) => (
            <li key={i.id} className={i.severity === "error" ? styles.issueError : styles.issueWarning}>
              <strong>{i.severity}</strong> <code>{i.code}</code>
              {i.field ? ` · ${fieldLabel(i.field)}` : ""} — {i.message}
              {(i.expected !== null || i.actual !== null) && (
                <span className={styles.sub}>
                  {" "}
                  (expected {i.expected ?? "—"}, actual {i.actual ?? "—"})
                </span>
              )}
            </li>
          ))}
        </ul>
      )}

      {invoice.corrections.length > 0 && (
        <details className={styles.corrections}>
          <summary>Correction history ({invoice.corrections.length})</summary>
          <ul>
            {invoice.corrections.map((c) => (
              <li key={c.id}>
                {formatDateTime(c.created_at)} · <strong>{fieldLabel(c.field)}</strong>: <code>{c.old_value ?? "null"}</code> → <code>{c.new_value ?? "null"}</code>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
