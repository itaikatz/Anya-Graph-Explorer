"""
test_query.py
Sample query test suite for the /query endpoint.

Run with (from project root):
    pytest scripts/test_query.py -v

Each test sends a real request to a locally running server and asserts on the
structure of the response. Tests do NOT mock the DB or LLM — they verify
end-to-end behaviour against the live Neo4j instance.

Start the server before running:
    uvicorn main:app --reload
"""

import pytest
import httpx

BASE_URL = "http://localhost:8000"


def post_query(question: str) -> dict:
    resp = httpx.post(f"{BASE_URL}/query", json={"question": question}, timeout=30)
    resp.raise_for_status()
    return resp.json()


# ── Response shape helpers ─────────────────────────────────────────────────────

def assert_shape(data: dict):
    """Every /query response must have these fields."""
    assert "concepts" in data
    assert "subgraph_edge_count" in data
    assert "verdict" in data
    assert "reasoning" in data
    assert "answer" in data
    assert "subgraph_edges" in data
    assert isinstance(data["concepts"], list)
    assert isinstance(data["subgraph_edge_count"], int)
    assert isinstance(data["subgraph_edges"], list)
    assert isinstance(data["answer"], str) and data["answer"]


# ── Tests ──────────────────────────────────────────────────────────────────────

def test_dog_is_animal():
    """Simple IsA lookup — expect TRUE with dog and animal in concepts."""
    data = post_query("Is a dog an animal?")
    assert_shape(data)
    assert "dog" in data["concepts"]
    assert data["verdict"] == "TRUE"
    assert data["subgraph_edge_count"] > 0


# TODO: add more test cases below as the suite grows
# def test_corgi_is_animal():       # multi-hop: corgi → dog → animal
# def test_can_all_birds_fly():     # induction / PARTIAL expected
# def test_what_can_dogs_do():      # open-ended, verdict should be null
# def test_unknown_concept():       # concept not in graph → UNKNOWN
# def test_empty_question():        # should return 400
