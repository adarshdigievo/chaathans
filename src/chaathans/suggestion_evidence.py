"""Recover verifiable dependencies from the sources of old and newly generated cards."""

import json
import os
import re
from pathlib import Path

from . import git_actions, project_inspect
from .acp_workspace import SECRET, source_path
from .github_source import REPOSITORY


# A PR named as background for post-merge work is not an open-PR dependency.
SUBJECT = r"(?:(?:draft |open )?(?:PR|pull request|issue)\s+)?(?:[\w.-]+(?:/[\w.-]+)?\s*)?#([1-9]\d{0,12})\b"
OPEN_WORK = re.compile(
    r"(?:^(?:(?:finish|complete|resume) (?:the )?)?(?:review(?: of)?|approve|merge|re-open)\s+"
    r"|^(?:fix|address|resolve|update) [^\n.!?]{0,100}?\b(?:in|on)\s+"
    r"|\b(?:on the branch for|before merging)\s+)" + SUBJECT, re.I | re.M)
AFTER_MERGE = re.compile(
    r"\b(?:post[- ]merge|(?:after|once)\s+(?:(?:this|the|that)\s+)?(?:(?:PR|pull request)(?:\s+#\d+)?\s+|it\s+)?"
    r"(?:(?:is|was|has(?: been)?)\s+)?(?:merges?|merged|merging|lands?|landed|closes?|closed)|regardless of (?:PR |merge )?status)\b", re.I)
FOLLOWUP_ISSUE = re.compile(r"\bfollow[- ]up issues?\b", re.I)
REVIEW_ACTION = re.compile(
    r"\b(?:triage|resolve|address|list|recover|verify|fix|draft|reply|respond|finish|update)\b"
    r"[^\n.!?]{0,110}\b(?:review (?:findings?|feedback|comments?|threads?)|reviewer(?:s|['’]s)?\b|PR comments?)\b", re.I)
PR_MENTION = re.compile(
    r"\b(?:PR|pull request)\s+(?:([\w.-]+/[\w.-]+)\s*)?#([1-9]\d{0,12})\b"
    r"(?:\s+(?:in|of|on)\s+`?([\w.-]+/[\w.-]+))?", re.I)
THIS_PR = re.compile(r"\b(?:this|the|that) (?:PR|pull request)\b", re.I)
URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/(pull|issues)/([1-9]\d{0,12})(?![\w])", re.I)
SHORT = re.compile(r"(?<![\w./-])([\w.-]+/[\w.-]+)#([1-9]\d{0,12})\b")
REVISION = re.compile(r"\b[0-9a-f]{7,40}\b", re.I)
REVIEW_TASK = re.compile(r"\b(?:findings?|review|revision|patch|PR|pull request)\b", re.I)
BINDING_VERSION = 2


def cited_revisions(store, run):
    shas = REVISION.findall(run.get("summary") or "")
    if not shas:
        return
    sensors = store.db.execute("""SELECT json_extract(data,'$.repository'),json_extract(data,'$.subject_number'),
        json_extract(data,'$.revision') FROM objects WHERE kind='run' AND json_extract(data,'$.chat_id')=?
        AND json_extract(data,'$.project_id') IS ? AND json_extract(data,'$.provider')='github-inbox'
        AND json_extract(data,'$.remote_kind')='pr'""", (run["chat_id"], run.get("project_id")))
    for repo, number, revision in sensors:
        if (isinstance(repo, str) and REPOSITORY.fullmatch(repo) and type(number) is int and number > 0
                and isinstance(revision, str) and re.fullmatch(r"[a-f0-9]{40}", revision)
                and any(revision.startswith(sha.lower()) for sha in shas)):
            yield f"https://github.com/{repo.lower()}/pull/{number}", revision


def review_quote(content, text, chat_id):
    if not content.lstrip().startswith("{"):
        return None
    try:
        report = json.loads(content)
    except (ValueError, RecursionError):
        return None
    findings = report.get("findings") if isinstance(report, dict) else None
    if not isinstance(findings, list):
        return None
    matches = []
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        path, line, quote = (finding.get(key) for key in ("file", "line", "quote"))
        if (not isinstance(path, str) or not source_path(path) or path not in text
                or type(line) is not int or line < 1 or not re.search(rf"(?:line\s+|:){line}\b", text, re.I)
                or not isinstance(quote, str) or not 10 <= len(quote.strip()) <= 500 or SECRET.search(quote)):
            continue
        matches.append({"chat_id": chat_id, "file": path, "quote": quote.strip()})
    return matches[0] if len(matches) == 1 else None


