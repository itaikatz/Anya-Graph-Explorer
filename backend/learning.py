"""
learning.py
The learning subsystem — everything for teaching the system new facts and retrieving
them, kept separate from the core ConceptNet query pipeline.

Contains:
  - request/response models for /teach and /learned/clear
  - the extraction front-end (intent gate, first-person rewrite, typed extraction)
  - the learned-region store (:LearnedConcept / :LEARNED_REL) + retrieval + clear
  - FusedStrategy (canonical ConceptNet + learned; the default /query strategy)
  - ingest() — the /teach orchestrator

Dependencies point one way: learning imports core (db, models, llm, explorer, graph);
core never imports learning.
"""

import re
import json
import math
import time
from typing import Callable
from pydantic import BaseModel

from backend.db import driver
from backend.models import Edge
from backend.llm import client, MODEL, _singularize, embed
from backend import graph


# ── Models (/teach, /learned/clear) ──────────────────────────────────────────

class TeachRequest(BaseModel):
    utterance: str
    user: str = "User"               # first-person references ("my", "I") rewrite to this identity
    dry_run: bool = True             # when true, run the full pipeline but write nothing


class ExtractedTriple(BaseModel):
    start: str
    relation: str
    end: str
    # Property-first: the natural-language `fact` is the primary record; `relation`
    # is a secondary index (ignored where it can't capture the fact — comparatives,
    # quantifiers — since reasoning reads the `fact` string, not the label).
    fact: str


class WouldStore(BaseModel):
    """What a real write would create — surfaced so a dry-run stays observable."""
    nodes: list[str]
    edges: list[ExtractedTriple]


class TeachStages(BaseModel):
    """Per-step trace of the ingestion pipeline (the debug view)."""
    intent: str                                  # "fact" | "question" | "request"
    rewritten: str | None = None
    triples: list[ExtractedTriple] = []
    would_store: WouldStore | None = None


class TeachResponse(BaseModel):
    dry_run: bool
    skipped: str | None = None                   # set to the intent when not a storable fact
    stages: TeachStages
    stored: WouldStore | None = None             # populated only when dry_run is false


class ClearLearnedResponse(BaseModel):
    deleted: int                                 # number of learned nodes removed


# ── Extraction front-end (intent gate, first-person rewrite, typed extraction) ─
# Pure LLM — no database access here. Shared with scripts/learned_extract_dryrun.py.

# ConceptNet-style relations + a few personal ones; RelatedTo is the fallback.
RELATIONS = [
    "IsA", "HasA", "PartOf", "CapableOf", "UsedFor", "AtLocation", "HasProperty",
    "MadeOf", "Causes", "Desires", "Owns", "LivesIn", "Occupation", "HasName",
    "NotCapableOf", "NotDesires", "NotHasProperty",
    "RelatedTo",
]

# Relations where a subject has ONE current value, so a new fact supersedes the old
# (latest-wins): "I live in Berlin" then "…Paris" retires Berlin. Multi-valued relations
# (Owns, IsA, HasProperty, …) accumulate instead. This is what gives episodic behaviour
# without a separate episodic store, source tag, or classifier (DECISIONS.md D20).
FUNCTIONAL_RELATIONS = {"LivesIn", "HasName", "Occupation"}

INTENT_PROMPT = """
Classify a single user utterance into exactly one of:
  fact     - a statement of knowledge to remember (e.g. "penguins cannot fly",
             "my dog is named Fido", "Paris is the capital of France")
  question - a request for information (e.g. "is a dog an animal?", "where do I live?")
  request  - an action/command that is not knowledge (e.g. "remind me to call the
             dentist", "delete my last note")
Reply with ONLY the single lowercase word: fact, question, or request.
""".strip()

