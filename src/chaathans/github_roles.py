"""Read scoped GitHub intake and authored-PR feedback into immutable, local evidence."""

import asyncio
import base64
import binascii
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from . import watch_chats
from . import acp_workspace, artifacts, github_inbox, pr_review_source
from .github_source import LOGIN, REPOSITORY, SourceError, SourceMissing
from .orchestration import fingerprint, queue_watch, watch_enabled
from .role_watches import active_github_retry, poll_schedule, scope_current
from .store import Problem, now
from .upstream import next_time

SHA = re.compile(r"[0-9a-f]{40}")


def timestamp(value):
    if not isinstance(value, str):
        return ""
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if dt.tzinfo else ""
    except ValueError:
        return ""


def search_page(watch, login, kind, cursor, *, sweep=False):
    """Advance one short search window. Retain its last second for timestamp ties."""
    contributor = watch["inbox_mode"] == "contributor"
    assigned = watch["inbox_mode"] == "assigned"
    scope = "org:" + watch["organization"] if watch.get("organization") else "repo:" + watch["repository"]
    sort = "created" if sweep or (kind == "issue" and not assigned) else "updated"
    since, page = cursor
    query = f"{scope} is:{kind} {sort}:>={since}"
    if assigned:
        query += " is:open assignee:" + login
    if contributor or sweep:
        query += " author:" + login
    if sweep:
        query += " is:open"
    body, headers = github_inbox.gh_json(
        "/search/issues?"
        + urlencode(
            {
                "q": query,
                "sort": sort,
                "order": "asc",
                "per_page": 3,
                "page": page,
            }
        )
    )
    if not isinstance(body, dict) or not isinstance(body.get("items"), list):
        raise SourceError("GitHub returned an unreadable search response.")
    if body.get("incomplete_results"):
        raise SourceError("GitHub returned a partial search. The watch will retry this window.")
    items = {}
    end = since
    for row in body["items"]:
        stamp = timestamp(row.get(sort + "_at"))
        match = re.fullmatch(
            r"https://api\.github\.com/repos/([^/?#]+/[^/?#]+)", str(row.get("repository_url") or ""), re.I
        )
        if not match:
            continue
        repo = match[1].casefold()
        actor = str((row.get("user") or {}).get("login") or "")
        number = row.get("number")
        if (
            not REPOSITORY.fullmatch(repo)
            or repo.split("/")[1] in (".", "..")
            or watch.get("repository")
            and repo != watch["repository"]
            or watch.get("organization")
            and repo.split("/")[0] != watch["organization"]
            or type(number) is not int
            or number < 1
            or stamp < since
            or bool(row.get("pull_request")) != (kind == "pr")
            or (contributor or sweep)
            and actor.casefold() != login.casefold()
        ):
            continue
        end = max(end, stamp)
        key = f"{repo}/{kind}/{number}"
        items[key] = dict(key=key, repository=repo, kind=kind, number=number, stamp=stamp)
    more = 'rel="next"' in headers.get("link", "")
    next_cursor = [end, page + 1 if more and end == since else 1]
    if sweep and not more:
        next_cursor = ["1970-01-01T00:00:00Z", 1]
    return list(items.values()), next_cursor, more


def verified_fixture(repo, head, files, *, limit=6):
    source = {}
    checks = []
    if not SHA.fullmatch(head or ""):
        return source, checks
    remaining = limit
    budget = acp_workspace.MAX_SNAPSHOT
    limitations = []
    for item in files:
        name = item.get("filename", "")
        blob = item.get("sha", "")
        if (
            item.get("status") == "removed"
            or pr_review_source.display_path(name) != name
            or not pr_review_source.source_path(name)
            or not SHA.fullmatch(blob or "")
        ):
            continue
        if not remaining or not budget:
            limitations.append(f"{name} — changed-file workspace budget exhausted")
            continue
        remaining -= 1
        try:
            row, _ = github_inbox.gh_json(f"/repos/{repo}/contents/{quote(name, safe='/')}?ref={head}")
            if (
                not isinstance(row, dict)
                or row.get("type") != "file"
                or row.get("path") != name
                or row.get("sha") != blob
                or row.get("encoding") != "base64"
                or not isinstance(row.get("size"), int)
                or not 0 <= row["size"] <= min(acp_workspace.MAX_FILE, budget)
            ):
                limitations.append(f"{name} — full text unavailable within the verified file limit")
                continue
            data = base64.b64decode("".join(row["content"].split()), validate=True)
            if (
                len(data) != row["size"]
                or hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() != blob
            ):
                limitations.append(f"{name} — blob verification failed")
                continue
            record, reason = pr_review_source.record(name, data)
            if reason:
                limitations.append(f"{name} — {reason}")
            if record is None:
                continue
            source[name] = record
            budget -= len(data)
            if name.lower().endswith(".json"):
                try:
                    json.loads(data)
                except (ValueError, RecursionError) as exc:
                    outcome = f"failed ({type(exc).__name__})"
                else:
                    outcome = "passed"
                checks.append(
                    {
                        "kind": "check",
                        "title": "JSON parsing · " + name,
                        "content": f"{outcome} at {head}; Git blob {blob}.",
                    }
                )
        except github_inbox.AccountError:
            raise
        except (SourceError, ValueError, KeyError, UnicodeError, binascii.Error):
            limitations.append(f"{name} — could not retrieve and verify the blob")
            continue
    if limitations:
        checks.append({"kind": "coverage", "title": "Initial changed-file capture", "content": "\n".join(limitations)})
    return source, checks


