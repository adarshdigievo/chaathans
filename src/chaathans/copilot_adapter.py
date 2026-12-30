"""GitHub Copilot ACP sessions and their native permission setting."""

import asyncio
from copy import copy
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
from urllib.parse import urlsplit
from pathlib import Path

from . import acp_workspace
from .acp_transport import AgentError

RETRY_NOTICE = "Info: Request failed due to a transient API error. Retrying..."
INTERRUPTED_NOTICE = "Info: Response was interrupted due to a server error."
RECONNECTING = "Info: Reconnecting · attempt "
EXECUTION_HEADER = "Error: Execution failed:"


def execution_candidate(text):
    # Copilot can pad a standalone wrapper. Four spaces or a tab can
    # introduce a Markdown code block. Keep the original text for replay.
    line = text.lstrip("\r\n")
    return line if line.startswith("    ") else line.lstrip(" ")


def has_execution_header(text):
    # The wrapper can end at the colon or put its detail on the next
    # line. An adjacent word, as in "failed:example", is ordinary prose.
    return text.startswith(EXECUTION_HEADER) and (
        len(text) == len(EXECUTION_HEADER) or text[len(EXECUTION_HEADER)].isspace()
    )


def retry_notice_prefix(part):
    if not part or "\n" in part:
        return False
    # A count may span chunks, and the interruption line can include
    # an optional retry suffix. Wait for a delimiter before emitting it.
    if part.startswith(RECONNECTING):
        return bool(re.fullmatch(r"[0-9]{0,10}", part[len(RECONNECTING):]))
    return any(notice.startswith(part) and notice != part
               for notice in (RETRY_NOTICE, INTERRUPTED_NOTICE + " Retrying...", RECONNECTING))


def continues_retry_notice(prefix, text):
    if text.startswith(("\r", "\n")):
        return False
    first = text.split("\n", 1)[0].rstrip("\r")
    combined = prefix.lstrip() + first
    return retry_notice_prefix(combined) or combined == INTERRUPTED_NOTICE + " Retrying..."


def is_retry_notice(text):
    part = text.strip()
    if part.startswith(RECONNECTING):
        return bool(re.fullmatch(r"[0-9]{1,10}", part[len(RECONNECTING):]))
    return part in (RETRY_NOTICE, INTERRUPTED_NOTICE, INTERRUPTED_NOTICE + " Retrying...")


def is_notice(text):
    return text.startswith((
        "Info: Disabled tools: ", "Info: Unknown tool name in the tool allowlist: ",
        "Warning: Run /login again to use Connectors.",
    )) or is_retry_notice(text)


SKILL_WARNING = (
    "Warning: ", " of ", " skills exceeded the ",
    "-character skill prompt budget and were partially or completely redacted. "
    "Set SKILL_CHAR_BUDGET to adjust (too many skills can degrade model performance).",
)


def is_skill_warning(text):
    return bool(re.fullmatch(r"[\d,]+".join(map(re.escape, SKILL_WARNING)), text.strip()))


def skill_warning_prefix(text):
    """Hold only a possible leading budget warning, including partial counts."""
    if not text.startswith("W") or len(text) > 256:
        return False
    for index, literal in enumerate(SKILL_WARNING):
        if index:
            count = re.match(r"[\d,]+", text)
            if not count:
                return not text
            text = text[count.end():]
        if len(text) < len(literal):
            return literal.startswith(text)
        if not text.startswith(literal):
            return False
        text = text[len(literal):]
    return False


def retry_failure_prefix(text):
    """Hold only a possible split diagnostic header, never the provider's detail."""
    if len(text) > 256:
        return False
    part = text.lstrip()
    if truncated_retry_failure(part):
        # A transport newline can follow an incomplete retry count.
        part = part.rstrip("\r\n")
    for start in ("Error: ", "Error: Execution failed: "):
        prefix = start + "Failed to get response from the AI model; retried "
        if prefix.startswith(part):
            return True
        if part.startswith(prefix) and "Last error: " not in part.rstrip():
            # The provider always reports a numeric count. Ordinary answers
            # such as "retried manually" must not become terminal failures.
            count = re.match(r"[0-9]+", part[len(prefix):])
            if count:
                tail = part[len(prefix) + count.end():]
                if " times".startswith(tail):
                    return True
                unit = re.match(r" times?\s+", tail)
                if not unit:
                    return False
                tail = tail[unit.end():]
                if tail.startswith("("):
                    wait = "(total retry wait time: "
                    if wait.startswith(tail):
                        return True
                    duration = re.match(r"\(total retry wait time: [\d.]+", tail)
                    if not duration:
                        return False
                    tail = tail[duration.end():]
                    if " second) ".startswith(tail) or " seconds) ".startswith(tail):
                        return True
                    unit = re.match(r" seconds?\)\s+", tail)
                    if not unit:
                        return False
                    tail = tail[unit.end():]
                return "Last error:".startswith(tail) or tail.rstrip() == "Last error:"
    return False


def bundled_notices(text, *, first_line=False):
    """Separate complete notice lines from other notices or a diagnostic."""
    if ("\n" not in text and "\r" not in text) or not text.lstrip().startswith(("Info:", "Warning:")):
        return None
    notices = []
    pos = 0
    for line in text.splitlines(keepends=True):
        if not line.strip():
            pos += len(line)
            continue
        if not line.endswith(("\n", "\r")) and retry_notice_prefix(line.lstrip()):
            break
        if not (is_notice(line.strip()) or is_skill_warning(line)):
            break
        notices.append(line.strip())
        pos += len(line)
    if not notices:
        return None
    rest = text[pos:]
    tail = rest.lstrip()
    # A complete retry line can share a frame with a partial answer.
    # Keep the retry state for any subsequent terminal diagnostic.
    if (first_line or any(is_retry_notice(line) for line in notices)
            or not tail or retry_notice_prefix(tail.rstrip()) or retry_failure_prefix(rest)
            or response_failure(rest) or has_execution_header(tail) or embedded_retry_notice(rest)):
        return notices, rest
    return None


