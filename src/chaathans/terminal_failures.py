"""Fixed diagnostic codes for opted-in custom PTY commands."""

import re


# The worker can append one ASCII digit and a newline to its READY handshake.
# The host resolves that digit locally. Never transmit a matched substring.
FAILURE_KINDS = {
    1: ("address_in_use", (b"address already in use", b"eaddrinuse", b"winerror 10048")),
    2: ("missing_dependency", (b"modulenotfounderror", b"err_module_not_found", b"cannot find module")),
    3: ("permission_denied", (b"permission denied", b"eacces", b"permissionerror", b"access is denied")),
    4: ("connection_refused", (b"connection refused", b"econnrefused", b"winerror 10061")),
    5: ("assertion_failed", (b"assertionerror", b"assertion failed")),
}
_CODES = {marker: code for code, (_, markers) in FAILURE_KINDS.items() for marker in markers}
_MATCH = re.compile(b"|".join(re.escape(marker) for marker in _CODES))
_OVERLAP = max(map(len, _CODES)) - 1


class FailureScan:
    def __init__(self):
        self.tail = b""
        self.code = None

    def observe(self, data):
        sample = self.tail + data.lower()
        for match in _MATCH.finditer(sample):
            if match.end() > len(self.tail):
                self.code = _CODES[match[0]]
        self.tail = sample[-_OVERLAP:]