def pull_material(repo, number, row, *, focus=(), source_limit=6):
    endpoint = f"/repos/{repo}/pulls/{number}"
    head = (row.get("head") or {}).get("sha")
    if not isinstance(head, str) or not SHA.fullmatch(head):
        return (
            [
                {
                    "kind": "coverage",
                    "title": "PR source unavailable",
                    "content": "The PR has no confirmed head SHA. No source or project tests were collected.",
                }
            ],
            {},
            None,
        )
    evidence = [
        {
            "kind": "revision",
            "title": "Pull request revision",
            "content": f"Head: {head}\nBase: {(row.get('base') or {}).get('sha') or 'unknown'}",
        }
    ]
    files, headers = github_inbox.gh_json(endpoint + "/files?per_page=12")
    if not isinstance(files, list):
        raise SourceError("GitHub returned an unreadable PR file list.")
    # Keep the complete file inventory independent of the amount of patch text shared.
    # Truncate each page before retaining it so collecting a large PR stays bounded.
    page = 1
    inventory = []
    remaining = 65536
    while True:
        for item in files:
            name = item.get("filename", "")
            patch = item.get("patch") or ""
            length = len(patch)
            size = min(length, 6000, remaining) if pr_review_source.repository_path(name) else 0
            inventory.append({"filename": name, "sha": item.get("sha"), "status": item.get("status"),
                              "patch": patch[:size], "patch_length": length})
            remaining -= size
        if 'rel="next"' not in headers.get("link", ""):
            break
        if page >= 250:
            break
        page += 1
        files, headers = github_inbox.gh_json(f"{endpoint}/files?per_page=12&page={page}")
        if not isinstance(files, list) or not files:
            raise SourceError("GitHub returned an incomplete PR file list.")
    files = inventory
    confirmed, _ = github_inbox.gh_json(endpoint)
    if (
        (confirmed.get("head") or {}).get("sha") != head
        or (confirmed.get("base") or {}).get("sha") != (row.get("base") or {}).get("sha")
    ):
        raise SourceError("The pull request revision changed while collecting its file list.")
    paths = []
    limitations = []
    withheld = 0
    remaining = 65536
    for item in files:
        patch = item.get("patch") or ""
        name = item.get("filename", "")
        label = pr_review_source.display_path(name)
        paths.append(label)
        eligible = label == name and pr_review_source.repository_path(name)
        if eligible and patch and remaining:
            limit = min(remaining, 6000)
            remaining -= min(len(patch), limit)
            evidence.append(
                {
                    "kind": "diff",
                    "title": name,
                    "content": patch[:limit],
                    "truncated": item["patch_length"] > limit,
                }
            )
            if item["patch_length"] > limit:
                limitations.append(f"{label} — patch excerpt ends at {limit:,} characters")
        else:
            withheld += 1
            reason = ("invalid repository path" if not eligible else "no patch supplied by GitHub" if not item["patch_length"]
                      else "patch budget exhausted")
            limitations.append(f"{label} — {reason}")
    total = confirmed.get("changed_files")
    more_files = 'rel="next"' in headers.get("link", "") or (isinstance(total, int) and total > len(files))
    coverage = f"Captured {len(files)} of {total} changed file records." if isinstance(total, int) else f"Captured {len(files)} changed file records."
    if more_files:
        coverage += " Additional changed files were outside the capture."
    if withheld:
        coverage += f" Patch text was unavailable or withheld for {withheld} files."
    if shortened := sum(bool(e.get("truncated")) for e in evidence):
        coverage += f" {shortened} patch excerpts are truncated."
    evidence.append({"kind": "coverage", "title": "PR patch coverage", "changed_paths": paths,
                     "content": "\n".join([coverage, *limitations])})
    priority = set(focus)
    source, checks = verified_fixture(repo, head, sorted(files, key=lambda f: f["filename"] not in priority), limit=source_limit)
    evidence.extend(checks)
    evidence.append(
        {
            "kind": "coverage",
            "title": "Exact-head fixture",
            "content": f"{len(source)} verified source files at {head}: "
            + (", ".join(source) or "none")
            + ". This is a bounded changed-file fixture. The initial file scan did not run project tests.",
        }
    )
    return evidence, source, head


