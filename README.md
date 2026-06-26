# Anya Graph Explorer

A web tool for exploring and querying a child-vocabulary knowledge graph in
natural language. The graph is built from [ConceptNet](https://conceptnet.io)
relations filtered to [WordBank](https://wordbank.stanford.edu) vocabulary.
Answers are **grounded** — the LLM reasons only over facts retrieved from the
graph, never its own training knowledge.

## Features

- **Ask** — natural-language questions (e.g. *"how many legs does a dog have?"*,
  *"tell me about dogs"*) answered from the graph, with a verdict + reasoning,
  and **live per-stage progress** (concept extraction → retrieval → reasoning).
- **Explore** — autocomplete search over concept names; view any node's
  neighbourhood; find the shortest **path** between two concepts.
- **Graph canvas** — a force-directed visualization (Cytoscape) of the relevant
  subgraph. For questions, the facts the LLM **actually cited** are highlighted
  while merely-surfaced ones are dimmed; hover to spotlight a node/edge.

## Architecture

- **Frontend** — React + Vite + TypeScript, Cytoscape.js. Talks to the backend
  via a typed client generated from the OpenAPI schema.
- **Backend** — FastAPI. Pipeline: LLM extracts concepts → Cypher retrieves a
  weighted subgraph from Neo4j → LLM reasons over those facts.
- **Database** — Neo4j (`:Concept` nodes, typed weighted relationships).
- **LLM** — OpenAI.

Design rationale and the key decisions live in [`DECISIONS.md`](DECISIONS.md).

## Prerequisites

- Python 3.11+
- Node.js 20+
- [Neo4j Desktop](https://neo4j.com/download/) (or any Neo4j 5.x reachable over Bolt)
- An OpenAI API key

## Setup

### 1. Set up the database — local *or* hosted

The app works with either a local Neo4j or a hosted one; you just point `.env`
at whichever you choose.

**Option A — local (Neo4j Desktop).** Create a local DBMS, set a password, and
**start** it. It listens on `bolt://localhost:7687` by default.

**Option B — hosted (Neo4j AuraDB Free).** Create a free instance at
[console.neo4j.io](https://console.neo4j.io) (pick **AuraDB Free**, not the paid
trial). It gives you a credentials file with a `neo4j+s://…` URI, a username, and
a password — save it; the password is shown only once. The free tier auto-pauses
after ~3 days of inactivity; the included [keep-alive workflow](.github/workflows/keepalive.yml)
(a daily GitHub Action that pings the database) prevents that.

### 2. Configure environment

```bash
cp .env.example .env
```

Edit `.env` and fill in **one** of the database blocks plus your OpenAI key:

```
# Local (Neo4j Desktop)
NEO4J_URI=bolt://localhost:7687
NEO4J_USER=neo4j
NEO4J_PASSWORD=your-neo4j-password

# — or — hosted (AuraDB): use the values from the credentials file Aura gave you.
# NEO4J_URI=neo4j+s://xxxxxxxx.databases.neo4j.io
# NEO4J_USER=xxxxxxxx        # the file calls this NEO4J_USERNAME; often the instance id, not "neo4j"
# NEO4J_PASSWORD=your-aura-password

OPENAI_API_KEY=sk-your-openai-key
```

> **AuraDB gotcha:** the downloaded credentials file names the username key
> `NEO4J_USERNAME`, but this app reads `NEO4J_USER` — copy the value across. And
> the username is frequently the **instance id** (e.g. `331135ef`), not `neo4j`,
> so use exactly what the file shows.

Switching between local and hosted later is just these three `NEO4J_*` lines.

### 3. Backend

From the repo root:

```bash
python -m venv .venv
.venv\Scripts\activate        # Windows  (use: source .venv/bin/activate on macOS/Linux)
pip install -r requirements.txt
```

### 4. Load the graph (quick path — uses the bundled seed)

This loads ~8.2k nodes / ~20.8k edges from [`seed/conceptnet_wordbank.csv`](seed/)
into whichever database your `.env` points at (local or AuraDB) — **no ConceptNet
download required**:

```bash
python scripts/load_seed.py
```

> Loading into AuraDB goes over the network (one round-trip per edge), so it
> takes several minutes rather than seconds — that's expected.

### 5. Run the backend

```bash
uvicorn backend.main:app --reload
```

API at `http://localhost:8000`, interactive docs at `http://localhost:8000/docs`.
To reach it from another device on your LAN (e.g. a phone), add `--host 0.0.0.0`.

### 6. Run the frontend

```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`. (The dev server also prints a LAN URL for phones.)

## Rebuilding the graph from source (optional)

The bundled seed is everything you need to run the app. To **regenerate** it from
raw ConceptNet (e.g. to change the vocabulary filter or weight threshold), you
need two inputs that are *not* in this repo because of their size:

- **A ConceptNet SQLite export** with an `edges` table of columns
  `rel, start_uri, end_uri, weight` (URIs like `/c/en/dog`). Built from the
  [ConceptNet 5.7 assertions dump](https://github.com/commonsense/conceptnet5/wiki/Downloads).
- **`wordbank_item_data.csv`** — the WordBank item list (column `item_definition`).

Then:

```bash
# Build the Neo4j graph from the source data
python scripts/build_graph.py --sqlite path/to/conceptnet_en.db --wordbank path/to/wordbank_item_data.csv

# Preview counts without writing, and tune the weight thresholds:
python scripts/build_graph.py --dry-run --min-weight-primary 1.1 --min-weight-secondary 2.0

# Re-export the seed so the repo ships the new graph
python scripts/export_seed.py
```

## Regenerating the frontend API types

After changing the backend's models or routes, regenerate the typed client
(backend must be running):

```bash
cd frontend
npm run gen:api
```

## Project structure

```
.
├── backend/        # FastAPI app: routes, Neo4j queries, LLM calls, models
├── frontend/       # React + Vite + TypeScript UI (Cytoscape canvas)
├── scripts/        # load_seed / export_seed / build_graph (+ tests)
├── seed/           # bundled graph seed (CSV) loaded by load_seed.py
├── requirements.txt
├── DECISIONS.md    # architecture decisions & rationale
└── .env.example
```

## Attribution

- **ConceptNet** — Robyn Speer, Joshua Chin, and Catherine Havasi (2017),
  licensed [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
- **WordBank** — Frank, Braginsky, Yurovsky, and Marchman, the open repository of
  children's vocabulary development.
