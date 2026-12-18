"""Bounded, read-only image evidence reported by tools or saved in project files."""

import base64
import binascii
import hashlib
import re
import struct

from .store import Problem

MAX_BYTES = 3 * 1024 * 1024
MAX_PIXELS = 24_000_000
MIMES = {"image/png", "image/jpeg", "image/webp"}


def image_type(data):
    if len(data) > MAX_BYTES or len(data) < 24:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n") and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])
        mime = "image/png"
    elif data[:2] == b"\xff\xd8":
        offset = 2
        while offset + 9 <= len(data) and data[offset] == 255:
            marker = data[offset + 1]
            if marker in (192, 193, 194):
                height, width = struct.unpack(">HH", data[offset + 5:offset + 9])
                break
            if marker in (0, 216, 217, 218) or offset + 4 > len(data):
                return None
            length = int.from_bytes(data[offset + 2:offset + 4], "big")
            if length < 2:
                return None
            offset += length + 2
        else:
            return None
        mime = "image/jpeg"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
        tag = data[12:16]
        if tag == b"VP8X":
            width = int.from_bytes(data[24:27], "little") + 1
            height = int.from_bytes(data[27:30], "little") + 1
        elif tag == b"VP8L" and data[20] == 47:
            bits = int.from_bytes(data[21:25], "little")
            width, height = (bits & 16383) + 1, ((bits >> 14) & 16383) + 1
        elif tag == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
            width, height = (item & 16383 for item in struct.unpack("<HH", data[26:30]))
        else:
            return None
        mime = "image/webp"
    else:
        return None
    return mime if 0 < width <= 12000 and 0 < height <= 12000 and width * height <= MAX_PIXELS else None


def tool_images(update):
    blocks = update.get("content")
    if not isinstance(blocks, list):
        return
    for block in blocks[:12]:
        image = block.get("content") if isinstance(block, dict) and block.get("type") == "content" else block
        if (isinstance(image, dict) and image.get("type") == "image" and image.get("mimeType") in MIMES
                and isinstance(image.get("data"), str) and 0 < len(image["data"]) <= (MAX_BYTES + 2)//3*4):
            yield {"type": "tool_image", "data": image["data"], "mime": image["mimeType"],
                   "title": "Image from " + str(update.get("title") or "agent tool")[:160]}


def store_image(store, run_id, event, *, reuse=False):
    try:
        data = base64.b64decode(event["data"], validate=True)
    except (ValueError, binascii.Error):
        return
    mime = image_type(data)
    if not mime or mime != event["mime"]:
        return
    digest = hashlib.sha256(data).hexdigest()
    db = store.db
    if reuse and db.execute("SELECT 1 FROM run_images WHERE run_id=? AND digest=?", (run_id, digest)).fetchone():
        return {"reference": f"[Chaathans image: {run_id}/{digest}]"}
    if db.execute("SELECT count(*) FROM run_images WHERE run_id=?", (run_id,)).fetchone()[0] >= 8:
        return
    if not db.execute("INSERT OR IGNORE INTO run_images VALUES (?,?,?,?)", (run_id, digest, mime, data)).rowcount:
        return
    return {"type": "evidence", "kind": "screenshot", "title": event["title"], "content": "Image returned by the agent tool.", "image_id": digest}


def omit_image_data(value):
    if isinstance(value, list):
        return [omit_image_data(item) for item in value]
    if isinstance(value, dict):
        if value.get("type") == "image":
            return {"type": "image", "mimeType": value.get("mimeType")}
        return {key: omit_image_data(item) for key, item in value.items()}
    return value


IMAGE_REFERENCE = re.compile(r"\[Chaathans image: ([A-Za-z0-9_-]{1,128})/([a-f0-9]{64})\]")
MAX_PROMPT_IMAGES = 4
MAX_PROMPT_BYTES = 6 * 1024 * 1024


def image_references(text):
    refs = list(dict.fromkeys(IMAGE_REFERENCE.findall(text)))
    if len(refs) > MAX_PROMPT_IMAGES:
        raise Problem(422, "Attach up to four recorded screenshots per message.")
    return refs


def resolve_images(store, chat_id, refs, *, load=False, sizes=False):
    """Only the originating chat may attach a retained screenshot from its run."""
    images = []
    total = 0
    for run_id, digest in refs:
        if run_id.startswith("chat-"):
            row = None
            if run_id == "chat-" + chat_id:
                row = store.db.execute(
                    """SELECT mime, length(data), CASE WHEN ? THEN data END
                       FROM chat_images WHERE chat_id=? AND digest=? AND length(data) BETWEEN 1 AND ?""",
                    (load, chat_id, digest, MAX_BYTES),
                ).fetchone()
        else:
            row = store.db.execute(
                """SELECT i.mime, length(i.data), CASE WHEN ? THEN i.data END
                   FROM run_images i JOIN objects r ON r.kind='run' AND r.id=i.run_id
                   WHERE i.run_id=? AND i.digest=? AND json_extract(r.data,'$.chat_id')=?
                       AND length(i.data) BETWEEN 1 AND ?""",
                (load, run_id, digest, chat_id, MAX_BYTES),
            ).fetchone()
        if not row or row[0] not in MIMES:
            raise Problem(422, "A referenced screenshot is unavailable in this chat. Select it again or remove its reference.")
        mime, size, data = row
        total += size
        if total > MAX_PROMPT_BYTES:
            raise Problem(422, "The attached screenshots exceed the 6 MiB limit. Remove a reference and try again.")
        if load:
            if hashlib.sha256(data).hexdigest() != digest or image_type(data) != mime:
                raise Problem(422, "A referenced screenshot could not be verified.")
            images.append({"reference": f"[Chaathans image: {run_id}/{digest}]", "mime": mime, "data": data, **({"size": size} if sizes else {})})
        elif sizes:
            images.append({"size":size})
    return images


def prompt_blocks(text, images, image_capable):
    blocks = [{"type": "text", "text": text}]
    if not images:
        return blocks
    if not image_capable:
        blocks.append({"type": "text", "text": "Screenshot pixels were not attached because this session accepts text input only. The user's reference and coordinates are in the message above."})
        return blocks
    for item in images:
        blocks.append({"type": "text", "text": "Screenshot " + item["reference"]})
        blocks.append({"type": "image", "mimeType": item["mime"], "data": base64.b64encode(item["data"]).decode("ascii")})
    return blocks


def _mac_command_image(status, output):
    """Draw locally. Launching installed Chrome can trigger macOS App Management alerts."""
    import json
    import subprocess
    from pathlib import Path

    # The script is fixed. Command output goes only to stdin, never into code or process arguments.
    script = Path(__file__).with_name("command_output.js")
    try:
        proc = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", script],
            input=json.dumps({"status": status, "output": output}).encode(),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10,
        )
    except subprocess.TimeoutExpired:
        raise ValueError("Rendering the command output timed out.") from None
    if proc.returncode or image_type(proc.stdout) != "image/png":
        raise ValueError("Could not render the command output on this Mac.")
    return proc.stdout