def code_ranges(text):
    """Protect closed fences, multiline code spans and indented examples."""
    if "`" not in text and "~~~" not in text and "    " not in text and "\t" not in text:
        return
    fence = StreamingFence()
    offset = 0
    span_start = None
    blank = indented = False
    for line in text.splitlines(keepends=True):
        indented = not fence.opening and (blank or indented) and line.startswith(("    ", "\t"))
        blank = not line.strip()
        if indented:
            yield offset, offset + len(line.rstrip("\r\n"))
        elif "`" in line or "~~~" in line or span_start is not None:
            opened = fence.opening
            fence.feed(line if line.endswith(("\r", "\n")) else line + "\n")
            if not opened and fence.opening:
                start = offset
            elif opened and not fence.opening:
                yield start, offset + len(line.rstrip("\r\n"))
            elif span_start is not None and fence.closed_span:
                yield span_start, offset + len(line.rstrip("\r\n"))
                span_start = None
            if not fence.inline:
                span_start = None
            elif span_start is None:
                # Only subsequent lines can be protected by this opener.
                span_start = offset + len(line)
        offset += len(line)


class StreamingFence:
    """Track a streamed Markdown fence without retaining the code inside it."""

    def __init__(self):
        self.opening = None
        self.character_header = False
        self.after_cr = False
        self.start_line()

    def start_line(self, inline_width=0):
        self.inline_width = inline_width
        self.continued_span = bool(inline_width)
        self.inline_run = 0
        self.line_has_text = False
        self.possible_diagnostics = []
        self.trailing_escape = False
        self.width = 0
        self.prefix = self.marker = ""
        self.tail = self.invalid = False

    @property
    def quoted(self):
        return self.opening is not None or (self.width >= 3 and not self.invalid)

    @property
    def inline(self):
        # The next non-backtick closes a span only for a matching run.
        # Two zeroes mean ordinary text, a pending run alone opens a span.
        return self.inline_width != self.inline_run

    @property
    def quoted_line(self):
        # Indented code and block quotes also contain literal examples.
        # Use this only for headers spelled one character at a time.
        return self.prefix.startswith(("    ", "\t")) or self.prefix.lstrip().startswith(">")

    def feed_inline(self, body):
        # Runs and escapes may span frames. Backslashes within a code
        # span are literal, and shorter or longer runs do not close it.
        if not self.inline_run and not self.trailing_escape and "`" not in body and "\\" not in body:
            return
        for char in body:
            if char == "`" and not self.trailing_escape:
                self.inline_run += 1
                continue
            if self.inline_run:
                if not self.inline_width:
                    self.inline_width = self.inline_run
                elif self.inline_width == self.inline_run:
                    self.inline_width = 0
                    self.closed_span = True
                    self.continued_span = False
                self.inline_run = 0
            self.trailing_escape = not self.inline_width and char == "\\" and not self.trailing_escape

    def spelled_header(self, prefix, text):
        """Only a header spelled entirely one character at a time is quoted code."""
        if not prefix:
            self.character_header = text in ("E", "I")
        elif len(text) != 1:
            self.character_header = False
        if not self.character_header:
            return False
        return self.complete_header(prefix + text)

    @staticmethod
    def complete_header(header):
        return is_retry_notice(header) or header in (
            EXECUTION_HEADER, "Error: Failed to get response from the AI model",
        )

    def closing_offset(self, text):
        # Advance the real tracker only when the answer is published.
        return copy(self).feed(text, stop_at_close=True)

    def closed_inline_prefix(self, text):
        # A closing line can also open the next example. Follow complete
        # lines with the real delimiter rules, including split backtick runs.
        if "`" not in text and not self.inline_run:
            return 0
        tracker = copy(self)
        offset = 0
        for line in text.splitlines(keepends=True):
            tracker.feed(line)
            if not tracker.inline:
                return offset + len(line.rstrip("\r\n")) if tracker.closed_span else 0
            offset += len(line)
        return 0

    def span_closing_offset(self, text, final):
        # A trailing run may grow in the next chunk. Blank lines end
        # the paragraph, so later backticks cannot close this span.
        for match in re.finditer(r"`+|(?:\r\n?|\n)[ \t]*(?:\r\n?|\n)", text):
            if match[0] == "\r\n":
                continue
            if not match[0].startswith("`"):
                break
            if len(match[0]) == (self.inline_width or self.inline_run) and (final or match.end() < len(text)):
                return match.end()
        return 0

    def completes_opening(self, text):
        # A split can occur anywhere in the indentation, list prefix or
        # marker. Let the same parser validate the rest of the opening line.
        if self.invalid or self.tail or not (self.prefix or self.marker):
            return False
        line = re.match(r"[^\r\n]*[\r\n]", text)
        if not line:
            return False
        fence = copy(self)
        fence.feed(line[0])
        return fence.opening is not None

    def separate_diagnostic(self, text):
        """A partial header inside an embedded example may just be text like EACCES."""
        # An E after "Error: " can continue "Execution" or begin a new
        # error. Track each matching prefix until the next frame decides.
        previous, self.possible_diagnostics = self.possible_diagnostics, []
        for prefix, spelled in [("", True), *previous]:
            part = prefix + text if prefix else text.lstrip()
            if not part or not fenced_diagnostic(part):
                continue
            spelled = spelled and len(text) == 1
            if spelled and self.complete_header(part):
                continue
            if (has_execution_header(part) or truncated_retry_failure(part)
                    or is_retry_notice(part.splitlines()[0]) or bundled_notices(part)):
                return True
            if len(part) <= 256:
                self.possible_diagnostics.append((part, spelled))
        return False

    def feed(self, text, *, stop_at_close=False):
        """Return the offset after a closing line, if this frame closes a previous block."""
        closed = 0
        self.closed_span = False
        if self.after_cr and text.startswith("\n"):
            closed = 1
            text = text[1:]
        self.after_cr = text.endswith("\r")
        for line in text.splitlines(keepends=True):
            body = line.rstrip("\r\n")
            if body and not self.opening:
                self.line_has_text |= bool(body.strip())
                self.feed_inline(body)
            if not self.invalid:
                if not self.marker:
                    # List indentation, quote marks and a list marker can
                    # arrive one character at a time. Bound the prefix and
                    # keep the code itself out of the tracker.
                    rest = body.lstrip(" \t>0123456789.)*+-")
                    size = len(body) - len(rest)
                    self.invalid = len(self.prefix) + size > 128
                    if not self.invalid:
                        self.prefix += body[:size]
                        if rest:
                            self.invalid = rest[0] not in "`~" or not re.fullmatch(
                                r"[ \t>]*(?:(?:[-+*]|[0-9]{1,9}[.)])[ \t]+)*", self.prefix)
                            if not self.invalid:
                                self.marker = rest[0]
                    body = rest
                if self.marker and not self.tail:
                    rest = body.lstrip(self.marker)
                    self.width += len(body) - len(rest)
                    self.tail = bool(rest)
                    body = rest
                if self.opening:
                    self.invalid |= bool(body.strip(" \t"))
                elif self.marker == "`":
                    self.invalid |= "`" in body
            closed += len(line)
            if line.endswith(("\r", "\n")):
                if not self.invalid and self.width >= 3:
                    if not self.opening:
                        self.opening = self.marker, self.width, self.prefix.count(">"), len(self.prefix)
                    elif (self.marker == self.opening[0] and self.width >= self.opening[1]
                          and self.prefix.count(">") == self.opening[2] and not self.prefix.strip(" \t>")
                          and len(self.prefix) <= max(3, self.opening[3])):
                        self.opening = None
                        if stop_at_close:
                            self.start_line()
                            return closed
                # A soft break can continue a span. A blank line or block
                # fence ends it, and a delimiter can end exactly at the break.
                self.feed_inline("\n")
                self.start_line(self.inline_width if self.line_has_text and not self.opening else 0)
        return 0

    def retry_cutoff(self, text):
        """Return the cut-off header or keep a split closing marker pending."""
        if not text.lstrip().startswith("Error: Failed to get response from the AI model"):
            return None
        marker = re.search(r"[\r\n][ \t>]*([`~]+)[ \t]*(?=[\r\n]|$)", text)
        if not marker:
            return None
        header = text[:marker.start()]
        if not (truncated_retry_failure(header) and retry_failure_prefix(header)):
            return None
        if self.closing_offset(text[:marker.end()] + "\n"):
            return header
        # Wait for enough characters to distinguish a split closer from
        # a path like ~/logs or a line starting with inline code.
        char, width = self.opening[:2] if self.opening else (self.marker, self.width)
        if (marker.end(1) == len(text) and len(text) <= 256
                and len(marker[1]) < width and not marker[1].strip(char)):
            return text
        return None


