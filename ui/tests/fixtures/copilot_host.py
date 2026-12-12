"""Serve the UI test workspace with a Copilot fixture that reports native Full access."""
from functools import partial
import sys
from types import SimpleNamespace
from unittest.mock import patch

from chaathans import api, cli, copilot_adapter


class Copilot:
    @staticmethod
    def providers():
        with patch.object(copilot_adapter, "_account_status", return_value=("installed", {"login": "fixture"})):
            row = copilot_adapter.provider_status(sys.executable)
        return [{**row, "_catalog_profile": "ui-fixture", "allowance_account": "ui-fixture"}]

    class OptionProbe:
        efforts_by_model = {}

        async def read(self, provider, model, review, identity):
            self.session = SimpleNamespace(
                copilot_catalog_revision=identity[1], copilot_permission_modes=["auto", "full"],
            )
            return []

        async def close(self):
            pass


if __name__ == "__main__":
    api.create_app = partial(api.create_app, runtime=Copilot())
    cli.main()
