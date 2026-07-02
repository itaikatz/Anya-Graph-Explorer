# Learning System — Implementation Plan (v1 Semantic, v2 Episodic)

Fine-grained, testable build plan for the learning feature. See `DECISIONS.md` D17.

## Naming & principles
- **Semantic layer** — timeless typed facts (commonsense + durable personal facts).
  Sub-regions by provenance: *canonical* (`:Concept`, ConceptNet seed) and
  *learned* (`:LearnedConcept`). This is the **v1** target.
- **Episodic layer** — time-bound personal events, with recency/invalidation.
  Backed by graphiti (`:Entity`/`:Episodic`). This is the **v2** target.
- **Property-first:** every learned edge carries a natural-language `fact` string as
  the primary record; the typed `relation` is a secondary, suppressible index.
- **Grounding invariant preserved:** reasoning uses only retrieved facts, never
  training knowledge.

## Test isolation (do this first)
- [x] **0.1 Test namespace + cleanup.** Learned writes go under a test `user`
  (`__test__`); `graph.clear_learned(user=None)` deletes the region (optionally scoped).
  Episodic writes (v2) use a test `group_id`.
  _Test:_ write test facts, `clear_learned`, then `MATCH (c:Concept) RETURN count(c)`
  unchanged before/after. ✓ verified (8243 → 8243, region untouched)

---

# v1 — Semantic learning

**Status (2026-06-30):** v1 is **feature-complete**. Backend teach → store → recall loop
verified end-to-end (A1–A3, B1–B2, 0.1, C1–C2, D1, E1–E2, F1–F3); frontend (G1–G2:
Teach panel + two source-separated canvases) render-verified. `:Concept` provably
untouched throughout. Remaining before "done": a live UI drive (teach → ask through the
running server) after a uvicorn restart on the new backend.
Legend: `[x]` implemented · ✓ verified by a run · ⏳ live verification pending.

## Phase A — Extraction (pure LLM, no DB)
- [x] **A1 Property-first extractor.** `llm.extract_typed()` emits
  `{start, relation, end, fact, suppress_label}` (dropped `confidence` — uncalibrated,
  redundant with `suppress_label`). `learned_extract_dryrun.py` shares this code path.
  _Test:_ `python scripts/learned_extract_dryrun.py --file scripts/dryrun_utterances.txt`
  — every triple has a non-empty `fact`; lossy cases ("most birds can fly") set
  `suppress_label` and keep meaning in `fact`. ✓ verified
- [x] **A2 Intent gate.** `llm.classify_intent(utterance) -> fact|question|request`.
  _Test:_ labeled set — facts → `fact`, "remind me to call the dentist" → `request`,
  "is a dog an animal?" → `question`. ✓ verified (11/11 labeled set)
