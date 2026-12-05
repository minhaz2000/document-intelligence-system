import styles from "./ui.module.css";

/** Accessible progress bar; `value` is a fraction 0..1. */
export function ProgressBar({ value, label }: { value: number; label?: string }) {
  const pct = Math.max(0, Math.min(100, Math.round(value * 100)));
  return (
    <div className={styles.progress} role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} aria-label={label ?? "Progress"}>
      <div className={styles.progressFill} style={{ width: `${pct}%` }} />
      <span className={styles.progressText}>{pct}%</span>
    </div>
  );
}
