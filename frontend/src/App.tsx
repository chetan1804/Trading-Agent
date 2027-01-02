import { useState } from "react";

import { API_ORIGIN } from "./api/client";
import { ApiKeyNotice } from "./components/ApiKeyNotice";
import { Sidebar } from "./components/Sidebar";
import { useActiveSection } from "./hooks/useActiveSection";
import { useApiKey } from "./hooks/useApiKey";
import { useDashboard } from "./hooks/useDashboard";
import { DEFAULT_BACKTEST_FORM } from "./lib/backtest";
import type { BacktestForm } from "./lib/backtest";
import { AccountOverview } from "./sections/AccountOverview";
import { AutomationSection } from "./sections/AutomationSection";
import { BacktestingSection } from "./sections/BacktestingSection";
import { MonitoringPanel } from "./sections/MonitoringPanel";
import { ResearchSection } from "./sections/ResearchSection";
import { RiskPanel } from "./sections/RiskPanel";

function App() {
  const activeSection = useActiveSection();
  const { data, error, updatedAt, loading, monitoring, monitoringError, refresh } = useDashboard();
  const { apiKeyNeeded, hasApiKey, acceptKey, forgetKey } = useApiKey(() => void refresh());
  // Kept here because background backtest jobs reuse the symbol, bars and capital.
  const [backtestForm, setBacktestForm] = useState<BacktestForm>(DEFAULT_BACKTEST_FORM);

  return (
    <main className="shell">
      <a className="skip-link" href="#overview">Skip to main content</a>
      <Sidebar activeSection={activeSection} />

      <section className="content" id="overview" tabIndex={-1}>
        <header className="topbar">
          <div>
            <p className="eyebrow">Indian markets / Overview</p>
            <h1>Operations</h1>
          </div>
          <div className="topbar-actions">
            <span className="environment"><span className="status-dot" /> PAPER</span>
            {hasApiKey && <button className="refresh-button" onClick={forgetKey}>Forget API key</button>}
            <button className="refresh-button" onClick={() => void refresh()} disabled={loading}>
              <span aria-hidden="true">↻</span> {loading ? "Updating" : "Refresh"}
            </button>
          </div>
        </header>

        <div className="snapshot-line">
          <span>Account snapshot</span>
          <span>{updatedAt ? `Updated ${updatedAt.toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata" })} IST` : "Waiting for API"}</span>
        </div>

        {apiKeyNeeded && <ApiKeyNotice rejected={hasApiKey} onSubmit={acceptKey} />}

        {error && !apiKeyNeeded && (
          <section className="notice" role="alert">
            <div><strong>Dashboard data unavailable</strong><p>{error}. Check that the API is running{API_ORIGIN ? ` at ${API_ORIGIN}` : ""}.</p></div>
            <button onClick={() => void refresh()}>Retry</button>
          </section>
        )}

        <AccountOverview data={data} />
        <RiskPanel risk={data?.risk} />
        <MonitoringPanel monitoring={monitoring} error={monitoringError} />
        <AutomationSection />
        <BacktestingSection form={backtestForm} onChange={setBacktestForm} />
        <ResearchSection backtestForm={backtestForm} />
        <footer>Research and paper-trading workspace <span>•</span> No live orders are enabled</footer>
      </section>
    </main>
  );
}

export default App;
