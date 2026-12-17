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
    permissions = sys.argv[2:] == ["permissions"]
    run, files, _, _ = issue_files(http, directory, permissions=permissions)
    store = http.app.state.host.store
    if permissions:
        # The sibling was saved before permission comparisons were recorded.
        store.db.execute("""
            UPDATE objects SET data=json_remove(data,'$.permission_changed','$.base_execute_bits')
            WHERE kind='approval' AND id=?
        """, (files[1],))
    http.portal.call(finish_github_proposals, store, run)
