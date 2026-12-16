"""A completed issue fix with a separate, unposted GitHub comment."""
from pathlib import Path
import sys

from chaathans.reviewers import finish_github_proposals

sys.path.insert(0, "tests")
from test_core_api import client
from test_issue_file_batch import issue_files

directory = Path(sys.argv[1])
with client(directory / "state") as http:
    http.patch("/api/preferences", json={"initiative": "no", "research_releases": False}).raise_for_status()
    run, files, _, _ = issue_files(http, directory)
    store = http.app.state.host.store
    if sys.argv[2:] == ["permissions"]:
        initial = store.get("approval", files[0])
        store.update("approval", files[0], executable=True, content="original\n", diff="",
                     result_sha256=initial["base_sha256"])
        store.update("approval", files[1], executable=False)
    http.portal.call(finish_github_proposals, store, run)
