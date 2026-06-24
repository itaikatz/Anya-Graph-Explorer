"""
build_graph.py
Reads all 680 wordbank words, queries ConceptNet (local SQLite),
and loads nodes + edges into Neo4j using MERGE so shared concepts
(e.g. "four legs") collapse into a single node.

Then does a second pass: for every node now in the graph (primary +
derived), adds any ConceptNet edge where both endpoints already exist.
This fills in missing derived→derived and derived→primary connections
(e.g. penguin RelatedTo flightless).

Usage:
    python build_graph.py [--sqlite PATH] [--wordbank PATH]
                          [--min-weight-primary W] [--min-weight-secondary W]
                          [--dry-run]

Both paths default to their locations relative to the anya/ directory.
Use --dry-run to count the nodes/edges each pass would add WITHOUT writing to
Neo4j — useful for tuning the weight thresholds. A dry run needs no DB connection.
"""

import csv
import re
import sqlite3
import os
import sys
import argparse
from pathlib import Path
from dotenv import load_dotenv
from neo4j import GraphDatabase

load_dotenv(Path(__file__).parent.parent / '.env', override=True)

NEO4J_URI      = os.getenv('NEO4J_URI')
NEO4J_USER     = os.getenv('NEO4J_USER')
NEO4J_PASSWORD = os.getenv('NEO4J_PASSWORD')

# Defaults resolve relative to the anya/ directory (two levels above scripts/)
ANYA_DIR         = Path(__file__).parents[2]
DEFAULT_SQLITE   = ANYA_DIR / 'conceptnet_en.db'
DEFAULT_WORDBANK = ANYA_DIR / 'wordbank_item_data.csv'
MIN_WEIGHT       = 1.1
BATCH_SIZE       = 500


def normalize_word(word: str) -> str:
    word = word.strip()
    word = re.sub(r'\*', '', word)
    word = re.sub(r'\s*\(.*?\)', '', word)
    word = word.strip().lower()
    word = re.sub(r'\s+', '_', word)
    return word


def uri_to_name(uri: str) -> str:
    parts = uri.rstrip('/').split('/')
    return parts[3].replace('_', ' ')


def fetch_edges(concept: str, db_path: Path, min_weight: float) -> list[dict]:
    """Fetch ConceptNet edges for a concept slug (underscored) or display name (spaced)."""
    slug = concept.replace(' ', '_')
    target = f'/c/en/{slug}'
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    cur = con.cursor()
    cur.execute("""
        SELECT rel, start_uri, end_uri, weight FROM edges
        WHERE (start_uri = ? OR end_uri = ?) AND weight >= ?
    """, (target, target, min_weight))
    rows = [dict(r) for r in cur.fetchall()]
    con.close()
    return [
        {'rel': r['rel'], 'start': uri_to_name(r['start_uri']),
         'end': uri_to_name(r['end_uri']), 'weight': r['weight']}
        for r in rows
    ]


def create_nodes(tx, names: list[str]):
    tx.run("UNWIND $names AS name MERGE (:Concept {name: name})", names=names)


def create_edges(tx, batch: list[dict]):
    for item in batch:
        rel_type = item['rel']
        tx.run(
            f"""
            MATCH (a:Concept {{name: $start}})
            MATCH (b:Concept {{name: $end}})
            MERGE (a)-[r:{rel_type}]->(b)
            ON CREATE SET r.weight = $weight
            ON MATCH SET r.weight = CASE WHEN r.weight < $weight
                                    THEN $weight ELSE r.weight END
            """,
            start=item['start'], end=item['end'], weight=item['weight']
        )


def load_into_neo4j(driver, all_edges: list[dict], existing_nodes: set = None):
    """Two-pass load: create any new nodes first, then merge edges."""
    with driver.session() as session:
        if existing_nodes is None:
            # First pass: create index + all unique nodes
            session.run("CREATE INDEX concept_name IF NOT EXISTS FOR (c:Concept) ON (c.name)")
            all_names = list({e['start'] for e in all_edges} | {e['end'] for e in all_edges})
            print(f"\nCreating {len(all_names):,} unique concept nodes...")
            for i in range(0, len(all_names), BATCH_SIZE):
                session.execute_write(create_nodes, all_names[i:i+BATCH_SIZE])
            print("Nodes done.")
        # Always: merge edges
        print(f"Creating {len(all_edges):,} edges...")
        for i in range(0, len(all_edges), BATCH_SIZE):
            batch = all_edges[i:i+BATCH_SIZE]
            session.execute_write(create_edges, batch)
            pct = (i + len(batch)) / len(all_edges) * 100
            sys.stdout.write(f"\r  {i+len(batch):,}/{len(all_edges):,} ({pct:.0f}%)...")
            sys.stdout.flush()
        print()