EXTRACT_TYPED_PROMPT = f"""
You extract facts from a statement as typed triples for a ConceptNet-style
knowledge graph.

Use ONLY these relations: {", ".join(RELATIONS)}.
Use RelatedTo only as a last resort when nothing else fits.

Rules:
- Extract EVERY fact stated, one triple each.
- Record what the statement SAYS, not what is true in the real world, and record it
  EXACTLY — same polarity, same claim. Extract asserted facts even when they are factually
  wrong or contradict common knowledge, and NEVER drop, negate, invert, or "correct" them.
  Positive stays positive; negative stays negative:
    "ostriches can fly"  -> ostrich CapableOf fly      (fact "Ostriches can fly")  — NOT NotCapableOf
    "penguins cannot fly" -> penguin NotCapableOf fly  (fact "Penguins cannot fly")
    "Berlin is the capital of France" -> recorded as stated.
  You are capturing the user's assertion, not verifying it.
- Node names: lowercase, singular, concise noun phrases ("dog", not "Dogs").
- Taxonomy: "X is a(n) Y" -> X IsA Y (include the general category, e.g. animal).
- Abilities: "X can Y" -> X CapableOf Y.
- Causation: "X causes / leads to Y" -> X Causes Y (e.g. "too much sugar causes
  cavities" -> sugar Causes cavities). Do not use CapableOf for causation.
- Negations: keep the fact, using the negated relation (do NOT drop it).
  "cannot / never" ability -> NotCapableOf (e.g. "penguins cannot fly" ->
  penguin NotCapableOf fly); "does not want/like" -> NotDesires; "is not / lacks"
  a property -> NotHasProperty.
- Preferences (favorite / likes / wants) -> Desires (e.g. "my favorite food is
  pizza" -> person Desires pizza). Do NOT model preferences as Owns/HasName.
- Possessions: a named person OWNS a physical thing or pet, with names captured
  separately, and EVERY fact string about the possessed thing keeps the owner.
  e.g. "Itai's dog is named Fido" -> two triples:
    [Itai Owns dog]     fact: "Itai owns a dog"
    [dog HasName Fido]  fact: "Itai's dog is named Fido"  (NEVER "The dog's name
    is Fido" — dropping the owner loses whose dog the fact is about)
  NEVER use Owns for people.
- Do NOT over-decompose a SINGLE relationship into partial facts that lose its meaning.
  "X is the capital of Y", "X is faster than Y", "X is between Y and Z" each express ONE
  relationship the typed vocabulary can't capture precisely: emit ONE triple linking the
  two entities with your best-effort relation, and make "fact" the COMPLETE assertion.
  e.g. "Berlin is the capital of France" -> ONE triple
  [berlin AtLocation france] with fact "Berlin is the capital of France" — NOT
  "Berlin is a capital" + "Berlin is part of France".
- Family / social relations: use RelatedTo between the person and the named
  relative or friend (e.g. "Itai's brother John" -> Itai RelatedTo John), and make
  the "fact" state the SPECIFIC relationship, never a generic one — fact:
  "John is Itai's brother", NOT "Itai is related to John". Then keep extracting
  facts about that person.
- Jobs: person Occupation job. Residence: person LivesIn place.
- Dates, years, ages, and times ("in 1990", "last month", "in 2019", "at noon") are NOT
  places, names, or residences. NEVER use LivesIn, AtLocation, or HasName for a date/time:
  that mis-types the fact and (for the single-valued LivesIn/HasName) lets an unrelated
  date silently overwrite a real value. Use HasProperty and keep the COMPLETE date in
  "fact" (e.g. "I was born in 1990" -> person HasProperty born, fact "The person was born
  in 1990").
- Only assert what is positively stated or explicitly negated; do not add facts that
  were not stated.

For EACH triple also return:
- "fact": one short third-person sentence stating the fact in plain language. This
  is the PRIMARY record — keep the full nuance the typed relation may lose (e.g.
  "diamonds are very hard", "most birds can fly", "a cheetah is faster than a dog").
  If the fact is about something that belongs to a person, the sentence must name
  that person ("Itai's dog is named Fido", never "The dog's name is Fido").

Return JSON exactly:
{{"triples": [{{"start": "...", "relation": "...", "end": "...", "fact": "..."}}]}}
If nothing is extractable, return {{"triples": []}}.
""".strip()

