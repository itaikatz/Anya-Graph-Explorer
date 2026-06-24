"""
models.py
Pydantic schemas for all API request and response bodies.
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
    # Which knowledge region this fact came from. "conceptnet" today; "graphiti"
    # once a temporal/learned region is fused in (see DECISIONS.md D4).
    source: str = "conceptnet"
    # True if the reasoning LLM cited this fact in its answer (see DECISIONS.md D15).
    used: bool = False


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
