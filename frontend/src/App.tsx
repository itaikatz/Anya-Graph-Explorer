import { useEffect, useMemo, useState } from "react";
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

// /teach response shape (called via fetch — see api/client note; not in the typed schema yet).
type TaughtTriple = { start: string; relation: string; end: string; fact: string };
type TeachResponse = {
  dry_run: boolean;
  skipped: string | null;
  stages: { intent: string; rewritten: string | null; triples: TaughtTriple[]; would_store: { nodes: string[]; edges: TaughtTriple[] } | null };
  stored: { nodes: string[]; edges: TaughtTriple[] } | null;
};

const edgeKey = (e: Edge) => `${e.start}|${e.relation}|${e.end}`;

// Display = top-N by weight, plus any LLM-cited edges not already in that set
// (pinned), so every cited edge is guaranteed visible (see DECISIONS.md D15).
function computeDisplayed(edges: Edge[]): Edge[] {
  const byWeight = [...edges].sort((a, b) => (b.weight ?? 0) - (a.weight ?? 0));
  const top = byWeight.slice(0, TOP_N);
  const topKeys = new Set(top.map(edgeKey));
  // Always pin cited AND learned edges — learned edges are weightless and would
  // otherwise be truncated by the top-N cap and never show.
  const pinned = edges.filter((e) => (e.used || e.source === "learned") && !topKeys.has(edgeKey(e)));
  return [...top, ...pinned];
}

function Legend() {
  return (
    <div className="legend">
      <span className="lg"><i className="sw cited" /> cited by the LLM</span>
      <span className="lg"><i className="sw faded" /> surfaced, not used</span>
      <span className="lg"><i className="sw anchor" /> query concept</span>
      <span className="lg"><i className="sw learned" /> learned (taught)</span>
    </div>
  );
}

