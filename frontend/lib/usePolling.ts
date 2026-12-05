"use client";

import { useEffect, useRef } from "react";

/** Call `fn` now and then every `intervalMs` while `active` is true. The latest `fn` is always used,
 * and a slow call is never overlapped by the next one. */
export function usePolling(fn: () => Promise<void> | void, intervalMs: number, active: boolean): void {
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        await ref.current();
      } finally {
        if (!cancelled) timer = setTimeout(tick, intervalMs);
      }
    };
    timer = setTimeout(tick, intervalMs);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [intervalMs, active]);
}
