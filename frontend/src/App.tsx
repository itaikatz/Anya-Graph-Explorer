import { useMemo, useState } from "react";
import { api, baseUrl, type QueryResponse, type Edge, type PathResponse } from "./api/client";
import GraphCanvas from "./GraphCanvas";
import Autocomplete from "./Autocomplete";
import "./App.css";

const VERDICT_COLORS: Record<string, string> = {
  TRUE: "#22c55e",
  FALSE: "#ef4444",
  UNKNOWN: "#f59e0b",
  PARTIAL: "#a855f7",
};

// Cap how many edges we draw at once; the rest are summarised in the badge.
const TOP_N = 80;

type Graph = { edges: Edge[]; anchors: string[]; label: string };
// A pipeline stage shown as live progress; `seconds` undefined = still running.
type Stage = { label: string; detail?: string; seconds?: number };

const edgeKey = (e: Edge) => `${e.start}|${e.relation}|${e.end}`;

export default function App() {
  // Ask: natural-language question -> POST /query
  const [question, setQuestion] = useState("");
  const [asking, setAsking] = useState(false);
  const [answer, setAnswer] = useState<QueryResponse | null>(null);
  const [askError, setAskError] = useState<string | null>(null);
  const [stages, setStages] = useState<Stage[]>([]);

  // Explore: node search -> GET /explore/search, then /explore/node/{name}
  const [term, setTerm] = useState("");
  const [exploreError, setExploreError] = useState<string | null>(null);

  // Explore: shortest path between two nodes -> GET /explore/path
  const [pathFrom, setPathFrom] = useState("");
  const [pathTo, setPathTo] = useState("");
  const [pathResult, setPathResult] = useState<PathResponse | null>(null);

  // The shared visualization (replace-per-query).
  const [graph, setGraph] = useState<Graph>({ edges: [], anchors: [], label: "" });

  // Display = top-N by weight, plus any LLM-cited edges not already in that set
  // (pinned), so every cited edge is guaranteed visible (see DECISIONS.md D15).
  const displayed = useMemo(() => {
    const byWeight = [...graph.edges].sort((a, b) => (b.weight ?? 0) - (a.weight ?? 0));
    const top = byWeight.slice(0, TOP_N);
    const topKeys = new Set(top.map(edgeKey));
    const pinned = graph.edges.filter((e) => e.used && !topKeys.has(edgeKey(e)));
    return [...top, ...pinned];
  }, [graph.edges]);
  const anyUsed = useMemo(() => graph.edges.some((e) => e.used), [graph.edges]);

  function ask() {
    setAsking(true);
    setAskError(null);
    setAnswer(null);
    setStages([]);

    // Stream per-stage progress over SSE; the final "result" event carries the
    // full QueryResponse, at which point we clear the progress and show it.
    const es = new EventSource(`${baseUrl}/query/stream?q=${encodeURIComponent(question)}`);
    let settled = false;

    es.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.event === "start") {
        setStages((prev) => [...prev, { label: msg.label }]);
      } else if (msg.event === "done") {
        setStages((prev) =>
          prev.map((s) =>
            s.label === msg.label ? { ...s, detail: msg.detail, seconds: msg.seconds } : s,
          ),
        );
      } else if (msg.event === "result") {
        settled = true;
        const data = msg.result as QueryResponse;
        setAnswer(data);
        setGraph({ edges: data.subgraph_edges, anchors: data.concepts, label: `Ask: “${question}”` });
        setStages([]);
        setAsking(false);
        es.close();
      } else if (msg.event === "error") {
        settled = true;
        setAskError(msg.detail || "Request failed");
        setAsking(false);
        es.close();
      }
    };
    es.onerror = () => {
      if (settled) return; // normal close after result — ignore
      setAskError("Connection to the server failed.");
      setAsking(false);
      es.close();
    };
  }

  async function loadNode(name: string) {
    setExploreError(null);
    const { data, error } = await api.GET("/explore/node/{name}", { params: { path: { name } } });
    if (error) setExploreError(`'${name}' not found`);
    else setGraph({ edges: data.edges, anchors: [name], label: `${name} — neighbours` });
  }

  async function findPath() {
    setPathResult(null);
    const { data, error } = await api.GET("/explore/path/{from_node}/{to_node}", {
      params: { path: { from_node: pathFrom, to_node: pathTo } },
    });
    if (error) return;
    setPathResult(data);
    if (data.found) {
      setGraph({
        edges: data.edges,
        anchors: [data.from_node, data.to_node],
        label: `${data.from_node} → ${data.to_node}`,
      });
    }
  }

  // Clicking a node on the canvas pulls in its neighbours (local expansion).
  async function expandNode(name: string) {
    const { data, error } = await api.GET("/explore/node/{name}", { params: { path: { name } } });
    if (error) return;
    setGraph((prev) => {
      const seen = new Set(prev.edges.map(edgeKey));
      const merged = [...prev.edges];
      for (const e of data.edges) {
        if (!seen.has(edgeKey(e))) {
          seen.add(edgeKey(e));
          merged.push(e);
        }
      }
      return { edges: merged, anchors: [...new Set([...prev.anchors, name])], label: prev.label };
    });
  }

  return (
    <div className="app">
      <header>
        <h1>ConceptNet Graph Debug</h1>
        <p className="muted">Ask a grounded question, or browse the graph directly.</p>
      </header>

      <main className="panels">
        <section className="panel">
          <h2>Ask</h2>
          <div className="row">
            <input
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && ask()}
              placeholder="e.g. how many legs does a dog have?"
            />
            <button onClick={ask} disabled={asking || !question.trim()}>
              {asking ? "Thinking…" : "Ask"}
            </button>
          </div>
          {askError && <p className="error">{askError}</p>}
          {stages.length > 0 && (
            <ul className="stages">
              {stages.map((s, i) => (
                <li key={i}>
                  <span className="stage-icon">{s.seconds == null ? "⏳" : "✓"}</span>
                  {s.label}
                  {s.detail ? ` — ${s.detail}` : ""}
                  {s.seconds != null ? ` (${s.seconds}s)` : "…"}
                </li>
              ))}
            </ul>
          )}
          {answer && (
            <div className="answer">
              {answer.verdict && (
                <span
                  className="verdict"
                  style={{ background: VERDICT_COLORS[answer.verdict] ?? "#888" }}
                >
                  {answer.verdict}
                </span>
              )}
              <p className="answer-text">{answer.answer}</p>
              {answer.reasoning && <p className="muted">{answer.reasoning}</p>}
              <p className="muted small">
                concepts: {answer.concepts.join(", ") || "—"} ·{" "}
                {answer.subgraph_edge_count} edges retrieved
              </p>
            </div>
          )}
        </section>

        <section className="panel">
          <h2>Explore nodes</h2>
          <p className="muted small">Start typing a concept and pick a suggestion to view it.</p>
          <div className="row">
            <Autocomplete
              value={term}
              onChange={setTerm}
              onPick={loadNode}
              onEnter={() => term.trim() && loadNode(term.trim())}
              placeholder="e.g. dog"
            />
          </div>
          {exploreError && <p className="error">{exploreError}</p>}

          <div className="path">
            <h3>Path between two nodes</h3>
            <div className="row">
              <Autocomplete
                value={pathFrom}
                onChange={setPathFrom}
                onPick={setPathFrom}
                onEnter={findPath}
                placeholder="from — e.g. dog"
              />
              <Autocomplete
                value={pathTo}
                onChange={setPathTo}
                onPick={setPathTo}
                onEnter={findPath}
                placeholder="to — e.g. cat"
              />
              <button onClick={findPath} disabled={!pathFrom.trim() || !pathTo.trim()}>
                Find path
              </button>
            </div>
            {pathResult && !pathResult.found && (
              <p className="muted">
                No path found between “{pathResult.from_node}” and “{pathResult.to_node}”
                (within 6 hops, or a node doesn’t exist).
              </p>
            )}
          </div>
        </section>
      </main>

      <section className="canvas-wrap">
        <div className="badge">
          {graph.edges.length
            ? `showing ${displayed.length} of ${graph.edges.length} edges · ${graph.label}`
            : "Ask a question or pick a node to populate the graph. Click any node to expand it."}
        </div>
        {anyUsed && (
          <div className="legend">
            <span className="lg"><i className="sw cited" /> cited by the LLM</span>
            <span className="lg"><i className="sw faded" /> surfaced, not used</span>
            <span className="lg"><i className="sw anchor" /> query concept</span>
          </div>
        )}
        <GraphCanvas edges={displayed} anchors={graph.anchors} onNodeTap={expandNode} />
      </section>
    </div>
  );
}
