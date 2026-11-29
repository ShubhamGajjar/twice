"""Generate the README diagram in both themes: python docs/images/make_diagram.py docs/images"""

import sys
from pathlib import Path

THEMES = {
    "light": {"card": "#f6f8fa", "line": "#d0d7de", "text": "#1f2328", "muted": "#59636e", "accent": "#0969da",
                  "accent_soft": "#ddf4ff", "bad": "#bc4c00", "bad_soft": "#fff1e5", "good": "#0969da", "bubble": "#ffffff"},
    "dark": {"card": "#161b22", "line": "#3d444d", "text": "#e6edf3", "muted": "#9198a1", "accent": "#4493f8",
                 "accent_soft": "#121d2f", "bad": "#f0883e", "bad_soft": "#2a1a0d", "good": "#4493f8", "bubble": "#0d1117"},
}
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', 'Noto Sans', Helvetica, Arial, sans-serif"
CARD_W, CARD_H, CARD_Y, GAP = 210, 252, 16, 40
W, H = 2 * 10 + 4 * CARD_W + 3 * GAP, 372
XS = [10 + i * (CARD_W + GAP) for i in range(4)]


def text(x, y, s, size=13, color="text", weight=400, anchor="start", italic=False):
    style = ' font-style="italic"' if italic else ""
    return (f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{{{color}}}" '
            f'text-anchor="{anchor}"{style}>{s}</text>')


def lines(x, y, rows, size=13, color="muted", gap=18, anchor="start"):
    return "\n".join(text(x, y + i * gap, r, size, color, anchor=anchor) for i, r in enumerate(rows))


def card(i, title_rows):
    x = XS[i]
    out = [f'<rect x="{x}" y="{CARD_Y}" width="{CARD_W}" height="{CARD_H}" rx="12" fill="{{card}}" stroke="{{line}}"/>',
           f'<circle cx="{x + 26}" cy="{CARD_Y + 30}" r="12" fill="{{accent}}"/>',
           text(x + 26, CARD_Y + 35, str(i + 1), 13, "card", 700, "middle")]
    for j, row in enumerate(title_rows):
        out.append(text(x + 46, CARD_Y + 35 + j * 20, row, 15, "text", 650))
    return "\n".join(out)


def arrow(i):
    x1, x2, y = XS[i] + CARD_W + 6, XS[i + 1] - 8, CARD_Y + CARD_H / 2
    return (f'<line x1="{x1}" y1="{y}" x2="{x2 - 6}" y2="{y}" stroke="{{muted}}" stroke-width="2"/>'
            f'<path d="M{x2 - 8},{y - 6} L{x2},{y} L{x2 - 8},{y + 6} Z" fill="{{muted}}"/>')


def bubble(x, y, w, label, said):
    return "\n".join([
        text(x, y, label, 12, "muted"),
        f'<rect x="{x}" y="{y + 8}" width="{w}" height="32" rx="10" fill="{{bubble}}" stroke="{{line}}"/>',
        text(x + 12, y + 29, said, 13, "text"),
    ])


def run_dot(cx, cy, mistake):
    if mistake:
        return (f'<circle cx="{cx}" cy="{cy}" r="11" fill="{{bad_soft}}" stroke="{{bad}}" stroke-width="1.5"/>'
                f'<path d="M{cx - 4},{cy - 4} L{cx + 4},{cy + 4} M{cx + 4},{cy - 4} L{cx - 4},{cy + 4}" '
                f'stroke="{{bad}}" stroke-width="2" stroke-linecap="round"/>')
    return (f'<circle cx="{cx}" cy="{cy}" r="11" fill="{{accent_soft}}" stroke="{{good}}" stroke-width="1.5"/>'
            f'<path d="M{cx - 5},{cy} L{cx - 1.5},{cy + 4} L{cx + 5},{cy - 4}" fill="none" '
            f'stroke="{{good}}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>')