def fenced_diagnostic(text):
    """A separate CLI frame outranks a quotation. Single-character quotes still stream."""
    part = text.lstrip()
    if retry_notice_prefix(part) or is_retry_notice(part.partition("\n")[0]) or bundled_notices(part):
        return True
    return part.startswith("E") and (
        has_execution_header(part) or retry_failure_prefix(part)
        or truncated_retry_failure(part) or response_failure(part) is not None
    )


def diagnostic_header(line, start=0):
    # Avoid copying a long suffix for every line of an ordinary log.
    return line.startswith((EXECUTION_HEADER, "Error: Failed to get response from the AI model"), start)


def diagnostic_line(line, retrying):
    """Only a complete or still-plausible provider error owns subsequent lines."""
    return has_execution_header(line) or (
        retrying and truncated_retry_failure(line) and (retry_failure_prefix(line) or response_failure(line) is not None)
    )


def embedded_retry_notice(text, *, retrying=False):
    """Find a full or split retry line after prose, outside quoted logs."""
    if "I" not in text or ("\n" not in text and "\r" not in text):
        return None
    # A generic error before the first notice is ordinary text. It cannot
    # hide the actual notice later in the frame. A confirmed error, on the
    # other hand, owns all its detail, even lines that look like notices.
    first = re.split(r"[\r\n]", text.lstrip(), maxsplit=1)[0].rstrip()
    if diagnostic_line(first, retrying) or is_notice(first) or is_skill_warning(first):
        return None
    fences = code_ranges(text)
    fence = next(fences, None)
    for match in re.finditer(r"(\r\n?|\n)[^\S\r\n]*(I|Error: )[^\r\n]*", text):
        # Hold the indentation with the tentative notice. Only the line
        # break belongs to the prose if the notice is confirmed.
        start = match.end(1)
        while fence and start >= fence[1]:
            fence = next(fences, None)
        if fence and start >= fence[0]:
            continue
        if match[2] == "Error: ":
            if diagnostic_line(match[0].strip(), retrying):
                return None
            continue
        if is_retry_notice(match[0]):
            return text[:match.start()], text[match.start():start], text[start:]
        if match.end() == len(text) and retry_notice_prefix(text[start:].lstrip()):
            # Hold the separator too. If the next chunk turns "I" into
            # ordinary prose, replay the original line break verbatim.
            return text[:match.start()], text[match.start():start], text[start:]
    return None


