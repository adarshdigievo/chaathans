"""Read the pull request explicitly attached to an imported Copilot workspace."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import UUID

from .github_source import repo_name
from .store import Problem


def _reference(repository, number, url=None):
    if not isinstance(repository, str) or type(number) is not int or number <= 0:
        return None
    try:
        repository = repo_name(repository)
    except Problem:
        return None
    if url and (not isinstance(url, str) or url.lower() != f"https://github.com/{repository}/pull/{number}"):
        return None
    return repository, number


def _retention_pr(db, workspace, row):
    """A badge may prefer the created PR. Retention needs every recorded link to agree."""
    if row is None:
        return False

    def links():
        for fields in (row[:3], row[3:]):
            if any(value is not None for value in fields):
                yield fields
        # A repository context by itself does not indicate a PR.
        for repo, created, created_url, source, source_url in db.execute("""
            SELECT repo_full_name, created_pr_number, created_pr_html_url, source_pr_number, source_pr_html_url
            FROM workspace_repo_contexts WHERE workspace_id = ?
        """, workspace):
            for number, url in ((created, created_url), (source, source_url)):
                if number is not None or url:
                    yield repo, number, url

    selected = None
    for fields in links():
        ref = _reference(*fields)
        if not ref or (selected and selected != ref):
            return False
        selected = ref
    return selected


def _copilot_workspace_pr(db, session, saved, for_retention):
    workspace = db.execute("SELECT id FROM workspaces WHERE session_id = ?", (session,)).fetchone()
    if not workspace:
        workspace = db.execute("SELECT workspace_id FROM workspace_session_aliases WHERE session_id = ?",
                               (session,)).fetchone()
    if not workspace:
        return saved
    row = db.execute("""
        SELECT created_pr_repo_full_name, created_pr_number, created_pr_html_url,
               source_pr_repo_full_name, source_pr_number, source_pr_html_url
        FROM workspaces WHERE id = ?
    """, workspace).fetchone()
    if for_retention:
        return _retention_pr(db, workspace, row)
    if row:
        # Copilot records the PR this workspace produced separately from the one it opened.
        for repository, number, url in (row[:3], row[3:]):
            if number is not None:
                return _reference(repository, number, url) or (False if saved is False else None)
    # A workspace with multiple repositories may only carry per-repository links.
    # There is no single chat badge when two repositories have different PRs.
    rows = db.execute("""
        SELECT repo_full_name, coalesce(created_pr_number, source_pr_number),
               CASE WHEN created_pr_number IS NOT NULL THEN created_pr_html_url ELSE source_pr_html_url END
        FROM workspace_repo_contexts WHERE workspace_id = ?
          AND (created_pr_number IS NOT NULL OR source_pr_number IS NOT NULL)
        LIMIT 2
    """, workspace).fetchall()
    if not rows:
        return None
    reference = _reference(*rows[0]) if len(rows) == 1 else None
    return reference or (False if saved is False else None)


def copilot_database():
    root = Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot").expanduser()
    return root / "data.db"


def imported_pull_request(source, *, require_current=False, unavailable=False, for_retention=False):
    """Strict callers may distinguish cache failures from invalid links (False) and no PR (None)."""
    if not isinstance(source, dict) or source.get("provider") != "copilot":
        return None
    record = source.get("pull_request")
    saved = _reference(record.get("repository"), record.get("number")) if isinstance(record, dict) else None
    require_current = require_current or for_retention
    if require_current:
        saved = False
    session = source.get("session_id")
    try:
        if not isinstance(session, str) or str(UUID(session)) != session:
            return saved
        path = copilot_database()
        if path.is_symlink():
            return saved
        if not path.is_file():
            return unavailable if require_current else saved
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            db.execute("PRAGMA trusted_schema = OFF")
            return _copilot_workspace_pr(db, session, saved, for_retention)
    except (OSError, sqlite3.Error):
        # The local cache is optional and its schema is owned by Copilot.
        return unavailable if require_current else saved
    except ValueError:
        return saved