def build() -> str:
    parts = []
    # 1. You correct Claude, twice
    x = XS[0] + 16
    parts.append(card(0, ["You correct Claude"]))
    parts.append(bubble(x, CARD_Y + 74, 178, "Monday", "No em dashes, please."))
    parts.append(bubble(x, CARD_Y + 136, 178, "Thursday, new session", "I said no em dashes!"))
    parts.append(lines(x, CARD_Y + 212, ["Each time, Claude redoes", "the work: time and tokens."]))

    # 2. twice notices
    x = XS[1] + 16
    parts.append(card(1, ["twice notices", "the repeat"]))
    parts.append(lines(x, CARD_Y + 92, ["After each session it reads", "the log, on your machine."]))
    for row, (label, dx) in enumerate((("Mon", 0), ("Thu", 1))):
        y = CARD_Y + 142 + row * 30
        parts.append(text(x, y + 5, label, 12, "muted"))
        for k in range(7):
            hit = k == 2 + dx * 2
            color = "bad" if hit else "line"
            parts.append(f'<rect x="{x + 36 + k * 21}" y="{y - 6}" width="15" height="14" rx="3" fill="{{{color}}}"/>')
    parts.append(lines(x, CARD_Y + 212, ["Next session, Claude", "brings it up once."]))

    # 3. Claude tests a rule
    x = XS[2] + 16
    parts.append(card(2, ["Claude tests", "a rule"]))
    parts.append(f'<rect x="{x}" y="{CARD_Y + 72}" width="178" height="30" rx="8" fill="{{accent_soft}}" stroke="{{accent}}"/>')
    parts.append(text(x + 89, CARD_Y + 92, "Never use em dashes.", 13, "text", 600, "middle"))
    parts.append(lines(x, CARD_Y + 126, ["Replays your request 5 times", "without the rule, 5 times with:"], gap=17))
    for row, (label, marks) in enumerate((("without", [1, 1, 0, 1, 0]), ("with rule", [0, 0, 0, 0, 0]))):
        y = CARD_Y + 180 + row * 32
        parts.append(text(x, y + 4, label, 12, "muted"))
        for k, m in enumerate(marks):
            parts.append(run_dot(x + 76 + k * 25, y, m))

    # 4. Kept only if it works
    x = XS[3] + 16
    parts.append(card(3, ["Kept only if", "it works"]))
    fx, fy = x, CARD_Y + 76
    parts.append(f'<path d="M{fx},{fy} h22 l8,8 v28 h-30 Z" fill="{{bubble}}" stroke="{{accent}}" stroke-width="1.5"/>')
    parts.append(f'<path d="M{fx + 6},{fy + 16} h18 M{fx + 6},{fy + 22} h18 M{fx + 6},{fy + 28} h12" stroke="{{accent}}" stroke-width="1.5"/>')
    parts.append(text(x + 42, CARD_Y + 90, "Fewer mistakes:", 13, "text", 600))
    parts.append(text(x + 42, CARD_Y + 108, "added to CLAUDE.md", 13, "muted"))
    parts.append(f'<line x1="{x}" y1="{CARD_Y + 134}" x2="{x + 178}" y2="{CARD_Y + 134}" stroke="{{line}}"/>')
    parts.append(text(x, CARD_Y + 160, "No difference:", 13, "text", 600))
    parts.append(lines(x, CARD_Y + 178, ["left out, or enforced", "with a hook instead"], color="muted"))
    parts.append(lines(x, CARD_Y + 222, ["Nothing is added", "without your yes."], color="muted"))

    for i in range(3):
        parts.append(arrow(i))

    # The payoff loop, under the cards
    y0 = CARD_Y + CARD_H
    loop_y = y0 + 46
    x_end, x_start = XS[3] + CARD_W / 2, XS[0] + CARD_W / 2
    parts.append(f'<path d="M{x_end},{y0 + 6} V{loop_y - 12} Q{x_end},{loop_y} {x_end - 12},{loop_y} '
                 f'H{x_start + 12} Q{x_start},{loop_y} {x_start},{loop_y - 12} V{y0 + 14}" '
                 f'fill="none" stroke="{{accent}}" stroke-width="2" stroke-dasharray="6 5"/>')
    parts.append(f'<path d="M{x_start - 6},{y0 + 16} L{x_start},{y0 + 6} L{x_start + 6},{y0 + 16} Z" fill="{{accent}}"/>')
    label_w = 400
    parts.append(f'<rect x="{W / 2 - label_w / 2}" y="{loop_y - 14}" width="{label_w}" height="28" rx="14" fill="{{card}}" stroke="{{accent}}"/>')
    parts.append(text(W / 2, loop_y + 5, "Next time, no correction and no redo.", 14, "accent", 650, "middle"))
    parts.append(text(W / 2, H - 10, "Example run counts. Real ones come from your own replays.", 11, "muted", anchor="middle", italic=True))

    body = "\n".join(parts)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
            f'font-family="{FONT}" role="img" aria-label="How twice works: you correct Claude in two sessions; '
            f'twice notices the repeat; Claude replays your request with and without a rule; the rule is kept only if '
            f'mistakes drop.">\n{body}\n</svg>\n')


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    template = build()
    for name, palette in THEMES.items():
        (out / f"how-it-works-{name}.svg").write_text(template.format(**palette), encoding="utf-8")
    print("wrote", out)
