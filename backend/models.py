"""
models.py
Core Pydantic schemas for the query + explore API. The /teach + /learned/clear
models live in learning.py alongside the rest of the learning subsystem.
"""

from typing import Literal
from pydantic import BaseModel


class QueryRequest(BaseModel):
    question: str


class Edge(BaseModel):
    start: str
    relation: str
    end: str
    weight: float | None
    # Which knowledge region this fact came from. "conceptnet" (canonical) or
    # "learned" (semantic learned region); "episodic" later.
    source: str = "conceptnet"
    # Property-first: a learned edge's natural-language fact (the primary record used
    # for reasoning). None for canonical ConceptNet edges (rendered as triples).
    fact: str | None = None
    # True if the reasoning LLM cited this fact in its answer (see DECISIONS.md D15).
    used: bool = False
    # Cosine similarity of this fact to the question, set by the rerank step.
    # Only populated on the /query path (Ask); None for explore views and learned edges.
    similarity: float | None = None


class QueryResponse(BaseModel):
    concepts: list[str]
    subgraph_edge_count: int
    verdict: Literal["TRUE", "FALSE", "UNKNOWN", "PARTIAL"] | None
    reasoning: str | None
    answer: str
    subgraph_edges: list[Edge]


# ── /explore/* responses (direct graph browsing, no LLM) ─────────────────────

class NodeSearchResponse(BaseModel):
    query: str
    matches: list[str]


class NeighborhoodResponse(BaseModel):
    node: str
    edges: list[Edge]


class PathResponse(BaseModel):
    from_node: str
    to_node: str
    found: bool
    edges: list[Edge]
