"""Resolve a local worktree for file changes approved against a verified GitHub PR."""

import hashlib
import os
import shlex
import tempfile
from pathlib import Path

from . import git_actions, project_inspect, role_watches
from .github_source import repo_name
from .store import Problem


class CheckoutRequired(Problem):
    def __init__(self, message):
        super().__init__(409, message)


def local_text(root, *args):
    return git_actions.text(root, *args, env=project_inspect.LOCAL_GIT_ENV, optional=True)


def project_root(project, repository, target):
    remotes = role_watches.github_remotes(project).values()
    if not {repository.casefold(), target["repository"]}.intersection(remotes):
        raise CheckoutRequired("The project’s Git remotes no longer match this pull request. Its draft is still saved.")
    try:
        return project_inspect.checkout_root(project["path"])
    except (OSError, ValueError, RuntimeError) as exc:
        raise CheckoutRequired("The project’s Git checkout is unavailable. Retry when the folder is accessible.") from exc


def matches(root, candidate, target):
    try:
        if not candidate.is_absolute() or candidate.resolve() != candidate:
            return False
        project_inspect.checkout_root(candidate)
    except (OSError, ValueError, RuntimeError):
        return False
    if candidate != root:
        common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
        candidate_common = local_text(candidate, *common)
        if not candidate_common or Path(candidate_common) != Path(local_text(root, *common)):
            return False
    return (local_text(candidate, "rev-parse", "--verify", "HEAD") == target["revision"] and
            local_text(candidate, "rev-parse", "--symbolic-full-name", "HEAD") in {"HEAD", "refs/heads/" + target["branch"]})


def check(root, candidate, target):
    if not matches(root, candidate, target):
        raise CheckoutRequired(f"The local checkout for {target['branch']} at {target['revision'][:12]} changed or is unavailable. "
                               "The draft is still saved.")
    return candidate


def fetch_revision(root, repository, number, revision):
    """Fetch the read-only PR head without using project-controlled remote URLs or fetch settings."""
    from . import github_inbox

    url = f"https://github.com/{repo_name(repository)}.git"
    with tempfile.TemporaryDirectory(prefix="chaathans-pr-fetch-") as temp:
        git_actions.git(temp, "init", "--bare", "--template=", "--object-format=" + local_text(root, "rev-parse", "--show-object-format"))
        env = {k: v for k, v in github_inbox.gh_environment().items() if k != "PATH"}
        env.update(GIT_OBJECT_DIRECTORY=local_text(root, "rev-parse", "--path-format=absolute", "--git-path", "objects"),
                   GIT_ALLOW_PROTOCOL="https")
        config = ["-c", "http.followRedirects=false"]
        if gh := github_inbox.gh_executable():
            config += ["-c", "credential.helper=!" + shlex.quote(Path(gh).as_posix()) + " auth git-credential"]
        try:
            git_actions.git(temp, *config, "fetch", "--no-tags", "--no-recurse-submodules", "--", url,
                            f"refs/pull/{number}/head:refs/chaathans/pr", env=env, timeout=120)
        except Problem as exc:
            raise CheckoutRequired("Chaathans could not fetch the reviewed commit from GitHub. "
                                   "The draft is saved and you can retry.") from exc
        if git_actions.text(temp, "rev-parse", "--verify", "refs/chaathans/pr^{commit}", env=env) != revision:
            raise CheckoutRequired("The fetched PR revision differs from the review. Retry to refresh the PR status.")


def _branch_repository(root, branch, project_remotes):
    tracking = local_text(root, "for-each-ref", "--format=%(upstream:remotename)%00%(upstream:remoteref)",
                          "--", "refs/heads/" + branch)
    remote, _, ref = tracking.partition("\0")
    if not remote:
        return project_remotes.get("origin")
    if ref != "refs/heads/" + branch:
        return None
    url = local_text(root, "config", "--get", f"remote.{remote}.url")
    match = role_watches.REMOTE.fullmatch(url.rstrip("/"))
    return match[1].removesuffix(".git").casefold() if match else None


def _existing_branch(root, project, target):
    # A detached HEAD only identifies a commit. Two different PRs can share
    # that commit while their checked-out files contain different local edits.
    records = git_actions.git(root, "worktree", "list", "--porcelain", "-z", env=project_inspect.LOCAL_GIT_ENV)
    for record in records.split(b"\0\0"):
        fields = dict(field.split(b" ", 1) for field in record.split(b"\0") if b" " in field)
        if (fields.get(b"HEAD") == target["revision"].encode() and fields.get(b"branch") == os.fsencode("refs/heads/" + target["branch"])
                and b"worktree" in fields):
            candidate = Path(os.fsdecode(fields[b"worktree"]))
            if (matches(root, candidate, target)
                    and _branch_repository(root, target["branch"], role_watches.github_remotes(project)) == target["repository"]):
                return candidate
    return None


def prepare(project, repository, number, target, directory, pinned, *, managed=False):
    """Return the verified checkout and whether it had to be materialized."""
    root = project_root(project, repository, target)
    if pinned:
        return check(root, Path(pinned), target), False
    if not managed and (existing := _existing_branch(root, project, target)):
        return existing, False
    revision = target["revision"]

    # A stable, detached worktree keeps successive approvals together without moving a local branch.
    scope = hashlib.sha256(f"{project['id']}:{repository}:{number}".encode()).hexdigest()[:20]
    folder = directory / "pr-worktrees" / scope
    candidate = folder / revision
    if candidate.resolve() != candidate:
        raise CheckoutRequired("The saved PR worktree location is no longer a regular local path.")
    if candidate.exists():
        return check(root, candidate, target), False
    if local_text(root, "rev-parse", "--verify", revision + "^{commit}") != revision:
        fetch_revision(root, repository, number, revision)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        add_worktree(root, candidate, revision, "--detach")
    except Problem as exc:
        raise CheckoutRequired("Git could not prepare a local worktree for this PR. The draft is saved and you can retry.") from exc
    return check(root, candidate, target), True


def worktree_config(root):
    # Repository attributes can select checkout filters installed in local Git config.
    # Materialize source bytes without invoking those programs or updating submodules.
    filters = git_actions.git(root, "config", "-z", "--name-only", "--get-regexp", r"^filter\..*\.(process|smudge|clean|required)$",
                              optional=True, env=project_inspect.LOCAL_GIT_ENV)
    config = ["-c", "submodule.recurse=false", "-c", "branch.autoSetupMerge=false"]
    if os.name == "nt":
        config += ["-c", "core.longpaths=true"]
    for raw in filters.split(b"\0"):
        if raw:
            name = os.fsdecode(raw)
            config += ["-c", name + ("=false" if name.endswith(".required") else "=")]
    return config


def add_worktree(root, candidate, revision, *options):
    git_actions.git(root, *worktree_config(root), "worktree", "add", *options, "--", str(candidate), revision,
                    env=project_inspect.LOCAL_GIT_ENV, timeout=120)
