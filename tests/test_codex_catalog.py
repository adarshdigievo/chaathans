import asyncio

from chaathans.codex_catalog import _catalog


class CatalogConnection:
    def __init__(self, pages):
        self.pages = pages
        self.cursors = []

    async def request(self, method, params):
        if method == "initialize":
            return {}
        assert method == "model/list" and params["includeHidden"] is False
        self.cursors.append(params["cursor"])
        return self.pages[params["cursor"]]

    async def send(self, message):
        assert message == {"method": "initialized"}


def test_catalog_preserves_the_visible_per_model_efforts_in_provider_order():
    pages = {
        None: {"data": [
            {"id": "astra", "displayName": "GPT-6.2-Astra", "defaultReasoningEffort": "max",
             "supportedReasoningEfforts": [{"reasoningEffort": level} for level in ("low", "xhigh", "max")]},
            {"id": "private", "hidden": True},
        ], "nextCursor": "page-2"},
        "page-2": {"data": [
            {"id": "astra"}, {"id": "fixed", "displayName": "Fixed", "supportedReasoningEfforts": []},
            {"id": "other", "displayName": "Some Model"},
        ], "nextCursor": None},
    }
    conn = CatalogConnection(pages)
    result = asyncio.run(_catalog(conn))
    assert conn.cursors == [None, "page-2"]
    assert result["options"] == [{"id": "model", "category": "model", "options": [
        {"value": "astra", "name": "6.2 Astra"}, {"value": "fixed", "name": "Fixed"},
        {"value": "other", "name": "Some Model"},
    ]}]
    assert result["effortsByModel"] == {
        "astra": [{"value": "low", "name": "Low"}, {"value": "xhigh", "name": "Xhigh"}, {"value": "max", "name": "Max"}],
        "fixed": [],
    }


def test_incomplete_page_sequence_does_not_replace_live_model_choices():
    page = {"data": [{"id": "first"}], "nextCursor": "repeated"}
    conn = CatalogConnection({None: page, "repeated": page})
    assert asyncio.run(_catalog(conn)) == {}
    assert conn.cursors == [None, "repeated"]
