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

### D16 — Learning: ingestion, identity, and display (episodic / graphiti)
Refines D3–D5 into a concrete plan for learning from the user over time. Chosen
architecture: **Option 2** — learned data lives in a **separate graphiti region**
in the same Neo4j; fusion happens at reasoning time (not via cross-region edges).

> **Revised — see D17.** A no-DB dry-run spike showed graphiti is strong on
> personal/temporal facts but unreliable on commonsense taxonomy. We're **starting
> with semantic typed extraction** (one separate learned region) and **deferring
> the episodic (graphiti) layer** to a later "temporal personal memory" exploration. D16 below remains
> the rationale/evidence for that deferred path.

- **Two explicit input modes, no intent classifier (for now):** an **Ask** field
  (read → retrieve + reason) and a **Teach** field (write → ingest). Explicit
  beats an LLM read/write classifier for a debug tool (predictable, no
  misclassification). A classifier is a later option behind the same split.
- **Ingestion:** Teach → `graphiti.add_episode(text, group_id)` — graphiti does
  entity/relation extraction, dedup, embeddings, and bi-temporal timestamping.
- **Retrieval = `FusedStrategy`** (behind the existing `ExplorationStrategy` seam):
  runs ConceptNet Cypher **and** `graphiti.search()`, tags each batch via the
  existing `Edge.source`, and merges. Reasoning is unchanged (the prompt is
  already provenance-aware). Reserve a share of the fact-cap for learned facts so
  ConceptNet volume can't crowd them out.
- **User identity is first-class.** Personal facts ("my dog's name is Fido") only
  work if they bind to the user. **First-person rewriting** (`my`/`I`/`me` → the
  user) on *both* Teach and Ask is the linchpin: it anchors personal facts on
  write and resolves "my" on read. Light preprocessing (regex or one-line LLM),
  not a full classifier.
- **Personal vs. general facts:** for a **single user** the distinction collapses
  — both go in one graphiti namespace; the fact content carries it (user-as-subject
  or not), and relevance retrieval surfaces the right one. It becomes first-class
  at **multi-user**: a shared `global` namespace for general knowledge vs. a
  per-user private namespace for personal facts, needing an ingest-time
  personal/general classifier + `group_id` split. **Design `group_id` as a
  parameter now** so multi-user is an extension, not a rewrite.
- **Temporal:** graphiti's bi-temporal model handles changing personal facts
  ("my dog is now Rex" invalidates the old fact), so reads return the current value.
- **Display: two source-separated canvases** — the existing ConceptNet canvas plus
  a **Learned canvas**. A cross-region query highlights the cited facts in *each*
  (e.g. `Fido→dog` in Learned, `dog→four legs` in ConceptNet); the shared concept
  highlighted in both is the visual bridge. Purely a presentation split of the same
  `source`-tagged subgraph — backend unchanged. (Single fused canvas was rejected:
  the regions aren't graph-connected, so they'd render as confusing disconnected
  clusters with duplicate concept nodes.)
- **Show-what-was-learned:** after a Teach, read back and display the extracted
  facts so the user can verify/correct them (extraction is approximate). The
  Learned canvas updates to spotlight the new nodes/edges.
- **Honest caveats:** extraction, coreference ("my dog" → which dog), and entity
  resolution are LLM/heuristic — reliable on clean cases, fallible on ambiguous
  ones. The show-what-was-learned view is the safety net.

### D17 — Learning v1: semantic typed extraction in one separate region (episodic/graphiti deferred)
**Decision (supersedes D16 as the starting point):** start with **Option (a)** — a
single learned region populated by our own typed extraction, mirroring ConceptNet's
schema. **Defer the episodic layer** (graphiti, Option b) to a later "temporal personal memory"
exploration, once changing personal facts over long conversations matter.

Why, from the dry-run spike (`scripts/graphiti_dryrun.py`): graphiti extracts
personal/temporal facts well but **mistypes or drops general commonsense**
(`Paris IS_A France`; "cheetahs run fast" → nothing). Semantic typed extraction with a
prompt constrained to ConceptNet's relations gives more consistent commonsense and
**reuses the existing typed-Cypher retrieval + canvas code** (just a different
label) instead of graphiti's foreign `:Entity`/embedding schema.

- **Region:** distinct label `:LearnedConcept` (separate node set; canonical
  `:Concept` untouched), **same typed schema** as ConceptNet (`IsA`, `HasA`,
  `CapableOf`, `UsedFor`, `AtLocation`, `HasProperty`, plus personal relations
  `Owns`, `LivesIn`, `Occupation`, `HasName`).