def embedded_retry_failure(text, *, retrying):
    """A retry frame can include partial prose before its final error line."""
    # The first diagnostic owns all following lines, including apparent
    # new headers or fragments in the provider's private error detail.
    if "E" not in text or ("\n" not in text and "\r" not in text):
        return None
    if has_execution_header(execution_candidate(text)) or (retrying and response_failure(text)):
        return None
    fences = code_ranges(text)
    fence = next(fences, None)
    for match in re.finditer(r"(\r\n?|\n)[^\S\r\n]*(?=E)", text):
        # Generic failures allow indentation in a standalone frame. Keep
        # it with the candidate so ordinary prose replays byte for byte.
        start = match.end(1)
        while fence and start >= fence[1]:
            fence = next(fences, None)
        if fence and start >= fence[0]:
            continue
        # Only a short suffix can still be an incomplete header.
        if len(text) - start > 256 and not diagnostic_header(text, match.end()):
            continue
        tail = text[start:]
        # Explicit execution errors do not require a preceding retry notice.
        candidate = execution_candidate(tail)
        if (has_execution_header(candidate) or EXECUTION_HEADER.startswith(candidate)
                or (retrying and (response_failure(tail) or retry_failure_prefix(tail)))):
            return text[:match.start()], match[1], tail
    return None


def continues_diagnostic(prefix, text, retrying):
    """After activity, distinguish a split header/status from a new answer."""
    partial = response_failure(prefix)
    if partial and partial.reading_code:
        # Providers also report HTTP classes such as 4xx or 5XX. Keep
        # their detail private even when activity splits the status.
        return text[0].isspace() or text[0] in "0123456789" or bool(re.match(r"[xX]{1,2}\b", text))
    combined = prefix + text
    if truncated_retry_failure(prefix):
        return retry_failure_prefix(combined) or response_failure(combined) is not None
    if diagnostic_start(combined, retrying):
        return True
    # In "Error: E" the E can start either "Execution" or another
    # "Error:". Let the normal overlap parser decide after activity too.
    return any(diagnostic_start(combined[i:], retrying)
               for i, char in enumerate(prefix) if i and char in "EI")


def diagnostic_start(text, retrying):
    """A held fragment of prose must not mask a fresh provider frame."""
    text = execution_candidate(text)
    part = text.lstrip()
    return bool(part) and (
        retry_notice_prefix(part) or is_notice(text) or bundled_notices(text) is not None
        or skill_warning_prefix(part) or is_skill_warning(part)
        or EXECUTION_HEADER.startswith(text) or has_execution_header(text)
        # Keep an indented split wrapper together until the frame parser
        # can distinguish provider padding from Markdown indentation.
        or (retrying and (has_execution_header(part) or retry_failure_prefix(text) or response_failure(text) is not None))
    )


def truncated_retry_failure(text):
    # A retry can end anywhere after the diagnostic's identifying clause.
    # Shorter fragments and continuations such as "retried manually" can be prose.
    part = text.lstrip().rstrip("\r\n")
    header = re.match(r"Error: (?:Execution failed: )?Failed to get response from the AI model", part)
    if not header:
        return False
    tail = part[header.end():]
    return "; retried ".startswith(tail) or bool(re.match(r"; retried (?:[0-9]+|\s*$)", tail))


def trailing_diagnostic(text):
    """Find the last possible header, including any following line breaks."""
    start = None
    for match in re.finditer(r"[\r\n][ \t]*(?=E)", text):
        start = match.end()
    return text[start:] if start is not None else ""


def stacked_retry_failure(text):
    """A new error line can interrupt an incomplete retry in the same frame."""
    part = text.lstrip()
    if not part.startswith("Error: Failed to get response from the AI model"):
        return False
    boundary = re.search(r"[\r\n]", part)
    if not boundary:
        return False
    first = part[:boundary.start()]
    if not (truncated_retry_failure(first) and retry_failure_prefix(first)):
        return False
    # A reconnect notice or a blank line can separate the two errors.
    # Inspect each line once, without copying the rest of a long frame.
    for line in part[boundary.end():].splitlines():
        candidate = line.lstrip()
        if is_retry_notice(candidate) or retry_notice_prefix(candidate):
            return True
        if candidate.startswith("E") and (
                has_execution_header(candidate) or truncated_retry_failure(candidate) or retry_failure_prefix(candidate)):
            return True
    return False


