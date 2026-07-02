"""
main.py
FastAPI application entry point.

Run with:
    uvicorn main:app --reload
"""

import time
import json
import queue
import logging
import threading

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from backend.models import (
    QueryRequest, QueryResponse,
    NodeSearchResponse, NeighborhoodResponse, PathResponse,
)
from backend.learning import TeachRequest, TeachResponse, ClearLearnedResponse
from backend import llm, graph, learning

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

    # Rewrite first-person ("my dog", "where do I live") to the user identity, symmetric
    # with teach, so the question matches the stored "<user> ..." facts. Gated: no LLM
    # call when the question has no first-person references.
    question = learning.rewrite_first_person(req.question, "User")

    t0 = time.perf_counter()
    concepts = llm.extract_concepts(question)
    logging.info(f"[1] concept extraction:  {time.perf_counter() - t0:.2f}s  → {concepts}")

    t1 = time.perf_counter()
    edges = learning.retrieve(concepts)
    edges = learning.rerank(question, edges)
    logging.info(f"[2] retrieval + rerank:  {time.perf_counter() - t1:.2f}s  → {len(edges)} edges")

    t2 = time.perf_counter()
    result = llm.reason(question, edges)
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
            # First-person rewrite, symmetric with teach (gated; see /query).
            question = learning.rewrite_first_person(q, "User")
            t = time.perf_counter()
            yield event({"event": "start", "label": "Concept extraction"})
            concepts = llm.extract_concepts(question)
            yield event({"event": "done", "label": "Concept extraction",
                         "detail": ", ".join(concepts) or "—",
                         "seconds": round(time.perf_counter() - t, 2)})

            t = time.perf_counter()
            yield event({"event": "start", "label": "Subgraph retrieval"})
            edges = learning.retrieve(concepts)
            edges = learning.rerank(question, edges)
            yield event({"event": "done", "label": "Subgraph retrieval",
                         "detail": f"{len(edges)} edges",
                         "seconds": round(time.perf_counter() - t, 2)})

            t = time.perf_counter()
            yield event({"event": "start", "label": "Reasoning"})
            result = llm.reason(question, edges)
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


# ── Teach: semantic learning ingestion (DECISIONS.md D17) ────────────────────

@app.post("/teach", response_model=TeachResponse)
def teach_utterance(req: TeachRequest):
    """
    Ingest an utterance into the semantic learned region.

    Runs the full pipeline (intent gate → first-person rewrite → typed extraction)
    and returns a per-stage trace. With dry_run (the default) nothing is written;
    with dry_run=false the triples are persisted into the :LearnedConcept region.
    """
    if not req.utterance.strip():
        raise HTTPException(status_code=400, detail="Utterance must not be empty.")
    return learning.ingest(req)


@app.get("/teach/stream")
def teach_stream(q: str, user: str = "User"):
    """
    Same pipeline as /teach (dry_run=False), but streams per-stage progress as
    Server-Sent Events, mirroring /query/stream: start/done events per stage, then
    a final 'result' event. ingest() runs in a worker thread and reports progress
    through a queue the response generator drains — a sync callback can't yield here.
    """
    def event(obj: dict) -> str:
        return f"data: {json.dumps(obj)}\n\n"

    def gen():
        if not q.strip():
            yield event({"event": "error", "detail": "Utterance must not be empty."})
            return

        events: "queue.Queue[dict | None]" = queue.Queue()

        # ingest() calls this at each stage boundary; translate to SSE start/done events.
        def on_stage(label: str, done: bool, detail: str | None, seconds: float | None):
            evt: dict = {"event": "done" if done else "start", "label": label}
            if done:
                if detail is not None:
                    evt["detail"] = detail
                if seconds is not None:
                    evt["seconds"] = seconds
            events.put(evt)

        def run():
            try:
                resp = learning.ingest(
                    TeachRequest(utterance=q, user=user, dry_run=False), on_stage=on_stage,
                )
                events.put({"event": "result", "result": resp.model_dump()})
            except Exception as e:  # surface failures to the client instead of hanging
                logging.exception("teach_stream failed")
                events.put({"event": "error", "detail": str(e)})
            finally:
                events.put(None)  # sentinel: pipeline finished

        threading.Thread(target=run, daemon=True).start()
        while True:
            evt = events.get()
            if evt is None:
                break
            yield event(evt)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/learned/clear", response_model=ClearLearnedResponse)
def clear_learned_region(user: str = "User"):
    """Delete all learned facts for a user (the :LearnedConcept region). Cannot touch
    canonical :Concept — the UI confirms before calling this (destructive)."""
    return ClearLearnedResponse(deleted=learning.clear_learned(user))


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
