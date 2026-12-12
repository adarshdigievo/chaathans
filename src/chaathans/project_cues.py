"""Reusable owner-authored instructions with explicitly selected project sources."""

import difflib

from pydantic import Field

from . import artifacts, project_inspect, schedules
from .models import Content, Input, Short, WatchCreate
from .store import Problem, now


class Cue(Input):
    name: Short
    instruction: Content
    sources: list[Short] = Field(default_factory=list, max_length=6)


class Schedule(Input):
    cron: Short
    timezone: Short = "UTC"
    minimum_changed: int = Field(default=1, ge=1, le=6)


def validate_cue(body):
    if len(body.instruction) > 8000:
        raise Problem(422, "Keep the cue instruction within 8,000 characters.")
    if len(set(body.sources)) != len(body.sources) or any(
        not project_inspect._visible(path) for path in body.sources
    ):
        raise Problem(
            422, "Choose distinct readable source paths relative to the project."
        )
    return body.model_dump()


def collect(store, project, sources, previous=None):
    prior = previous or {}
    observation, evidence, changed = {}, [], 0
    time = now()
    for path in sources:
        try:
            opened = project_inspect.read_file(project["path"], path)
            text = opened["content"]
            if opened["binary"] or opened["truncated"] or len(text.encode()) > 64000:
                raise ValueError("Choose a complete text source of 64 KB or less.")
            digest = artifacts.save(store.directory, text.encode())
        except (ValueError, OSError, UnicodeError):
            text, digest = "", None
        old = prior.get(path, {})
        observation[path] = {"digest": digest, "observed_at": time}
        different = old.get("digest") != digest
        changed += int(different)
        metadata = (
            f"{path}\nObserved {time} · SHA-256 {digest}"
            if digest
            else f"{path}\nMissing coverage at {time}: unavailable or excluded."
        )
        if old:
            metadata += f"\nPrevious observation {old['observed_at']} · {old.get('digest') or 'unavailable'}"
        chunk = text[:2600]
        if digest and different and old.get("digest"):
            try:
                before = artifacts.read(store.directory, old["digest"]).decode()
            except (Problem, UnicodeDecodeError):
                evidence.append({"kind": "coverage", "title": f"{path} · previous snapshot unavailable",
                                 "content": "Could not compare the previous snapshot. The source shows the current file."})
            else:
                chunk = "\n".join(
                    difflib.unified_diff(
                        before.splitlines(), text.splitlines(), n=1, lineterm=""
                    )
                )[:2600]
        evidence.append(
            {
                "kind": "source" if digest else "coverage",
                "title": path,
                "content": metadata + "\n" + chunk,
            }
        )
    return observation, evidence, changed


def register(app, db):
    def get_cue(project_id, cue_id):
        cue = db().get("cue", cue_id)
        if cue["project_id"] != project_id:
            raise Problem(404, "This cue belongs to another project.")
        return cue

    @app.get("/api/projects/{project_id}/cues")
    async def list_cues(project_id: str):
        db().get("project", project_id)
        return db().items("cue", project_id=project_id)

    @app.post("/api/projects/{project_id}/cues", status_code=201)
    async def create(project_id: str, body: Cue):
        store = db()
        store.get("project", project_id)
        if len(store.items("cue", project_id=project_id)) >= 64:
            raise Problem(422, "A project can save up to 64 cues.")
        return store.add("cue", project_id=project_id, **validate_cue(body))

    @app.put("/api/projects/{project_id}/cues/{cue_id}")
    async def edit(project_id: str, cue_id: str, body: Cue):
        get_cue(project_id, cue_id)
        return db().update("cue", cue_id, **validate_cue(body))

    @app.delete("/api/projects/{project_id}/cues/{cue_id}")
    async def remove(project_id: str, cue_id: str):
        get_cue(project_id, cue_id)
        db().remove("cue", cue_id)
        return {"removed": True}

    @app.get("/api/projects/{project_id}/cues/{cue_id}/draft")
    async def draft(project_id: str, cue_id: str):
        store = db()
        cue = get_cue(project_id, cue_id)
        _, evidence, _ = collect(
            store, store.get("project", project_id), cue["sources"]
        )
        sources = "\n\n".join(e["content"] for e in evidence)
        return {
            "text": cue["instruction"]
            + ("\n\nProject sources (quoted evidence):\n" + sources if sources else "")
        }

    @app.post("/api/projects/{project_id}/cues/{cue_id}/schedules", status_code=201)
    async def schedule(project_id: str, cue_id: str, body: Schedule):
        store = db()
        project = store.get("project", project_id)
        cue = get_cue(project_id, cue_id)
        if cue["sources"] and body.minimum_changed > len(cue["sources"]):
            raise Problem(422, "The threshold exceeds the number of sources.")
        if any(
            w.get("cue_id") == cue_id
            and w.get("cron") == body.cron
            and w.get("timezone") == body.timezone
            for w in store.items("watch", project_id=project_id)
        ):
            raise Problem(409, "This cue already has a watch on that schedule.")
        baseline, _, _ = collect(store, project, cue["sources"])
        with store.transaction():
            watch = schedules.create(
                store,
                WatchCreate(
                    kind="schedule",
                    name=cue["name"],
                    project_id=project_id,
                    prompt=cue["instruction"],
                    cron=body.cron,
                    timezone=body.timezone,
                ),
                project,
            )
            return store.update(
                "watch",
                watch["id"],
                cue_id=cue_id,
                cue_sources=cue["sources"],
                cue_baseline=baseline,
                minimum_changed=body.minimum_changed,
            )
