"""Access the desktop Secret Service through the distribution's libsecret client."""
import os
import shutil
import subprocess
import sys


class SecretServiceUnavailable(RuntimeError):
    pass


class LinuxVault:
    def __init__(self):
        self.client = shutil.which("secret-tool", path=os.defpath)
        if not self.client:
            raise SecretServiceUnavailable(
                "Install the secret-tool client (libsecret-tools on Debian)."
            )

    def _run(self, args, *, secret=None):
        env = os.environ.copy()
        if getattr(sys, "frozen", False):
            # A system executable must load its system libraries, outside PyInstaller.
            original = env.pop("LD_LIBRARY_PATH_ORIG", None)
            env.pop("LD_LIBRARY_PATH", None)
            if original:
                env["LD_LIBRARY_PATH"] = original
        try:
            return subprocess.run(
                [self.client, *args], input=secret or b"", capture_output=True,
                env=env, timeout=30, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise SecretServiceUnavailable("Unlock the system credential store and try again.") from None

    def set_password(self, service, ref, value):
        result = self._run(["store", "--label", service, "service", service, "username", ref], secret=value.encode())
        if result.returncode:
            raise SecretServiceUnavailable("Unlock the system credential store and try again.")

    def get_password(self, service, ref):
        result = self._run(["lookup", "service", service, "username", ref])
        if result.returncode == 0:
            return result.stdout.rstrip(b"\n").decode()
        if result.returncode == 1 and not result.stderr:
            return None
        raise SecretServiceUnavailable("The system credential store is unavailable.")

    def delete_password(self, service, ref):
        attrs = ["service", service, "username", ref]
        result = self._run(["clear", *attrs])
        if result.returncode == 0:
            return
        if result.returncode == 1 and not result.stderr:
            # libsecret clear skips locked items. A search without unlocking still
            # lists their metadata. Only an empty, successful search confirms absence.
            found = self._run(["search", "--all", *attrs])
            if found.returncode == 0 and not found.stdout and not found.stderr:
                return
        raise SecretServiceUnavailable("Unlock the credential store and retry removing the saved credential.")