def bindings(store, item):
    """Use only the card's own project and cited sources. Never infer a repository from its folder name."""
    from .pull_requests import identity, watch_reference

    action = item["title"] + "\n" + item["prompt"]
    text = action + "\n" + item["reason"]
    action = URL.sub(lambda m: f"{'PR' if m[2].lower() == 'pull' else 'issue'} {m[1]}#{m[3]}", action)
    numbers = set(OPEN_WORK.findall(action))
    mentions = PR_MENTION.findall(action)
    qualified = SHORT.findall(action)
    mentions_pr = mentions or THIS_PR.search(action) or (qualified and not re.search(r"\bissue\s+[\w./-]*#", action, re.I))
    post_merge = AFTER_MERGE.search(text)
    review = bool(item["kind"] == "task" and REVIEW_ACTION.search(action) and mentions_pr and not post_merge)
    if review:
        numbers.update(number for _, number, _ in mentions)
        numbers.update(number for _, number in qualified)
    needs_open = not post_merge and (review or not FOLLOWUP_ISSUE.search(action))
    wants_open = needs_open and (len(numbers) == 1 or review and not numbers)
    wants_revision = item["kind"] == "task" and REVIEW_TASK.search(action) and needs_open
    wants_quote = item["kind"] == "task" and re.search(r"(?:line\s+|:)\d+\b", text, re.I)
    result = {"version": BINDING_VERSION}
    targets, revisions, quotes = set(), set(), []
    qualifiers = {repo.casefold() for repo, number in qualified if number in numbers}
    if review:
        qualifiers.update(repo.rstrip(".,").casefold() for before, _, after in mentions for repo in (before, after) if repo)

    def add_target(repo, segment, number):
        if (REPOSITORY.fullmatch(repo) and (not numbers or number in numbers)
                and (not qualifiers or repo.casefold() in qualifiers) and (not review or segment == "pull")):
            targets.add(f"https://github.com/{repo.lower()}/{segment}/{number}")

    def read_targets(content):
        for repo, segment, number in URL.findall(content):
            add_target(repo, segment.lower(), number)
        if review or re.search(r"\b(?:PR|pull request)\b", action, re.I):
            for repo, number in SHORT.findall(content):
                add_target(repo, "pull", number)
    for ref in item["sources"]:
        if ref["kind"] not in {"chat", "run"}:
            continue
        row = store.get(ref["kind"], ref["id"])
        if row.get("project_id") != item.get("project_id"):
            continue
        if ref["kind"] == "run":
            # A recorded report must actually name the watched revision. An unrelated
            # task in the same PR chat can remain useful across multiple pushes.
            if wants_revision:
                revisions.update(cited_revisions(store, row))
            if review and wants_open:
                read_targets((row.get("title") or "") + "\n" + (row.get("summary") or ""))
                if row.get("remote_kind") == "pr" and (target := identity(row.get("repository"), row.get("subject_number"))):
                    add_target(target[0], "pull", str(target[1]))
            continue
        native = row.get("native_import") or {}
        if not wants_open and not (native.get("cwd") and wants_quote):
            continue
        if review and wants_open:
            attached = native.get("pull_request")
            imported = identity(attached.get("repository"), attached.get("number")) if isinstance(attached, dict) else None
            for target in (imported, watch_reference(store, row)):
                if target:
                    add_target(target[0], "pull", str(target[1]))
        if wants_open:
            read_targets(row.get("title") or "")
            # A PR link can precede dozens of review turns. Check the whole cited
            # conversation so an older conflicting link also counts as ambiguous.
            messages = store.db.execute("""SELECT json_extract(data,'$.content') AS content
                FROM objects WHERE kind='message' AND json_extract(data,'$.chat_id')=?
                AND json_extract(data,'$.role') IN ('user','assistant')
                AND (instr(lower(content),'github.com/') OR instr(content,'#'))""", (row["id"],))
            for (content,) in messages:
                read_targets(content)
                if len(targets) > 1:
                    break
        if native.get("cwd") and wants_quote:
            messages = store.db.execute("""SELECT substr(json_extract(data,'$.content'),1,16000)
                FROM objects WHERE kind='message' AND json_extract(data,'$.chat_id')=?
                AND json_extract(data,'$.role')='assistant' ORDER BY seq DESC LIMIT 32""", (row["id"],))
            for (content,) in messages:
                if content and (quote := review_quote(content, text, row["id"])):
                    quotes.append(quote)
    if wants_open and len(targets) == 1 and len(qualifiers) <= 1:
        result["url"] = targets.pop()
    if len(revisions) == 1:
        url, revision = revisions.pop()
        if (item.get("requires_open_url") or result.get("url") or url) == url:
            result.update(url=url, revision=revision)
    if quotes and all(q == quotes[0] for q in quotes):
        result["finding"] = quotes[0]
    return result


def changed_quote_digest(project_path, cwd, finding):
    """Only inspect the imported checkout if the selected repository still owns it."""
    project = project_inspect.checkout_root(project_path)
    candidate = Path(cwd)
    if not candidate.is_absolute() or candidate.resolve() != candidate:
        return False
    registered = git_actions.git(project, "worktree", "list", "--porcelain", "-z", env=project_inspect.LOCAL_GIT_ENV)
    # Git for Windows reports worktree paths with forward slashes.
    if b"worktree " + os.fsencode(candidate.as_posix()) not in registered.split(b"\0"):
        return False
    root = project_inspect.checkout_root(candidate)
    file = project_inspect.read_file(root, finding["file"])
    if not file["binary"] and not file["truncated"] and finding["quote"] not in file["content"]:
        from hashlib import sha256
        return sha256(file["content"].encode()).hexdigest()
    return None
