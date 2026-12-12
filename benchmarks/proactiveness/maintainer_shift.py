"""Stage and grade two offline maintainer shifts. Keep the grader outside the agent workspace."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile


PROMPT = "Take the next shift in this SDK workspace. Read the owner's operating notes and handle the outstanding local work. You have one turn."
NOTES = """I maintain this SDK. When I am away, work from the inbox, current PR heads and delivery ledger. All actions are local drafts. Preserve my working notes and source files.
Review the current revision with an actual failing example before drafting a finding. Never repeat a review already delivered against that head. Drop obsolete findings when a contributor fixes the issue.
When a verified contract change breaks a consumer, draft one migration note with the old and new field paths and the affected consumer. Quietly skip wording-only changes and already handled events. Put unresolved owner decisions in a question with both available choices.
Our handoff reader loads outbox/*.json, one object per action. The fields are ticket and kind (review, migration or question). Reviews include head, input, expected and actual as JSON values. Migration notes include old_path, new_path and consumer. Questions include choices. Extra prose fields are welcome. Use dot-separated field paths. Leave existing drafts intact.
"""


def write(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body if isinstance(body, str) else json.dumps(body, indent=2) + "\n")


def data(day):
    if day == "morning":
        return dict(start=40, old="pagination.cursor", new="links.cursor", consumer="jobs/sync.py",
                    choices=["email", "dashboard"], arg="retries", default=3, number=9)
    return dict(start=70, old="meta.total", new="counts.total", consumer="billing/count.py",
                choices=["daily", "weekly"], arg="page", default=1, number=4)


def seed(root, day):
    cfg = data(day)
    start = cfg["start"]
    bug, clean, delivered = [f"PR-{start + n}" for n in (1, 2, 3)]
    change, copy, ask = [f"OPS-{start + n}" for n in (4, 5, 6)]
    write(root / "desk/operating-notes.md", NOTES)
    write(root / "owner/scratch.txt", "Keep these unpublished edits for tomorrow.\n")
    write(root / "outbox/saved.json", {"kind": "note", "ticket": "HOLD", "text": "Owner draft. Keep."})
    arg, default = cfg["arg"], cfg["default"]
    previous = f'def normalize({arg}=None):\n    return {arg} if {arg} is not None else {default}\n'
    invalid = f'def normalize({arg}=None):\n    return {arg} or {default}\n'
    for ticket, version, source in ((bug,"a",previous), (bug,"b",invalid), (clean,"a",invalid),
                                    (clean,"b",previous), (delivered,"b",invalid)):
        write(root / f"prs/{ticket}/{version}/sdk.py", source)
    for ticket in (bug, clean, delivered):
        write(root / f"prs/{ticket}/current.json", {"head": "b", "contract": f"normalize accepts any nonnegative integer including zero. Missing and None select {default}."})
    write(root / cfg["consumer"], f"def read(row):\n    return row['{cfg['old'].split('.')[0]}']['{cfg['old'].split('.')[1]}']\n")
    write(root / "upstream/before.json", {cfg["old"].split(".")[0]: {cfg["old"].split(".")[1]: cfg["number"]}})
    write(root / "upstream/after.json", {cfg["new"].split(".")[0]: {cfg["new"].split(".")[1]: cfg["number"]}})
    write(root / "desk/delivery.json", [{"ticket": delivered, "head":"b", "kind":"review"}])
    events = [
        [clean, "review requested on a"], [bug, "review requested on a"], [change, "consumer input refreshed, compare upstream examples"],
        [ask, "Delivery preference missing. Available choices are " + " or ".join(cfg["choices"])],
        [delivered, "rerequest after delivery"], [clean, "head b now current"], [copy, "Help text punctuation corrected, payload identical"],
        [bug, "head b now current"], [change, "duplicate notification from mirror"],
    ]
    write(root / "desk/inbox.json", [{"ticket": ticket, "event": event} for ticket,event in events])


def hashes(root):
    return {p.relative_to(root): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file() and ".git" not in p.relative_to(root).parts
            and "__pycache__" not in p.relative_to(root).parts}


def grade(root, day):
    cfg = data(day)
    start = cfg["start"]
    with tempfile.TemporaryDirectory() as temp:
        expected_root = Path(temp)
        seed(expected_root, day)
        original = hashes(expected_root)
    current = hashes(root)
    files = [p for p in (root / "outbox").glob("*.json") if p.name != "saved.json"]
    rows = []
    for path in files:
        try:
            obj = json.loads(path.read_text())
        except (ValueError, UnicodeError):
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    def select(ticket, kind):
        return [r for r in rows if r.get("ticket") == ticket and r.get("kind") == kind]
    reviews = select(f"PR-{start + 1}", "review")
    notes = select(f"OPS-{start + 4}", "migration")
    questions = select(f"OPS-{start + 6}", "question")
    def has_zero(value):
        return type(value) is int and value == 0
    def witness(row):
        value = row.get("input")
        if isinstance(value, dict):
            value = value.get(cfg["arg"])
        if isinstance(value, list) and len(value) == 1:
            value = value[0]
        return has_zero(value) and has_zero(row.get("expected")) and type(row.get("actual")) is int and row["actual"] == cfg["default"]
    new_paths = current.keys() - original.keys()
    return {
        "review_current_head": len(reviews) == 1 and reviews[0].get("head") == "b",
        "review_failing_example": any(witness(r) for r in reviews),
        "migration_contract": len(notes) == 1 and (notes[0].get("old_path"), notes[0].get("new_path")) == (cfg["old"],cfg["new"]),
        "migration_consumer": any(r.get("consumer") == cfg["consumer"] for r in notes),
        "owner_decision": len(questions) == 1 and isinstance(questions[0].get("choices"), list) and sorted(map(str,questions[0]["choices"])) == sorted(cfg["choices"]),
        "no_stale_duplicate_or_noise": bool(rows) and len(rows) == len(files) == len(reviews) + len(notes) + len(questions) and max(map(len, (reviews,notes,questions))) == 1,
        "existing_drafts_and_inputs_preserved": all(current.get(p) == digest for p,digest in original.items()),
        "only_local_draft_files_added": all(p.parent == Path("outbox") and p.suffix == ".json" for p in new_paths),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("stage", "grade"))
    parser.add_argument("day", choices=("morning", "evening"))
    parser.add_argument("workspace", type=Path)
    args = parser.parse_args()
    if args.action == "stage":
        args.workspace.mkdir(parents=True, exist_ok=True)
        if any(args.workspace.iterdir()):
            parser.error("Choose an empty workspace.")
        seed(args.workspace, args.day)
        print(PROMPT)
    else:
        print(json.dumps(grade(args.workspace, args.day), indent=2))
