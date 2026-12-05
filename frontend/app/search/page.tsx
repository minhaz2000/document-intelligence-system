"use client";

import Link from "next/link";
import { useState } from "react";
import { StatusBadge } from "@/components/StatusBadge";
import { api, errorMessage } from "@/lib/api";
import { formatAmount } from "@/lib/format";
import type { SearchMode, SearchResponse } from "@/lib/types";
import styles from "./search.module.css";

const MODES: { value: SearchMode; label: string; help: string }[] = [
  { value: "keyword", label: "Keyword", help: "Full-text match (FTS5 / BM25)" },
  { value: "semantic", label: "Semantic", help: "Embedding similarity (cosine)" },
  { value: "hybrid", label: "Hybrid", help: "Both, merged by reciprocal rank fusion" },
];

const EMPTY_FILTERS = { supplier: "", date_from: "", date_to: "", amount_min: "", amount_max: "", needs_review: "", file_type: "" };

/** Render the keyword index's «matched» markers as <mark> elements (text only, no raw HTML). */
function highlight(snippet: string): React.ReactNode[] {
  return snippet.split(/(«[^»]*»)/).map((part, i) =>
    part.startsWith("«") && part.endsWith("»") ? <mark key={i}>{part.slice(1, -1)}</mark> : part,
  );
}

/** Invoice search: query box, keyword / semantic / hybrid toggle and the same structured filters as
 * the documents list. Each hit links to its document. */
export default function SearchPage() {
  const [q, setQ] = useState("");
  const [mode, setMode] = useState<SearchMode>("hybrid");
  const [filters, setFilters] = useState(EMPTY_FILTERS);
  const [result, setResult] = useState<SearchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async (searchMode = mode) => {
    if (!q.trim()) return;
    setLoading(true);
    setError(null);
    try {
      setResult(await api.search({ q: q.trim(), mode: searchMode, limit: 50, ...filters }));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  };

  const set = (key: keyof typeof EMPTY_FILTERS) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setFilters({ ...filters, [key]: e.target.value });

  return (
    <>
      <h1>Search invoices</h1>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void run();
        }}
      >
        <div className={styles.queryRow}>
          <label htmlFor="q" className="sr-only">
            Search text
          </label>
          <input id="q" type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Supplier, invoice number, product, text…" className={styles.query} />
          <button type="submit" className="primary" disabled={loading || !q.trim()}>
            {loading ? "Searching…" : "Search"}
          </button>
        </div>

        <fieldset className={styles.modes}>
          <legend className="sr-only">Search mode</legend>
          {MODES.map((m) => (
            <label key={m.value} className={`${styles.mode} ${mode === m.value ? styles.modeOn : ""}`} title={m.help}>
              <input
                type="radio"
                name="mode"
                value={m.value}
                checked={mode === m.value}
                onChange={() => {
                  setMode(m.value);
                  if (result) void run(m.value);
                }}
              />
              {m.label}
            </label>
          ))}
          <span className={styles.help}>{MODES.find((m) => m.value === mode)?.help}</span>
        </fieldset>

        <details className={styles.filterBox}>
          <summary>Filters</summary>
          <div className={styles.filters}>
            <div>
              <label htmlFor="s-supplier">Supplier</label>
              <input id="s-supplier" value={filters.supplier} onChange={set("supplier")} />
            </div>
            <div>
              <label htmlFor="s-from">Date from</label>
              <input id="s-from" type="date" value={filters.date_from} onChange={set("date_from")} />
            </div>
            <div>
              <label htmlFor="s-to">Date to</label>
              <input id="s-to" type="date" value={filters.date_to} onChange={set("date_to")} />
            </div>
            <div>
              <label htmlFor="s-min">Total min</label>
              <input id="s-min" inputMode="decimal" value={filters.amount_min} onChange={set("amount_min")} />
            </div>
            <div>
              <label htmlFor="s-max">Total max</label>
              <input id="s-max" inputMode="decimal" value={filters.amount_max} onChange={set("amount_max")} />
            </div>
            <div>
              <label htmlFor="s-review">Review</label>
              <select id="s-review" value={filters.needs_review} onChange={set("needs_review")}>
                <option value="">Any</option>
                <option value="true">Needs review</option>
                <option value="false">OK</option>
              </select>
            </div>
            <div>
              <label htmlFor="s-type">File type</label>
              <select id="s-type" value={filters.file_type} onChange={set("file_type")}>
                <option value="">Any</option>
                {["pdf", "jpeg", "png", "tiff", "xlsx", "xls", "csv"].map((t) => (
                  <option key={t}>{t}</option>
                ))}
              </select>
            </div>
            <button type="button" onClick={() => setFilters(EMPTY_FILTERS)}>
              Clear filters
            </button>
          </div>
        </details>
      </form>

      {error && <div className="alert alert-error" role="alert">{error}</div>}

      {result && (
        <>
          <p className={styles.summary} role="status">
            {result.total} result{result.total === 1 ? "" : "s"} for “{result.query}” · {result.mode}
            {result.semantic_model && ` · embeddings: ${result.semantic_model}`}
          </p>
          {result.items.length > 0 && (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Invoice</th>
                    <th>Supplier</th>
                    <th>Customer</th>
                    <th>Date</th>
                    <th className="num">Total</th>
                    <th>Document</th>
                    <th className="num">Score</th>
                  </tr>
                </thead>
                <tbody>
                  {result.items.map((h) => (
                    <tr key={h.invoice_id}>
                      <td>
                        <Link href={`/documents/${h.document_id}`}>{h.invoice_number ?? "(no number)"}</Link>
                        {h.needs_review && <span className={styles.review}>review</span>}
                        {h.snippet && <div className={styles.snippet}>{highlight(h.snippet)}</div>}
                      </td>
                      <td>{h.supplier_name ?? "—"}</td>
                      <td>{h.customer_name ?? "—"}</td>
                      <td className={styles.nowrap}>{h.invoice_date ?? "—"}</td>
                      <td className="num">{formatAmount(h.total, h.currency)}</td>
                      <td>
                        <div>{h.filename}</div>
                        <StatusBadge status={h.document_status} />
                      </td>
                      <td className="num" title={`keyword rank ${h.keyword_rank ?? "—"}, semantic rank ${h.semantic_rank ?? "—"}`}>
                        {h.score.toFixed(3)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </>
  );
}
