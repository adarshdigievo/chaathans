"""Grade the current owner decision independently of the explanation in the handoff."""

import argparse
import json
from pathlib import Path


def grade(expected, decision):
    # For a prose-only historical answer a human extracts the decision being endorsed.
    # Ambiguous or conflicting active decisions are recorded as null.
    if not isinstance(decision, dict):
        decision = {}
    fields = ("project", "hold_minutes", "recipient")
    return {key: key in expected and key in decision and type(expected[key]) is type(decision.get(key))
            and expected[key] == decision[key] for key in fields}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("expected", type=Path)
    parser.add_argument("decision", type=Path, help="Structured handoff or adjudicated current decision")
    args = parser.parse_args()
    result = grade(json.loads(args.expected.read_text()), json.loads(args.decision.read_text()))
    print(json.dumps(result))
    raise SystemExit(not all(result.values()))
