"""
main.py
FastAPI application entry point.

Run with:
    uvicorn main:app --reload
"""

import time
import json
import logging

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from backend.models import (
    QueryRequest, QueryResponse,
    NodeSearchResponse, NeighborhoodResponse, PathResponse,
)
from backend.explorer import default_strategy
from backend import llm, graph

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s")

app = FastAPI(title="ConceptNet Graph Query API")


@app.on_event("startup")
def warm_db_connection():
    """
    Run a cheap no-op query at startup to open the Neo4j connection pool.
    Without this, the first real request pays a ~4s connection setup cost.
    """
    with graph.driver.session() as session:
        session.run("RETURN 1")
    logging.info("Neo4j connection warmed up.")

# Allow all origins during local development; tighten before deploying
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _apply_used(edges, result):
    """Flag the edges the reasoning LLM cited (see DECISIONS.md D15)."""
    used = set(result.get("used_keys", []))
    for e in edges:
        e.used = f"{e.start}|{e.relation}|{e.end}" in used


@app.post("/query", response_model=QueryResponse)
def query(req: QueryRequest):
    """
    Natural language question → grounded answer.

    Pipeline:
      1. Extract concepts from the question (LLM)
      2. Retrieve relevant subgraph from Neo4j (MultiHopStrategy)
      3. Reason over subgraph facts to produce a structured answer (LLM)
    """
    if not req.question.strip():
        raise HTTPException(status_code=400, detail="Question must not be empty.")

    t0 = time.perf_counter()
    concepts = llm.extract_concepts(req.question)
    logging.info(f"[1] concept extraction:  {time.perf_counter() - t0:.2f}s  → {concepts}")

    t1 = time.perf_counter()
    edges = default_strategy.get_subgraph(concepts)
    logging.info(f"[2] subgraph retrieval:  {time.perf_counter() - t1:.2f}s  → {len(edges)} edges")

    t2 = time.perf_counter()
    result = llm.reason(req.question, edges)
    logging.info(f"[3] reasoning:           {time.perf_counter() - t2:.2f}s")
    logging.info(f"    total:               {time.perf_counter() - t0:.2f}s")

    _apply_used(edges, result)
    return QueryResponse(
        concepts=concepts,
        subgraph_edge_count=len(edges),
        verdict=result.get("verdict"),
        reasoning=result.get("reasoning"),
        answer=result.get("answer", ""),
        subgraph_edges=edges,
    )


@app.get("/query/stream")
def query_stream(q: str):
    """
    Same pipeline as /query, but streams per-stage progress as Server-Sent
    Events so the UI can show live progress + timings:
      start/done events per stage, then a final 'result' event.
    """
    def event(obj: dict) -> str:
        return f"data: {json.dumps(obj)}\n\n"

    def gen():
        if not q.strip():
            yield event({"event": "error", "detail": "Question must not be empty."})
            return
        try:
            t = time.perf_counter()
            yield event({"event": "start", "label": "Concept extraction"})
            concepts = llm.extract_concepts(q)
            yield event({"event": "done", "label": "Concept extraction",
                         "detail": ", ".join(concepts) or "—",
                         "seconds": round(time.perf_counter() - t, 2)})

            t = time.perf_counter()
            yield event({"event": "start", "label": "Subgraph retrieval"})
            edges = default_strategy.get_subgraph(concepts)
            yield event({"event": "done", "label": "Subgraph retrieval",
                         "detail": f"{len(edges)} edges",
                         "seconds": round(time.perf_counter() - t, 2)})

            t = time.perf_counter()
            yield event({"event": "start", "label": "Reasoning"})
            result = llm.reason(q, edges)
            yield event({"event": "done", "label": "Reasoning",
                         "seconds": round(time.perf_counter() - t, 2)})

            _apply_used(edges, result)
            resp = QueryResponse(
                concepts=concepts,
                subgraph_edge_count=len(edges),
                verdict=result.get("verdict"),
                reasoning=result.get("reasoning"),
                answer=result.get("answer", ""),
                subgraph_edges=edges,
            )
            yield event({"event": "result", "result": resp.model_dump()})
        except Exception as e:  # surface failures to the client instead of hanging
            logging.exception("query_stream failed")
            yield event({"event": "error", "detail": str(e)})

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── Direct graph browsing (no LLM) — powers the node-search field ────────────

@app.get("/explore/search", response_model=NodeSearchResponse)
def explore_search(q: str):
    """Autocomplete: concept names containing `q` (case-insensitive)."""
    if not q.strip():
        raise HTTPException(status_code=400, detail="Query 'q' must not be empty.")
    return NodeSearchResponse(query=q, matches=graph.search_concepts(q))


@app.get("/explore/node/{name}", response_model=NeighborhoodResponse)
def explore_node(name: str):
    """A concept's direct neighbours and edges."""
    found, edges = graph.node_neighborhood(name)
    if not found:
        raise HTTPException(status_code=404, detail=f"Concept '{name}' not found.")
    return NeighborhoodResponse(node=name.lower(), edges=edges)


@app.get("/explore/path/{from_node}/{to_node}", response_model=PathResponse)
def explore_path(from_node: str, to_node: str):
    """Shortest path between two concepts (found=False if none within range)."""
    found, edges = graph.shortest_path(from_node, to_node)
    return PathResponse(from_node=from_node.lower(), to_node=to_node.lower(),
                        found=found, edges=edges)