def main(sqlite_path: Path, wordbank_path: Path,
         weight_primary: float, weight_secondary: float, dry_run: bool):
    # A dry run only counts — it never touches Neo4j, so skip the connection.
    driver = None if dry_run else GraphDatabase.driver(
        NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD))

    # Fail fast on connection/auth problems before the long SQLite passes,
    # since the driver otherwise only connects lazily on the first write.
    if not dry_run:
        try:
            driver.verify_connectivity()
        except Exception as e:
            sys.exit(
                f"Error: cannot reach Neo4j at {NEO4J_URI} as {NEO4J_USER}: {e}\n"
                "Is the DBMS started in Neo4j Desktop and the .env password correct?"
            )

    # ── Pass 1: primary words ───────────────────────────────────────────────
    with open(wordbank_path, encoding='utf-8') as f:
        wordbank_rows = list(csv.DictReader(f))
    words = [normalize_word(r['item_definition']) for r in wordbank_rows]
    print(f"Loaded {len(words)} words from Wordbank.")

    all_edges = []
    skipped = []
    for i, word in enumerate(words):
        edges = fetch_edges(word, sqlite_path, weight_primary)
        if not edges:
            skipped.append(word)
            continue
        all_edges.extend(edges)
        sys.stdout.write(f"\r  Queried {i+1}/{len(words)} words — {len(all_edges)} edges so far...")
        sys.stdout.flush()

    # Unique node names and edge keys reflect what MERGE will actually create.
    pass1_nodes = {e['start'] for e in all_edges} | {e['end'] for e in all_edges}
    pass1_edge_keys = {(e['start'], e['rel'], e['end']) for e in all_edges}
    print(f"\nPass 1 (weight >= {weight_primary}): "
          f"{len(words) - len(skipped)}/{len(words)} words matched — "
          f"{len(pass1_nodes):,} unique nodes, {len(pass1_edge_keys):,} unique edges "
          f"({len(all_edges):,} raw).")
    if skipped:
        print(f"  Words with no ConceptNet edges ({len(skipped)}): "
              f"{', '.join(skipped[:10])}{'...' if len(skipped) > 10 else ''}")

    if not dry_run:
        load_into_neo4j(driver, all_edges)

    # ── Pass 2: enrich derived nodes ────────────────────────────────────────
    print("\n-- Pass 2: enriching derived nodes --")
    # Pass 2 connects nodes that already exist after pass 1. In a dry run that
    # set is derived in memory; otherwise it is read back from Neo4j.
    if dry_run:
        all_nodes = pass1_nodes
    else:
        with driver.session() as s:
            result = s.run("MATCH (c:Concept) RETURN c.name AS name")
            all_nodes = {r['name'] for r in result}
    print(f"{len(all_nodes):,} nodes in graph after pass 1")

    enrich_edges = []
    node_list = sorted(all_nodes)
    for i, node in enumerate(node_list):
        for e in fetch_edges(node, sqlite_path, weight_secondary):
            if e['start'] in all_nodes and e['end'] in all_nodes:
                enrich_edges.append(e)
        if (i + 1) % 500 == 0 or (i + 1) == len(node_list):
            sys.stdout.write(
                f"\r  Queried {i+1:,}/{len(node_list):,} nodes — "
                f"{len(enrich_edges):,} edges to add..."
            )
            sys.stdout.flush()

    pass2_edge_keys = {(e['start'], e['rel'], e['end']) for e in enrich_edges}
    net_new = pass2_edge_keys - pass1_edge_keys
    print(f"\nPass 2 (weight >= {weight_secondary}): "
          f"{len(pass2_edge_keys):,} unique edges between existing nodes, "
          f"{len(net_new):,} net-new (not already added in pass 1). "
          f"Pass 2 adds no new nodes.")

    if dry_run:
        total_edges = len(pass1_edge_keys | pass2_edge_keys)
        print(f"\n[DRY RUN] Nothing written. If committed: "
              f"{len(pass1_nodes):,} nodes and {total_edges:,} edges total.")
        return

    load_into_neo4j(driver, enrich_edges, existing_nodes=all_nodes)
    driver.close()
    print("Done. Neo4j graph built and enriched successfully.")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(
        description='Build the Neo4j ConceptNet graph from a SQLite ConceptNet export.'
    )
    parser.add_argument(
        '--sqlite', type=Path, default=DEFAULT_SQLITE,
        help=f'Path to the ConceptNet SQLite file (default: {DEFAULT_SQLITE})',
    )
    parser.add_argument(
        '--wordbank', type=Path, default=DEFAULT_WORDBANK,
        help=f'Path to the WordBank item CSV (default: {DEFAULT_WORDBANK})',
    )
    parser.add_argument(
        '--min-weight-primary', type=float, default=MIN_WEIGHT,
        help=f'Minimum ConceptNet weight for pass 1 / primary words (default: {MIN_WEIGHT})',
    )
    parser.add_argument(
        '--min-weight-secondary', type=float, default=None,
        help='Minimum ConceptNet weight for pass 2 / enrichment (default: same as primary)',
    )
    parser.add_argument(
        '--dry-run', action='store_true',
        help='Count the nodes/edges each pass would add without writing to Neo4j (no DB connection needed)',
    )
    args = parser.parse_args()

    # Pass 2 reuses the primary threshold unless a secondary one is given.
    weight_secondary = (
        args.min_weight_secondary if args.min_weight_secondary is not None
        else args.min_weight_primary
    )

    for path, label in [(args.sqlite, 'SQLite file'), (args.wordbank, 'WordBank CSV')]:
        if not path.exists():
            sys.exit(f'Error: {label} not found: {path}')

    main(args.sqlite, args.wordbank,
         args.min_weight_primary, weight_secondary, args.dry_run)
