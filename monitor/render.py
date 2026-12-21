from __future__ import annotations

LEGACY = "#{?#{@claude_state}, #[default]  , }"
COLORS = {"W": "#fb4934", "D": "#689d6a", "R": "#d79921"}
FORMATS = ("window-status-format", "window-status-current-format")


def strip() -> str:
    result = ""
    for mark, color in reversed(COLORS.items()):
        match = "#{m:*" + mark + "*,#{P:#{@am_mark}}}"
        result = "#{?" + match + ",#[bg=" + color + "]  #[default]," + result + "}"
    return result


def summary() -> str:
    parts = []
    for mark, threshold in (("W", 48), ("D", 62), ("R", 76)):
        total = "#{@am_" + mark + "}"
        condition = "#{&&:" + total + ",#{e|>=:#{client_width}," + str(threshold) + "}}"
        parts.append("#{?" + condition + ",#[fg=" + COLORS[mark] + "]" +
                     mark + total + " #[default],}")
    return "".join(parts)


def decorate(options: dict[str, str], style: str, counts: bool) -> tuple[dict[str, str], list[str]]:
    if style == "off":
        return {}, []
    result = {}
    warnings = []
    legacy = all(options[k].endswith(LEGACY) and "@claude_state" not in options[k][:-len(LEGACY)]
                 for k in FORMATS)
    conflict = not legacy and any("@claude_state" in options[k] for k in FORMATS)
    if conflict:
        warnings.append("unfamiliar legacy window format")
    if not conflict or style == "strip":
        for key in FORMATS:
            base = options[key].removesuffix(LEGACY) + " " if legacy else options[key]
            result[key] = base + strip()
    if counts:
        result["status-right"] = summary() + options["status-right"]
    return result, warnings
