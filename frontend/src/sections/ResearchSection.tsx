import { useState } from "react";
import type { ChangeEvent, FormEvent } from "react";

import { apiFetch, ensureOk, errorMessage } from "../api/client";
import type { AgentReport, ResearchClaim, ResearchReport } from "../api/types";
import { EmptyState } from "../components/common";
import type { BacktestForm } from "../lib/backtest";
import { briefMeta, DEFAULT_RESEARCH_INPUTS, engineLabel, fallbackReason, researchPayload, sourceDetail, sourceKindLabel, storedDataLine } from "../lib/research";
import type { ResearchInputs } from "../lib/research";
import { JobPanel } from "./JobPanel";

const DEFAULT_OBJECTIVE = "Assess the recent market context and summarize key risks.";

async function postJson(path: string, body: unknown) {
  const response = await apiFetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  await ensureOk(response, false);
  return response.json();
}

function Citations({ ids }: { ids: string[] }) {
  if (!ids.length) return null;
  return <span className="citations">{ids.map((id) => <a key={id} className="citation" href={`#research-source-${id}`}>[{id}]</a>)}</span>;
}

function ClaimList({ claims }: { claims: ResearchClaim[] }) {
  return <ul>{claims.map((claim) => <li key={claim.text}>{claim.text} <Citations ids={claim.citations} /></li>)}</ul>;
}

