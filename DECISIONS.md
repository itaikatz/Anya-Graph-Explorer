# Decision Record — Web Debug Tool for the ConceptNet Graph

**Date:** 2026-06-22
**Status:** Agreed; ready to build v1
**Context:** Turn `experiment2_conceptnet`'s CLI reasoning pipeline into a richer
web tool the client can open at a URL — a NL question + a node/connection search,
with an LLM text answer and a live node visualization of the subgraph involved.

This file records *what we decided and why*, especially for the load-bearing,
expensive-to-reverse choices. It is not a build plan.

---

## TL;DR

- The backend already largely exists (`experiment3_graph_explorer`). The real new
  work is the **frontend** plus three small **`/explore/*`** Cypher endpoints.
- **Graphiti is deferred.** Its real role is the *learning / write layer*, not a
  better reader of ConceptNet. Nothing in v1 depends on it; it drops into existing
  seams later.
- **One Neo4j instance, two regions:** ConceptNet (active) + a future Graphiti
  region. Federated at the *reasoning* layer, not physically merged.
- **Frontend:** one unified screen, a persistent Cytoscape.js canvas, **replace
  per query**, showing **top-N edges by weight** with expand.

---

## Starting point (what already exists)

- `experiment2_conceptnet/query_graph.py` — CLI REPL: LLM extracts concepts →
  hardcoded multi-hop Cypher pulls a weighted subgraph from Neo4j → LLM reasons
  over *only* those facts (grounded; no training knowledge).
- `experiment3_graph_explorer/` — FastAPI port of that pipeline behind
  `POST /query`, returning verdict/reasoning/answer **plus the subgraph edges**.
  Has CORS, Pydantic models, and a pluggable `ExplorationStrategy` interface
  (`MultiHopStrategy` default). `frontend/` is empty; `/explore/*` endpoints are
  documented but unbuilt.
- Stack today: Neo4j + **OpenAI** (no graphiti anywhere in exp2/exp3).

---

## Decisions

### D1 — Modularity: three swappable seams
Keep the system modular so components swap independently:
1. **LLM provider** — `llm.py` behind an interface (`extract_concepts`, `reason`);
   OpenAI now, Anthropic later. Clean swap.
2. **Retrieval strategy** — the existing `ExplorationStrategy` (`concepts → edges`).
3. **Graph store** — `graph.py` connection + queries behind an interface.

**Why:** cheap insurance; the strategy seam is what makes graphiti/embedding/
text-to-Cypher droppable later without touching routes or reasoning.

