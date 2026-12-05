"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import styles from "./ui.module.css";

const LINKS = [
  { href: "/", label: "Upload" },
  { href: "/documents", label: "Documents" },
  { href: "/search", label: "Search" },
];

/** Top navigation; marks the current section with aria-current. */
export function Nav() {
  const path = usePathname();
  const current = (href: string) => (href === "/" ? path === "/" : path.startsWith(href));
  return (
    <header className={styles.header}>
      <nav className={styles.nav} aria-label="Main">
        <span className={styles.brand}>Document Intelligence</span>
        {LINKS.map((l) => (
          <Link key={l.href} href={l.href} className={styles.navLink} aria-current={current(l.href) ? "page" : undefined}>
            {l.label}
          </Link>
        ))}
      </nav>
    </header>
  );
}
