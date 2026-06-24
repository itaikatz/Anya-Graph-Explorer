"""
graph.py
Neo4j connection and all Cypher queries.

The driver is initialised once at import time from environment variables.
Switching from local Docker to AuraDB only requires changing NEO4J_URI in .env.
"""

import os
import time
import logging
from dotenv import load_dotenv
from pathlib import Path
from neo4j import GraphDatabase

from backend.models import Edge

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s")

load_dotenv(Path(__file__).parent.parent / ".env", override=True)

driver = GraphDatabase.driver(
    os.getenv("NEO4J_URI"),
    auth=(os.getenv("NEO4J_USER"), os.getenv("NEO4J_PASSWORD")),
    keep_alive=True,  # prevents Docker/OS from dropping idle TCP connections
)


def fetch_subgraph(concepts: list[str]) -> list[Edge]:
    """
    Pull a weighted subgraph around the given concepts using three passes:
      1. Direct edges (1-hop) from/to each concept, ordered by weight
      2. Two-hop paths through intermediate nodes
      3. Transitive IsA chains up to 4 hops (for taxonomy: corgi→dog→animal)
    """
    edges: dict[tuple, float | None] = {}

    with driver.session() as session:
        for concept in concepts:

            t0 = time.perf_counter()
            rows = session.run(
                """
                MATCH (a:Concept {name: $name})-[r]-(b:Concept)
                RETURN a.name AS start_name, type(r) AS rel,
                       b.name AS end_name, r.weight AS weight,
                       startNode(r).name AS src
                ORDER BY r.weight DESC
                LIMIT 150
                """,
                name=concept,
            )
            for row in rows:
                if row["src"] == row["start_name"]:
                    key = (row["start_name"], row["rel"], row["end_name"])
                else:
                    key = (row["end_name"], row["rel"], row["start_name"])
                edges[key] = row["weight"]
            logging.info(f"  [{concept}] pass1 direct:    {time.perf_counter()-t0:.2f}s")

            t1 = time.perf_counter()
            rows2 = session.run(
                """
                MATCH (a:Concept {name: $name})-[r1]->(mid)-[r2]->(b)
                RETURN a.name AS s1, type(r1) AS r1t, mid.name AS mid_name,
                       type(r2) AS r2t, b.name AS e2,
                       r1.weight AS w1, r2.weight AS w2
                ORDER BY r1.weight DESC, r2.weight DESC
                LIMIT 80
                """,
                name=concept,
            )
            for row in rows2:
                edges.setdefault((row["s1"],       row["r1t"], row["mid_name"]), row["w1"])
                edges.setdefault((row["mid_name"], row["r2t"], row["e2"]),       row["w2"])
            logging.info(f"  [{concept}] pass2 two-hop:  {time.perf_counter()-t1:.2f}s")

            t2 = time.perf_counter()
            rows3 = session.run(
                """
                MATCH (a:Concept {name: $name})-[:IsA*1..4]->(b)
                RETURN a.name AS start_name, b.name AS end_name
                LIMIT 30
                """,
                name=concept,
            )
            for row in rows3:
                edges.setdefault((row["start_name"], "IsA*", row["end_name"]), None)
            logging.info(f"  [{concept}] pass3 isa:      {time.perf_counter()-t2:.2f}s")

    return [
        Edge(start=s, relation=r, end=e, weight=w)
        for (s, r, e), w in edges.items()
    ]


# ── Direct graph browsing (powers /explore/*, no LLM involved) ───────────────

def search_concepts(query: str, limit: int = 20) -> list[str]:
    """Find concept names containing the query string (names are stored lowercase)."""
    with driver.session() as session:
        rows = session.run(
            """
            MATCH (c:Concept)
            WHERE c.name CONTAINS $q
            RETURN c.name AS name
            ORDER BY size(c.name), c.name
            LIMIT $limit
            """,
            q=query.lower(), limit=limit,
        )
        return [row["name"] for row in rows]


def node_neighborhood(name: str, limit: int = 150) -> tuple[bool, list[Edge]]:
    """Return (node_exists, direct neighbour edges) for a concept, top by weight."""
    with driver.session() as session:
        rows = session.run(
            """
            MATCH (a:Concept {name: $name})
            OPTIONAL MATCH (a)-[r]-(b:Concept)
            RETURN a.name AS start_name, type(r) AS rel, b.name AS end_name,
                   r.weight AS weight, startNode(r).name AS src
            ORDER BY r.weight DESC
            LIMIT $limit
            """,
            name=name.lower(), limit=limit,
        ).data()

    if not rows:
        return False, []  # node does not exist

    edges = []
    for row in rows:
        if row["rel"] is None:
            continue  # node exists but has no neighbours
        # Normalise to (source → target) using the relationship's real direction.
        if row["src"] == row["start_name"]:
            edges.append(Edge(start=row["start_name"], relation=row["rel"],
                              end=row["end_name"], weight=row["weight"]))
        else:
            edges.append(Edge(start=row["end_name"], relation=row["rel"],
                              end=row["start_name"], weight=row["weight"]))
    return True, edges


def shortest_path(from_node: str, to_node: str, max_hops: int = 6) -> tuple[bool, list[Edge]]:
    """Return (found, edges) for the shortest undirected path between two concepts."""
    with driver.session() as session:
        record = session.run(
            # Endpoints are inlined into shortestPath (rather than matched
            # separately) to avoid a cartesian-product plan. max_hops is inlined
            # because variable-length bounds can't be parameters; int() guards it.
            f"""
            MATCH p = shortestPath(
                (a:Concept {{name: $from_node}})-[*..{int(max_hops)}]-(b:Concept {{name: $to_node}})
            )
            RETURN p
            """,
            from_node=from_node.lower(), to_node=to_node.lower(),
        ).single()

    if record is None:
        return False, []  # missing node(s) or no path within max_hops

    edges = [
        Edge(start=rel.start_node["name"], relation=rel.type,
             end=rel.end_node["name"], weight=rel.get("weight"))
        for rel in record["p"].relationships
    ]
    return True, edges
