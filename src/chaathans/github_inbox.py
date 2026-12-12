"""Read mentions and review requests from an explicitly selected GitHub repository or organization."""

import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone, timedelta
from urllib.parse import urlencode, urlsplit

from . import watch_chats
from . import artifacts
from .github_source import REPOSITORY, SourceError, SourceMissing, repo_name
from .orchestration import fingerprint, queue_watch
from .acp_workspace import SECRET
from .store import now
from .upstream import next_time


def gh_environment():
    # Use the local CLI's own sign-in. Omit API tokens from the host environment.
    env = {
        k: os.environ[k]
        for k in (
            "HOME",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "SystemRoot",
            "PATH",
            "GH_CONFIG_DIR",
            "XDG_CONFIG_HOME",
            "LANG",
            "TMP",
            "TEMP",
        )
        if k in os.environ
    }
    env.update(GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", GH_PAGER="cat", GH_HOST="github.com")
    return env


class AccountError(SourceError):
    """A credential or rate-limit failure applies to the entire poll."""

    def __init__(self, message, retry_after=300, *, status="forbidden"):
        super().__init__(message, retry_after)
        self.status = status


class MissingCLI(SourceError):
    pass


def gh_executable():
    if path := shutil.which("gh"):
        return path
    from .agent_runtime import executable

    return executable("gh")


def gh_json(endpoint, modified=None):
    executable = gh_executable()
    if not executable:
        raise MissingCLI("Install the GitHub CLI and sign in on this host.")
    env = gh_environment()
    args = [executable, "api", "--hostname", "github.com", "--method", "GET", "--include"]
    if modified:
        if "\r" in modified or "\n" in modified:
            raise SourceError("GitHub returned an invalid conditional request header.")
        header = "If-None-Match" if modified.startswith(('"', 'W/"')) else "If-Modified-Since"
        args.extend(["--header", f"{header}: {modified}"])
    args.append(endpoint)
    try:
        p = subprocess.run(
            args,
            cwd=tempfile.gettempdir(),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=15,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise SourceError("The signed-in GitHub CLI did not return in time.") from exc
    if len(p.stdout) > 2_097_152:
        raise SourceError("The repository inbox response exceeds its size limit.")
    head, sep, body = p.stdout.replace(b"\r\n", b"\n").partition(b"\n\n")
    headers = {}
    for line in head.decode(errors="replace").splitlines()[1:]:
        key, divider, value = line.partition(":")
        if divider:
            headers[key.casefold()] = value.strip()
    if re.match(rb"HTTP/[\d.]+ 304\b", head):
        return None, headers
    if p.returncode:
        diagnostic = (p.stderr or b"").lower()
        if (re.match(rb"HTTP/[\d.]+ 429\b", head) or headers.get("x-ratelimit-remaining") == "0"
                or "retry-after" in headers or b"rate limit" in diagnostic):
            try:
                delay = int(headers.get("retry-after") or max(60, int(headers.get("x-ratelimit-reset", 0)) - time.time()))
            except (ValueError, OverflowError):
                delay = 60
            raise AccountError("GitHub has limited requests. Try again after the reset.", delay, status="rate_limited")
        if (re.match(rb"HTTP/[\d.]+ 401\b", head) or b"gh auth login" in diagnostic
                or b"not logged in" in diagnostic or b"bad credentials" in diagnostic):
            raise AccountError("Sign in to GitHub CLI on this computer.", status="signed_out")
        if re.match(rb"HTTP/[\d.]+ (404|410)\b", head):
            raise SourceMissing("This GitHub item was removed or is no longer accessible.")
        if re.match(rb"HTTP/[\d.]+ 403\b", head):
            raise AccountError("Check the signed-in GitHub account and its access to the repository.")
        if not re.match(rb"HTTP/[\d.]+ ", head):
            raise SourceError("Could not reach GitHub. Check the network connection and try again.")
        raise SourceError("GitHub could not complete this request. Try again.")
    try:
        return json.loads(body if sep else p.stdout), headers
    except ValueError as exc:
        raise SourceError("The GitHub CLI returned an unreadable repository record.") from exc


def inbox(repository, modified, organization=None):
    scoped_repo = repo_name(repository) if not organization else None
    if organization and not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?", organization):
        raise SourceError("Choose a GitHub organization login.")
    profile, _ = gh_json("/user")
    login = profile.get("login")
    if not login or not isinstance(login, str):
        raise SourceError("The host's GitHub account could not be verified.")
    endpoint = f"/repos/{scoped_repo}/notifications" if scoped_repo else "/notifications"
    query = endpoint + "?all=true&per_page=100"
    rows, headers = gh_json(query, modified)
    if rows is None:
        return {"login": login, "unchanged": True}
    if not isinstance(rows, list):
        raise SourceError("GitHub returned an unreadable list of notifications.")
    more = 'rel="next"' in headers.get("link", "")
    # GitHub has no organization notification endpoint. Filter its authenticated
    # inbox locally before fetching any subject or persisting repository details.
    for page in (2, 3):
        if not more:
            break
        extra, links = gh_json(query + "&page=" + str(page))
        if not isinstance(extra, list):
            raise SourceError("GitHub returned an unreadable list of notifications.")
        rows.extend(extra)
        more = 'rel="next"' in links.get("link", "")
    threads = {}
    watermark = ""
    for row in rows:
        if not isinstance(row, dict):
            continue
        resource = row.get("repository") or {}
        repo = str(resource.get("full_name") or "").casefold()
        if not REPOSITORY.fullmatch(repo) or repo.split("/")[1] in (".", ".."):
            continue
        owner = resource.get("owner") or {}
        if (
            scoped_repo
            and repo != scoped_repo
            or organization
            and (
                repo.split("/")[0] != organization
                or owner.get("type", "Organization") != "Organization"
                or str(owner.get("login", organization)).casefold() != organization
            )
        ):
            continue
        watermark = max(watermark, str(row.get("updated_at") or ""))
        if row.get("reason") not in {"mention", "team_mention", "review_requested"}:
            continue
        subject = row.get("subject") or {}
        target = urlsplit(subject.get("url") or "")
        matched = re.fullmatch(
            rf"/repos/{re.escape(repo)}/(issues|pulls)/([1-9][0-9]*)", target.path, re.I
        )
        if not matched or target.scheme != "https" or target.netloc != "api.github.com":
            continue
        kind, number = matched.groups()
        number = str(int(number))
        identifier = str(row["id"])
        if identifier in threads and threads[identifier]["updated_at"] >= str(row["updated_at"]):
            continue
        threads[identifier] = {
            "thread_id": identifier,
            "repository": repo,
            "updated_at": str(row["updated_at"]),
            "reason": row["reason"],
            "subject": SECRET.sub("[redacted]", str(subject.get("title") or "GitHub request"))[:500],
            "latest_comment_url": subject.get("latest_comment_url"),
            "endpoint": f"/repos/{repo}/{kind.lower()}/{number}",
            "url": f"https://github.com/{repo}/{'pull' if kind.lower() == 'pulls' else 'issues'}/{number}",
        }
    try:
        minimum = max(60, int(headers.get("x-poll-interval", "60")))
    except ValueError:
        minimum = 60
    return {
        "login": login,
        "threads": list(threads.values()),
        "watermark": watermark,
        "more": more,
        "minimum": minimum,
        "modified": headers.get("last-modified"),
    }


MENTION = re.compile(r"(?<![\w@/])@([a-z0-9-]+(?:/[a-z0-9_-]+)?)(?![\w/-])", re.I)


def recipients(body):
    return {name.casefold() for name in MENTION.findall(body)}


def recent_mention(thread, login, since, targets):
    repo = thread["repository"]
    number = thread["endpoint"].rsplit("/", 1)[1]
    kinds = ["issues", "pulls"] if "/pulls/" in thread["endpoint"] else ["issues"]
    selected = None
    for kind in kinds:
        query = urlencode({"per_page": 100, **({"since": since} if since else {})})
        comments, _ = gh_json(f"/repos/{repo}/{kind}/{number}/comments?{query}")
        if not isinstance(comments, list):
            raise SourceError("GitHub returned an unreadable comment list.")
        for comment in comments:
            if not isinstance(comment, dict):
                continue
            stamp = str(comment.get("updated_at") or comment.get("created_at") or "")
            source = str(comment.get("issue_url") or comment.get("pull_request_url") or "").casefold()
            actor = str((comment.get("user") or {}).get("login", "")).casefold()
            if (source in targets and stamp >= since and actor != login and type(comment.get("id")) is int
                    and login in recipients(str(comment.get("body") or ""))
                    and (not selected or (stamp, comment["id"]) > selected[:2])):
                selected = stamp, comment["id"], comment, f"/repos/{repo}/{kind}/comments/{comment['id']}"
    return selected[2:] if selected else None


def details(thread, login, seen_at, since):
    login = login.casefold()
    row, _ = gh_json(thread["endpoint"])
    if not isinstance(row, dict):
        raise SourceError("The requested issue or pull request was unavailable.")
    reason = thread["reason"]
    if reason == "review_requested" and (
        row.get("state") == "closed"
        or (isinstance(row.get("requested_reviewers"), list) and not row.get("requested_teams")
            and all(str(reviewer.get("login", "")).casefold() != login.casefold() for reviewer in row["requested_reviewers"]))
    ):
        return None
    event = thread["updated_at"]
    evidence = [
        {"kind": "source", "title": "GitHub request", "content": thread["url"]},
        {
            "kind": "request",
            "title": "Request context",
            "content": SECRET.sub("[redacted]", str(row.get("body") or "No description was provided."))[
                :6000
            ],
        },
    ]
    if thread.get("latest_comment_url"):
        comment_url = urlsplit(str(thread["latest_comment_url"]))
        repo = thread["repository"]
        valid = re.fullmatch(
            rf"/repos/{re.escape(repo)}/(?:issues|pulls)/comments/[1-9][0-9]*", comment_url.path, re.I
        )
        if (
            valid
            and comment_url.scheme == "https"
            and comment_url.netloc == "api.github.com"
            and not comment_url.query
            and not comment_url.fragment
        ):
            try:
                comment, _ = gh_json(comment_url.path)
                number = thread["endpoint"].rsplit("/", 1)[1]
                targets = {
                    f"https://api.github.com/repos/{repo}/{kind}/{number}" for kind in ("issues", "pulls")
                }
                if (
                    isinstance(comment, dict)
                    and str(comment.get("issue_url") or comment.get("pull_request_url") or "").casefold()
                    in targets
                ):
                    text = str(comment.get("body") or "")
                    comment_path = comment_url.path
                    if reason == "mention":
                        names = recipients(text)
                        self_reply = str((comment.get("user") or {}).get("login", "")).casefold() == login
                        if self_reply or (login not in names and (seen_at or names)):
                            # The latest reply can change while the original notification
                            # reason stays the same. Look for the owner's actual request.
                            match = recent_mention(thread, login, seen_at or since, targets)
                            if not match:
                                return None
                            comment, comment_path = match
                            text = str(comment.get("body") or "")
                    if reason in {"mention", "team_mention"}:
                        event = fingerprint([comment_path, text])
                    evidence.append(
                        {
                            "kind": "comment",
                            "title": "Thread comment",
                            "content": SECRET.sub("[redacted]", str(comment.get("body") or ""))[:6000],
                        }
                    )
            except SourceError:
                if reason == "mention":
                    raise
                evidence.append(
                    {
                        "kind": "coverage",
                        "title": "Comment unavailable",
                        "content": "GitHub did not return the latest thread comment.",
                    }
                )
    source = {}
    head = None
    if "/pulls/" in thread["endpoint"]:
        from .github_roles import pull_material

        material, source, head = pull_material(
            thread["repository"], int(thread["endpoint"].rsplit("/", 1)[1]), row
        )
        evidence.extend(material)
    else:
        evidence.append(
            {
                "kind": "coverage",
                "title": "Issue scope",
                "content": "The issue has no attached source revision. Assessment uses its recorded text.",
            }
        )
    if reason == "review_requested" and head:
        event = head
    return evidence, source, head, event


async def check(watches, watch, project, *, manual=False):
    store = watches.store
    identifier = watch["id"]
    if watch.get("retry_at") and watch["retry_at"] > now():
        return {"status": "backoff", "watch": watch, "error": watch["last_error"]}
    try:
        if watch.get("organization") and not watch.get("account"):
            organization, _ = await asyncio.to_thread(gh_json, "/orgs/" + watch["organization"])
            if (
                not isinstance(organization, dict)
                or str(organization.get("login")).casefold() != watch["organization"]
            ):
                raise SourceError("GitHub could not confirm the selected organization.")
        source = await asyncio.to_thread(
            inbox, watch.get("repository"), watch.get("modified"), watch.get("organization")
        )
        if watch.get("account") and watch["account"].casefold() != source["login"].casefold():
            raise SourceError(
                f"This watch belongs to {watch['account']}. Restore that gh sign-in or create a new watch."
            )
        if source.get("unchanged"):
            result = store.update(
                "watch",
                identifier,
                last_status="unchanged",
                last_error=None,
                retry_at=None,
                last_checked_at=now(),
                next_check_at=next_time(max(watch["interval_seconds"], watch.get("poll_minimum", 60))),
            )
            return {"status": "unchanged", "watch": result}
        known = watch.get("seen_threads") or {}
        first = watch.get("account") is None
        since = watch.get("notification_since", watch.get("watermark", ""))
        if first:
            since = ((datetime.now(timezone.utc) - timedelta(days=watch["backfill_days"])).strftime("%Y-%m-%dT%H:%M:%SZ")
                     if watch.get("backfill_days") else source["watermark"])
        changed = [
            thread for thread in source["threads"]
            if thread["updated_at"] >= since and thread["updated_at"] > known.get(thread["thread_id"], "")
        ] if not first or watch.get("backfill_days") else []
        # Advance each thread independently: another page can deliver an older
        # newly visible request after the newest timestamp has already advanced.
        batch = sorted(changed, key=lambda t: (t["updated_at"], t["thread_id"]))[:8]
        reports = []
        for thread in batch:
            report = await asyncio.to_thread(details, thread, source["login"], known.get(thread["thread_id"]), since)
            if report:
                reports.append((thread, report))
        if batch:
            account, _ = await asyncio.to_thread(gh_json, "/user")
            if str(account.get("login", "")).casefold() != source["login"].casefold():
                raise SourceError(
                    "The GitHub account changed during collection. The cursor was preserved."
                )
    except SourceError as exc:
        retry = next_time(exc.retry_after)
        result = store.update(
            "watch",
            identifier,
            last_status="error",
            last_error=str(exc),
            retry_at=retry,
            next_check_at=retry,
            last_checked_at=now(),
        )
        return {"status": "error", "watch": result, "error": str(exc)}
    outcome = "requests" if reports else "baseline" if watch.get("account") is None else "unchanged"
    results = []
    last_run_id = watch.get("last_run_id")
    with store.transaction():
        for thread, (evidence, source_files, head, event) in reports:
            identity = [project["id"], source["login"].casefold(), thread["repository"], thread["thread_id"]]
            legacy = "github-notification:" + fingerprint([*identity, thread["updated_at"]])
            key = "github-request:" + fingerprint([*identity, thread["reason"], event])
            if watch.get("organization"):
                store.set_setting("github-observed:" + watch["id"] + ":" + thread["repository"], True)
            prior = store.setting(key, None) or store.setting(legacy, None)
            if prior:
                if isinstance(prior, str):
                    last_run_id = prior
                    store.set_setting(key, prior)
                continue
            title = f"{'Review requested' if thread['reason'] == 'review_requested' else 'Mention'}: {thread['subject']}"
            chat = watch_chats.ensure(store, watch)
            summary = (
                f"{title}\n\nGitHub notified {source['login']} in {thread['repository']}. {thread['url']}"
            )
            run = store.add(
                "run",
                title=title[:240],
                origin="watch",
                provider="github-inbox",
                project_id=project["id"],
                chat_id=chat["id"],
                watch_id=identifier,
                status="completed",
                outcome="unreviewed",
                started_on_desktop=False,
                started_at=now(),
                finished_at=now(),
                summary=summary,
                evidence=evidence,
                revision=head or thread["updated_at"],
                **({"verified_source_revision": head, "review_source_version": 2} if head and source_files else {}),
                source_fixture=artifacts.save(store.directory, json.dumps(source_files).encode()),
                thread_id=thread["thread_id"],
                repository=thread["repository"],
            )
            store.add("message", role="system", content=summary, run_id=run["id"], chat_id=chat["id"])
            store.event(run["id"], {"type": "source", "text": thread["url"]})
            results.append({"chat": chat, "run": run, "agent_run": queue_watch(store, watch, run, manual_trigger=manual)})
            last_run_id = run["id"]
            store.set_setting(key, last_run_id)
        if reports and not results:
            outcome = "unchanged"
        delivered = {t["thread_id"] for t in batch}
        pending_ids = {t["thread_id"] for t in changed} - delivered
        for thread in source["threads"]:
            if thread["thread_id"] not in pending_ids:
                known[thread["thread_id"]] = max(thread["updated_at"], known.get(thread["thread_id"], ""))
        latest = (
            watch.get("watermark", "")
            if pending_ids
            else max(source["watermark"], watch.get("watermark", ""))
        )
        known = dict(sorted(known.items(), key=lambda item: item[1], reverse=True)[:500])
        coverage = (
            (
                "The first 300 account threads were checked for this organization."
                if watch.get("organization")
                else "The first 300 repository threads were checked."
            )
            if source["more"]
            else None
        )
        result = store.update(
            "watch",
            identifier,
            last_status=outcome,
            last_checked_at=now(),
            next_check_at=next_time(max(watch["interval_seconds"], source["minimum"])),
            last_run_id=last_run_id,
            last_error=None,
            retry_at=None,
            account=source["login"],
            seen_threads=known,
            notification_since=since,
            coverage=coverage,
            watermark=latest,
            poll_minimum=source["minimum"],
            modified=None if pending_ids else source["modified"],
        )
    return {"status": outcome, "watch": result, "results": results, **(results[-1] if results else {})}
