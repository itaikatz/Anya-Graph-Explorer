"""
explorer.py
Pluggable subgraph exploration strategies.

All strategies implement the ExplorationStrategy interface: given a list of
concept names, return a list of Edge objects. The route in main.py always
calls strategy.get_subgraph() and never knows which strategy is in use.

Current strategies:
  MultiHopStrategy  — default; hardcoded 1/2/3-hop Cypher traversal (see graph.py)
"""

from abc import ABC, abstractmethod
from backend.models import Edge
from backend import graph


class ExplorationStrategy(ABC):
    @abstractmethod
    def get_subgraph(self, concepts: list[str]) -> list[Edge]:
        """Return edges relevant to the given concepts."""
        ...


class MultiHopStrategy(ExplorationStrategy):
    """
    Retrieves the subgraph via three Cypher passes:
      - 1-hop direct edges (top 150 by weight)
      - 2-hop paths through intermediate nodes (top 80)
      - Transitive IsA chains up to 4 hops (top 30)

    This is the default strategy, ported from experiment2/query_graph.py.
    """

    def get_subgraph(self, concepts: list[str]) -> list[Edge]:
        return graph.fetch_subgraph(concepts)


# The default strategy used by the /query route
default_strategy: ExplorationStrategy = MultiHopStrategy()
