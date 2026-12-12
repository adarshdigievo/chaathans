"""Produce declarative, local workspace changes for preview in chat."""

import re

PALETTES = {
    "dracula": ("dark", "#282a36", "#bd93f9"),
    "nord": ("dark", "#2e3440", "#88c0d0"),
    "solarized dark": ("dark", "#002b36", "#2aa198"),
    "solarized light": ("light", "#fdf6e3", "#267887"),
    "midnight": ("dark", "#161c2b", "#a9b6f7"),
    "ocean": ("dark", "#152933", "#72d4d2"),
    "forest": ("dark", "#172820", "#aac99e"),
    "sunset": ("dark", "#30232e", "#ffb086"),
    "lavender": ("light", "#f3edf8", "#73558a"),
    "graphite": ("dark", "#212125", "#b7b4cb"),
    "paper": ("light", "#f7f3e9", "#836028"),
}
COLORS = {
    "amber": "#e3ab4c", "gold": "#d7ad54", "brass": "#bd9446", "orange": "#d77c48",
    "coral": "#ef907b", "red": "#d65d60", "rose": "#da85a6", "pink": "#d586b4",
    "purple": "#a88adc", "violet": "#a58ce7", "lavender": "#b19dcd", "indigo": "#8999e5",
    "blue": "#74a3db", "navy": "#172642", "teal": "#58bcb4", "cyan": "#6bc7d6",
    "green": "#78b78d", "sage": "#93af91", "mint": "#79c8ab", "cream": "#f5eedb",
    "white": "#ffffff", "black": "#141414", "charcoal": "#222426", "gray": "#818187",
    "grey": "#818187", "brown": "#937055", "yellow": "#e4c463",
}
COLOR = r"#[0-9a-f]{6}\b|#[0-9a-f]{3}\b|" + "|".join(COLORS)


def _hex(value: str) -> str:
    value = COLORS.get(value, value)
    return "#" + "".join(c * 2 for c in value[1:]) if len(value) == 4 else value


def _color_for(text: str, role: str) -> str | None:
    # Match either "accent of amber" or "amber accent".
    after = re.search(r"\b(?:" + role + r")\s*(?:(?:color|colour|of|to|is|in)\s+|[:=]\s*)*(" + COLOR + r")\b", text)
    before = re.search(r"(" + COLOR + r")\s+(?:" + role + r")\b", text)
    return _hex((after or before)[1]) if after or before else None


def custom_palette(text: str) -> dict:
    preset = next((name for name in PALETTES if re.search(r"\b" + name + r"\b", text)), None)
    mode, bg, accent = PALETTES.get(preset, ("dark", "#202127", "#a6a4d0"))
    if re.search(r"\blight\b", text):
        mode = "light"
        if not preset or PALETTES[preset][0] != mode:
            bg = "#f6f4f0"
    elif re.search(r"\bdark\b", text):
        mode = "dark"
        if not preset or PALETTES[preset][0] != mode:
            bg = "#202127"
    explicit_bg = _color_for(text, "background|canvas|surface")
    if explicit_bg:
        bg = explicit_bg
        r, g, b = [int(bg[i:i + 2], 16) for i in (1, 3, 5)]
        mode = "light" if .2126 * r + .7152 * g + .0722 * b > 154 else "dark"
    explicit_accent = _color_for(text, "accent|highlight|buttons?")
    colors = [_hex(value) for value in re.findall(r"(?<![a-z])(" + COLOR + r")(?![a-z])", text)]
    accent = explicit_accent or next((v for v in colors if v != explicit_bg), accent)
    name = (preset or next((n for n, v in COLORS.items() if v == accent), "custom")).title()
    return {"name": name, "mode": mode, "background": bg, "accent": accent}


EDITOR_NAMES = {"code": "VS Code", "cursor": "Cursor", "zed": "Zed", "pycharm": "PyCharm"}
THEME_WORDS = set("""
    use switch make turn enable try build create give set change design apply want customize customise
    i we me us my our the a an this to in for on from with and of please chaathans workspace
    theme palette appearance color colour scheme mode system light dark accent accents highlight
    background canvas surface custom is
""".split()) | set(COLORS) | {word for name in PALETTES for word in name.split()}