_FIRST_PERSON = re.compile(r"\b(i|me|my|mine|myself|we|our|us)\b", re.IGNORECASE)


def classify_intent(utterance: str) -> str:
    """Gate the /teach pipeline: is this a fact to store, a question, or a request?"""
    resp = client.chat.completions.create(
        model=MODEL, temperature=0,
        messages=[
            {"role": "system", "content": INTENT_PROMPT},
            {"role": "user", "content": utterance},
        ],
    )
    intent = resp.choices[0].message.content.strip().lower()
    return intent if intent in {"fact", "question", "request"} else "fact"


def rewrite_first_person(text: str, user: str | None) -> str:
    """Rewrite first-person references to the user's name — but only when some are
    present (an un-gated rewrite hallucinates on non-personal input)."""
    if not user or not _FIRST_PERSON.search(text):
        return text
    resp = client.chat.completions.create(
        model=MODEL, temperature=0,
        messages=[
            {"role": "system", "content":
                f"Rewrite the statement in the third person, replacing first-person "
                f"references (I, me, my, mine, we, our) with '{user}'. Change nothing "
                f"else and add no information. Output only the sentence."},
            {"role": "user", "content": text},
        ],
    )
    return resp.choices[0].message.content.strip()


def extract_typed(text: str) -> list[ExtractedTriple]:
    """Extract property-first typed triples from a statement (no DB writes)."""
    resp = client.chat.completions.create(
        model=MODEL, temperature=0,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": EXTRACT_TYPED_PROMPT},
            {"role": "user", "content": text},
        ],
    )
    raw = json.loads(resp.choices[0].message.content).get("triples", [])
    triples = []
    for t in raw:
        # Defensively skip malformed rows; a triple needs at least start/relation/end.
        if not all(t.get(k) for k in ("start", "relation", "end")):
            continue
        triples.append(ExtractedTriple(
            start=_singularize(str(t["start"]).lower().strip()),
            relation=str(t["relation"]).strip(),
            end=_singularize(str(t["end"]).lower().strip()),
            fact=str(t.get("fact") or "").strip(),
        ))
    return triples


# ── Learned region store (:LearnedConcept / :LEARNED_REL) ─────────────────────
# All writes target the distinct :LearnedConcept label + :LEARNED_REL edge type,
# so they are structurally incapable of touching canonical :Concept nodes.

def store_learned(triples: list, user: str) -> None:
    """Persist learned triples into the :LearnedConcept region (unified fact-edge model).

    Each fact is a :LEARNED_REL edge carrying the natural-language `fact` (the primary
    record) + typed `relation` + `created_at`. Nodes MERGE per (name, user).

    Temporal (episodic) behaviour, latest-wins: for a FUNCTIONAL relation
    (LivesIn/HasName/Occupation) a new value supersedes the old — existing *current*
    edges with the same (subject, relation) but a different fact are marked
    `invalid_at = now`. Multi-valued relations just accumulate. Re-teaching an identical
    fact is idempotent, and re-asserting a previously-superseded fact revives it.
    """
    if not triples:
        return
    with driver.session() as session:
        for t in triples:
            if t.relation in FUNCTIONAL_RELATIONS:
                # supersede the previous current value on this functional relation
                session.run(
                    """
                    MATCH (a:LearnedConcept {name: $start, user: $user})
                          -[old:LEARNED_REL {relation: $relation}]->(:LearnedConcept)
                    WHERE old.invalid_at IS NULL AND old.fact <> $fact
                    SET old.invalid_at = datetime()
                    """,
                    start=t.start, user=user, relation=t.relation, fact=t.fact,
                )
            session.run(
                """
                MERGE (a:LearnedConcept {name: $start, user: $user})
                MERGE (b:LearnedConcept {name: $end, user: $user})
                MERGE (a)-[r:LEARNED_REL {relation: $relation, fact: $fact}]->(b)
                ON CREATE SET r.source = 'learned', r.created_at = datetime()
                ON MATCH SET r.invalid_at = null
                """,
                start=t.start, end=t.end, user=user,
                relation=t.relation, fact=t.fact,
            )