def feedback_context(repo, number, row, entries):
    """Link incoming feedback to its parent discussion and the current PR commits."""
    head = row["head"]["sha"]
    items, paths = [], [entry["path"] for entry in entries if entry.get("path")]
    base = f"/repos/{repo}"
    def load(path):
        try:
            result, _ = github_inbox.gh_json(base + path)
            return result
        except github_inbox.AccountError:
            raise
        except SourceError as exc:
            items.append({"kind": "coverage", "title": "PR context unavailable", "content": str(exc)})
            return None

    commit = load(f"/commits/{head}")
    if isinstance(commit, dict) and commit.get("sha") == head:
        details = commit.get("commit") or {}
        author = (commit.get("author") or {}).get("login") or (details.get("author") or {}).get("name")
        link = f"https://github.com/{repo}/commit/{head}"
        changed = [f for f in commit.get("files", []) if isinstance(f.get("filename"), str)]
        paths.extend(f["filename"] for f in changed)
        items.append({"kind": "history", "title": "Current head commit",
                      "content": f"{link} by {author}\n{str(details.get('message') or '')[:1800]}\n"
                                 + "\n".join(paths[:100])[:1600]})
        for f in changed[:6]:
            if pr_review_source.source_path(f["filename"]) and f.get("patch"):
                items.append({"kind": "history", "title": "Head commit change · " + f["filename"],
                              "content": f["patch"][:2500]})
    count = row.get("commits")
    if type(count) is int and count > 1:
        page = (count - 1) // 100 + 1
        recent = load(f"/pulls/{number}/commits?per_page=100&page={page}")
        if isinstance(recent, list) and recent and recent[-1].get("sha") == head:
            lines = []
            for c in recent[-10:]:
                sha = c.get("sha") or ""
                if SHA.fullmatch(sha):
                    message = str((c.get("commit") or {}).get("message") or "").partition("\n")[0][:240]
                    author = (c.get("author") or {}).get("login") or ((c.get("commit") or {}).get("author") or {}).get("name")
                    lines.append(f"{sha} · {author} · {message}")
            items.append({"kind": "history", "title": "Recent commits on this PR", "content": "\n".join(lines)})

    def add_comment(c, kind, anchor):
        if not isinstance(c, dict) or type(c.get("id")) is not int:
            return
        actor = (c.get("user") or {}).get("login")
        body = str(c.get("body") or "")
        link = f"https://github.com/{repo}/pull/{number}#{anchor}{c['id']}"
        items.append({"kind": "discussion", "title": kind + " · " + str(actor),
                      "content": f"{link}\n{c.get('created_at', '')}\n{body[:2400]}"})

    for parent in dict.fromkeys(e.get("parent_comment_id") for e in entries):
        if type(parent) is int and parent > 0:
            c = load(f"/pulls/comments/{parent}")
            if isinstance(c, dict) and str(c.get("pull_request_url", "")).casefold() == f"https://api.github.com/repos/{repo}/pulls/{number}".casefold():
                add_comment(c, "Original inline comment", "discussion_r")
                if c.get("path"):
                    paths.append(c["path"])
    if any(e.get("source_kind") == "comment" for e in entries):
        count = row.get("comments") or 1
        page = (count - 1) // 30 + 1
        recent = load(f"/issues/{number}/comments?per_page=30&page={page}")
        if isinstance(recent, list):
            if page > 1 and len(recent) < 8:
                prev = load(f"/issues/{number}/comments?per_page=30&page={page-1}")
                recent = (prev if isinstance(prev, list) else []) + recent
            triggers = {e.get("source_id") for e in entries}
            for c in reversed([c for c in recent if c.get("id") not in triggers][-8:]):
                add_comment(c, "PR discussion", "issuecomment-")
    return items, paths