class ResponseFailure:
    """Keep only local metadata, even if the provider detail spans many chunks."""

    def __init__(self, retries=None):
        self.retries = retries
        self.code = ""
        self.http_prefix = ""
        self.reading_code = retries is not None
        self.awaiting_detail = self.reading_code
        self.followups = []

    @classmethod
    def execution(cls, text):
        # Whitespace can arrive in the same frame as the wrapper or on
        # its own. In either case the private detail is still to come.
        error = cls()
        detail = text.lstrip()
        if not has_execution_header(detail):
            # A truncated generic error already identifies a failed response.
            return error
        # A buffered wrapper can be joined to a fresh header. A tool or
        # thought between that header and its detail is not recovery.
        while has_execution_header(detail):
            detail = detail[len(EXECUTION_HEADER):].lstrip()
        if nested := response_failure(detail):
            return nested
        if detail.startswith("E") and retry_failure_prefix(detail):
            error.followups.append(detail)
        error.awaiting_detail = not detail or bool(error.followups)
        return error

    def consume_followup(self, text):
        # A second error may start before any answer has recovered the
        # first. Retain only a possible header, never replay its fragments.
        # A fresh header can look like detail for an earlier wrapper.
        # Prefer the newest candidate and retain overlapping prefixes
        # ("Error: E" and "E") until a later frame disambiguates them.
        candidates = [trailing_diagnostic(text), text]
        candidates.extend(prefix + text for prefix in self.followups)
        self.followups = []
        for part in candidates:
            header = part.lstrip()
            if not header.startswith("E"):
                continue
            if retry_failure_prefix(header):
                self.followups.append(header)
            elif not self.followups:
                if error := response_failure(header):
                    return error
                if has_execution_header(header):
                    return ResponseFailure.execution(header)
        if self.followups:
            self.awaiting_detail = True
        else:
            self.consume(text)
        return self

    def consume(self, text):
        if not self.reading_code:
            if text.strip() not in ("", ":", "-"):
                self.awaiting_detail = False
            return
        if not self.code:
            # The optional HTTP prefix can itself span frames. Retain only
            # its matching characters, never any provider detail.
            text, self.http_prefix = (self.http_prefix + text).lstrip(), ""
            if len(text) <= 4 and "HTTP".startswith(text.upper()):
                self.http_prefix = text
                return
            if text[:4].upper() == "HTTP" and text[4:5].isspace():
                text = text[4:].lstrip()
            if not text:
                return
        # A bare status, even with a trailing space, can precede a separate
        # provider detail frame. Remember only whether that detail started.
        remaining = 3 - len(self.code)
        prefix = self.code + text[:4]
        # A class such as 5xx can be split across frames just like 502.
        # Both can precede a separate frame containing private details.
        if re.fullmatch(r"[45][0-9xX]{0,2}", prefix):
            self.code = prefix
        else:
            match = re.match(r"([45][0-9xX]{2})\b", prefix)
            self.code = match[1] if match else ""
            self.reading_code = False
            self.awaiting_detail = bool(match) and text[remaining:].strip() in ("", ":", "-")

    def __str__(self):
        if self.retries is None:
            return "Copilot could not complete the request. Retry this turn."
        status = f" (HTTP {self.code})" if len(self.code) == 3 and self.code.isdigit() else ""
        return f"Copilot could not get a model response{status} after {self.retries} retries. Retry this turn."


def response_failure(text):
    """Copilot can send a terminal provider error as text and then signal end_turn."""
    match = re.fullmatch(
        r"Error: (?:Execution failed: )?Failed to get response from the AI model; retried (\d+) times?"
        r"(?:\s+\(total retry wait time: [\d.]+ seconds?\))?\s+Last error:\s+(\S.*)", text.lstrip(), re.S,
    )
    if match:
        error = ResponseFailure(match[1])
        error.consume(match[2])
        return error


def buffered_failure(text):
    """Return only safe metadata when an incomplete diagnostic ends the stream."""
    if has_execution_header(text) or truncated_retry_failure(text):
        return response_failure(text) or ResponseFailure.execution(text)


async def github_reachable():
    """Copilot can report ACP auth_required when its account lookup is offline."""
    # Only public github.com accounts are supported. A missing CA bundle or
    # a blocked API subdomain alone shouldn't suppress the sign-in prompt.
    # Split the five-second budget across TCP connections and send no data.
    # A captive portal can accept TCP too. In that ambiguous case, keep the
    # original authentication prompt instead of delaying sign-in for two hours.
    for host in ("api.github.com", "github.com"):
        try:
            async with asyncio.timeout(2.5):
                _, writer = await asyncio.open_connection(host, 443)
        except OSError:
            continue
        writer.close()
        return True
    return False


def _account_status():
    config = Path(os.environ.get("COPILOT_HOME", Path.home() / ".copilot")) / "config.json"
    try:
        if config.stat().st_size > 2_000_000:
            return "unknown", None
        # Native config.json is JSON with whole-line comments. Import only the public
        # account selector. Copilot itself resolves the credential when opening ACP.
        lines = config.read_text(encoding="utf-8-sig").splitlines()
        config = json.loads("\n".join(line for line in lines if not line.lstrip().startswith("//")))
        if not isinstance(config, dict):
            return "unknown", None
        item = config.get("lastLoggedInUser")
        if item is None:
            return "signed_out", None
        if item["host"] not in ("https://github.com", "github.com"):
            return "unknown", None
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}", item["login"]):
            return "unknown", None
        return "installed", {"host": item["host"], "login": item["login"]}
    except FileNotFoundError:
        return "signed_out", None
    except (OSError, TypeError, ValueError, KeyError):
        return "unknown", None


def selected_account():
    return _account_status()[1]


def native_binary(cli):
    if os.name != "nt":
        return cli
    # Windows .cmd and PowerShell launchers need a shell. Use the vendor's
    # native executable, including its normal WinGet link directory.
    if cli and Path(cli).suffix.lower() == ".exe" and Path(cli).is_absolute():
        return cli
    env_paths = [p for p in os.get_exec_path() if p and Path(p).is_absolute()]
    if local := os.environ.get("LOCALAPPDATA"):
        env_paths.append(str(Path(local) / "Microsoft" / "WinGet" / "Links"))
    return next(
        (str(Path(p) / "copilot.exe") for p in env_paths if (Path(p) / "copilot.exe").is_file()), None
    )