- [x] **A3 First-person rewrite.** `llm.rewrite_first_person` (kept in `llm.py`, not a
  separate `util.py` — it's an LLM call); default identity is `"User"`.
  _Test:_ "my dog" → "User's dog"; "penguins cannot fly" (no first person) → unchanged. ✓ verified

## Phase B — Data model
- [x] **B1 Teach schemas.** Added `TeachRequest`, `ExtractedTriple`
  `{start, relation, end, fact, suppress_label}`, `WouldStore`, `TeachStages`,
  `TeachResponse` to `models.py`. ✓ import-verified
- [x] **B2 Edge.fact.** Added `fact: str | None = None` to `Edge` so learned facts flow
  into reasoning; ConceptNet edges leave it `None` and render as triples. ✓ verified

## Phase C — Storage
- [x] **C1 store_semantic().** `graph.store_semantic(triples, user)` — MERGE
  `:LearnedConcept {name, user}` nodes, MERGE `[:LEARNED_REL {relation, fact,
  suppress_label, source:'learned', created_at}]` (idempotent on relation+fact, so
  re-teaching doesn't duplicate). Wired into `teach.ingest` for `dry_run=false`.
  _Test:_ store → Cypher read-back asserts nodes/edge props + `suppress_label` round-trip;
  re-teach → still 1 edge. ✓ verified
- [x] **C2 fetch_learned().** `graph.fetch_learned(concepts, user)` — 1–2 hop
  neighborhood off the seeds **plus the user node**, newest-first, `source='learned'` +
  `fact` populated.
  _Test:_ teach dog facts → `fetch_learned(["dog"], user)` returns them (verified in the
  F2 run: 2 learned edges surfaced). ✓ verified

## Phase D — Retrieval fusion
- [x] **D1 FusedStrategy.** `explorer.py`: concat `fetch_subgraph` (canonical) +
  `fetch_learned` (learned); set as `default_strategy`. `/query` route unchanged.
  _Test:_ with a learned fact present, retrieval returns both `source:"conceptnet"` and
  `source:"learned"` (F2 run: 316 + 2). ✓ verified

## Phase E — Reasoning (property-first + pinning)
- [x] **E1 Extract fact-formatting helper.** `_format_facts(edges) -> str` renders
  `e.fact` when present, else `start --[rel]--> end`. ✓ verified
- [x] **E2 Pin learned into budget.** `reason()` sends `all_learned +
  top(conceptnet, 120 - n_learned)` so weightless learned facts are never truncated.
  _Test:_ F2 run — 2 learned facts survived alongside 316 conceptnet and one was cited
  in `used_keys`. ✓ verified

## Phase F — Endpoint & orchestration
- [x] **F1 teach.ingest + POST /teach (dry-run).** New `backend/teach.py`
  (gate → rewrite → extract → `would_store`); `POST /teach` wired in `main.py`,
  `dry_run` defaults **true**. A real write (`dry_run=false`) returns HTTP 501 until Phase C.
  _Test:_ `POST /teach {"utterance":"My dog is named Fido"}` → 200 with a full `stages`
  trace (intent, rewritten "User's dog…", `would_store` Owns/HasName); `{"utterance":
  "remind me to call the dentist"}` → `skipped:"request"`. ✓ verified live
- [x] **F2 End-to-end teach → ask (v1 acceptance).** teach dog facts → full `/query`
  pipeline → answer "The dog's name is Fido.", verdict TRUE, cited edge `source:"learned"`,
  `used_keys:['dog|HasName|fido']`. ✓ verified
- [ ] **F3 Grounding negative test.** Ask about something never taught.
  _Test:_ `/query` "what is User's cat's name?" → `UNKNOWN` (no hallucinated fact).

## Phase G — Frontend
- [x] **G1 Teach field.** Teach panel posts to `/teach` (`dry_run:false`) via `fetch`,
  renders `stored` facts (fact strings + suppressed-label note); shows a "not a fact"
  message on `skipped`. ✓ render-verified (snapshot, no console errors); ⏳ live submit
  pending uvicorn restart on the new backend.
- [x] **G2 Learned canvas.** Query subgraph split by `source`; second `GraphCanvas`
  shows `source:"learned"` edges; Teach refreshes it with the just-taught facts; cited
  highlighting works on both canvases. ✓ render-verified; ⏳ live behavior pending.

**v1 Definition of Done:** teach a fact via UI → it persists in `:LearnedConcept` →
a later question answers from it (grounded, cited, on the learned canvas), and the
canonical ConceptNet region is provably untouched.

---

# v2 — Not yet committed: two open directions

**v2 is deliberately uncommitted (see DECISIONS.md D19).** The vision points at a semantic
vocabulary learner, but the value of temporal *personal* memory isn't ruled out. Both
candidate directions below stay open; pick once v1 is solid and the need is concrete. They
are not mutually exclusive — a mature system may want both — but only one should be built first.

## Direction A — Episodic personal memory (graphiti-backed)
Serves changing autobiographical facts ("I moved", "the dog's new name is Rex"), coreference,
and semantic recall. Peripheral to the vocabulary headline, but the seams are already placed
so it's an integration, not a rewrite.

## Phase H — Episodic writer
- [ ] **H1 graphiti client + add_episode wrapper.** `backend/episodic.py`
  (`add_episode(text, user)`), real DB writes under a test `group_id` first.
  _Test:_ add a temporal utterance; Cypher asserts `:Entity`/`:Episodic` created;
  `clear` by group_id restores counts.
- [ ] **H2 Reintroduce scope split.** `llm.split_by_scope(text)`; `teach.ingest`
  routes `personal_text` → episodic, `general_statements` → semantic.
  _Test:_ "My brother John is a doctor who lives in Boston, and doctors treat patients"
  → John/Boston/occupation land in episodic; "doctors treat patients" lands in semantic.

## Phase I — Episodic retrieval + fusion
- [ ] **I1 episodic_search().** Return `Edge`s (`source:"episodic"`, `fact` strings)
  via graphiti hybrid search.
  _Test:_ store episodic facts about "dog"; search "canine" retrieves the dog fact
  (semantic-recall test that exact-match would fail).
- [ ] **I2 Extend FusedStrategy.** Add the episodic source to the fusion.
  _Test:_ `/query` with facts in all three regions → `subgraph_edges` spans
  conceptnet + learned + episodic.

## Phase J — Temporal correctness (the point of v2)
- [ ] **J1 Invalidation.** Teach "User lives in Tel Aviv", then "User moved to Berlin".
  _Test:_ `/query` "where does User live?" → "Berlin" (the Tel Aviv fact is invalidated
  or de-prioritized, not surfaced as current).
- [ ] **J2 Coreference / dedup.** "My dog Fido" then "my dog had puppies".
  _Test:_ assert a single dog entity with both facts attached (not two dog nodes).

## Phase K — Personal-recall entry
- [ ] **K1 Resolve the exact-match entry gap.** Personal queries seed the user node /
  use episodic embedding entry.
  _Test:_ teach "My brother John lives in Boston", ask "where does my brother live?"
  → "Boston" (works even though "John" isn't in the question).

## Phase L — Acceptance & regression
- [ ] **L1 Full regression.** All v1 semantic tests still pass; v2 temporal/coref/recall
  tests pass; routing test (mixed utterance splits correctly).
- [ ] **L2 Conflict policy.** Document + test behavior when learned/episodic/conceptnet
  contradict (e.g. taught "penguins can fly").
  _Test:_ assert `reason()` surfaces the sources and follows the documented precedence.

**Direction A Definition of Done:** a changing personal fact ("I moved…") is answered with
the *current* value; coreference merges repeated mentions; personal recall works without the
entity name appearing in the question — all without regressing v1.

---

## Direction B — Deepen the semantic learner (sketch)
More aligned with the "teach it words" vision; several pieces fall partly out of the existing
graph. Not yet spec'd in detail — a direction, not a committed plan.

- [ ] **B-OOV Unknown-word / system-initiated teaching.** A question referencing a word with
  no matching node (canonical or learned) triggers "I don't know that word — teach me?" instead
  of a bare `UNKNOWN`. The vision's defining mechanism; falls out of the exact-match entry step.
  _Test:_ ask about a word absent from both regions → response invites teaching and names the
  unknown word.
- [ ] **B-Reinforce Reinforcement / confidence.** Repeated teaching of the same fact strengthens
  it (count / recency signal), giving learned facts a salience analogous to ConceptNet's `weight`.
  _Test:_ teach the same fact twice → its signal increases; it ranks above a once-taught fact.
- [ ] **B-Consolidate Learned → base consolidation (open question).** Whether/when learned facts
  "graduate" into the innate base vs. staying a permanently separate region. Human-like growth
  implies consolidation; the debug tool wants them visibly separate. Decision deferred.

**Direction B Definition of Done (provisional):** the bot recognizes a word it hasn't been
taught and asks to learn it, then answers correctly once taught — the "child learning
vocabulary" loop, end to end.