def feedback_entry(kind, row, repo, number, login, since):
    actor = str((row.get("user") or {}).get("login") or "")
    stamp = timestamp(
        row.get("submitted_at") if kind == "review" else row.get("updated_at") or row.get("created_at")
    )
    identifier = row.get("id")
    if (
        not actor
        or actor.casefold() == login.casefold()
        or type(identifier) is not int
        or identifier < 1
        or not stamp
        or stamp < since
        or row.get("state") == "PENDING"
    ):
        return None
    target = row.get("pull_request_url") or row.get("issue_url")
    if target and str(target).casefold() not in {
        f"https://api.github.com/repos/{repo}/pulls/{number}",
        f"https://api.github.com/repos/{repo}/issues/{number}",
    }:
        return None
    state = str(row.get("state") or kind)
    body = acp_workspace.SECRET.sub("[redacted]", str(row.get("body") or ""))
    location = str(row.get("path") or "")[:500]
    line = row.get("line") or row.get("original_line")
    revision = str(row.get("commit_id") or "")
    identity = fingerprint([kind, identifier, stamp, state, body[:3000]])
    anchor = {"review": "pullrequestreview-", "inline": "discussion_r", "comment": "issuecomment-"}[kind]
    review_id = (
        identifier if kind == "review" else row.get("pull_request_review_id") if kind == "inline" else None
    )
    group = (
        f"review:{review_id}:{actor.casefold()}"
        if type(review_id) is int and not row.get("in_reply_to_id")
        else f"{kind}:{identifier}"
    )
    return identity, {
        "group": group,
        "source_kind": kind,
        "source_id": identifier,
        "review_id": review_id,
        "parent_comment_id": row.get("in_reply_to_id"),
        "path": location,
        "reviewer": actor,
        "review_state": state,
        "review_sha": revision,
        "stamp": stamp,
        "url": f"https://github.com/{repo}/pull/{number}#{anchor}{identifier}",
        "kind": "feedback",
        "title": f"{actor} · {state}",
        "content": f"{stamp}\n{location}{':' + str(line) if line else ''} {revision}\n{body[:65536]}".strip(),
        **({"truncated": True} if len(body) > 65536 else {}),
    }


def feedback(repo, number, login, since, cursor):
    """Stage bounded pages until summary and inline streams have both reached the tail."""
    staged = dict(cursor.get("staged", {}))
    pages = dict(cursor.get("pages", {}))
    etags = dict(cursor.get("etags", {}))
    finished = set(cursor.get("finished", []))
    streams = {
        "review": f"/repos/{repo}/pulls/{number}/reviews",
        "inline": f"/repos/{repo}/pulls/{number}/comments",
        "comment": f"/repos/{repo}/issues/{number}/comments",
    }
    for kind, endpoint in streams.items():
        if kind in finished:
            continue
        page = pages.get(kind, 1)
        params = {"per_page": 50}
        if kind != "review":
            params["since"] = since
        if kind == "inline":
            params.update(sort="created", direction="asc")
        for _ in range(2):
            url = endpoint + "?" + urlencode({**params, "page": page})
            etag = etags.get(kind)
            rows, headers = github_inbox.gh_json(url, etag) if etag else github_inbox.gh_json(url)
            if rows is None and etag:
                finished.add(kind)
                break
            etags.pop(kind, None)
            if not isinstance(rows, list):
                raise SourceError("GitHub returned an unreadable feedback page.")
            for row in rows:
                entry = feedback_entry(kind, row, repo, number, login, since)
                if entry:
                    staged[entry[0]] = entry[1]
            if 'rel="next"' not in headers.get("link", ""):
                finished.add(kind)
                if not rows and page > 1:
                    page -= 1
                elif len(rows) < params["per_page"] and headers.get("etag"):
                    etags[kind] = headers["etag"]
                break
            page += 1
        pages[kind] = page
    if len(finished) < len(streams):
        return {}, {"pages": pages, "etags": etags, "staged": staged, "finished": sorted(finished)}
    return staged, {"pages": pages, "etags": etags}


def current_assignment(row, login, repo, number):
    if row.get("state") != "open" or not any(
        str(user.get("login", "")).casefold() == login.casefold() for user in row.get("assignees", [])
    ):
        return None
    endpoint = f"/repos/{repo}/issues/{number}/events"
    rows, headers = github_inbox.gh_json(endpoint + "?per_page=100")
    # Read the newest bounded pages first so a later unassignment or
    # reassignment cannot be mistaken for the original assignment.
    last_page = 1
    if 'rel="next"' in headers.get("link", ""):
        last = re.search(r'<([^>]+)>; rel="last"', headers["link"])
        page = parse_qs(urlsplit(last[1]).query).get("page", [""])[0] if last else ""
        if not re.fullmatch(r"[1-9][0-9]{0,6}", page):
            raise SourceError("Could not verify the latest assignment page.")
        last_page = int(page)
    event = None
    for page in range(last_page, max(last_page - 3, 0), -1):
        if page > 1:
            timeline, _ = github_inbox.gh_json(endpoint + f"?per_page=100&page={page}")
        else:
            timeline = rows
        if not isinstance(timeline, list):
            raise SourceError("Could not verify the assignment history.")
        event = next(
            (
                e
                for e in reversed(timeline)
                if e.get("event") in ("assigned", "unassigned")
                and str((e.get("assignee") or {}).get("login", "")).casefold() == login.casefold()
            ),
            None,
        )
        if event:
            break
    if not event:
        if last_page > 3:
            raise SourceError("No current assignment was verified within the latest 300 issue events.")
        return None
    if (
        event["event"] != "assigned"
        or type(event.get("id")) is not int
        or not timestamp(event.get("created_at"))
    ):
        return None
    return {"id": event["id"], "at": timestamp(event["created_at"])}


