from concurrent.futures import ThreadPoolExecutor, TimeoutError

import pytest

from chaathans.store import Store


def test_desktop_handoff_waits_for_the_retiring_owner_and_preserves_state(tmp_path):
    owner = Store(tmp_path)
    chat = owner.add("chat", title="Local draft")
    owner.desktop_stopping.touch()
    with ThreadPoolExecutor(max_workers=1) as pool:
        opening = pool.submit(Store, tmp_path, wait_for_desktop_shutdown=True)
        try:
            with pytest.raises(TimeoutError):
                opening.result(timeout=0.15)
            with pytest.raises(RuntimeError, match="Another Chaathans host"):
                Store(tmp_path)
        finally:
            owner.close()
        reopened = opening.result(timeout=3)
    try:
        assert reopened.get("chat", chat["id"])["title"] == "Local draft"
        assert not reopened.desktop_stopping.exists()
        with pytest.raises(RuntimeError, match="Another Chaathans host"):
            Store(tmp_path, wait_for_desktop_shutdown=True)
    finally:
        reopened.close()
