"""
llm.py
Query-side OpenAI calls + shared primitives:
  1. extract_concepts  — identify which concepts to look up in the graph
  2. reason            — answer the question using only the retrieved subgraph facts
Also owns the shared OpenAI client, model names, and the singulariser used by both
the query side (here) and the learning side (learning.py).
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
# Reasoning must hold the grounding line against the model's world-knowledge priors,
# which gpt-4o-mini can't reliably suppress (e.g. "ostriches can't fly"). Use a stronger
# model for that step only; extraction/intent stay on the cheaper mini.
REASON_MODEL = "gpt-4o"
EMBED_MODEL = "text-embedding-3-small"


def embed(texts: list[str]) -> list[list[float]]:
    """Batch-embed strings in a single API call (used to rerank retrieved edges by
    relevance to the question — see learning.rerank)."""
    resp = client.embeddings.create(model=EMBED_MODEL, input=texts)
    return [d.embedding for d in resp.data]

# ── Deterministic node-name normalization ────────────────────────────────────
# Retrieval is exact-name match and ConceptNet names are singular, so both the
# concepts we look up (Ask) and the names we store (Teach) must be singularized —
# the LLM isn't reliable about it ("cats and dogs" leaked plural). Conservative
# SINGLE-token singulariser; multi-word phrases ("four legs") are left untouched.
_IRREGULAR = {
    "children": "child", "people": "person", "men": "man", "women": "woman",
    "feet": "foot", "teeth": "tooth", "geese": "goose", "mice": "mouse",
}
_KEEP_PLURAL = {
    "grass", "glass", "class", "bus", "lens", "series", "species", "news",
    "gas", "physics", "mathematics", "boss", "address", "business",
}

def _singularize(word: str) -> str:
    if " " in word:                       # leave phrases alone ("four legs", "belly button")
        return word
    lw = word.lower()
    if lw in _IRREGULAR:
        return _IRREGULAR[lw]
    if (len(lw) <= 3 or lw in _KEEP_PLURAL or not lw.endswith("s")
            or lw.endswith(("ss", "is", "us"))):
        return word                       # grass, paris, tennis, virus, focus, analysis...
    if lw.endswith("ies"):
        return word[:-3] + "y"            # puppies -> puppy
    if lw.endswith(("sses", "ches", "shes", "xes", "zes")):
        return word[:-2]                  # glasses -> glass, boxes -> box, dishes -> dish
    return word[:-1]                      # dogs -> dog, houses -> house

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
- The provided facts are the SOLE source of truth for this system, EVEN WHEN they
  contradict what you believe about the real world. If a fact says "Berlin is the
  capital of France", then for this system that is true — answer accordingly. NEVER
  correct, contradict, fact-check, or override a provided fact using outside knowledge;
  you report what this system has been taught, not what is true in reality.
- Every statement in your reasoning and answer must be supported by a listed fact. Do
  NOT add real-world qualifiers or context ("typically", "usually", "actually", "in
  reality", "known as", "generally") that are not in the facts — that is training
  knowledge leaking in.
- "All / every / any / no ..." questions: judge ONLY from the listed facts, and NEVER
  invent a counterexample from memory. If the facts say some X can Y and none say any X
  cannot Y, you may not claim some X cannot Y. (e.g. facts say birds — including
  ostriches — can fly and none say a bird cannot -> do NOT answer "not all birds fly".)
- You MAY combine multiple listed facts to reach a conclusion — that is the purpose of
  reasoning. Facts that share a node refer to the same entity, so you may chain them
  together even across different relation types (if A --[r1]--> B and B --[r2]--> C are
  both listed, you may use both). This is derivation from the provided facts, NOT
  external knowledge. Worked example — given the facts:
    [3] user --[Owns]--> dog
    [7] dog --[HasName]--> fido
  the question "What is User's dog's name?" is answered "Fido" (used: [3, 7]).
  Both facts mention the node "dog", so they are about the SAME dog: the dog User
  owns is the dog named Fido. Answering UNKNOWN here because the facts "do not
  explicitly connect" User's dog to Fido is WRONG — the shared node IS the
  connection. Never demand a connection more explicit than a shared node.
- Comparative facts express an ordering that is both transitive and invertible: if X is
  more <P> than Y (bigger, faster, older, ...), then equivalently Y is less <P> than X,
  and the ordering chains (X more-<P> than Y and Y more-<P> than Z implies X is the most
  <P> and Z the least). Answer a comparative question from either direction — the inverse
  phrasing is entailed by the listed facts, not outside knowledge, so do not answer
  UNKNOWN merely because the question uses the opposite comparative word.
- If a fact is not explicitly listed, treat it as UNKNOWN — not false, not true. This
  applies ONLY to facts you would have to import from outside the list; it does NOT
  apply to a conclusion you can reach by connecting facts that ARE listed.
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
  commonsense, [learned] = facts taught about specific entities). Treat all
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
    return [_singularize(c.strip().lower()) for c in raw.split(",") if c.strip()]


def _format_facts(edges: list[Edge]) -> str:
    """Numbered fact lines for the reasoning prompt. Property-first: a learned edge's
    natural-language `fact` is shown verbatim; a ConceptNet edge falls back to its
    triple. Sources are tagged only when facts span more than one region."""
    if not edges:
        return "(no relevant facts found in the graph)"
    multi_source = len({e.source for e in edges}) > 1
    lines = []
    for i, e in enumerate(edges):
        # Always show the triple so shared nodes reveal how facts CONNECT (e.g.
        # user->dog and dog->fido share "dog", so the dog IS the user's dog).
        # Append the natural-language fact for learned edges — it carries nuance the
        # typed relation may lose. Fact-string-only rendering hid the connectivity.
        triple = f"{e.start} --[{e.relation}]--> {e.end}"
        body = f'{triple}  ("{e.fact}")' if e.fact else triple
        w = f"  [w={e.weight:.2f}]" if e.weight is not None else ""
        src = f"  [{e.source}]" if multi_source else ""
        lines.append(f"  [{i}] {body}{w}{src}")
    return "\n".join(lines)


def reason(question: str, edges: list[Edge]) -> dict:
    """
    Call the LLM to answer the question using only the provided subgraph edges.
    Returns a dict with keys: verdict, reasoning, answer.
    """
    # Pin learned facts (weightless but high-value) so ConceptNet's volume can't crowd
    # them out of the fact cap; fill the remainder with top-weighted ConceptNet
    # (see DECISIONS.md D17 / LEARNING_PLAN E2). Numbered so the LLM can cite what it used.
    learned = [e for e in edges if e.source != "conceptnet"]
    canonical = sorted((e for e in edges if e.source == "conceptnet"),
                       key=lambda e: e.weight if e.weight is not None else 0.0, reverse=True)
    sent = learned + canonical[: max(0, 120 - len(learned))]
    facts = _format_facts(sent)

    resp = client.chat.completions.create(
        model=REASON_MODEL,
        messages=[
            {"role": "system", "content": REASON_PROMPT},
            {"role": "user", "content": f"Question: {question}\n\nKnowledge graph facts:\n{facts}"},
        ],
        temperature=0,
        seed=0,  # best-effort determinism: same question + facts -> same answer across runs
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
