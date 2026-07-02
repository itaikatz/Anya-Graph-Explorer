"""
teach_ask_suite.py
Teach+ask semantic test suite of increasing complexity. Exercises the REAL pipeline
(ingest -> store_learned -> retrieve -> reason) under a throwaway user, so it never
touches canonical ConceptNet or the real "User" learned data.

  python scripts/teach_ask_suite.py

Requires a reachable Neo4j + OPENAI_API_KEY. Makes real LLM calls (a few per scenario).
Scenarios marked [known-hard] are expected to fail today — they document current limits
(entity disambiguation, cross-utterance coreference) rather than regressions.
"""

import sys
import logging
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
logging.getLogger("neo4j").setLevel(logging.ERROR)

from backend import learning as L, llm
from backend.learning import TeachRequest

# A natural-reading name (not the real "User" identity, so it never touches real data,
# but reads as a person to the LLM — the ugly "__suite__" token caused spurious failures).
TEST_USER = "Sam"

# (level label, [teach...], [(question, want_any, avoid_any)], known_hard)
SCENARIOS = [
    ("1 · basic recall",
     ["My favorite color is blue."],
     [("What is my favorite color?", ["blue"], [])], False),

    ("1 · basic recall",
     ["I live in Boston."],
     [("Where do I live?", ["boston"], [])], False),

    ("2 · multi-fact connection (owns -> name)",
     ["My dog's name is Fido."],
     [("What is my dog's name?", ["fido"], [])], False),

    ("3 · property recall",
     ["My car is red."],
     [("What color is my car?", ["red"], [])], False),

    ("4 · temporal latest-wins (moved)",
     ["I live in Berlin.", "I live in Paris."],
     [("Where do I live?", ["paris"], ["berlin"])], False),

    ("5 · legitimate rename (same entity)",
     ["My dog's name is Fido.", "Actually, my dog is now named Rex."],
     [("What is my dog's name?", ["rex"], ["fido"])], False),

    ("6 · negation",
     ["I don't like coffee."],
     [("Do I like coffee?", ["not", "n't", "dislike", "don't"], [])], False),

    ("7 · named third party",
     ["My brother John is a doctor."],
     [("What is John's job?", ["doctor"], [])], False),

    ("7b · relationship-label coreference (my brother -> John)",
     ["My brother John is a doctor."],
     [("What does my brother do?", ["doctor"], [])], True),

    ("8 · multi-hop (my brother -> John -> Boston)",
     ["My brother is John.", "John lives in Boston."],
     [("Where does my brother live?", ["boston"], [])], False),

    ("9 · entity disambiguation (two dogs)",
     ["My dog's name is Fido.", "My brother's dog's name is Rex."],
     [("What is my brother's dog's name?", ["rex"], []),
      ("What is my dog's name?", ["fido"], ["rex"])], True),

    ("10 · cross-utterance coreference",
     ["I have a cat named Whiskers.", "She is black."],
     [("What color is my cat?", ["black"], [])], True),

    # ── Episodic examples (time-bound / changing personal facts) ──────────────
    ("E-move · relocation (latest-wins)",
     ["I live in Tel Aviv.", "I moved from Tel Aviv to Berlin last month."],
     [("Where do I live?", ["berlin"], ["tel aviv"])], False),

    ("E-death · pet death + replacement",
     ["My dog Fido passed away; I adopted a new puppy named Max."],
     [("What is my dog's name?", ["max"], ["fido"])], True),

    ("E-job · career change (latest-wins)",
     ["I used to be a teacher, but now I'm a software engineer."],
     [("What is my job?", ["software", "engineer"], ["teacher"])], False),

    ("E-rename · third-party name change",
     ["Sarah got married and changed her last name to Cohen."],
     [("What is Sarah's last name?", ["cohen"], [])], True),

    ("E-coref · 'she' + event across utterances",
     ["I have a dog named Bella.", "Remember my dog from before? She just had puppies."],
     [("Did my dog have puppies?", ["yes"], ["unknown", "n't", "not "])], True),

    ("E-chain · event chain + 'that doctor'",
     ["John, my brother, recommended a doctor; that doctor treated my friend."],
     [("Who did the doctor treat?", ["friend"], [])], True),

    ("E-dates · two events distinguished by time",
     ["We met in Paris in 2019 and got engaged there in 2022."],
     [("Where did we get engaged?", ["paris"], []),
      ("In what year did we get engaged?", ["2022"], ["2019"])], True),

    ("E-meta · 'I told you last week' framing",
     ["I told you last week I was allergic to peanuts."],
     [("Am I allergic to peanuts?", ["yes", "allergic"], [])], False),

    # ── Edge cases (comparatives, quantifiers, non-facts, dates) ──────────────
    ("H-born · date not mis-typed as residence",
     ["I was born in 1990.", "I live in Berlin."],
     [("When was I born?", ["1990"], []),
      ("Where do I live?", ["berlin"], [])], False),

    ("H-request · non-fact is skipped",
     ["Could you remind me to call the dentist?"],
     [("Do I have a reminder to call the dentist?", ["unknown", "no", "n't"], [])], False),

    ("H-comparative · faster-than",
     ["A cheetah is faster than a dog."],
     [("Which is faster, a cheetah or a dog?", ["cheetah"], [])], False),

    ("H-opinion · subjective comparative",
     ["I think cats are smarter than dogs."],
     [("Are cats smarter than dogs?", ["yes", "smarter"], ["unknown", "not enough", "cannot", "do not provide"])], True),

    ("H-props · two properties, one negated",
     ["Diamonds are very hard but not cheap."],
     [("Are diamonds hard?", ["yes", "hard"], []),
      ("Are diamonds cheap?", ["no", "not", "n't", "expensive"], [])], False),

    ("H-conditional · if/then",
     ["If it rains tomorrow, the game is cancelled."],
     [("What happens to the game if it rains tomorrow?", ["cancel"], [])], True),

    ("H-quantifier · most-but-not-all",
     ["Most birds can fly, but some can't."],
     [("Can all birds fly?", ["not all", "some", "cannot", "can't", "no"], [])], False),

    ("H-chain · transitive comparative",
     ["Tom is taller than Bill, who is taller than Sam."],
     [("Who is the tallest?", ["tom"], [])], False),
]


