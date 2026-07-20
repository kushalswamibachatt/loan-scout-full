import ThemeToggle from "./ThemeToggle";

export default function Header() {
  return (
    <header className="top">
      <div className="wrap">
        <div className="brandmark">
          <svg className="glyph" viewBox="0 0 32 32" fill="none" aria-hidden="true">
            <path d="M4 7h24" stroke="var(--brand)" strokeWidth="2.6" strokeLinecap="round" />
            <path d="M8 14h16" stroke="var(--accent)" strokeWidth="2.6" strokeLinecap="round" />
            <path d="M12 21h8" stroke="var(--accent)" strokeWidth="2.6" strokeLinecap="round" />
            <path d="M16 21v6" stroke="var(--ember)" strokeWidth="2.6" strokeLinecap="round" />
            <circle cx="16" cy="28" r="2.1" fill="var(--ember)" />
          </svg>
          Hades
        </div>
        <span className="tag">cascade console · loan-scout</span>
        <div className="sp">
          <ThemeToggle />
        </div>
      </div>
    </header>
  );
}