def collect(watch, login, item, since, cursor):
    repo, n, kind = item["repository"], item["number"], item["kind"]
    endpoint = f"/repos/{repo}/{'pulls' if kind == 'pr' else 'issues'}/{n}"
    row, _ = github_inbox.gh_json(endpoint)
    if not isinstance(row, dict) or row.get("number") != n:
        raise SourceError("GitHub could not confirm this issue or PR.")
    user = str((row.get("user") or {}).get("login") or "")
    url = f"https://github.com/{repo}/{'pull' if kind == 'pr' else 'issues'}/{n}"
    if str(row.get("html_url") or "").casefold() != url:
        raise SourceError("GitHub returned a different repository or issue.")
    contributor = watch["inbox_mode"] == "contributor"
    if contributor and (kind != "pr" or user.casefold() != login.casefold()):
        return None
    assigned = watch["inbox_mode"] == "assigned"
    assignment = current_assignment(row, login, repo, n) if assigned else None
    if assigned and (not assignment or assignment["at"] < since):
        return None
    if row.get("state") == "closed":
        return None
    evidence = [
        {"kind": "source", "title": "GitHub request", "content": url},
        {
            "kind": "request",
            "title": "Opened by " + user,
            "content": acp_workspace.SECRET.sub("[redacted]", str(row.get("body") or ""))[:6000],
        },
    ]
    owner_authored = kind == "pr" and user.casefold() == login.casefold()
    tracks_reviews = owner_authored and (contributor or watch["inbox_mode"] == "maintainer")
    if tracks_reviews and cursor.get("delivery"):
        responses, cursor = cursor["delivery"], {"pages": cursor["pages"], "etags": cursor.get("etags", {})}
    else:
        responses, cursor = feedback(repo, n, login, since, cursor) if tracks_reviews else ({}, {})

    head = (row.get("head") or {}).get("sha") if kind == "pr" else None
    if kind == "pr" and (not isinstance(head, str) or not SHA.fullmatch(head)):
        raise SourceError("GitHub could not confirm the PR head. The watch will retry.")
    if kind == "issue":
        evidence.append(
            {
                "kind": "coverage",
                "title": "Issue scope",
                "content": "The report includes the issue text. Verify it against the linked project before proposing a fix.",
            }
        )
    if assignment:
        evidence.append(
            {
                "kind": "source",
                "title": "Current assignment",
                "content": f"Assigned to {login} on {assignment['at']}. GitHub issue event {assignment['id']}.",
            }
        )
    label = (
        "Issue assigned to you"
        if assigned
        else "Feedback on your PR"
        if contributor
        else "Pull request revision"
        if kind == "pr"
        else "New issue"
    )
    return {
        "title": f"{label} · {repo}#{n}: "
        + acp_workspace.SECRET.sub("[redacted]", str(row.get("title") or ""))[:160],
        "evidence": evidence,
        "responses": responses,
        "cursor": cursor,
        "row": row,
        "head": head,
        "author": user,
        "owner_authored": owner_authored,
        "assignment": assignment,
    }


@dataclass(frozen=True)
class ReceiptScope:
    local: str
    shared: str | None
    aliases: tuple[str, ...]

    def seen(self, store, identity, observed):
        local_key = self.local + identity
        local = store.setting(local_key, None)
        if not self.shared:
            return bool(local)
        shared_key = self.shared + identity
        shared = store.setting(shared_key, None)
        if local:
            if not shared:
                observed[shared_key] = local
            return True
        if shared:
            observed[local_key] = shared
            return True
        for prefix in self.aliases:
            if prior := store.setting(prefix + identity, None):
                observed[local_key] = prior
                observed[shared_key] = prior
                return True
        return False

    def record(self, store, identity, sensor_id):
        store.set_setting(self.local + identity, sensor_id)
        if self.shared:
            store.set_setting(self.shared + identity, sensor_id)


def receipt_scopes(store, project, watch, login, item, manual):
    # Explicit watches and owner-triggered checks keep their checkout scope.
    automatic = not manual and watch.get("follows_project_role")
    aliases = []
    if automatic:
        # Older builds only wrote per-project receipts. Honor those when the
        # same review is first seen by another enrolled checkout after upgrade.
        aliases = [row[0] for row in store.db.execute("""
            SELECT DISTINCT json_extract(data,'$.project_id') FROM objects WHERE kind='watch'
              AND json_extract(data,'$.follows_project_role')=1 AND lower(json_extract(data,'$.repository'))=?
              AND lower(json_extract(data,'$.account'))=? AND json_extract(data,'$.project_id')!=?
        """, (item["repository"].casefold(), login.casefold(), project["id"]))]

    def scope(mode):
        subject = [login.casefold(), item["key"], mode]
        def prefix(key):
            return "github-role:" + fingerprint(key) + ":"
        return ReceiptScope(prefix([project["id"], *subject]), prefix(subject) if automatic else None,
                            tuple(prefix([p, *subject]) for p in aliases))
    return scope(watch["inbox_mode"]), scope("contributor")