export default function App() {
  // Ask: natural-language question -> POST /query
  const [question, setQuestion] = useState("");
  const [asking, setAsking] = useState(false);
  const [answer, setAnswer] = useState<QueryResponse | null>(null);
  const [askError, setAskError] = useState<string | null>(null);
  const [stages, setStages] = useState<Stage[]>([]);

  // Teach: natural-language fact -> POST /teach (persists into the learned region)
  const [teachText, setTeachText] = useState("");
  const [teaching, setTeaching] = useState(false);
  const [taught, setTaught] = useState<TeachResponse | null>(null);
  const [teachError, setTeachError] = useState<string | null>(null);
  const [teachStages, setTeachStages] = useState<Stage[]>([]);
  const [clearing, setClearing] = useState(false);

  // Explore: node search -> GET /explore/search, then /explore/node/{name}
  const [term, setTerm] = useState("");
  const [exploreError, setExploreError] = useState<string | null>(null);

  // Explore: shortest path between two nodes -> GET /explore/path
  const [pathFrom, setPathFrom] = useState("");
  const [pathTo, setPathTo] = useState("");
  const [pathResult, setPathResult] = useState<PathResponse | null>(null);

  // Two source-separated views (DECISIONS.md D17): canonical ConceptNet + learned.
  const [graph, setGraph] = useState<Graph>({ edges: [], anchors: [], label: "" });
  const [learned, setLearned] = useState<Graph>({ edges: [], anchors: [], label: "" });

  // Start every session from a blank slate: wipe the learned region on page load
  // (silent — no confirm; the "Clear learned data" button still confirms).
  useEffect(() => {
    fetch(`${baseUrl}/learned/clear?user=User`, { method: "POST" }).catch(() => {});
  }, []);

  const displayed = useMemo(() => computeDisplayed(graph.edges), [graph.edges]);
  const learnedDisplayed = useMemo(() => computeDisplayed(learned.edges), [learned.edges]);
  const anyUsed = useMemo(() => graph.edges.some((e) => e.used), [graph.edges]);
  const hasLearned = useMemo(() => graph.edges.some((e) => e.source === "learned"), [graph.edges]);
  const learnedAnyUsed = useMemo(() => learned.edges.some((e) => e.used), [learned.edges]);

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
        // Split the fused subgraph by provenance into the two canvases.
        const all = data.subgraph_edges;
        const label = `Ask: “${question}”`;
        // Main canvas shows the whole retrieved subgraph (learned edges are outlined
        // + pinned so they're always visible); the Learned canvas isolates them.
        setGraph({ edges: all, anchors: data.concepts, label });
        setLearned({ edges: all.filter((e) => e.source === "learned"), anchors: data.concepts, label });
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

  function teach() {
    setTeaching(true);
    setTeachError(null);
    setTaught(null);
    setTeachStages([]);

    // Stream per-stage progress over SSE (mirrors ask()); the final "result" event
    // carries the full TeachResponse, at which point we clear progress and show it.
    const es = new EventSource(`${baseUrl}/teach/stream?q=${encodeURIComponent(teachText)}`);
    let settled = false;

    es.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.event === "start") {
        setTeachStages((prev) => [...prev, { label: msg.label }]);
      } else if (msg.event === "done") {
        setTeachStages((prev) =>
          prev.map((s) =>
            s.label === msg.label ? { ...s, detail: msg.detail, seconds: msg.seconds } : s,
          ),
        );
      } else if (msg.event === "result") {
        settled = true;
        const data = msg.result as TeachResponse;
        setTaught(data);
        if (data.stored) {
          // Show the just-taught facts on the learned canvas.
          const edges: Edge[] = data.stored.edges.map((t) => ({
            start: t.start, relation: t.relation, end: t.end,
            weight: null, source: "learned", used: false,
          }));
          setLearned({ edges, anchors: data.stored.nodes, label: `Taught: “${teachText}”` });
        }
        setTeachStages([]);
        setTeaching(false);
        es.close();
      } else if (msg.event === "error") {
        settled = true;
        setTeachError(msg.detail || "Teach failed");
        setTeaching(false);
        es.close();
      }
    };
    es.onerror = () => {
      if (settled) return; // normal close after result — ignore
      setTeachError("Connection to the server failed.");
      setTeaching(false);
      es.close();
    };
  }

  async function clearLearned() {
    if (!window.confirm("Delete all learned facts? This cannot be undone.")) return;
    setClearing(true);
    setTeachError(null);
    try {
      const res = await fetch(`${baseUrl}/learned/clear?user=User`, { method: "POST" });
      if (!res.ok) throw new Error(`Server error ${res.status}`);
      setLearned({ edges: [], anchors: [], label: "" });
      setTaught(null);
    } catch (e) {
      setTeachError(e instanceof Error ? e.message : "Clear failed");
    } finally {
      setClearing(false);
    }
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

  // Clicking a node on the canonical canvas pulls in its neighbours (local expansion).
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
        <h1>Anya Graph Explorer</h1>
        <p className="muted">Ask a grounded question, teach it a new fact, or browse the graph directly.</p>
      </header>

      <main className="panels">
        <section className="panel">
          <h2>Ask</h2>
          <p className="muted small hint">Ask a natural-language question; the answer is grounded strictly in the retrieved subgraph.</p>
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
          <h2>Teach</h2>
          <p className="muted small hint">Teach a fact; it’s stored in the learned region and shown on the Learned canvas.</p>
          <div className="row">
            <input
              value={teachText}
              onChange={(e) => setTeachText(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && teachText.trim() && teach()}
              placeholder="e.g. my dog’s name is Fido"
            />
            <button onClick={teach} disabled={teaching || !teachText.trim()}>
              {teaching ? "Teaching…" : "Teach"}
            </button>
          </div>
          {teachError && <p className="error">{teachError}</p>}
          {teachStages.length > 0 && (
            <ul className="stages">
              {teachStages.map((s, i) => (
                <li key={i}>
                  <span className="stage-icon">{s.seconds == null ? "⏳" : "✓"}</span>
                  {s.label}
                  {s.detail ? ` — ${s.detail}` : ""}
                  {s.seconds != null ? ` (${s.seconds}s)` : "…"}
                </li>
              ))}
            </ul>
          )}
          {taught?.skipped && (
            <p className="muted skipped">Not stored — that reads like a <b>{taught.skipped}</b>, not a fact.</p>
          )}
          {taught?.stored && (
            <div className="taught">
              {taught.stages.rewritten && taught.stages.rewritten !== teachText && (
                <p className="muted small">read as: “{taught.stages.rewritten}”</p>
              )}
              <p className="muted small">Learned {taught.stored.edges.length} fact(s):</p>
              {taught.stored.edges.map((t, i) => (
                <div className="fact" key={i}>
                  • {t.fact}{" "}
                  <span className="rel">
                    [{t.start} {t.relation} {t.end}]
                  </span>
                </div>
              ))}
            </div>
          )}
        </section>

      </main>

      {/* Full-width collapsible band between the input panels and the canvases.
          Collapsed by default (plain <details>); it drives the canvases below. */}
      <details className="panel explore-panel">
        <summary className="explore-summary">Explore Graph</summary>
        <div className="panel-body">
          <p className="muted small">Start typing a concept and pick a suggestion to view it.</p>
          <div className="row explore-row">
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
        </div>
      </details>

      <div className="canvases">
        <section className="canvas-col">
          <h3>Retrieved subgraph</h3>
          <div className="badge">
            {graph.edges.length
              ? `showing ${displayed.length} of ${graph.edges.length} edges · ${graph.label}`
              : "Ask a question or pick a node. Click any node to expand it."}
          </div>
          {(anyUsed || hasLearned) && <Legend />}
          <GraphCanvas edges={displayed} anchors={graph.anchors} onNodeTap={expandNode} />
        </section>

        <section className="canvas-col">
          <div className="col-head">
            <h3>Learned</h3>
            <button className="btn-sm" onClick={clearLearned} disabled={clearing}>
              {clearing ? "Clearing…" : "Clear learned data"}
            </button>
          </div>
          <div className="badge">
            {learned.edges.length
              ? `${learnedDisplayed.length} edge(s) · ${learned.label}`
              : "Teach a fact, or ask a question that draws on learned knowledge."}
          </div>
          {learnedAnyUsed && <Legend />}
          <GraphCanvas edges={learnedDisplayed} anchors={learned.anchors} />
        </section>
      </div>
    </div>
  );
}
