from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from chaathans.store import Store


def test_shared_readers_get_the_requested_chat(tmp_path):
    store = Store(tmp_path)
    try:
        chats = [store.add("chat", title=f"Chat {i}") for i in range(4)]
        start = Barrier(len(chats))

        def read(chat):
            start.wait(timeout=5)
            for _ in range(200):
                assert store.get("chat", chat["id"]) == chat

        with ThreadPoolExecutor(max_workers=len(chats)) as pool:
            list(pool.map(read, chats))
    finally:
        store.close()