def capture_output(result):
    """Render a bounded, redacted transcript without capturing the user's screen."""
    import html
    import os
    import shutil
    import subprocess
    import sys
    import tempfile
    from pathlib import Path
    from .acp_workspace import SECRET

    output = SECRET.sub("[redacted]", result.get("output", "")).strip()
    shown = "\n".join(line[:160] for line in output.splitlines()[:30])[:6000]
    status = "Timed out" if result.get("timed_out") else f"Exit {result.get('exit_code')}"
    if statuses := result.get("live_http_statuses"):
        status += " · HTTP " + ", ".join(str(s) for s in statuses)
    if shown != output or result.get("truncated"):
        status += " · Output excerpt"
    if sys.platform == "darwin":
        return _mac_command_image(status, shown)

    candidates = []
    if os.name == "nt":
        candidates = [str(Path(os.environ[k]) / "Google/Chrome/Application/chrome.exe")
                      for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if k in os.environ]
    browser = next((item for item in candidates if Path(item).is_file()), None) or shutil.which("chromium") or shutil.which("google-chrome")
    if not browser:
        raise ValueError("Chrome or Chromium is required to capture command output on this host.")
    with tempfile.TemporaryDirectory(prefix="chaathans-output-") as temp:
        root = Path(temp)
        document = root / "output.html"
        document.write_text('<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
                            '<style>body{margin:38px;font:16px system-ui;color:#182d31}h1{font-size:22px}pre{padding:16px;'
                            'border-left:3px solid #448274;background:#f4f7f6;font:14px/1.5 monospace;white-space:pre-wrap;overflow-wrap:anywhere}</style>'
                            '<h1>Command output</h1><p>'+html.escape(status)+'</p><pre>'+html.escape(shown)+'</pre>',encoding="utf-8")
        png = root / "output.png"
        try:
            proc = subprocess.run([browser,"--headless","--disable-background-networking","--disable-extensions","--disable-sync",
                                   "--no-first-run","--hide-scrollbars","--window-size=1100,1050","--user-data-dir="+str(root/"profile"),
                                   "--screenshot="+str(png),document.as_uri()],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL,timeout=25)
        except subprocess.TimeoutExpired:
            raise ValueError("The browser timed out while capturing command output.") from None
        if proc.returncode or not png.is_file() or png.stat().st_size > MAX_BYTES:
            raise ValueError("The browser could not capture this command output.")
        return png.read_bytes()
