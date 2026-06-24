"""
export_seed.py
Dump the built :Concept graph from Neo4j to a compact CSV seed
(start, relation, end, weight). This lets the repo ship a small, loadable
dataset so cloners don't need the full ~1.2 GB ConceptNet SQLite.

Run once after building/updating the graph:
    python scripts/export_seed.py [--out seed/conceptnet_wordbank.csv]
"""

import os
import csv
import argparse
from pathlib import Path
from dotenv import load_dotenv
from neo4j import GraphDatabase

load_dotenv(Path(__file__).parent.parent / ".env", override=True)

DEFAULT_OUT = Path(__file__).parent.parent / "seed" / "conceptnet_wordbank.csv"


def main(out: Path):
    driver = GraphDatabase.driver(
        os.getenv("NEO4J_URI"),
        auth=(os.getenv("NEO4J_USER"), os.getenv("NEO4J_PASSWORD")),
    )
    out.parent.mkdir(parents=True, exist_ok=True)

    with driver.session() as session, open(out, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["start", "relation", "end", "weight"])
        rows = session.run(
            "MATCH (a:Concept)-[r]->(b:Concept) "
            "RETURN a.name AS start, type(r) AS relation, b.name AS end, r.weight AS weight"
        )
        n = 0
        for row in rows:
            writer.writerow([row["start"], row["relation"], row["end"], row["weight"]])
            n += 1

    driver.close()
    print(f"Exported {n:,} edges to {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Export the Neo4j graph to a CSV seed.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    main(args.out)
