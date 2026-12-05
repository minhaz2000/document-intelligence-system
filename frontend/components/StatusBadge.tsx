import styles from "./ui.module.css";

/** Coloured pill for a document / job / upload status. */
export function StatusBadge({ status }: { status: string }) {
  const tone =
    status === "COMPLETED" || status === "SUCCEEDED" || status === "UPLOADED"
      ? styles.ok
      : status === "FAILED" || status === "REJECTED"
        ? styles.bad
        : status === "PROCESSING" || status === "RUNNING" || status === "UPLOADING"
          ? styles.busy
          : styles.neutral;
  return <span className={`${styles.badge} ${tone}`}>{status}</span>;
}

/** "Needs review" marker. */
export function ReviewBadge({ needsReview }: { needsReview: boolean }) {
  return needsReview ? <span className={`${styles.badge} ${styles.warn}`}>Needs review</span> : <span className={styles.muted}>OK</span>;
}
