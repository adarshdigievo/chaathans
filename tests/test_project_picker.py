from urllib.parse import parse_qs, urlsplit

import pytest

from chaathans import project_picker
from chaathans.github_source import SourceError
from test_core_api import client


def test_folder_chooser_lists_only_directories_and_protects_service(tmp_path):
    root = tmp_path.resolve()
    service = root / "private-data"
    for name in ("Beta", "alpha", ".hidden"):
        (root / name).mkdir()
    (root / "file.txt").write_text("do not list")
    with client(service) as http:
        result = http.get("/api/project-picker/folders", params={"path": str(root)}).json()
        assert result["entries"] == [
            {"name": "alpha", "path": str(root / "alpha")},
            {"name": "Beta", "path": str(root / "Beta")},
        ]
        assert result["parent"] == str(root.parent)
        assert not result["selectable"]  # a navigation parent of the service directory
        for folder in ("alpha", ".hidden"):
            detail = http.get("/api/project-picker/folders", params={"path": str(root / folder)}).json()
            assert detail["selectable"] and detail["entries"] == []
        for invalid in (str(root / "absent"), str(root / "file.txt"), "relative"):
            assert http.get("/api/project-picker/folders", params={"path": invalid}).status_code == 422
        assert http.get("/api/project-picker/folders", params={"path": str(service)}).status_code == 403
        assert http.get("/api/project-picker/folders", headers={"authorization": ""}).status_code == 401


def test_gh_autocomplete_is_read_only_and_limits_input(tmp_path, monkeypatch):
    calls = []
    owned = {"full_name": "Example/Parser", "private": True}
    def gh(endpoint):
        calls.append(endpoint)
        return ([owned] if endpoint.startswith("user/repos") else {"items": [owned, {}, {"full_name": "bad"}]}), {}
    monkeypatch.setattr(project_picker, "gh_json", gh)
    with client(tmp_path) as http:
        url = "/api/project-picker/repositories"
        assert http.get(url).json() == [{"name": "Example/Parser", "private": True}]
        assert calls[-1].startswith("user/repos?")
        for term, expected in (("Parser", "Parser in:name"), ("Example/Par", "user:Example Par in:name"),
                               ("juniper/ dashboard", "user:juniper dashboard in:name")):
            assert http.get(url, params={"q": term}).json()[0]["name"] == "Example/Parser"
            assert parse_qs(urlsplit(calls[-1]).query)["q"] == [expected]
        count = len(calls)
        for source in ("/tmp/repo", "~/Code", r"C:\Projects\Repo", "https://example.com/my.git", "o/p?q=token", "org:example"):
            assert http.get(url, params={"q": source}).json() == []
        assert len(calls) == count
        assert http.get("/api/state").json()["projects"] == []


def test_folder_listing_is_bounded_and_symlink_cannot_enter_service(tmp_path):
    service = (tmp_path / "private").resolve()
    service.mkdir()
    for number in range(202):
        (tmp_path / f"folder-{number:03d}").mkdir()
    result = project_picker.folders(str(tmp_path), service)
    assert result["truncated"] and len(result["entries"]) == 200
    assert result["entries"][0]["name"] == "folder-000"
    link = tmp_path / "alias"
    try:
        link.symlink_to(service, target_is_directory=True)
    except OSError:
        pytest.skip("Host cannot create a directory symlink")
    with pytest.raises(project_picker.Problem, match="private"):
        project_picker.folders(str(link), service)


def test_gh_suggestions_have_actionable_failure_without_exposing_gh_output(tmp_path, monkeypatch):
    def unavailable(_endpoint):
        raise SourceError("Raw CLI failure")
    monkeypatch.setattr(project_picker, "gh_json", unavailable)
    with client(tmp_path) as http:
        result = http.get("/api/project-picker/repositories")
        assert result.status_code == 503
        assert "gh auth status" in result.json()["detail"]
        assert "Raw CLI" not in result.text


def test_source_chat_validates_reuses_restores_and_clones_locally(tmp_path, monkeypatch):
    from chaathans import api, source_checkout

    folder = tmp_path / "my-fork"
    folder.mkdir()
    def checkout(path):
        for name, content in {
            "pyproject.toml": '[project]\nname="chaathans"',
            "desktop/package.json": '{"name":"chaathans-desktop"}',
            "ui/src/App.tsx": "",
            "src/chaathans/api.py": "",
        }.items():
            target = path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)

    calls = []
    async def local_clone(mode, path, source):
        calls.append((mode, path, source))
        checkout(path)
    monkeypatch.setattr(api, "git_project", local_clone)
    with client(tmp_path / "data") as http:
        url = "/api/projects/source-chat"
        def open_chat(path, mode="open"):
            return http.post(url, json={"path": str(path), "mode": mode})
        assert open_chat(folder).status_code == 422
        assert open_chat(tmp_path / "data").status_code == 422
        assert open_chat("relative-path").status_code == 422
        assert http.get("/api/state").json()["projects"] == []
        checkout(folder)
        opened = http.post("/api/projects/open-folders", json={"paths":[str(folder)], "role":"Contributor"}).json()["projects"][0]
        assert http.get("/api/project-picker/chaathans-source").json()["path"] == str(folder.resolve())
        first = open_chat(folder).json()
        assert first["project"]["id"] == opened["id"] and first["project"]["role"] == "Contributor"
        chat = first["chat"]
        assert chat["origin"] == "user" and chat["project_id"] == opened["id"]
        assert open_chat(folder).json()["chat"]["id"] == chat["id"]
        assert open_chat(folder, "clone").status_code == 409 and not calls
        detail = http.get("/api/chats/" + chat["id"]).json()
        assert detail["messages"] == [] and detail["runs"] == []
        http.delete("/api/projects/" + opened["id"]).raise_for_status()
        assert open_chat(folder).json()["chat"]["id"] == chat["id"]
        http.patch("/api/chats/" + chat["id"], json={"archived":True}).raise_for_status()
        assert open_chat(folder).json()["chat"]["id"] != chat["id"]
        destination = tmp_path / "new checkout"
        cloned = open_chat(destination, "clone").json()
        assert calls == [("clone", destination.resolve(), source_checkout.REPOSITORY)]
        assert cloned["project"]["path"] == str(destination.resolve()) and cloned["project"]["mode"] == "clone"
        assert cloned["project"]["role"] == "Contributor" and cloned["project"]["role_source"] == "default"
