"""
run_query.py
Send a natural language question to the running API and pretty-print the response.

Usage:
    python scripts/run_query.py "Is a dog an animal?"
"""

import sys
import json
import httpx

BASE_URL = "http://localhost:8000"


def main():
    if len(sys.argv) < 2:
        print("Usage: python scripts/run_query.py \"<question>\"")
        sys.exit(1)

    question = sys.argv[1]
    print(f"\nQuestion: {question}\n")

    resp = httpx.post(f"{BASE_URL}/query", json={"question": question}, timeout=30)
    resp.raise_for_status()

    data = resp.json()
    summary = {
        "concepts":            data["concepts"],
        "subgraph_edge_count": data["subgraph_edge_count"],
        "verdict":             data["verdict"],
        "reasoning":           data["reasoning"],
        "answer":              data["answer"],
    }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
