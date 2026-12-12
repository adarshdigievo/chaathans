"""Select the native credential store shared by desktop features."""
import sys

from .linux_vault import LinuxVault


def vault():
    # Select a system backend explicitly so third-party plaintext backends cannot win.
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
    elif sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring as Keyring
    elif sys.platform.startswith("linux"):
        return LinuxVault()
    else:
        raise RuntimeError("No supported system credential store.")
    return Keyring()
