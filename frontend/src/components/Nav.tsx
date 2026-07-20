"use client";
import { useEffect, useState } from "react";

const SECTIONS = [
  { id: "breakdown", n: "01", label: "cohorts" },
  { id: "switches", n: "◨", label: "switches" },
  { id: "editor", n: "02", label: "editor" },
  { id: "comparison", n: "03", label: "compare" },
  { id: "audit", n: "04", label: "audit" },
];

// The PRD's "section gauge": sticky anchor nav with a scroll-spy underline.
export default function Nav() {
  const [active, setActive] = useState<string | null>(null);

  useEffect(() => {
    function onScroll() {
      const line = (window.innerHeight || 0) * 0.32;
      let cur: string | null = null;
      for (const s of SECTIONS) {
        const el = document.getElementById(s.id);
        if (el && el.getBoundingClientRect().top <= line) cur = s.id;
      }
      setActive(cur);
    }
    window.addEventListener("scroll", onScroll, { passive: true });
    window.addEventListener("resize", onScroll);
    onScroll();
    return () => {
      window.removeEventListener("scroll", onScroll);
      window.removeEventListener("resize", onScroll);
    };
  }, []);

  return (
    <nav className="gauge" aria-label="Console sections">
      <div className="wrap">
        <ul>
          {SECTIONS.map((s) => (
            <li key={s.id}>
              <a href={"#" + s.id} className={active === s.id ? "active" : undefined}>
                <span className="g-n">{s.n}</span>
                {s.label}
              </a>
            </li>
          ))}
        </ul>
      </div>
    </nav>
  );
}
