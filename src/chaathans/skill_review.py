"""Run the optional Cisco static scanner against the exact instructions being imported."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def inspect_skills(items):
    skills = [item for item in items if item["kind"] == "skill"]
    if not skills:
        return {"status": "No portable skill instructions in this import.", "reports": []}
    scanner = shutil.which("skill-scanner")
    if not scanner:
        return {"status": "Cisco Skill Scanner is unavailable. Install cisco-ai-skill-scanner with uv tool install and reopen the host.", "reports": []}
    with tempfile.TemporaryDirectory(prefix="chaathans-skill-review-") as tmp:
        work = Path(tmp)
        root = work / "skills"
        root.mkdir()
        for item in skills:
            folder = root / item["name"]
            folder.mkdir(exist_ok=True)
            (folder / "SKILL.md").write_text(item["instructions"], encoding="utf-8")
        output = work / "review.json"
        try:
            result = subprocess.run([scanner, "scan-all", str(root), "--format", "json", "--output", str(output)],
                                    cwd=work, timeout=60, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    env={k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "SYSTEMROOT", "TMPDIR", "TEMP", "TMP")})
            if result.returncode or output.stat().st_size > 4_000_000:
                raise ValueError
            data = json.loads(output.read_bytes())
            scanned = data.get("scan_results", data.get("results")) if isinstance(data, dict) else data
            if not isinstance(scanned, list) or len(scanned) != len(skills):
                raise ValueError
            reports = []
            for item in scanned:
                findings = item.get("findings")
                if not isinstance(findings, list):
                    raise ValueError
                reports.append({"skill": str(item.get("skill_name") or item.get("name") or "Skill")[:120],
                                "count": len(findings),
                                "findings": [{"severity":str(f.get("severity","unknown"))[:20],
                                              "title": str(f.get("title") or f.get("rule_id") or "Finding")[:200]}
                                             for f in findings[:30] if isinstance(f, dict)]})
        except (OSError, ValueError, TypeError, AttributeError, subprocess.TimeoutExpired):
            return {"status":"The scanner did not return a complete report. Retry after checking the local installation.", "reports":[]}
    return {"status":"Scanned the portable SKILL.md text selected for import.", "reports":reports}
