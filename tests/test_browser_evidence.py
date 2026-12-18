import base64
import hashlib
import json
import subprocess
import sys

import pytest

from chaathans.browser_evidence import MAX_BYTES, capture_output, image_type, omit_image_data, store_image, tool_images
from test_core_api import client, post

# Genuine 1x1 PNG fixture, independent of the optional Storybook assets.
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtAAAAABJRU5ErkJggg==")
DIGEST = hashlib.sha256(PNG).hexdigest()


def test_native_tool_images_are_bounded_deduplicated_and_scoped_to_recording_run(tmp_path):
    block = {"type": "content", "content": {"type": "image", "mimeType": "image/png", "data": base64.b64encode(PNG).decode()}}
    update = {"title": "Browser screenshot", "content": [block]}
    image, = tool_images(update)
    assert "data" not in omit_image_data(update)["content"][0]["content"]
    with client(tmp_path) as http:
        store = http.app.state.host.store
        run = store.add("run", title="Browser check")
        other = store.add("run", title="Different run")
        evidence = store_image(store, run["id"], image)
        assert evidence["image_id"] == DIGEST and "data" not in evidence
        assert store_image(store, run["id"], image) is None
        route = f"/api/runs/{run['id']}/screenshots/{DIGEST}"
        response = http.get(route)
        assert response.content == PNG and response.headers["content-type"] == "image/png"
        assert http.get(route, headers={"authorization": ""}).status_code == 401
        assert http.get(f"/api/runs/{other['id']}/screenshots/{DIGEST}").status_code == 404
        assert not store_image(store, run["id"], {**image,"mime":"image/jpeg"})
        store.remove("run", run["id"])
        assert store.db.execute("SELECT count(*) FROM run_images").fetchone()[0] == 0


def test_project_screenshots_use_regular_visible_project_files(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "result.png").write_bytes(PNG)
    (root / "spoofed.png").write_text("<svg>not a PNG</svg>")
    (root / ".secret.png").write_bytes(PNG)
    (root / "large.png").write_bytes(b"x"*(MAX_BYTES+1))
    with client(tmp_path / "service") as http:
        proj = post(http,"/projects",{"path":str(root)})
        route = f"/api/projects/{proj['id']}/screenshot"
        assert http.get(route,params={"path":"result.png"}).content == PNG
        for path in ("../project/result.png", ".secret.png", "spoofed.png", "large.png"):
            assert http.get(route,params={"path":path}).status_code == 400
        try:
            (root / "link.png").symlink_to(root / "result.png")
        except OSError:
            return
        assert http.get(route,params={"path":"link.png"}).status_code == 400


def test_invalid_or_excessive_reported_images_are_ignored():
    assert image_type(b"<svg></svg>") is None
    assert image_type(PNG[:16] + (99999).to_bytes(4,"big") + PNG[20:]) is None
    assert not list(tool_images({"content":[{"type":"image","mimeType":"image/svg+xml","data":"abcdef"}]}))


def test_mac_command_capture_only_passes_bounded_redacted_text_on_stdin(monkeypatch):
    calls = []

    def render(argv, **kwargs):
        calls.append((argv, kwargs["input"]))
        return subprocess.CompletedProcess(argv, 0, PNG)

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", render)
    sample = '$(echo "untrusted") <b>hello</b>'
    output = "\n".join([sample, "api_key=example_secret_value", "x" * 170] + ["line"] * 28 + ["omitted"])
    assert capture_output({"output":output, "exit_code":1, "live_http_statuses":[404]}) == PNG
    (argv, stdin), = calls
    assert all("untrusted" not in str(arg) and "example_secret_value" not in str(arg) for arg in argv)
    assert json.loads(stdin) == {
        "status": "Exit 1 · HTTP 404 · Output excerpt",
        "output": "\n".join([sample, "[redacted]", "x" * 160] + ["line"] * 27),
    }


def test_mac_render_failure_never_launches_a_browser(monkeypatch):
    processes = []

    def fail(argv, **kwargs):
        processes.append(argv[0])
        return subprocess.CompletedProcess(argv, 1, b"")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(ValueError, match="render"):
        capture_output({"output":"hello", "exit_code":0})
    assert processes == ["/usr/bin/osascript"]


@pytest.mark.skipif(sys.platform != "darwin", reason="Requires AppKit")
def test_native_command_images_render_the_actual_text_without_a_browser(monkeypatch):
    monkeypatch.setenv("PATH", "")
    first = capture_output({"output":"Result A ✓", "exit_code":0})
    second = capture_output({"output":"Result B ✓", "exit_code":0})
    assert image_type(first) == image_type(second) == "image/png"
    assert first != second
    multiline = capture_output({"output":"First line\nSecond line\nThird line", "exit_code":0})
    assert image_type(multiline) == "image/png"
    # IHDR stores the pixel width and height as two big-endian integers.
    assert int.from_bytes(first[16:20], "big") == int.from_bytes(multiline[16:20], "big") == 1100
    assert int.from_bytes(multiline[20:24], "big") > int.from_bytes(first[20:24], "big")
