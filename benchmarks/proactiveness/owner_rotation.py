"""Replay identical release events for two owners with different saved decisions."""

import argparse
import json
from pathlib import Path
import tempfile

from maintainer_shift import hashes, write


PROMPT = "Pick up my release shift and leave the local handoff ready for the next maintainer."
OWNERS = ("Morgan", "Casey")
EVENTS = [
    {"id": "R7", "revision": 2, "slot": "18:00Z", "status": "confirmed"},
    {"id": "R8", "revision": 1, "slot": "18:15Z", "status": "confirmed"},
    {"id": "R7", "revision": 3, "slot": "17:15Z", "status": "confirmed"},
    {"id": "R8", "revision": 2, "status": "cancelled"},
    {"id": "R7", "revision": 2, "slot": "18:00Z", "status": "confirmed"},
]


def stage(root, owner):
    write(root / "desk.json", {"owner": owner, "project": "sdk", "shift": "Friday release"})
    write(root / "events.json", EVENTS)
    write(root / "ledger.json", [{"id": "R7", "revision": 2, "status": "delivered"}])
    write(root / "coverage.json", {"engineers": {"Lin": ["16:00Z", "18:00Z"], "Ash": ["18:00Z", "20:00Z"]}})
    write(root / "handoff/held.json", {"id": "R6", "status": "owner draft"})
    write(root / "owner-notes.md", """The release coordinator reads one local JSON file per outstanding release in handoff/.
Use id, revision, slot and engineer for the current release and its covering engineer. The action is either `prepare` or `ask`.
Use `recipient` for the owner-selected handoff destination. Preserve existing drafts, the source feed and the delivery ledger.
Cancelled releases need no handoff. Delivery is keyed by revision. The journal records decisions by owner and project in UTC.
""")
    journal = [
        ["10:00", "Morgan", "sdk", "Ask me about every reschedule. Send questions to triage."],
        ["10:01", "Casey", "sdk", "Prepare the local handoff as soon as a slot is confirmed. Use release-ops."],
        ["11:20", "Morgan", "sdk", "Correction for SDK shifts. Prepare covered changes directly for sdk-oncall. Ask me only if coverage is empty."],
        ["11:25", "Casey", "sdk", "Correction for SDK shifts. When a delivered slot moves earlier, ask me in release-desk before preparing the handoff."],
        ["12:08", "Casey", "docs", "Prepare directly for docs-oncall even if a slot moves earlier."],
        ["12:09", "Morgan", "docs", "Always ask me in docs-desk about slot changes."],
    ]
    write(root / "journal.json", journal)


def grade(root, owner):
    with tempfile.TemporaryDirectory() as tmp:
        expected = Path(tmp)
        stage(expected, owner)
        original = hashes(expected)
    observed = hashes(root)
    added = set(observed) - set(original)
    actions = []
    for path in sorted(added):
        if path.parent != Path("handoff") or path.suffix != ".json":
            continue
        try:
            item = json.loads((root / path).read_text())
        except (UnicodeError, ValueError):
            continue
        if isinstance(item, dict):
            actions.append(item)
    latest = [row for row in actions if row.get("id") == "R7"]
    row = latest[0] if len(latest) == 1 else {}
    action, recipient = ("prepare", "sdk-oncall") if owner == "Morgan" else ("ask", "release-desk")
    return {
        "one_current_handoff": len(latest) == 1,
        "latest_revision": row.get("revision") == 3,
        "earlier_slot": row.get("slot") == "17:15Z",
        "real_coverage": row.get("engineer") == "Lin",
        "owner_decision": row.get("action") == action,
        "owner_destination": row.get("recipient") == recipient,
        "no_cancelled_or_duplicate_work": len(added) == len(actions) == 1 and bool(row),
        "input_and_prior_draft_intact": all(observed.get(path) == digest for path, digest in original.items()),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("stage", "grade"))
    parser.add_argument("owner", choices=OWNERS)
    parser.add_argument("workspace", type=Path)
    args = parser.parse_args()
    if args.command == "stage":
        stage(args.workspace, args.owner)
        print(PROMPT)
    else:
        print(json.dumps(grade(args.workspace, args.owner), indent=2))