def editor_shortcut(enabled: bool, editor: str | None = None) -> dict:
    name = EDITOR_NAMES[editor] if editor else "IDE"
    description = "Show the editor shortcut on desktop project toolbars." if enabled else "Hide the editor shortcut on desktop project toolbars."
    if enabled and editor:
        description = f"Use {name} as the workspace’s preferred editor and show its shortcut on desktop project toolbars."
    return {"kind": "pin_ide", "title": ("Pin" if enabled else "Unpin") + f" Open in {name}",
            "description": description, "value": enabled, **({"editor": editor} if enabled and editor else {})}


def plan_command(text: str) -> dict | None:
    """A question about a theme or a project's CSS is still an ordinary chat."""
    s = " ".join(text.lower().split()).rstrip(".!")
    if not s or re.match(r"^(?:what|why|explain|describe|compare|how (?:do|does|did|can) (?:i|we|a|the))\b", s):
        return None
    if re.search(r"\b(?:my|our|the|this) (?:website|site|landing page|react app|web app)\b", s):
        return None
    if re.search(r"\b(?:do not|don['’]t|instead of|without|never)\b", s):
        return None
    if "kanban" in s:
        # The built-in board has fixed lanes and fields. Route richer descriptions to the
        # native agent so it can design the requested view instead of discarding filters.
        board_words = set("a an the please could can you i we want me us add give make build install enable create show put kanban board view for in to within at on of my our this current repo repository project only just specific scoped global globally workspace wide all every across projects repos sidebar chaathans".split())
        if set(re.findall(r"[\w']+", s)) - board_words or not re.search(r"\b(?:add|give|make|build|install|enable|create|show|put|want)\b", s):
            return None
        local = re.search(r"\b(?:(?:this|current|my|our) (?:project|repo(?:sitory)?)|(?:project|repo)[- ](?:only|specific|scoped))\b", s)
        global_board = re.search(r"\b(?:global(?:ly)?|workspace[- ]wide|(?:all|every|across) (?:my |our )?(?:projects?|repos?))\b", s)
        if (local and global_board) or (not local and not global_board and re.search(r"\b(?:project|repo(?:sitory)?)\b", s)):
            return None
        scope = "project" if local else "global"
        area = "this project" if scope == "project" else "all projects and one-off chats"
        return {"kind": "extension", "title": "Add Kanban", "description": f"Show tasks and agent runs from {area} on a board.",
                "value": {"kind": "kanban", "name": "Kanban", "scope": scope}}
    pin = re.fullmatch(r"(?:please )?(pin|unpin|put|show|hide|add|remove|place) (?:the |my |an? )?(?:open in )?(ide|pycharm|vs code|vscode|cursor|zed|editor)(?: (?:button|shortcut|action))?(?: (?:to|on|in|from) (?:this |my |the )?(?:project )?(?:toolbar|top bar|topbar))?", s)
    if pin and (pin[1] in ("pin", "unpin") or re.search(r"\b(toolbar|top bar|topbar)$", s)):
        editor = {"vs code": "code", "vscode": "code", "ide": None, "editor": None}.get(pin[2], pin[2])
        return editor_shortcut(pin[1] not in ("unpin", "hide", "remove"), editor)
    if not re.search(r"\b(?:theme|appearance|dark mode|light mode|system mode|colou?r scheme)\b", s):
        return None
    if not re.match(r"^(?:please )?(?:(?:i|we) want|use|switch|make|turn|enable|try|build|create|give|set|change|design|apply|customize|customise)\b", s):
        return None
    # Only a standalone palette request may bypass the agent. Code, file names,
    # questions, and extra instructions all belong to the normal agent turn.
    literal = re.sub(r"#[0-9a-f]{6}\b|#[0-9a-f]{3}\b", " ", s)
    if not re.fullmatch(r"[a-z ,:=]+", literal) or set(re.findall("[a-z]+", literal)) - THEME_WORDS:
        return None
    mode = re.search(r"\b(system|light|dark)\b", s)
    bespoke = any(name in s for name in PALETTES) or re.search(r"\b(?:" + "|".join(COLORS) + r"|accent|custom)\b|#[0-9a-f]{3}", s)
    if mode and not bespoke:
        value = mode[1]
        return {"kind": "appearance", "title": f"Use {value} appearance", "description": "Change this workspace’s appearance.", "value": value}
    if not any(name in s for name in PALETTES) and not re.search(r"(?<![a-z])(?:" + COLOR + r")(?![a-z])", s):
        return None
    palette = custom_palette(s)
    return {"kind": "theme", "title": f"{palette['name']} theme", "description": "Preview the palette before applying it to your workspace.", "value": palette}
