const NAV_LINKS = [
  { id: "overview", icon: "◫", label: "Overview" },
  { id: "portfolio", icon: "▤", label: "Portfolio" },
  { id: "execution", icon: "⇄", label: "Execution" },
  { id: "automation", icon: "↻", label: "Automation" },
  { id: "backtesting", icon: "⌁", label: "Backtesting" },
  { id: "research", icon: "⌕", label: "AI Research" },
];

export function Sidebar({ activeSection }: { activeSection: string }) {
  return (
    <aside className="sidebar">
      <a className="brand" href="#overview" aria-label="Trading platform home">
        <span className="brand-mark">T</span>
        <span>
          Northstar<span className="brand-subtitle">Trading systems</span>
        </span>
      </a>
      <nav aria-label="Main navigation">
        {NAV_LINKS.map(({ id, icon, label }) => (
          <a
            key={id}
            className={`nav-link${activeSection === id ? " active" : ""}`}
            href={`#${id}`}
            aria-current={activeSection === id ? "location" : undefined}
          >
            <span>{icon}</span> {label}
          </a>
        ))}
      </nav>
      <div className="sidebar-note">
        <span className="status-dot" /> Paper environment
        <small>Live trading disabled</small>
      </div>
    </aside>
  );
}