def fetch_learned(concepts: list[str], user: str, limit: int = 60) -> list[Edge]:
    """Learned-region edges within 1–2 hops of the seed concepts, plus the user's own
    identity node (so personal facts surface even when the question says 'my X' rather
    than naming the entity). Newest-first if the region ever exceeds `limit`.

    Returns Edge objects tagged source='learned' with their `fact` string populated.
    """
    # The identity node is named after the (lowercased) user, since first-person
    # rewrite substitutes the user string before extraction.
    names = [c.lower() for c in concepts] + [user.lower()]
    with driver.session() as session:
        rows = session.run(
            """
            MATCH p = (a:LearnedConcept {user: $user})-[:LEARNED_REL*1..2]-(:LearnedConcept)
            WHERE a.name IN $names
            UNWIND relationships(p) AS r
            WITH DISTINCT r WHERE r.invalid_at IS NULL
            RETURN startNode(r).name AS start, r.relation AS rel,
                   endNode(r).name AS end, r.fact AS fact, r.created_at AS created
            ORDER BY created DESC
            LIMIT $limit
            """,
            user=user, names=names, limit=limit,
        ).data()
    return [
        Edge(start=row["start"], relation=row["rel"], end=row["end"],
             weight=None, source="learned", fact=row["fact"])
        for row in rows
    ]


def clear_learned(user: str | None = None) -> int:
    """Delete the learned region (:LearnedConcept nodes + their edges), optionally
    scoped to one user. Cannot affect :Concept (different label). Returns count deleted."""
    match = "MATCH (n:LearnedConcept)" if user is None else "MATCH (n:LearnedConcept {user: $user})"
    with driver.session() as session:
        record = session.run(
            f"""
            {match}
            WITH collect(n) AS ns
            FOREACH (x IN ns | DETACH DELETE x)
            RETURN size(ns) AS deleted
            """,
            user=user,
        ).single()
    return record["deleted"] if record else 0


# ── Retrieval: canonical ConceptNet + learned, concatenated ───────────────────

def retrieve(concepts: list[str], user: str = "User") -> list[Edge]:
    """The /query retrieval: ConceptNet edges (source='conceptnet') + learned edges
    (source='learned'), concatenated and fused at reasoning (the reason prompt is
    provenance-aware). Two fetches because the two regions have different schemas;
    they'd collapse into one query only if ConceptNet were migrated to the learned
    schema (deliberately not done — see DECISIONS.md D20)."""
    return graph.fetch_subgraph(concepts) + fetch_learned(concepts, user)