- **Both personal and commonsense facts live here** (uniform schema, one region).
- **Ingestion (Teach):** first-person rewrite **only when first-person is present**
  (the un-gated rewrite hallucinated on non-personal input — fixed in the spike) →
  LLM extracts ConceptNet-style typed triples → normalise/dedup (lowercase,
  "dogs"→"dog") → `MERGE` into `:LearnedConcept`.
- **Truth-agnostic extraction (write-side grounding):** the extractor records what the
  user *asserts*, even when it contradicts the model's world knowledge ("Berlin is the
  capital of France" is stored as `berlin PartOf france`). The model's training must not
  veto user teaching — the counterpart of the read-side grounding invariant, and required
  for a "teachable" system that can hold beliefs the model disagrees with. (Early prompt
  wording "do not invent facts" caused silent drops of false-but-stated facts; fixed by an
  explicit truth-agnostic rule.)
- **Reasoning honors provided facts over priors (read-side grounding, reinforced):** the
  reasoner must NOT correct or override a provided fact with training knowledge, even when
  it contradicts reality. Strong model priors were overriding taught facts — "Berlin is the
  capital of France" got "corrected" to Paris (which appeared in ZERO retrieved facts).
  Fixed by an explicit "provided facts are the sole source of truth, even when they
  contradict the real world" rule in the reason prompt. Write-side and read-side truth-
  agnosticism are both required for a teachable system.