def provider_status(cli):
    cli = native_binary(cli)
    status, account = _account_status() if cli and os.name in ("nt", "posix") else ("unavailable", None)
    available = account is not None
    detail = (
        "Signed in through the installed CLI."
        if available
        else "Install GitHub Copilot CLI and select a github.com account using copilot login."
    )
    return {
        "id": "copilot",
        "name": "GitHub Copilot",
        "available": available,
        "status": status,
        "detail": detail,
        "steering": False,
        "adapter": "copilot --acp",
        "queue": True,
        "background": available,
        "background_workspace": "native_readonly",
        "review": available,
        "workspace_tools": "native_project",
    }


def prompt(project, message, previous_digest=None):
    """Return the prompt, its source fingerprint and the exact excerpts available to the writer."""
    remaining = 24000
    excerpt = []
    for path, file in acp_workspace.snapshot(project).items():
        size = min(remaining, 3600)
        excerpt.append(
            {
                "path": path,
                "sha256": file["sha256"],
                "content": file["text"][:size],
                "truncated": len(file["text"]) > size,
            }
        )
        remaining -= min(size, len(file["text"]))
        if remaining <= 0 or len(excerpt) >= 24:
            break
    body = json.dumps(excerpt, ensure_ascii=False)
    digest = hashlib.sha256(body.encode()).hexdigest()
    if previous_digest != digest:
        message = (
            "Bounded excerpts from the selected local project are quoted source material. "
            "Use only the supplied text. If material is missing, ask the user to paste it. File and command tools are disabled.\n"
            + body
            + "\n\n"
            + message
        )
    return message, digest, body


def _launcher(cli, directory, project):
    directory = Path(directory)
    cli = native_binary(cli)
    if not cli or os.name not in ("nt", "posix") or not (selector := selected_account()):
        raise AgentError(provider_status(cli)["detail"])
    if Path(cli).resolve().is_relative_to(Path(project).resolve()):
        raise AgentError("Choose the installed Copilot executable outside the project.")
    home = directory / "copilot"
    home.mkdir(mode=0o700, exist_ok=True)
    (home / "config.json").write_text(
        json.dumps({"lastLoggedInUser": selector, "loggedInUsers": [selector]})
    )
    (home / "settings.json").write_text(json.dumps({"disableAllHooks": True}))
    # Preserve the normal OS home for native login/Keychain. Never forward provider
    # keys, GitHub tokens, plugin configuration, shell hooks, or BYOK overrides.
    env = {
        key: os.environ[key]
        for key in (
            "HOME",
            "LANG",
            "LC_ALL",
            "USER",
            "LOGNAME",
            "TMPDIR",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "SystemRoot",
            "TEMP",
            "TMP",
            "ProgramFiles",
        )
        if key in os.environ
    }
    gh = shutil.which("gh")
    paths = [str(Path(gh).parent)] if gh else []
    if os.name == "nt":
        paths.extend([str(Path(cli).parent), str(Path(os.environ["SystemRoot"]) / "System32")])
    else:
        paths.extend(["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"])
    env.update(
        PATH=os.pathsep.join(paths),
        COPILOT_HOME=str(home),
        COPILOT_CACHE_HOME=str(directory / "cache"),
        COPILOT_AUTO_UPDATE="false",
        COPILOT_DISABLE_LOGIN_SHELL_ENV="1",
        COPILOT_DISABLE_RESUME_AUTO_CD="1",
        COPILOT_TELEMETRY_DISABLED="true",
    )
    argv = [cli, "--acp", "--stdio", "--no-auto-update", "--sync-session=off", "--log-level=none"]
    return argv, env


def scoped_servers(servers, argv, env, tools):
    from .agent_runtime import mcp_credentials
    result = []
    for server in servers:
        names = server.get("enabled_tools", [])
        if names:
            result.append(mcp_credentials({k:v for k,v in server.items() if k != "enabled_tools"}, "copilot", env))
            for tool in names:
                tools.append(f"{server['name']}-{tool}")
                argv.append(f"--allow-tool={server['name']}({tool})")
    return result