### D2 — Graphiti is NOT a retrieval engine over ConceptNet
Graphiti (Zep's framework) is a Python library on top of Neo4j. At ingest it uses
an LLM to extract entities/relations from *unstructured text* into its own schema
(`Entity`/`Episodic` nodes, `RELATES_TO` edges) with **embeddings** + **bi-temporal**
metadata. At query time `search()` runs a *fixed* hybrid pipeline (vector + BM25 +
BFS + rerank). **It does not generate Cypher.**

So graphiti is *not* the "smart Cypher" we first imagined, and importing ConceptNet
into it (even via `add_triplet`) is a net loss for the commonsense data:
- pays the embedding cost on every node *and* edge;
- flattens typed relations (`IsA`, `HasA`) into generic `RELATES_TO` + a `fact`
  string, which `search()` ranks by similarity, not by type/weight — losing the
  structure that powers the legged-animal reasoning;
- adds bi-temporal machinery that is meaningless for atemporal commonsense;
- is a black box, which is bad for a *debug* tool;
- couples us to a young, moving schema.

**The one useful property** graphiti has for us — semantic entry-point matching
("canine" → "dog") — is obtainable far more cheaply by adding a vector index to the
`:Concept` **nodes** (see D6), without adopting graphiti.

### D3 — Graphiti's real role is the LEARNING (write) layer
Reading ConceptNet doesn't need graphiti; **learning new facts at runtime does.**
Writing NL statements into a graph is exactly what graphiti is built for. Both
kinds of learning flow through the same `add_episode(...)` path:
- **Temporal** ("user X lives in Tel Aviv") — graphiti timestamps it and
  auto-**invalidates** the old fact when X moves.
- **Atemporal** ("a quokka is a small marsupial that can climb trees") — same call;
  extracted facts just never get invalidated.

What graphiti produces from an utterance: an `Episodic` node (verbatim provenance);
`Entity` nodes (`quokka`, `marsupial`, `tree`) with name embeddings, deduped against
existing ones; and `Entity` edges stored as `(:Entity)-[:RELATES_TO {name:"IS_A",
fact:"A quokka is a small marsupial", fact_embedding, valid_at, invalid_at,
episodes:[…]}]->(:Entity)`. Note: the Neo4j edge type is `RELATES_TO` with the
relation as a *property* and an LLM-chosen label — **structurally different** from
ConceptNet's native `IsA` edge.

### D4 — One Neo4j instance, two regions, federated at reasoning time
Graphiti "sits on top of" the same Neo4j; it just owns its own nodes/edges within
it. So a single DB holds:
- the **ConceptNet region** (`:Concept`, typed/weighted) — queried by our Cypher;
- the **Graphiti region** (`:Entity`/`:Episodic`, embedded/temporal) — queried by
  `graphiti.search()`.

**Fusion happens at the reasoning layer, not the graph layer.** A future
`FusedStrategy` gathers edges from both regions, tags each with its source, and
hands the combined fact list to the reasoning LLM (which already reasons over a flat
fact list). No physical cross-region links / entity resolution in v1 — that's a
separate future project only if multi-hop *traversal across regions* is ever needed.

**Cheap insurance taken now:** add a `source` field to the `Edge` model
(`"conceptnet"` / `"graphiti"`) and write the reasoning prompt to handle
mixed-provenance facts.

### D5 — Atemporal learned facts go to the Graphiti region (when learning lands)
When learning is built, *all* learned facts — temporal and atemporal — go through
graphiti, **not** into the curated `:Concept` base. Rationale: our reasoning is
LLM-level over a flat fact list, so *where* a fact lives matters far less than
whether retrieval *surfaces* it (graphiti's embeddings do). This gives uniform
write + dedup + revisability and keeps unvetted user input out of the trusted
ConceptNet base.

*Reversal condition:* if the goal becomes curating a permanent, typed, auditable
KB indistinguishable from ConceptNet, route atemporal learning into the `:Concept`
region instead (and build a typed extract→MERGE pipeline). Not the current intent.

If/when graphiti is added, constrain extraction with a small **custom edge-type
ontology mirroring ConceptNet** (`IsA`, `HasA`, `PartOf`, `CapableOf`,
`HasProperty`) so predicates read consistently across regions.

### D6 — Retrieval at scale: embedding-hybrid is the target default
The dominant relevance failure as the graph grows is **entry-point selection**
(exact string match misses synonyms/morphology), not traversal. Comparison:
- **MultiHop (current):** brittle exact-match entry, floods on hub nodes; cheap,
  deterministic, fully debuggable.
- **Text-to-Cypher:** highest expressiveness (counting/aggregation), highest
  variance; can hallucinate relations or emit runaway queries. Keep as an
  *optional* strategy, gated (read-only, timeout, forced `LIMIT`, schema in prompt).
- **Graphiti/hybrid:** best relevance-at-scale, but via embeddings+rerank over its
  own schema — costly and lossy for typed ConceptNet (see D2).

**Target default:** *embeddings on `:Concept` nodes for semantic anchor selection*
→ existing typed multi-hop traversal → optional rerank by similarity to the
question. Gets graphiti's best property without its baggage, keeps typed precision.
It's an independent, deferrable upgrade behind the same strategy seam.

### D7 — Strategy is a first-class, selectable UI input
Because this is an *experimentation* tool, retrieval strategy is selectable in the
UI (MultiHop vs embedding-hybrid vs text-to-Cypher), so the same question can be
compared across strategies. Show retrieval **metrics** (edge count, latency,
overlap) to make comparisons meaningful. The `ExplorationStrategy` seam makes this
nearly free.

### D8 — Node search is plain Cypher, unrelated to graphiti
The "search specific nodes/connections" field is powered by three small Cypher
endpoints, independent of graphiti (which would never have served ConceptNet node
lookup):
- `GET /explore/search?q=` — `MATCH (c:Concept) WHERE c.name CONTAINS $q … LIMIT 20`
- `GET /explore/node/{name}` — node's direct neighbours/edges
- `GET /explore/path/{from}/{to}` — `shortestPath`

### D9 — Frontend: one unified screen, persistent graph canvas
Single screen; both inputs feed the same central graph canvas. Asking a question
highlights the subgraph it reasoned over; searching/clicking a node centers and
expands locally. (Not separate Ask/Explore tabs.)

### D10 — Canvas lifecycle: replace per query
Each NL question **resets** the canvas to exactly the subgraph that question
reasoned over; clicking/searching expands locally and persists until the next
query, which wipes it. Rationale: the core debug question is "what did the LLM see
for *this* question?" — a fresh canvas answers it unambiguously and bounds render
load. Cross-question accumulation is rejected (it muddies provenance and grows into
a hairball); a "pin/snapshot" affordance covers occasional comparisons.

### D11 — Visualization: Cytoscape.js, plain (no React wrapper), `cose` cloud
Cytoscape.js, chosen because our edges carry **type + weight + direction + source**
and rendering those **labels inline** is the whole point of a debug tool
(react-force-graph has only hover labels). Implemented as a **thin hand-written
React wrapper** over plain `cytoscape` — *not* `react-cytoscapejs`, which still
declares React 16–18 peers and conflicts with React 19.

**Layout: built-in `cose` force-directed "cloud".** This revised the original
plan (`fcose`/`dagre`) for two reasons learned in implementation:
- **`fcose` (the plugin) corrupts cytoscape's render state** — after layout, a
  subset of nodes silently report `visible() === false` (despite valid size/opacity),
  and since a hub like the searched node is among them, *all* its edges vanish. The
  built-in `cose` (and `concentric`, `grid`) do not have this bug. **Do not use the
  fcose plugin with this stack.**
- A `concentric` (radial, hub-centered) layout was tried and rejected — the user
  preferred an organic cloud.

**`cose` is weight-aware:** higher-weight edges get a shorter `idealEdgeLength`
(mapped via `log2`, since ConceptNet weights are unnormalised) and higher
`edgeElasticity`, so strongly-related concepts sit closer to the query node —
proximity encodes relatedness. A `boundingBox` set to the canvas's actual
width/height makes the cloud fill the wide space instead of piling up vertically.

**Edge labels:** light text on an opaque dark chip (readable, and visually above
the line; cytoscape draws edge labels below nodes by default). The canvas is pinned
to a **fixed dark background** so the hardcoded graph palette is theme-independent.

**Hover tooltips:** hovering a node or edge shows the fact triple
("source relation target"); for a node, its connecting fact(s). DIY via cytoscape
`mouseover`/`mouseout` + a positioned overlay div (no popper/tippy dependency).

**Rendering caveat — `StrictMode` is intentionally removed** (`main.tsx`): its dev
double-mount runs the canvas init effect twice and corrupts cytoscape's imperative
state. Elements are also set via `cy.json({ elements })` (atomic) rather than
`remove()` + `add()`.

### D12 — Rendering: top-N by weight + count badge + responsive sizing
Retrieval can return ~350 edges; that can't render readably. Show the **top N by
weight** (currently `TOP_N = 80`), with a count badge ("showing 80 of 150") and
node-click **expansion** (click a node to merge in its neighbours).

**Responsive node/font sizing:** node font, padding, and edge-label font scale with
node count (few nodes → large and legible; ~80 nodes → small to fit), applied before
layout so spacing accounts for node size. This keeps a 2-node path readable without
making an 80-node cloud overflow.

### D13 — FE↔BE contract: REST/JSON via OpenAPI, with a generated TS client
The frontend↔backend boundary is **HTTP + JSON**, served by FastAPI. The contract
is FastAPI's auto-generated **OpenAPI schema** (derived from the Pydantic models;
also powers `/docs`). The frontend's API types + call functions are **generated
from that schema** (e.g. `openapi-typescript` / `openapi-fetch`), not hand-written.

**Why:** Pydantic → OpenAPI → TS types gives end-to-end type safety — a renamed
field breaks the frontend build instead of failing at runtime — plus a free Swagger
debug UI at `/docs`. Rejected: GraphQL (overkill for ~4 fixed endpoints), gRPC
(needs grpc-web proxy, loses Swagger), tRPC (TS-only; backend is Python).
**SSE** to be added later *only* for streaming the LLM answer (the deferred
streaming open question); REST stays for everything else.

### D14 — Internal backend seams are defined as `abc.ABC` contracts
Each swappable in-process seam (D1) is a written-down `abc.ABC` with
`@abstractmethod`s, like the existing `ExplorationStrategy`. So `LLMProvider`,
`GraphStore`, and future strategies are *forced* to match the contract (Python
refuses to instantiate an incomplete implementation). Stick with `ABC` (not
`Protocol`) for consistency with the existing code.

**Pydantic models are the shared vocabulary across both kinds of interface:** the
same `Edge`/`QueryResponse` types define the network contract *and* are passed
across the internal seams — no translation layer.

### D15 — Highlight LLM-cited edges (used vs. merely surfaced)
Retrieval surfaces a broad subgraph (~300 edges), most irrelevant to the question.
To show which facts the LLM *actually used*, the reasoning step now self-reports
its citations and the canvas dims the rest.

- **Source = LLM self-report (Ask only).** Facts sent to the reasoning LLM are
  **numbered**; the response includes `used: number[]` (indices of facts it relied
  on). Accepted as approximate/self-reported — for a debug tool, that *is* the
  signal of interest. Explore/path have no LLM step, so no "used" concept.
- **Decouple + pin (not align-down).** The LLM still receives the top ~120 facts
  by weight (full context — don't starve it). The canvas displays **(top-N by
  weight) ∪ (all cited edges)** so every cited edge is guaranteed visible without
  shrinking the LLM's input.
- **Visual:** cited edges/nodes render full-strength; non-cited are **dimmed**
  (low opacity), edges *and* their labels. Query anchors keep their distinct color
  and are never dimmed. A node counts as "used" if it's an endpoint of a cited edge
  or is a query anchor. Dimming applies only when ≥1 edge is cited (so explore/path
  views render everything full).
- **Legend** above the canvas explains: solid = cited by the LLM, dimmed =
  surfaced but unused, plus the anchor color.
- **Schema:** `Edge.used: bool` (default false), set by the backend from the LLM's
  cited indices, flowing through `/query` and `/query/stream`.

---

## v1 scope

**Build now**
- Reuse the existing `MultiHopStrategy` `POST /query` pipeline.
- Add `Edge.source` field + mixed-provenance-aware reasoning prompt (D4).
- Build `GET /explore/search | node | path` Cypher endpoints (D8).
- Build the unified React + Vite frontend: two inputs, answer panel, Cytoscape
  canvas (replace-per-query, top-N), strategy selector + metrics (D7–D12).
- Wire OpenAPI→TypeScript client generation into the frontend build (D13).
- Define the seams as `abc.ABC` contracts: `LLMProvider`, `GraphStore`, alongside
  the existing `ExplorationStrategy` (D14).

**Deferred (each drops into an existing seam)**
- Graphiti learning layer (D3, D5) — when learning is a real requirement.
- Embedding-hybrid retrieval (D6) — when entry-point recall matters at scale.
- Text-to-Cypher strategy (D6) — for counting/aggregation questions.
- Anthropic provider swap (D1).

---

## Open questions (consciously left open)

- **Hosting / "client goes to a URL":** **v1 runs local-only** (localhost) — hosting
  deferred. When it moves to a shared URL, revisit auth, API-key handling, and LLM
  cost controls.
- **LLM response streaming** to the frontend: **stage-level progress is now
  implemented** — `GET /query/stream` emits SSE `start`/`done` events per pipeline
  stage (concept extraction, subgraph retrieval, reasoning) with real timings, and
  the "Ask" UI shows them live then clears to the answer. *Token-level* streaming of
  the answer text itself is still open. (SSE is outside the OpenAPI/codegen typed
  client — the frontend consumes it via `EventSource`.)
- **Provenance & trust model for learned facts** (part of the learning milestone):
  are atemporal taught facts global/shared while personal facts are per-user
  (`group_id`)? How are contradictions resolved — learned-vs-ConceptNet
  (e.g. "penguins can't fly" vs "birds can fly") and learned-vs-learned?
