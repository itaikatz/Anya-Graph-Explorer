"""
load_seed.py
Load the bundled CSV seed (start, relation, end, weight) into Neo4j, recreating
the :Concept graph. This is the quick path — no ConceptNet download needed.

Run once against a fresh, empty Neo4j:
    python scripts/load_seed.py [--seed seed/conceptnet_wordbank.csv]
"""

import os
import csv
import sys
import argparse
from pathlib import Path
from dotenv import load_dotenv
from neo4j import GraphDatabase

load_dotenv(Path(__file__).parent.parent / ".env", override=True)

DEFAULT_SEED = Path(__file__).parent.parent / "seed" / "conceptnet_wordbank.csv"
BATCH_SIZE = 500


def create_nodes(tx, names: list[str]):
    tx.run("UNWIND $names AS name MERGE (:Concept {name: name})", names=names)


def create_edges(tx, batch: list[dict]):
    for item in batch:
        # relation comes from our own export (ConceptNet relation types, e.g.
        # RelatedTo / IsA) — safe to inline as a Cypher relationship type.
        tx.run(
            f"""
            MATCH (a:Concept {{name: $start}})
            MATCH (b:Concept {{name: $end}})
            MERGE (a)-[r:{item['relation']}]->(b)
            SET r.weight = $weight
            """,
            start=item["start"], end=item["end"], weight=item["weight"],
        )


def main(seed: Path):
    if not seed.exists():
        sys.exit(f"Seed file not found: {seed}")

    with open(seed, encoding="utf-8") as f:
        edges = [
            {
                "start": r["start"],
                "relation": r["relation"],
                "end": r["end"],
                "weight": float(r["weight"]) if r["weight"] not in (None, "") else None,
            }
            for r in csv.DictReader(f)
        ]

    driver = GraphDatabase.driver(
        os.getenv("NEO4J_URI"),
        auth=(os.getenv("NEO4J_USER"), os.getenv("NEO4J_PASSWORD")),
    )
    driver.verify_connectivity()

    names = list({e["start"] for e in edges} | {e["end"] for e in edges})
    with driver.session() as session:
        session.run("CREATE INDEX concept_name IF NOT EXISTS FOR (c:Concept) ON (c.name)")
        print(f"Creating {len(names):,} nodes...")
        for i in range(0, len(names), BATCH_SIZE):
            session.execute_write(create_nodes, names[i:i + BATCH_SIZE])
        print(f"Creating {len(edges):,} edges...")
        for i in range(0, len(edges), BATCH_SIZE):
            session.execute_write(create_edges, edges[i:i + BATCH_SIZE])
            sys.stdout.write(f"\r  {min(i + BATCH_SIZE, len(edges)):,}/{len(edges):,}")
            sys.stdout.flush()

    driver.close()
    print("\nDone. Graph loaded from seed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Load the CSV seed into Neo4j.")
    parser.add_argument("--seed", type=Path, default=DEFAULT_SEED)
    args = parser.parse_args()
    main(args.seed)