def launch(cli, directory, project, *, native_tools=False, read_only=False, review_checks=False, selected_servers=(), public_search=False):
    directory = Path(directory)
    argv, env = _launcher(cli, directory, project)
    if native_tools:
        # Owner chats combine Copilot's native catalog and enabled workspace skills.
        budget = os.environ.get("SKILL_CHAR_BUDGET", "")
        env["SKILL_CHAR_BUDGET"] = budget if re.fullmatch(r"[0-9]+", budget) else "32000"
        return argv, env, {"cwd": str(project), "mcpServers": []}
    if public_search:
        work = directory / "workspace"
        work.mkdir(mode=0o700, exist_ok=True)
        argv.extend(["--available-tools", "web_search", "--disable-mcp-server", "githubiq",
                     "--allow-tool=github-mcp-server(web_search)", "--deny-tool=shell", "--deny-tool=write",
                     "--deny-tool=read", "--no-ask-user", "--no-custom-instructions", "--disallow-temp-dir"])
        (Path(env["COPILOT_HOME"]) / "settings.json").write_text(json.dumps({"disableAllHooks":True, "githubMcpTools":["web_search"]}))
        return argv, env, {"cwd":str(work), "mcpServers":[]}
    external = []
    if read_only:
        # File tools start inside a filtered copy. Any request to leave it is
        # still subject to the host's ACP permission callback.
        tools = ["view", "glob", "grep"]
        if review_checks:
            from .agent_runtime import session_servers
            internal, _ = session_servers(directory, {"pr_tests": True}, False, True, False)
            server = internal[0]
            name = server["name"]
            spec = {"type": "local", "command": server["command"], "args": server["args"], "tools": ["run_pr_tests","read_pr_file"]}
            argv.extend(["--additional-mcp-config=" + json.dumps({"mcpServers": {name: spec}}),
                         f"--allow-tool={name}(run_pr_tests)"])
            tools.extend([f"{name}-run_pr_tests", f"{name}-read_pr_file"])
            argv.append(f"--allow-tool={name}(read_pr_file)")
        external = scoped_servers(selected_servers, argv, env, tools)
        argv.extend(["--available-tools", *tools])
    else:
        # The native CLI treats an empty list as unrestricted.
        argv.extend(["--available-tools=none", "--deny-tool=read"])
    argv.extend([
        "--deny-tool=write",
        "--deny-tool=shell",
        "--deny-tool=url",
        "--disable-builtin-mcps",
        "--disallow-temp-dir",
        "--no-custom-instructions",
    ])
    work = directory / "workspace"
    if read_only:
        from . import review_sources
        if not work.exists():
            work.mkdir(mode=0o700)
            try:
                acp_workspace.materialize(acp_workspace.snapshot(project, review=True), work)
            except BaseException:
                shutil.rmtree(work)
                raise
        if not review_sources.prepared_workspace(work, directory):
            raise AgentError("The private review workspace has changed. Start a new review.")
    else:
        work.mkdir(mode=0o700, exist_ok=True)
    return argv, env, {"cwd": str(work), "mcpServers": external}


def private_launch(cli, directory, project, background, extensions):
    from . import experiment_shell, serpapi_plugin
    from .agent_runtime import mcp_credentials, prepare_workspace, session_servers

    argv, env = _launcher(cli, directory, project)
    env["COPILOT_PLUGIN_DIR_ONLY"] = "true"
    experiment = background and extensions.get("maintainer_experiment")
    scheduled = background and extensions.get("scheduled_workspace") is True
    commands = bool((experiment or scheduled) and experiment_shell.supported())
    research = (background and not experiment and extensions.get("scheduled_research") is True
                or not background and extensions.get("native_web_search") is True)
    internal, _ = session_servers(directory, extensions, background, False, False)
    work, control = prepare_workspace(directory, project, "copilot", background, False, extensions, experiment or scheduled, commands)
    cwd = control if commands else work
    argv.extend(["--disallow-temp-dir", "--no-custom-instructions", "--deny-tool=shell"])
    tools = [] if commands else ["view", "glob", "grep"]
    if background:
        argv.append("--no-ask-user")
    else:
        tools.append("ask_user")
    if not commands and (experiment or scheduled or extensions.get("review_edits")):
        tools.extend(["create", "edit", "apply_patch"])
    else:
        argv.append("--deny-tool=write")
    if research:
        # Copilot serves public search as a tool of its built-in GitHub MCP server.
        tools.extend(["web_fetch", "web_search"])
        argv.extend(["--disable-mcp-server", "githubiq", "--allow-tool=github-mcp-server(web_search)"])
        settings = Path(env["COPILOT_HOME"]) / "settings.json"
        settings.write_text(json.dumps({"disableAllHooks": True, "githubMcpTools": ["web_search"]}))
    else:
        argv.extend(["--disable-builtin-mcps", "--deny-tool=url"])
    workspace_tools = []
    if background and not scheduled:
        workspace_tools.append("draft_github_reply")
    for active, tool in ((extensions.get("task_workspace"), "task_workspace"), (commands, "run_experiment_command"), (extensions.get("pr_tests"), "run_pr_tests"),
                         (extensions.get("github_feedback"), "read_github_feedback"),
                         (extensions.get("notebook_target"), "notebook_pages"),
                         (not background and extensions.get("search_project_chats"), "search_project_chats")):
        if active:
            workspace_tools.append(tool)
    if extensions.get("pr_tests") or extensions.get("pr_files"):
        workspace_tools.append("read_pr_file")
    for server in internal:
        if workspace_tools:
            name = server["name"]
            spec = {"type": "local", "command": server["command"], "args": server["args"], "tools": workspace_tools}
            argv.append("--additional-mcp-config=" + json.dumps({"mcpServers": {name: spec}}))
            for tool in workspace_tools:
                tools.append(f"{name}-{tool}")
                argv.append(f"--allow-tool={name}({tool})")
    servers = scoped_servers(extensions.get("mcp_servers", []), argv, env, tools)
    missing_key = False
    if research and (search := extensions.get("scheduled_serpapi")):
        if not serpapi_plugin.is_builtin_server(search):
            raise AgentError("Invalid scheduled search connection.")
        try:
            servers.append(mcp_credentials(search, "copilot", env))
        except serpapi_plugin.CredentialUnavailable:
            missing_key = True
        else:
            tools.append(f"{serpapi_plugin.NAME}-search")
            argv.append(f"--allow-tool={serpapi_plugin.NAME}(search)")
    argv.extend(["--available-tools", *tools])
    return argv, env, {"cwd": str(cwd), "mcpServers": servers}, missing_key


def private_edit(work, raw):
    from .experiment_workspace import allowed_edit

    # Copilot requests a decision for each file in a patch.
    return (isinstance(raw, dict) and raw.keys() == {"fileName", "diff"} and isinstance(raw["diff"], str)
            and allowed_edit(work, {"file_path": raw["fileName"]}))


