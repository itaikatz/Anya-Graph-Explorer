"""
llm.py
OpenAI calls for the two LLM steps in the query pipeline:
  1. extract_concepts  — identify which concepts to look up in the graph
  2. reason            — answer the question using only the retrieved subgraph facts
"""

import os
import json
from dotenv import load_dotenv
from pathlib import Path
from openai import OpenAI

from backend.models import Edge

load_dotenv(Path(__file__).parent.parent / ".env", override=True)

client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

MODEL = "gpt-4o-mini"

# ── Prompts ────────────────────────────────────────────────────────────────────

EXTRACT_PROMPT = """
You are a concept extractor. Given a natural language question, return the key
concepts that should be looked up in a knowledge graph. Return ONLY a
comma-separated list of lowercase concept names (as they might appear in
ConceptNet, e.g. "dog", "four legs", "belly button"). No explanation.

Examples:
Q: Is a corgi an animal?
A: corgi, animal

Q: Can all birds fly?
A: bird, fly

Q: What do dogs and cats have in common?
A: dog, cat

Q: Where are dogs found?
A: dog
""".strip()

REASON_PROMPT = """
You are a knowledge graph reasoning engine. You will be given:
  1. A natural language question.
  2. A subgraph of facts extracted from a ConceptNet knowledge graph.

Your job is to reason over the facts and answer the question.

STRICT RULES — these override everything else:
- Use ONLY the facts listed below. Do NOT use any external or training knowledge.
- If a fact is not explicitly listed, treat it as UNKNOWN — not false, not true.
- A missing edge means "not in this database", NOT "the relationship doesn't exist".
- Never cite a specific example unless that concept and relationship appear
  explicitly in the provided facts.
- If the facts are insufficient to answer, say UNKNOWN and explain what is missing.

Each fact is prefixed with an integer index like [12]. These indices are internal
identifiers used ONLY to fill the "used" field below — never write an index number
in "reasoning" or "answer".

You MUST respond with valid JSON matching this schema exactly:
{
  "verdict": "TRUE" | "FALSE" | "UNKNOWN" | "PARTIAL" | null,
  "reasoning": "<1 sentence justifying the answer by citing the specific fact(s) by their content, e.g. 'dog HasA four legs'; do not restate the answer or use index numbers>",
  "answer": "<natural language answer to the question>",
  "used": [<integer indices of EVERY fact your answer draws on; for an open-ended
            summary this is normally many facts, not an empty list; [] only if the
            facts were genuinely insufficient to answer>]
}

Notes:
- IsA* means a transitive IsA chain (e.g. corgi IsA* animal = corgi→dog→animal).
- PARTIAL means the facts explicitly support "some but not all".
- For open-ended questions (e.g. "What can X do?" or "Tell me about X"), set
  verdict to null and write a short natural-language paragraph drawn only from the
  provided facts. The "answer" field is ALWAYS a single string, never a list/array.
  List in "used" the index of every fact your paragraph draws on (usually several).
- A fact may carry a source tag in brackets (e.g. [conceptnet] = general
  commonsense, [graphiti] = facts learned about specific entities). Treat all
  provided facts as equally valid grounding regardless of their source.
""".strip()

# ── Functions ──────────────────────────────────────────────────────────────────

def extract_concepts(question: str) -> list[str]:
    """Call the LLM to pull key concept names out of a natural language question."""
    resp = client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": EXTRACT_PROMPT},
            {"role": "user",   "content": question},
        ],
        temperature=0,
    )
    raw = resp.choices[0].message.content.strip()
    return [c.strip().lower() for c in raw.split(",") if c.strip()]


def reason(question: str, edges: list[Edge]) -> dict:
    """
    Call the LLM to answer the question using only the provided subgraph edges.
    Returns a dict with keys: verdict, reasoning, answer.
    """
    # Send the top 120 facts by weight, numbered so the LLM can cite which it used.
    sent = sorted(edges, key=lambda e: e.weight if e.weight is not None else 0.0,
                  reverse=True)[:120]
    if not sent:
        facts = "(no relevant facts found in the graph)"
    else:
        # Only tag sources when facts span more than one region, to keep the
        # common single-source (ConceptNet) case clean.
        multi_source = len({e.source for e in sent}) > 1
        lines = []
        for i, e in enumerate(sent):
            w = f"  [w={e.weight:.2f}]" if e.weight is not None else ""
            src = f"  [{e.source}]" if multi_source else ""
            lines.append(f"  [{i}] {e.start} --[{e.relation}]--> {e.end}{w}{src}")
        facts = "\n".join(lines)

    resp = client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": REASON_PROMPT},
            {"role": "user", "content": f"Question: {question}\n\nKnowledge graph facts:\n{facts}"},
        ],
        temperature=0.2,
        response_format={"type": "json_object"},
    )
    result = json.loads(resp.choices[0].message.content)
    # Defensive: the model occasionally returns a list for open-ended answers,
    # but the schema (and UI) expect a single string — flatten it into a paragraph.
    if isinstance(result.get("answer"), list):
        result["answer"] = " ".join(str(x) for x in result["answer"])

    # Map the cited indices back to edge keys ("start|relation|end") so callers
    # can flag which edges the LLM actually used (see DECISIONS.md D15).
    used_keys = []
    for i in result.get("used", []) or []:
        if isinstance(i, int) and 0 <= i < len(sent):
            e = sent[i]
            used_keys.append(f"{e.start}|{e.relation}|{e.end}")
    result["used_keys"] = used_keys
    return result
