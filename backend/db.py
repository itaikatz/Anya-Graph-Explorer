"""
db.py
The Neo4j driver, initialised once at import time from environment variables.
Shared by the canonical ConceptNet queries (graph.py) and the learning subsystem
(learning.py). Switching from local Docker to AuraDB only requires changing
NEO4J_URI in .env.
"""

import os
import logging
from dotenv import load_dotenv
from pathlib import Path
from neo4j import GraphDatabase

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s")

load_dotenv(Path(__file__).parent.parent / ".env", override=True)

driver = GraphDatabase.driver(
    os.getenv("NEO4J_URI"),
    auth=(os.getenv("NEO4J_USER"), os.getenv("NEO4J_PASSWORD")),
    keep_alive=True,  # prevents Docker/OS from dropping idle TCP connections
)