def event_groups(store, scope, review_scope, report, item, contributor):
    groups = {}
    observed = report["observed_receipts"] = {}
    for identity, entry in report["responses"].items():
        if not review_scope.seen(store, identity, observed):
            groups.setdefault(entry["group"], []).append((identity, entry))
    reviews = sorted(groups.values(), key=lambda group: min(e["stamp"] for _, e in group))
    # Keep the rest in this subject's durable cursor and deliver on following polls.
    if len(reviews) > 4:
        report["cursor"]["delivery"] = {
            key: entry for group in reviews[4:] for key, entry in group
        }
    events = [(review_scope, group) for group in reviews[:4]]
    if not contributor and not item.get("sweep_only"):
        assignment = report.get("assignment")
        identity = f"assignment:{assignment['id']}" if assignment else report["head"] or "opened"
        if not scope.seen(store, identity, observed):
            events.insert(0, (scope, [(identity, {})]))
    return events


def record_event(store, watch, project, item, report, scope, group, material, fixture, stamp, manual):
    # A review summary and its inline comments form one conversation. A later
    # discussion reply has its own receipt, even on an unchanged pull request.
    fresh = [(key, entry) for key, entry in group if not scope.seen(store, key, report["observed_receipts"])]
    if not fresh:
        return None
    entries = sorted(
        (entry for _, entry in fresh if entry),
        key=lambda e: (e["source_kind"] != "review", e["stamp"], e["source_id"]),
    )
    primary = entries[0] if entries else {}
    title = report["title"]
    if entries:
        title = (
            f"{primary['reviewer']} · {title.replace('Pull request revision', 'Feedback on your PR', 1)}"
        )
    chat = None
    # GitHub can expose the summary before every inline note is indexed.
    # Preserve the review's conversation when its remaining evidence arrives.
    review_key = None
    observed_watch = watch
    if primary.get("group", "").startswith("review:"):
        review_key = "chat:" + primary["group"]
        for prefix in (scope.local, scope.shared, *scope.aliases):
            if not prefix or not (existing := store.setting(prefix + review_key, None)):
                continue
            try:
                saved = store.get("chat", existing)
                if saved.get("archived"):
                    continue
                if saved.get("project_id") != project["id"]:
                    owner = store.get("watch", saved["watch_id"])
                    if (not scope.shared or not owner.get("follows_project_role")
                            or owner.get("repository") != item["repository"]
                            or str(owner.get("account")).casefold() != report["author"].casefold()
                            or not current_scope(store, owner, False)):
                        continue
                    watch, project = owner, store.get("project", owner["project_id"])
            except Problem as exc:
                if exc.status not in (404, 410):
                    raise
            else:
                chat = saved
                store.update("watch", watch["id"], watch_chat_id=chat["id"])
                break
    if chat is None:
        chat = watch_chats.new_report(store, watch, title)
    if review_key:
        scope.record(store, review_key, chat["id"])
    github_event = (
        "pr_review"
        if entries
        else "pull_request"
        if item["kind"] == "pr"
        else "assignment"
        if report.get("assignment")
        else "issue"
    )
    sensor = store.add(
        "run",
        chat_id=chat["id"],
        project_id=project["id"],
        watch_id=watch["id"],
        origin="watch",
        provider="github-inbox",
        status="completed",
        repository=item["repository"],
        subject_number=item["number"],
        remote_kind=item["kind"],
        github_event=github_event,
        owner_authored=report["owner_authored"],
        github_work="feedback_fix" if entries else "pr_review" if item["kind"] == "pr" else "issue_fix",
        review_id=primary.get("review_id"),
        reviewer=primary.get("reviewer"),
        review_state=primary.get("review_state"),
        review_sha=primary.get("review_sha"),
        assignment_event=(report.get("assignment") or {}).get("id"),
        title=title,
        summary=title,
        evidence=[*report["evidence"][:2], *entries, *report["evidence"][2:], *material],
        revision=report["head"] or item["stamp"],
        source_fixture=fixture,
        outcome="unreviewed",
        finished_at=stamp,
        started_at=stamp,
    )
    store.add("message", role="system", chat_id=chat["id"], run_id=sensor["id"], content=title)
    agent = queue_watch(store, watch, sensor, manual_trigger=manual)
    for key, _ in fresh:
        scope.record(store, key, sensor["id"])
    if watch["id"] != observed_watch["id"]:
        owner_scope = receipt_scopes(store, project, watch, report["author"], item, True)[1]
        for key, _ in fresh:
            owner_scope.record(store, key, sensor["id"])
        store.update("watch", watch["id"], last_run_id=sensor["id"])
    return {"chat": chat, "run": sensor, "agent_run": agent}


