#!/usr/bin/env python3
"""Write Claude Code themes for the palettes in ~/.claude/themes. Re-run after editing a palette."""
import json
from pathlib import Path

# accent, accent2, text, muted, green, red, yellow, blue, cyan, background
PALETTES = {
    "tokyo-night": ("Tokyo Night", "#bb9af7", "#7aa2f7", "#c0caf5", "#737aa2", "#9ece6a", "#f7768e", "#e0af68", "#7aa2f7", "#7dcfff", "#1a1b26"),
    "catppuccin-mocha": ("Catppuccin Mocha", "#cba6f7", "#f5c2e7", "#cdd6f4", "#7f849c", "#a6e3a1", "#f38ba8", "#f9e2af", "#89b4fa", "#94e2d5", "#1e1e2e"),
    "gruvbox": ("Gruvbox", "#fe8019", "#fabd2f", "#ebdbb2", "#928374", "#b8bb26", "#fb4934", "#fabd2f", "#83a598", "#8ec07c", "#282828"),
    "nord": ("Nord", "#88c0d0", "#81a1c1", "#e5e9f0", "#7b88a1", "#a3be8c", "#bf616a", "#ebcb8b", "#81a1c1", "#8fbcbb", "#2e3440"),
    "dracula": ("Dracula", "#bd93f9", "#ff79c6", "#f8f8f2", "#6272a4", "#50fa7b", "#ff5555", "#f1fa8c", "#8be9fd", "#8be9fd", "#282a36"),
}


def mix(a, b, weight):
    """`weight` of colour a over colour b."""
    pa, pb = (tuple(int(x[i:i + 2], 16) for i in (1, 3, 5)) for x in (a, b))
    return "#" + "".join(f"{round(p * weight + q * (1 - weight)):02x}" for p, q in zip(pa, pb))


def theme(name, accent, accent2, text, muted, green, red, yellow, blue, cyan, bg):
    # Diffs and message backgrounds are tinted over the terminal's own near-black, not the palette's.
    base = "#111113"
    return {"name": name, "base": "dark", "overrides": {
        "claude": accent, "claudeShimmer": mix(accent, "#ffffff", 0.7), "text": text, "inverseText": bg,
        "inactive": muted, "subtle": muted, "suggestion": cyan, "permission": blue, "remember": yellow,
        "success": green, "error": red, "warning": yellow, "merged": accent2,
        "promptBorder": mix(accent, base, 0.6), "planMode": cyan, "autoAccept": accent2, "bashBorder": yellow,
        "diffAdded": mix(green, base, 0.18), "diffRemoved": mix(red, base, 0.18),
        "diffAddedDimmed": mix(green, base, 0.1), "diffRemovedDimmed": mix(red, base, 0.1),
        "diffAddedWord": mix(green, base, 0.35), "diffRemovedWord": mix(red, base, 0.35),
        "userMessageBackground": mix(accent, base, 0.09), "bashMessageBackgroundColor": mix(yellow, base, 0.07),
        "memoryBackgroundColor": mix(accent2, base, 0.08), "selectionBg": mix(accent, base, 0.25),
        "rate_limit_fill": accent, "rate_limit_empty": mix(muted, base, 0.35),
        "briefLabelYou": cyan, "briefLabelClaude": accent,
    }}


if __name__ == "__main__":
    folder = Path.home() / ".claude" / "themes"
    folder.mkdir(exist_ok=True)
    for slug, palette in PALETTES.items():
        (folder / f"{slug}.json").write_text(json.dumps(theme(*palette), indent=2) + "\n")
        print(slug)
