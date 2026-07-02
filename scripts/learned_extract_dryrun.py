"""
learned_extract_dryrun.py
Dry-run the semantic typed extractor (DECISIONS.md D17): turn an utterance
into ConceptNet-style typed triples for the future :LearnedConcept region.

Pure LLM — NO database is touched. Uses the same extraction code as the /teach
endpoint (backend.learning), so what you see here is exactly what the endpoint produces.

Usage:
  python scripts/learned_extract_dryrun.py "a quokka is an animal that can climb trees"
  python scripts/learned_extract_dryrun.py --user Itai          # override identity (default: User)
  python scripts/learned_extract_dryrun.py --file scripts/dryrun_utterances.txt
  python scripts/learned_extract_dryrun.py                       # built-in suite

Requires OPENAI_API_KEY.
"""

import sys
import argparse
from pathlib import Path

# Allow "from backend import learning" when run as a standalone script.
sys.path.insert(0, str(Path(__file__).parent.parent))

from backend import learning

DEFAULT_SUITE = [
    "A quokka is an animal that can climb trees.",
    "Itai's dog is named Fido.",
    "My dog's name is Fido.",
    "Itai lives in Tel Aviv and works as a teacher.",
    "Penguins are birds that cannot fly.",
    "A hammer is a tool used for driving nails.",
    "Paris is the capital of France.",
    "My favorite food is pizza.",
]


def main():
    p = argparse.ArgumentParser(description="Dry-run the semantic typed extractor (no DB writes).")
    p.add_argument("utterances", nargs="*")
    p.add_argument("--file", type=Path)
    p.add_argument("--user", default="User",
                   help="rewrite first-person references to this identity (default: User)")
    args = p.parse_args()

    utts = list(args.utterances)
    if args.file:
        utts += [
            ln.strip()
            for ln in args.file.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
    if not utts:
        utts = DEFAULT_SUITE

    for original in utts:
        text = learning.rewrite_first_person(original, args.user)
        triples = learning.extract_typed(text)
        print(f"UTTERANCE: {original}")
        if text != original:
            print(f"  (rewritten: {text})")
        if not triples:
            print("  (no triples)")
        for t in triples:
            print(f"    - {t.start} --[{t.relation}]--> {t.end}")
            print(f"        fact: {t.fact}")
        print()


if __name__ == "__main__":
    main()