def current_scope(store, watch, manual):
    try:
        current = store.get("watch", watch["id"])
        project = store.get("project", watch["project_id"])
    except Problem as exc:
        if exc.status in (404, 410):
            return None
        raise
    fields = (
        "project_id",
        "organization",
        "repository",
        "inbox_mode",
        "enabled",
        "interval_seconds",
        "account",
        "role_retired",
        "role_started_at",
        "checkout_repository",
    )
    if any(current.get(k) != watch.get(k) for k in fields):
        return None
    if (
        not scope_current(current, project)
        or current.get("follows_project_role")
        and not current.get("enabled")
    ):
        return None
    if not manual and not watch_enabled(current, project, store.setting("preferences", {})):
        return None
    return current


async def collect_subject(store, project, watch, login, item, since, manual):
    cursor_key = f"github-feedback-pages:{watch['id']}:{item['key']}"
    report = await asyncio.to_thread(collect, watch, login, item, since, store.setting(cursor_key, {}))
    if not report:
        return None
    scope, review_scope = receipt_scopes(store, project, watch, login, item, manual)
    report["groups"] = event_groups(
        store, scope, review_scope, report, item, watch["inbox_mode"] == "contributor"
    )
    material, fixture = [], None
    if report.get("groups") and item["kind"] == "pr":
        material, source, _ = await asyncio.to_thread(
            pull_material, item["repository"], item["number"], report["row"]
        )
        fixture = artifacts.save(store.directory, json.dumps(source).encode())
    return item, report, cursor_key, material, fixture