export function ResearchSection({ backtestForm }: { backtestForm: BacktestForm }) {
  const [inputs, setInputs] = useState<ResearchInputs>(DEFAULT_RESEARCH_INPUTS);
  const [objective, setObjective] = useState(DEFAULT_OBJECTIVE);
  const [useStoredData, setUseStoredData] = useState(true);
  const [research, setResearch] = useState<ResearchReport | null>(null);
  const [researchError, setResearchError] = useState<string | null>(null);
  const [researchLoading, setResearchLoading] = useState(false);
  const [agentReport, setAgentReport] = useState<AgentReport | null>(null);
  const [agentError, setAgentError] = useState<string | null>(null);
  const [agentLoading, setAgentLoading] = useState(false);
  const field = (key: keyof ResearchInputs) => (event: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
    setInputs({ ...inputs, [key]: event.target.value });

  const runResearch = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setResearchLoading(true);
    setResearchError(null);
    try {
      setResearch((await postJson("/api/ai/research", { ...researchPayload(inputs), use_stored_data: useStoredData })) as ResearchReport);
    } catch (fetchError) {
      setResearchError(errorMessage(fetchError, "Research request failed"));
      setResearch(null);
    } finally {
      setResearchLoading(false);
    }
  };

  const runAgent = async () => {
    setAgentLoading(true);
    setAgentError(null);
    try {
      const body = { ...researchPayload(inputs), objective: objective.trim() };
      setAgentReport((await postJson("/api/agents/run", body)) as AgentReport);
    } catch (fetchError) {
      setAgentError(errorMessage(fetchError, "Agent request failed"));
      setAgentReport(null);
    } finally {
      setAgentLoading(false);
    }
  };

  return (
    <section className="research-section" id="research">
      <div className="section-heading"><div><p className="eyebrow">Structured inputs only</p><h2>Market research</h2></div><span className="readonly-tag">NON-TRADING</span></div>
      <div className="research-grid">
        <form className="panel research-form" onSubmit={runResearch}>
          <div className="research-form-heading"><p className="eyebrow">Analysis inputs</p><h3>Market context</h3></div>
          <p className="research-disclaimer">The brief can use this platform's stored bars, indicators and news, plus anything you add below. Each becomes a numbered source the brief must cite. Nothing is fetched and no trades are placed.</p>
          <fieldset className="research-fieldset">
            <legend>Instrument</legend>
            <label>Symbol<input required value={inputs.symbol} onChange={field("symbol")} /></label>
            <label className="research-checkbox"><input type="checkbox" checked={useStoredData} onChange={(event) => setUseStoredData(event.target.checked)} />Use stored bars, indicators and news</label>
            <div className="research-numbers">
              <label>Price (INR)<input type="number" min="0" step="any" value={inputs.price} onChange={field("price")} /></label>
              <label>Change (%)<input type="number" step="any" value={inputs.change} onChange={field("change")} /></label>
              <label>Volume<input type="number" min="0" step="any" value={inputs.volume} onChange={field("volume")} /></label>
            </div>
          </fieldset>
          <fieldset className="research-fieldset">
            <legend>Research sources</legend>
            <label>Headlines<textarea rows={3} value={inputs.news} onChange={field("news")} placeholder="One headline per line" /></label>
            <label>Research documents<textarea rows={3} value={inputs.documents} onChange={field("documents")} placeholder="One source excerpt per line" /></label>
          </fieldset>
          <fieldset className="research-fieldset">
            <legend>Objective</legend>
            <label>Research question<textarea rows={2} value={objective} onChange={(event) => setObjective(event.target.value)} /></label>
          </fieldset>
          {researchError && <p className="research-error" role="alert">Research unavailable: {researchError}</p>}
          {agentError && <p className="research-error" role="alert">Agent unavailable: {agentError}</p>}
          <div className="research-actions">
            <button className="refresh-button research-submit" type="submit" disabled={researchLoading}>{researchLoading ? "Preparing summary…" : "Generate summary"}</button>
            <button className="refresh-button research-submit" type="button" onClick={() => void runAgent()} disabled={agentLoading || !inputs.symbol.trim() || !objective.trim()}>{agentLoading ? "Reviewing inputs…" : "Run research agent"}</button>
          </div>
        </form>
        <article className="panel research-result" aria-live="polite">
          <div className="panel-heading"><div><h3>{research ? `${research.symbol} research brief` : "Research brief"}</h3><p>{research ? briefMeta(research.confidence, research.generation) : "Generated from the inputs supplied"}</p></div>{research && <span className="count-badge">{engineLabel(research.generation)}</span>}</div>
          {research ? <>
            {storedDataLine(research.data_used) && <p className="research-muted">{storedDataLine(research.data_used)}</p>}
            {fallbackReason(research.generation) && <p className="research-muted" role="status">{fallbackReason(research.generation)} Showing the rule-based brief.</p>}
            <p className="research-summary">{research.summary} <Citations ids={research.summary_citations} /></p>
            <h4>Highlights</h4><ClaimList claims={research.highlights} />
            <h4>Risks and uncertainty</h4><ClaimList claims={research.risks} />
            <h4>Sources</h4>{research.sources.length ? <ol className="research-sources">{research.sources.map((source) => <li key={source.id} id={`research-source-${source.id}`}><strong>{source.id}</strong> <span className="research-muted">{sourceKindLabel(source.kind)}{sourceDetail(source) ? ` (${sourceDetail(source)})` : ""}</span> {source.text}</li>)}</ol> : <p className="research-muted">No sources were supplied.</p>}
          </> : <EmptyState>Enter a symbol and optional context to create a research brief.</EmptyState>}
          <p className="research-footnote">Written by Claude when the LLM is on, otherwise by local rules, from the sources listed only. Check the cited sources yourself; this is not a trading instruction.</p>
        </article>
      </div>
      <article className="panel agent-result" aria-live="polite">
        <div className="panel-heading"><div><h3>{agentReport ? `${agentReport.symbol} research workflow` : "Research agent"}</h3><p>Deterministic workflow using only the inputs above</p></div>{agentReport && <span className="count-badge">{agentReport.sentiment.sentiment} sentiment</span>}</div>
        {agentReport ? <div className="agent-result-grid">
          <section className="agent-result-column"><h4>Review plan</h4><ul>{agentReport.plan.map((item) => <li key={item}>{item}</li>)}</ul><h4>Checks</h4><ul>{agentReport.actions.map((item) => <li key={item}>{item}</li>)}</ul></section>
          <section className="agent-result-column"><h4>Retrieved research</h4>{agentReport.research_context.sources.length ? <ul>{agentReport.research_context.sources.map((source) => <li key={source.source_id}><strong>[{source.source_id}]</strong> {source.excerpt}</li>)}</ul> : <p className="research-muted">{agentReport.research_context.answer}</p>}<h4>Risks and data gaps</h4><ul>{agentReport.risks_and_uncertainties.map((item) => <li key={item}>{item}</li>)}</ul></section>
        </div> : <EmptyState>Ask a question above to run the research workflow.</EmptyState>}
        <p className="research-footnote">This workflow does not fetch or verify data, call an LLM, or approve or submit an order.</p>
      </article>
      <JobPanel researchInputs={inputs} backtestForm={backtestForm} />
    </section>
  );
}