# ── Relevance rerank: drop edges not semantically related to the question ─────
# Retrieval casts a wide net (recall); most edges are irrelevant to the specific
# question (343 retrieved, ~3 cited). Rerank by embedding similarity to the question
# and keep only edges above a cosine cutoff — precision without a wider re-architecture.
RERANK_THRESHOLD = 0.35   # calibrated: cleanly separates relevant (~0.4-0.6) from noise (~0.0-0.15)
RERANK_MIN = 8            # never send fewer than this (avoid empty on oddly-phrased queries)
RERANK_MAX = 80           # cap broad queries


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def rerank(question: str, edges: list[Edge], threshold: float = RERANK_THRESHOLD) -> list[Edge]:
    """Keep only ConceptNet edges whose fact is semantically relevant to the question
    (cosine >= threshold), dropping the long tail of tangential edges. Learned facts are
    always kept (few, high-value) but still scored so the UI can show their relevance.
    One batched embedding call; a min/max guard so a query never ends up with zero or an
    unbounded number of edges."""
    learned = [e for e in edges if e.source != "conceptnet"]
    cn = [e for e in edges if e.source == "conceptnet"]
    if not cn and not learned:
        return edges
    # Embed the question, ConceptNet triples, and learned facts in one call.
    cn_strings = [f"{e.start} {e.relation} {e.end}" for e in cn]
    learned_strings = [e.fact or f"{e.start} {e.relation} {e.end}" for e in learned]
    vecs = embed([question] + cn_strings + learned_strings)
    qv = vecs[0]
    cn_vecs = vecs[1:1 + len(cn)]
    learned_vecs = vecs[1 + len(cn):]
    # Learned facts are always kept; score them only to expose relevance in the UI (tooltip).
    for ev, e in zip(learned_vecs, learned):
        e.similarity = _cosine(qv, ev)
    if not cn:
        return learned
    scored = sorted(((_cosine(qv, ev), e) for ev, e in zip(cn_vecs, cn)),
                    key=lambda p: p[0], reverse=True)
    for s, e in scored:
        e.similarity = s  # expose the relevance score to the UI (tooltip)
    kept = [e for s, e in scored if s >= threshold]
    if len(kept) < RERANK_MIN:
        kept = [e for _, e in scored[:RERANK_MIN]]
    return learned + kept[:RERANK_MAX]


# ── Ingestion orchestrator (/teach) ──────────────────────────────────────────
# One pass: intent gate -> first-person rewrite -> typed extraction -> (would-)store.
# With dry_run (the default), the full pipeline runs and reports what WOULD be written
# but nothing touches Neo4j. With dry_run=false, the triples are persisted.

def _would_store(triples: list[ExtractedTriple]) -> WouldStore:
    """Collapse triples into the node set + edges a real write would create."""
    nodes: list[str] = []
    for t in triples:
        for name in (t.start, t.end):
            if name not in nodes:
                nodes.append(name)
    return WouldStore(nodes=nodes, edges=triples)


# Progress callback: invoked at the start (done=False) and end (done=True, with
# detail + elapsed seconds) of each pipeline stage, so a streaming caller can surface
# live progress. See /teach/stream in main.py.
StageCallback = Callable[[str, bool, str | None, float | None], None]


def ingest(req: TeachRequest, on_stage: StageCallback | None = None) -> TeachResponse:
    """Run the ingestion pipeline and return a per-stage trace. If on_stage is given,
    it's called at the start and end of each stage for live progress reporting."""
    # Wrap each stage so timing + progress reporting stays in one place; returns the fn's result.
    def stage(label: str, fn, detail=lambda r: None):
        if on_stage:
            on_stage(label, False, None, None)
        t = time.perf_counter()
        result = fn()
        if on_stage:
            on_stage(label, True, detail(result), round(time.perf_counter() - t, 2))
        return result

    intent = stage("Understanding", lambda: classify_intent(req.utterance), lambda r: r)
    if intent != "fact":
        # Not knowledge — don't extract or store (e.g. "remind me to call the dentist").
        return TeachResponse(dry_run=req.dry_run, skipped=intent,
                             stages=TeachStages(intent=intent))

    rewritten = stage("Rewriting", lambda: rewrite_first_person(req.utterance, req.user), lambda r: r)
    triples = stage("Extracting facts", lambda: extract_typed(rewritten),
                    lambda r: f"{len(r)} fact(s)")
    would = _would_store(triples)

    stored = None
    if not req.dry_run:
        stage("Storing", lambda: store_learned(triples, req.user))
        stored = would                       # what was persisted (echoed for the UI)

    return TeachResponse(
        dry_run=req.dry_run,
        stages=TeachStages(
            intent=intent,
            rewritten=rewritten,
            triples=triples,
            would_store=would,
        ),
        stored=stored,
    )