- **Reasoning runs on a stronger model (`gpt-4o`); extraction/intent stay on `gpt-4o-mini`.**
  Prompt tightening alone could not hold grounding against the strongest priors — even with
  the exact case ("ostriches can fly" → "can all birds fly?") written verbatim into the
  reason prompt, mini still injected "ostriches are flightless." `gpt-4o` follows the same
  grounding rule and answers cleanly (TRUE when taught, UNKNOWN when nothing's stored). It
  was a model-capability limit, not a prompt gap. Only `reason()` uses `REASON_MODEL`;
  extraction has no prior-conflict and stays on the cheaper mini. Cost/latency: one 4o call
  per query — a few seconds, negligible at this scale.
- **Fact-string fidelity (no over-decomposition):** a single relationship the typed
  vocabulary can't express ("X is the capital of Y", "X is faster than Y") is emitted as ONE
  triple whose `fact` preserves the COMPLETE assertion (with `suppress_label`), not split
  into partial facts that lose the relationship. Property-first only works if the `fact`
  string is a faithful, complete rendering ("Berlin is the capital of France", not "Berlin
  is a capital" + "Berlin is in France").
- **Retrieval:** `FusedStrategy` runs the existing multi-hop Cypher against **both**
  `:Concept` and `:LearnedConcept`, tags by `source`, merges; reasoning unchanged.
- **Display:** two canvases (canonical / learned), same typed style (D16).
- **Show-what-was-learned + correct** after each Teach (extraction is approximate).
- **No graphiti dependency in v1.**
- **Known limitation:** temporal handling is manual (e.g. latest-fact-wins or
  explicit correction); no automatic bi-temporal invalidation.
- **Deferred (Option b):** graphiti for automatic bi-temporal *personal* memory,
  entity resolution, and semantic recall — revisit when long-term changing personal
  facts become a priority. D16 + the dry-run harness hold the rationale/evidence.

### D18 — /teach LLM call budget (latency lever, not yet optimized)
The `/teach` pipeline makes up to **3 sequential `gpt-4o-mini` calls**: `classify_intent`
(always), `rewrite_first_person` (only when first-person is present), and `extract_typed`
(only when intent is "fact"). So: non-fact → 1 call, non-first-person fact → 2, first-person
fact → 3.

Per-call fit: **`extract_typed`** is the hard call (structured triples + `suppress_label`
judgment) and justifies the model — if anything it's the one to *upgrade* for quality.
**`classify_intent`** (3-way label) and **`rewrite_first_person`** (pronoun swap) are simple
enough for a cheaper/nano tier or partial rules; the rewrite only needs an LLM for
verb-agreement edge cases ("I am" → "User is").

At ~10 teaches/day **cost is negligible**; the real cost is **latency** (sequential
round-trips). Known levers, deliberately **not** taken yet: (a) fold intent detection into
`extract_typed` (1–2 calls instead of 2–3); (b) downgrade/de-LLM the rewrite. Leave
`extract_typed` as-is. Revisit only if teach latency becomes annoying.

### D19 — North star, ConceptNet-as-seed, and an intentionally open v2
**Context (stakeholder vision):** the long-term goal is a chatbot that *learns and grows
like a human* — ultimately a child-like limited vocabulary the user must teach. For now a
debug/demo tool is sufficient; the only design constraint the vision imposes today is
**"don't foreclose it."**

**ConceptNet = innate seed knowledge.** It stays permanently as the base the bot is "born
with" — the reasoning being you must start somewhere, and a zero-knowledge bot can't hold a
conversation. Learned facts accrete on top in the separate `:LearnedConcept` region. This
confirms v1's ConceptNet-centric retrieval is load-bearing, **not** scaffolding to remove.

**Strategic framing:** the vision's headline (teaching *words / vocabulary*) is a
**semantic-memory** problem, so v1's semantic learned layer is the strategically aligned
core and a sound first step — not a detour.

**v2 direction: consciously left OPEN** between two candidates (not mutually exclusive, but
only one built first); decision deferred until v1 is solid and the need is concrete:
- **(A) Episodic / graphiti** — automatic bi-temporal *personal* memory, entity resolution,
  semantic recall. Seams already placed (`ExplorationStrategy`, `Edge.source`, `group_id`,
  two-canvas), so it's an integration, not a rewrite. Serves changing autobiographical facts,
  which are peripheral to the vocabulary headline.
- **(B) Deepen the semantic layer** — system-initiated teaching (out-of-vocabulary detection:
  a word with no node → "unknown, teach me?"), reinforcement/confidence that grows with
  repeated teaching, possible consolidation of learned facts into the base. More aligned with
  the vocabulary vision; partly falls out of existing retrieval.

**Open contradiction to reconcile before building the "child" experience (stakeholder-level,
not blocking the demo):** "born with ConceptNet" = born a commonsense-competent *adult*;
"limited vocabulary like a child who must be taught words" = the opposite. Both cannot hold.
Must be resolved before investing in the child-learner UX.

### D20 — Unified fact-edge memory model (semantic + episodic in one graph; graphiti dropped)
**Decision (supersedes the "three separate neighborhoods + graphiti" direction):** all
*learned* data — semantic and episodic — uses ONE uniform fact-edge format in the existing
Neo4j. Episodic is not a separate store or module; it is the same edge plus two time tags and
a latest-wins rule. **graphiti is dropped entirely** (both semantic and episodic). Vectors are
deferred as an optional column. ConceptNet is unchanged — still its own region, queried and
fused at reasoning as today.

**Why not graphiti:** the `add_triplet` spike showed its write path is LLM-heavy (~2–3 LLM
calls + 3 embeddings + 2 searches per fact) — the opposite of the latency goal — plus it needs
driver/db-config work (spike hit `DatabaseNotFound`), a heavy dependency, and a foreign schema.
For *timeless semantic* facts its temporal/resolution machinery is dead weight; for *episodic*
it's overkill versus a simple latest-wins.

**The model — one shape for every learned fact:**
- Node: `{ name, source, embedding? }` — e.g. `{name:"berlin", source:"learned"}`.
- Edge: `(a)-[FACT { relation, fact, source, valid_at?, invalid_at? }]->(b)` — `fact` (the NL
  sentence) is the primary record; `relation` is a rough index; the two time tags are used by
  episodic ONLY (semantic leaves them empty).

**Storage — semantic** ("dogs are loyal"): extract → MERGE nodes (same name = same node) →
create edge, `source=semantic`, no timestamps.

**Storage — episodic** ("I live in Berlin", later "…Paris"): extract → MERGE nodes → **①** find
the current contradicting edge (same subject + relation, `invalid_at IS NULL`) and set its
`invalid_at = now` → **②** create the new edge, `valid_at = now`. Same nodes, same edge, same
function — one `if source==episodic` branch. Invalidated edges are KEPT (audit trail / as-of
queries), just filtered out of "current".

**Retrieval — identical for both:** seed nodes by name (later: by vector) → gather connected
facts → **skip any with `invalid_at` set** → hand surviving fact strings to reasoning →
ConceptNet fused in as today.

**Dedup policy — deliberately minimal:** exact-name match *within a source* only (safe). NO
cross-source or similarity-based merging. (Rejected the vector-cosine merge idea: node-name
embeddings don't disambiguate senses — "apple" fruit vs company share a token, so cosine can't
tell them apart; the version that can is context-based entity resolution = graphiti's hard,
LLM-heavy path; and false merges silently corrupt canonical and are near-irreversible.)
Cross-region bridging happens at *reasoning* (the LLM reads facts from both), not via merged nodes.

**What we lose by NOT using graphiti (accepted):**
- **Rigorous contradiction detection** — graphiti LLM-judges whether a new fact truly
  invalidates an old one; we use a crude "same subject + relation" heuristic (see limitation).
- **Automatic entity resolution / coreference** — "my dog" / "Fido" / "he" won't auto-link
  across utterances; we do exact-name only.
- **Built-in hybrid vector retrieval** (semantic recall, "canine"→"dog") — deferred, addable
  later as an `embedding` column, not precluded.
- **A maintained framework for the hard temporal/resolution logic** — we own that code.
- *Accepted because:* writes stay fast (no per-fact LLM), no heavy dep / schema coexistence /
  connection issues, one inspectable model that fits the debug/explorer purpose, and history is
  retained so basic as-of queries still work.

**Known limitation (the main robustness gap):** latest-wins must fire ONLY on **single-valued
(functional) relations** — `LivesIn`, `HasName` (one current value) — NOT multi-valued ones —
`Owns`, `RelatedTo` ("I have a dog" then "I have a cat" must NOT invalidate the dog). Needs a
per-relation cardinality flag; graphiti got this free via LLM contradiction reasoning.

**When we'd reconsider graphiti:** if robust bi-temporal + coreference + entity resolution
become real requirements (long, complex personal-memory conversations). The unified model
doesn't preclude it — episodic facts could migrate, or graphiti be adopted for just that layer.

**Supersedes/revises:** the three-neighborhood direction and "graphiti as the engine for learned
data" (add_triplet spike — rejected). Revises D19's v2-(A), where "episodic = graphiti" was
assumed; episodic is now DIY latest-wins in the unified model, graphiti a later fallback only if
that robustness is needed.

**Implemented (even simpler than sketched above):** no `source` classifier and no separate
`valid_at` — episodic behaviour falls out of *relation cardinality*. A `FUNCTIONAL_RELATIONS`
set (`LivesIn`, `HasName`, `Occupation`) marks single-valued relations; storing a new value on
one supersedes the prior current edge (`invalid_at = now`), while multi-valued relations
(`Owns`, `IsA`, `HasProperty`, …) accumulate. Retrieval skips `invalid_at IS NOT NULL`;
superseded edges are retained (audit trail); re-asserting a superseded fact revives it. Lives in
`learning.py` (`store_learned` + `fetch_learned`). Verified end-to-end: teach Berlin→Paris yields
"Paris" only, re-assert revives, IsA accumulates, `:Concept` untouched (8243).

### D21 — Retrieval precision: query-time relevance rerank (B-light, no pre-embedding)
**Problem:** `fetch_subgraph` casts a wide recall net — "how many legs does a dog have"
retrieved **343 edges**, of which the LLM cited **3**. Noise came from the 2-hop pass
(`dog → body → coffin`) and polysemy on a seed (`leg → table/furniture`).

**Decision:** rerank the *already-retrieved* edges by embedding similarity to the question,
keeping only those above a cosine cutoff. Chose **B-light** (query-time rerank) over
**B-heavy** (pre-embed the whole graph + a Neo4j vector index): B-light needs **no re-import,
no schema change, no vector index, no migration** — just one batched embedding call per query.
First use of embeddings in the project.

**What gets embedded — the fact/edge, not the node name.** Facts live on EDGES (nodes store
only `name`); each candidate edge is embedded as its sentence — `e.fact` for learned,
`"start relation end"` for ConceptNet. The relation + endpoints give sense-in-context, so
"apple IsA fruit" and "apple RelatedTo company" separate — sidestepping the node-name
ambiguity that dooms name-based approaches. The fact is the natural vector key.

**Cutoff, not top-N.** Keep edges with cosine **≥ 0.35** (calibrated: relevant edges cluster
~0.40–0.62, noise ~0.00–0.15). A threshold is adaptive — narrow questions keep few edges,
broad ones keep more — with a floor (never < 8, avoids empty) and cap (< 80). **Learned facts
are always kept** (few, high-value). `learning.rerank()` + `llm.embed()`; wired into `/query`
and `/query/stream`, so the pruned set feeds both reasoning and the canvas.

**Result:** dog-legs 343 → 33 edges (~90% cut), answer preserved ("A dog has four legs"),
learned facts survive, canvas shows the pruned set instead of a hairball.

**Trade-off:** +~1s latency per query (batched embed of candidates). Optional pairing:
tighten `fetch_subgraph` limits to embed fewer candidates. The `0.35` threshold is a tunable
constant (0.40 tighter ~12 edges, 0.30 looser ~92).

**When to go B-heavy:** if you want vector *retrieval* (semantic entry / synonym recall, not
just rerank) or the learned region grows large — then pre-embed the graph (fact embeddings on
edges + a Neo4j vector index). Deferred; not needed for the current tool.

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
