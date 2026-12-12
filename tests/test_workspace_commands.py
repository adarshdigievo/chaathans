from chaathans.workspace_commands import plan_command


def test_workspace_changes_and_scope():
    theme = plan_command("Give Chaathans a charcoal background with an amber accent theme")
    assert theme["value"]["background"] == "#222426"
    assert theme["value"]["accent"] == "#e3ab4c"
    assert plan_command("Create a theme with background #fff and accent #0af")["value"]["mode"] == "light"
    assert plan_command("Use dark mode")["value"] == "dark"
    assert plan_command("Build me a Kanban board in the sidebar")["kind"] == "extension"
    assert plan_command("Pin Open in IDE to the top bar")["kind"] == "pin_ide"
    assert plan_command("Explain how dark mode works") is None
    assert plan_command("Add a theme to my website") is None


def test_board_scope_and_custom_views_reach_the_intended_handler():
    assert plan_command("Give this project a Kanban board.")["value"]["scope"] == "project"
    assert plan_command("Give me a workspace-wide Kanban")["value"]["scope"] == "global"
    assert plan_command("Give this repo a Kanban just for failed runs called Retry desk") is None
    assert plan_command("Don't add a Kanban board") is None
    assert plan_command("Add a Kanban board for the billing project") is None
    assert plan_command("Give a project a Kanban board") is None
    assert plan_command("Give the workspace a high-contrast theme") is None
    assert plan_command("Use dark mode only in this chat") is None


def test_named_editor_and_unpin_do_not_change_unrelated_preferences():
    pin = plan_command("Add Open in PyCharm to this toolbar")
    assert pin["value"] is True and pin["editor"] == "pycharm"
    assert "preferred editor" in pin["description"]
    unpin = plan_command("Unpin the editor shortcut")
    assert unpin["value"] is False and "editor" not in unpin
    assert plan_command("Remove the editor tests from the toolbar documentation") is None