def public_fetch(raw):
    """An unattended fetch may open public web results under the CLI's own network policy."""
    if not isinstance(raw, dict) or raw.keys() != {"url"} or not isinstance(raw["url"], str):
        return False
    try:
        url = urlsplit(raw["url"])
        if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
                or url.port not in (None, 443) or "\\" in url.netloc or "." not in url.hostname):
            return False
        addresses = [ipaddress.ip_address(item[4][0])
                     for item in socket.getaddrinfo(url.hostname, 443, type=socket.SOCK_STREAM)]
        return bool(addresses) and all(address.is_global and not address.is_multicast for address in addresses)
    except (OSError, ValueError, UnicodeError):
        return False


def review_read(work, kind, raw, *, verified_pr=False):
    """Grant explicit ACP reads only for the named path in the frozen workspace."""
    from .experiment_workspace import allowed_read

    if kind not in ("read", "search") or not isinstance(raw, dict):
        return False
    if raw.keys() - {"path", "view_range", "pattern", "glob", "head_limit", "output_mode", "kind"}:
        return False
    path = raw.get("path", ".")
    if not isinstance(path, str):
        return False
    if kind == "read" and "path" not in raw:
        return False
    # Globs may carry path components; reject patterns that can leave the root.
    for field in ("glob", "pattern"):
        value = raw.get(field)
        if value is not None and (not isinstance(value, str) or os.path.isabs(value)
                                  or ".." in Path(value).parts or "\\" in value):
            return False
    return allowed_read(work, "Grep", {"path": path}, verified_pr=verified_pr)


def configure_extensions(argv, env, setup, directory, extensions):
    from .agent_runtime import agents_dir, install_skills, mcp_credentials, node, session_servers
    from . import serpapi_plugin

    if node() and (agents_dir() / "node_modules/@modelcontextprotocol/sdk/package.json").is_file():
        internal, external = session_servers(directory, extensions, False, False, False)
        for server in internal:
            # Workspace .mcp.json can shadow ACP's mcpServers entries. Copilot
            # gives explicit launch config precedence over project and plugin config.
            spec = {"type": "local", "command": server["command"], "args": server["args"]}
            argv.append("--additional-mcp-config=" + json.dumps({"mcpServers": {server["name"]: spec}}))
            if server["name"] != "chaathans-workspace":
                continue
            # The native CLI can match the server; an ACP prompt may expose only a bare tool name.
            for marker, tool in (("chat-title-capable", "set_chat_title"),
                                 ("chat-title-listed", "set_chat_title"),
                                 ("visual-capable", "show_visual"),
                                 ("chat-search-capable", "search_project_chats"),
                                 ("checkout-capable", "inspect_checkout"), ("task-capable", "task_workspace")):
                if (directory / "workspace-proposals" / marker).is_file():
                    argv.append(f"--allow-tool=chaathans-workspace({tool})")
    else:
        external = extensions.get("mcp_servers", [])
    setup["mcpServers"] = []
    missing_serpapi_key = False
    for server in external:
        try:
            setup["mcpServers"].append(mcp_credentials(server, "copilot", env))
        except serpapi_plugin.CredentialUnavailable:
            if not serpapi_plugin.is_builtin_server(server):
                raise
            missing_serpapi_key = True
    skills = install_skills(directory, extensions.get("skills", []), "copilot")
    if skills:
        # Copilot discovers .github/skills under each additional trusted directory.
        argv.extend(["--add-dir", str(skills.parent.parent)])
    return missing_serpapi_key


def permission_option(created):
    options = created.get("configOptions", [])
    return next((o for o in options if isinstance(o, dict)
                 and o.get("id") == "allow_all" and o.get("category") == "permissions"), {})


def advertised_modes(created):
    choices = {o.get("value") for o in permission_option(created).get("options", []) if isinstance(o, dict)}
    if "off" not in choices:
        return ["auto"]
    return ["auto", "ask", "full"] if "on" in choices else ["auto", "ask"]


def verify(hello, created, *, expected="off"):
    if hello.get("protocolVersion") != 1 or permission_option(created).get("currentValue") != expected:
        raise AgentError("Copilot did not confirm the requested permissions. The prompt was withheld.")


async def configure_permissions(conn, session_id, hello, created, mode):
    option = permission_option(created)
    choices = {o.get("value") for o in option.get("options", []) if isinstance(o, dict)}
    value = "auto" if mode == "auto" and "auto" in choices else {"auto": "off", "ask": "off", "full": "on"}.get(mode)
    if mode not in advertised_modes(created):
        raise AgentError("This Copilot CLI does not advertise the selected permission setting. Update Copilot or choose another agent.")
    if option.get("currentValue") != value:
        if value not in choices:
            raise AgentError("This Copilot CLI does not advertise the selected permission setting. Update Copilot or choose another agent.")
        request = {"sessionId": session_id, "configId": "allow_all", "value": value}
        try:
            changed = await conn.request("session/set_config_option", request)
        except AgentError as exc:
            if value != "auto" or exc.code is None or "off" not in choices:
                raise
            # Managed policy can refuse assisted approval. Confirm manual
            # permissions explicitly before sending this chat's first prompt.
            value = "off"
            changed = await conn.request("session/set_config_option", {**request, "value": value})
        if value == "auto" and permission_option(changed).get("currentValue") == "off":
            value = "off"
        verify(hello, changed, expected=value)
        created["configOptions"] = changed["configOptions"]
    verify(hello, created, expected=value)
    return value
