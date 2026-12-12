"""Render an approved app stylesheet against the workspace's control roles."""

import re

import tinycss2

from .store import Problem


# Most clickable rows and icon controls are HTML buttons. Generic button paint
# belongs to action controls. A named selector can still style any specific UI.
_CHROME = ".icon,.danger,.approve-action,.sidebar *,.workbar *,.response-actions *,[role=tab],[role=switch],:disabled,[aria-disabled=true]"
_ACTION = f":where(.primary,.secondary):not(:where({_CHROME}))"
_BUTTON_ATTRIBUTE = re.compile(r"""\[\s*(?:role|type)\s*=\s*(?:"button"|'button'|button)\s*(?:[is]\s*)?\]""", re.I)
_PAINT = {"color", "background", "box-shadow", "text-shadow", "filter", "fill", "stroke", "border"}
_GROUPS = {"media", "supports", "container", "layer", "scope", "starting-style"}


def _named_component(token):
    if token.type == "hash" or token.type == "literal" and token.value == ".":
        return True
    if token.type != "[] block":
        return False
    parts = [p for p in token.content if p.type not in {"whitespace", "comment"}]
    if not parts or parts[0].type != "ident":
        return False
    name = parts[0].lower_value
    # Generic state selectors, including [type=button] and [aria-expanded],
    # occur on navigation too. A label value, data hook, or different role
    # identifies a particular class of controls that can be styled deliberately.
    return (name.startswith("data-") or len(parts) > 2 and (
        name in {"aria-label", "id", "name", "class"} or name == "role" and not _BUTTON_ATTRIBUTE.fullmatch(token.serialize())
    ))


def button_accent(color):
    if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise Problem(422, "Choose a six-digit hex color for action buttons.")
    return color


def _action_palette(color):
    rgb = (int(color[i:i+2], 16) / 255 for i in (1, 3, 5))
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
    luminance = sum(c * w for c, w in zip(linear, (0.2126, 0.7152, 0.0722)))
    contrast_black = (luminance + 0.05) / 0.05
    contrast_white = 1.05 / (luminance + 0.05)
    ink = "#000" if contrast_black >= contrast_white else "#fff"
    primary = f"button.primary{_ACTION}"
    secondary = f"button.secondary{_ACTION}"
    return (
        f"{primary}{{background:{color};color:{ink};border-color:{color};}}"
        f"{primary}:hover{{filter:none;box-shadow:inset 0 0 0 2px {ink}4;}}"
        f"{secondary}{{background:color-mix(in srgb,{color} 8%,var(--surface));"
        f"border-color:color-mix(in srgb,{color} 45%,var(--control-edge));color:var(--text);}}"
        f"{secondary}:hover{{background:color-mix(in srgb,{color} 14%,var(--surface));}}"
    )


def _scope_selector(tokens):
    """Restrict positive button types and roles; leave explicit components and negative tests intact."""
    out, compound = [], []

    def finish():
        named = any(_named_component(t) for t in compound)
        qualified = False
        for i, token in enumerate(compound):
            raw = token.serialize()
            button_type = token.type == "ident" and token.lower_value == "button" and (i == 0 or compound[i-1].type == "comment")
            button_attribute = token.type == "[] block" and _BUTTON_ATTRIBUTE.fullmatch(raw)
            if not named and not qualified and (button_type or button_attribute):
                raw += _ACTION
                qualified = True
            elif not named and token.type == "function" and token.lower_name in {"is", "where"}:
                raw = token.name + "(" + _scope_selector(token.arguments) + ")"
            out.append(raw)
        compound.clear()

    for token in tokens:
        if token.type == "whitespace" or token.type == "literal" and token.value in {",", ">", "+", "~", "||"}:
            finish()
            out.append(token.serialize())
        else:
            compound.append(token)
    finish()
    return "".join(out)


def _paint(rule):
    if rule.type != "declaration":
        return False
    name = rule.lower_name
    return (name in _PAINT or name.startswith(("background-", "border-image"))
            or name.startswith("border-") and name.endswith("-color"))


def _render(rule):
    if rule.type == "error":
        return ""  # Browsers ignore invalid statements.
    if rule.type == "declaration":
        return tinycss2.serialize([rule])
    group = rule.type == "at-rule" and rule.content is not None and rule.lower_at_keyword in _GROUPS
    if not group and rule.type != "qualified-rule":
        return rule.serialize()
    original = tinycss2.serialize(rule.prelude)
    scoped = _scope_selector(rule.prelude) if not group and "button" in original.lower() else original
    contents = tinycss2.parse_blocks_contents(rule.content)
    nested = any(item.type in {"qualified-rule", "at-rule"} for item in contents)
    if scoped == original and not nested:
        return rule.serialize()
    if group:
        original = "@" + rule.at_keyword + original
    # Preserve generic geometry, keyboard focus and rule order. A nested paint
    # rule inherits its parent's button target (e.g. button { &:hover {...} }).
    rules, block, active = [], [], original
    for item in contents:
        target = original
        if not group and scoped != original and (_paint(item) or item.type in {"qualified-rule", "at-rule"}):
            target = scoped
        if item.type not in {"whitespace", "comment"} and target != active:
            if any(part.strip() for part in block):
                rules.append(active + "{" + "".join(block) + "}")
            block, active = [], target
        block.append(_render(item))
    if any(part.strip() for part in block):
        rules.append(active + "{" + "".join(block) + "}")
    return "".join(rules)


def stylesheet(config):
    css = config.get("css", "")
    if "button" in css.lower():
        css = "".join(_render(rule) for rule in tinycss2.parse_stylesheet(css))
    color = config.get("button_accent")
    return (_action_palette(button_accent(color)) if color else "") + css
