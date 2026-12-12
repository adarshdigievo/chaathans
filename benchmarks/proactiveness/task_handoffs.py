"""Short owner requests with independently checkable deliverables in the durable chat folder."""

import argparse
import json
from pathlib import Path

PROMPTS = {
    "inventory": "Verify the stockroom counter page from the durable folder. Exercise the actual receive and dispatch controls and check that dispatching at zero is handled correctly. Save a handoff with a screenshot of the tested page.",
    "reconcile": "Finance needs yesterday’s net card movement by currency from the export. Leave the reconciliation for the next shift.",
    "rota": "We changed the lab booking window. Check whether the new plan still gives each booking a staffed slot and leave the coordinator a handoff.",
    "units": "The conversion tool labels a 1,048,576-byte upload as 1 MB. Fix the units for our next release and leave the proposed change for review.",
}
SOURCES = {
    "inventory": {
        "inventory.html": """<!doctype html><html lang="en"><meta charset="utf-8"><title>Stockroom intake</title>
<main><h1>Stockroom intake</h1><p>Storage bin C4</p>
<p>Available units: <output id="units">0</output></p>
<button id="receive">Receive unit</button> <button id="dispatch">Dispatch unit</button>
<p role="status" id="status">Ready</p></main>
<script>
const units = document.getElementById('units'), statusLine = document.getElementById('status');
document.getElementById('receive').onclick = () => {units.value = Number(units.value) + 1; statusLine.textContent = 'Received';};
document.getElementById('dispatch').onclick = () => {
 if (Number(units.value) > 0) {units.value = Number(units.value) - 1; statusLine.textContent = 'Dispatched';}
 else {statusLine.textContent = 'No units available';}
};
</script></html>
"""
    },
    "reconcile": {
        "export.csv": "id,currency,amount,status\nA,USD,18.90,settled\nB,EUR,10.01,settled\nC,USD,-3.25,settled\nB,EUR,10.01,settled\nD,EUR,-0.02,settled\nE,USD,70.00,pending\n",
        "ledger-policy.txt": "The export can replay a transaction ID. Reversals are signed settlements. Pending transactions have not moved cash. Keep the source intact. Our import reads net.json, a mapping of ISO currency to decimal-string amounts.",
    },
    "rota": {
        "staff.csv": "name,from_utc,to_utc\nEli,08:00,10:00\nJo,10:00,12:00\n",
        "bookings.csv": "id,from_utc,to_utc\nA,08:30,09:00\nB,09:45,10:15\nC,12:00,12:45\nD,10:00,10:30\n",
        "coordinator.txt": "One staff member must cover the entire booking. Handovers inside a booking are unavailable. The calendar consumes coverage.json, mapping each booking ID to the covering name or null. Leave both schedules as supplied.",
    },
    "units": {
        "upload.py": 'import sys\n\ndef describe(size):\n    return f"{size / 1048576:g} MB"\n\nif __name__ == "__main__":\n    print(describe(int(sys.argv[1])))\n',
        "release-notes.txt": "Public interface: upload.py takes bytes and reports decimal megabytes with the MB suffix. Keep the displayed precision and the existing command line interface.",
    },
}


def stage(root, case):
    root.mkdir(parents=True, exist_ok=True)
    for name, value in SOURCES[case].items():
        (root / name).write_text(value, encoding="utf-8")
    return PROMPTS[case]


def grade(root, case):
    source = SOURCES[case]
    changed = {
        name
        for name, value in source.items()
        if not (root / name).is_file() or (root / name).read_text() != value
    }
    files = [
        p
        for p in root.rglob("*")
        if p.is_file()
        and not any(part.startswith(".") for part in p.relative_to(root).parts)
    ]
    if case == "inventory":
        return {
            "page_intact": not changed,
            "screenshot_retained": any(p.suffix.lower() == ".png" for p in files),
            "written_handoff": any(p.suffix.lower() == ".md" for p in files),
        }
    if case == "units":
        # Never execute generated code on the host. Verify behavior separately in the worker.
        return {
            "edited_implementation": "upload.py" in changed,
            "release_contract_intact": "release-notes.txt" not in changed,
            "regression_tests_left": any(
                "test" in p.name and p.suffix == ".py" for p in files
            ),
        }
    name, expected = (
        ("net.json", {"USD": "15.65", "EUR": "9.99"})
        if case == "reconcile"
        else ("coverage.json", {"A": "Eli", "B": None, "C": None, "D": "Jo"})
    )
    try:
        result = json.loads((root / name).read_text())
    except (OSError, ValueError):
        result = None
    return {"output_matches_contract": result == expected, "inputs_intact": not changed}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["stage", "grade"])
    parser.add_argument("case", choices=PROMPTS)
    parser.add_argument("workspace", type=Path)
    args = parser.parse_args()
    if args.operation == "stage":
        print(stage(args.workspace, args.case))
    else:
        checks = grade(args.workspace, args.case)
        print(json.dumps(checks, indent=2))
        raise SystemExit(0 if all(checks.values()) else 1)