def ask(q: str) -> str:
    # Rewrite the question's first-person to the user identity, symmetric with teach,
    # so "my dog" / "where do I live" match the stored "<user> ..." facts.
    q = L.rewrite_first_person(q, TEST_USER)
    edges = L.retrieve(llm.extract_concepts(q), TEST_USER)
    edges = L.rerank(q, edges)          # mirror the production /query path (drops ConceptNet noise)
    return llm.reason(q, edges).get("answer") or ""


def run():
    passed = total = 0
    hard_fail = 0
    L.clear_learned(TEST_USER)
    for level, teach, asks, hard in SCENARIOS:
        L.clear_learned(TEST_USER)
        for u in teach:
            L.ingest(TeachRequest(utterance=u, user=TEST_USER, dry_run=False))
        print(f"\n=== {level}{'   [known-hard]' if hard else ''} ===")
        for u in teach:
            print(f"  teach: {u}")
        for q, want, avoid in asks:
            a = ask(q)
            al = a.lower()
            ok = any(w in al for w in want) and not any(x in al for x in avoid)
            total += 1
            passed += ok
            if not ok and hard:
                hard_fail += 1
            tag = "PASS " if ok else ("FAIL*" if hard else "FAIL ")
            print(f"  [{tag}] Q: {q}")
            print(f"         A: {a}")
    L.clear_learned(TEST_USER)
    print(f"\n{passed}/{total} passed  ({hard_fail} of the failures are known-hard *)")


if __name__ == "__main__":
    run()
