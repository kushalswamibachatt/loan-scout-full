"use client";

export default function ThemeToggle() {
  function toggle() {
    const cur = document.documentElement.getAttribute("data-theme") || "light";
    const next = cur === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    try { localStorage.setItem("hades-theme", next); } catch {}
  }
  return (
    <button className="themebtn" onClick={toggle} aria-label="Toggle theme" title="Toggle theme">
      ◐
    </button>
  );
}