async def check(watches, watch, project, *, manual=False):
    store = watches.store
    stamp = now()
    shared_retry = active_github_retry(store, stamp)
    if shared_retry:
        return {"status": "backoff", "watch": poll_schedule(watch, shared_retry),
                "retry_at": max(shared_retry, watch.get("retry_at") or ""), "error": "GitHub is limiting requests."}
    if watch.get("retry_at") and watch["retry_at"] > stamp:
        return {"status": "backoff", "watch": watch}
    original = watch
    try:
        profile, _ = await asyncio.to_thread(github_inbox.gh_json, "/user")
        login = profile.get("login")
        if (
            not isinstance(login, str)
            or not LOGIN.fullmatch(login)
            or watch.get("account")
            and watch["account"].casefold() != login.casefold()
        ):
            raise SourceError("Restore this watch's original GitHub account.")
        first = not watch.get("account")
        if first:
            target = (
                "/orgs/" + watch["organization"]
                if watch.get("organization")
                else "/repos/" + watch["repository"]
            )
            scope, _ = await asyncio.to_thread(github_inbox.gh_json, target)
            if str(scope.get("login") or scope.get("full_name") or "").casefold() != (
                watch.get("organization") or watch["repository"]
            ):
                raise SourceError("GitHub could not confirm the selected scope.")
            if (
                watch.get("resolve_fork_parent")
                and watch["inbox_mode"] == "contributor"
                and scope.get("fork")
            ):
                parent = str((scope.get("parent") or {}).get("full_name") or "").casefold()
                if not REPOSITORY.fullmatch(parent) or parent.split("/")[1] in (".", ".."):
                    raise SourceError("GitHub could not confirm this fork's upstream repository.")
                watch = {**watch, "repository": parent}
        since = (
            watch.get("start_at")
            or timestamp(watch.get("role_started_at"))
            or timestamp(
                (datetime.now(timezone.utc) - timedelta(days=watch.get("backfill_days", 0))).isoformat()
            )
        )
        baseline = first and not watch.get("backfill_days") and not watch.get("role_started_at")
        contributor = watch["inbox_mode"] == "contributor"
        streams = (
            ("pr", "authored")
            if contributor
            else ("issue",)
            if watch["inbox_mode"] == "assigned"
            else ("issue", "pr", "authored")
        )
        cursors = dict(watch.get("role_cursors") or {})
        known = dict(watch.get("role_seen") or {})
        pending_key = "github-feedback-pending:" + watch["id"]
        items = dict(store.setting(pending_key, {}))
        backlog = False
        for stream in streams:
            sweep = stream == "authored"
            if sweep and baseline:
                continue
            initial = "1970-01-01T00:00:00Z" if sweep else watch.get("watermark") or since
            rows, cursors[stream], more = await asyncio.to_thread(
                search_page,
                watch,
                login,
                "pr" if sweep else stream,
                cursors.get(stream, [initial, 1]),
                sweep=sweep,
            )
            if not sweep and not more:
                # Search indexing can lag the resource itself. Replay a bounded
                # overlap on every completed pass; event receipts absorb repeats.
                overlap = datetime.fromisoformat(cursors[stream][0]) - timedelta(minutes=30)
                floor = max(since, timestamp(overlap.isoformat()))
                # An empty search must not walk an idle repository back in time.
                if rows:
                    cursors[stream] = [floor, 1]
            backlog |= more and not sweep
            for row in rows:
                if sweep:
                    items.setdefault(row["key"], {**row, "sweep_only": True})
                elif row["stamp"] > known.get(row["key"], ""):
                    items[row["key"]] = {**items.get(row["key"], {}), **row, "sweep_only": False}
                if not sweep:
                    known[row["key"]] = row["stamp"]
        pending = {}
        reports = []
        reads = 0
        for item in [] if baseline else items.values():
            if item.get("retry_at", "") > stamp or reads >= 12:
                pending[item["key"]] = item
                continue
            reads += 1
            try:
                collected = await collect_subject(store, project, watch, login, item, since, manual)
            except github_inbox.AccountError:
                raise
            except SourceError as exc:
                attempts = min(item.get("attempts", 0) + 1, 8)
                if isinstance(exc, SourceMissing) and attempts >= 3:
                    # A later search update or authored-PR sweep can rediscover it.
                    continue
                pending[item["key"]] = {
                    **item,
                    "attempts": attempts,
                    "retry_at": next_time(min(86400, exc.retry_after * 2 ** (attempts - 1))),
                    "error": str(exc),
                }
                continue
            if collected:
                reports.append(collected)
                cursor = collected[1]["cursor"]
                if "staged" in cursor or cursor.get("delivery"):
                    pending[item["key"]] = {
                        k: v for k, v in item.items() if k not in ("retry_at", "error", "attempts")
                    }
        if items and not baseline:
            after, _ = await asyncio.to_thread(github_inbox.gh_json, "/user")
            if str(after.get("login")).casefold() != login.casefold():
                raise SourceError("The GitHub account changed during collection.")
    except (SourceError, KeyError, OSError, TypeError, ValueError) as exc:
        if not current_scope(store, original, manual):
            return {"status": "superseded", "watch": original}
        retry = next_time(getattr(exc, "retry_after", 300))
        if isinstance(exc, github_inbox.AccountError) and exc.status == "rate_limited":
            # All role watches use the same signed-in GitHub CLI and search allowance.
            store.set_setting("github-role-retry-at", max(store.setting("github-role-retry-at", ""), retry))
        watch = store.update(
            "watch",
            original["id"],
            last_status="error",
            last_error=str(exc),
            retry_at=retry,
            next_check_at=retry,
            last_checked_at=stamp,
        )
        return {"status": "error", "watch": watch}
    results = []
    with store.transaction():
        current = current_scope(store, original, manual)
        if not current:
            return {"status": "superseded", "watch": original}
        last_id = current.get("last_run_id")
        for item, report, cursor_key, material, fixture in reports:
            store.set_setting("github-observed:" + watch["id"] + ":" + item["repository"], True)
            if report["cursor"]:
                store.set_setting(cursor_key, report["cursor"])
            for scope, group in report.get("groups", []):
                recorded = record_event(
                    store, watch, project, item, report, scope, group, material, fixture, stamp, manual
                )
                if recorded:
                    results.append(recorded)
                    if recorded["run"]["watch_id"] == watch["id"]:
                        last_id = recorded["run"]["id"]
            # Keep both scopes current when a previous checkout or an older build
            # delivered the event. A later manual check should only collect new activity.
            for key, sensor_id in report.get("observed_receipts", {}).items():
                store.set_setting(key, sensor_id)
        store.set_setting(pending_key, pending)
        outcome = "requests" if results else "baseline" if first else "unchanged"
        errors = [item for item in pending.values() if item.get("error")]
        coverage = (
            f"{len(errors)} GitHub item(s) could not be read. Their checks will retry."
            if errors
            else "More activity is available. The next check resumes from the saved page."
            if backlog or pending
            else None
        )
        label = {}
        if (watch.get("follows_project_role") and original.get("repository") != watch.get("repository")
                and original.get("name") == f"{project['role']} · {original['repository']}"):
            label["name"] = f"{project['role']} · {watch['repository']}"
        watch = store.update(
            "watch",
            watch["id"],
            **label,
            last_status=outcome,
            last_checked_at=stamp,
            last_error=None,
            retry_at=None,
            next_check_at=next_time(
                min(60, watch["interval_seconds"]) if backlog or pending else watch["interval_seconds"]
            ),
            last_run_id=last_id,
            account=login,
            start_at=since,
            repository=watch.get("repository"),
            role_cursors=cursors,
            role_seen=dict(sorted(known.items(), key=lambda x: x[1], reverse=True)[:500]),
            coverage=coverage,
        )
    return {"status": outcome, "watch": watch, "results": results, **(results[-1] if results else {})}
