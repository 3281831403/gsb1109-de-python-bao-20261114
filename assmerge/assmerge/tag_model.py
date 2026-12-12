"""
Deterministic model of ASS inline override-tag state.

The renderer state for one Dialogue line is the event's line style modified by
the override blocks (``{...}``) encountered so far in the text.  A bare ``\\r``
restores the *line* style, ``\\rName`` restores a *named* style, and every other
supported stateful tag mutates the running style.

This module turns that behaviour into data we can:

* walk fragment by fragment (each text fragment plus the style it renders with);
* materialise back into an override block that reproduces a given state — this is
  what lets us split a line at a cut point without losing the style stages that
  sat before the cut;
* flag blocks we cannot move across a cut (timed karaoke, vector drawings,
  positioning and anything unknown) so a cut that would land inside one is
  rejected with an explicit position instead of being guessed at.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pysubs2 import Color, SSAStyle

# A brace-delimited override sequence, same definition pysubs2 uses.
OVERRIDE_BLOCK = re.compile(r"\{([^{}]*)\}")

# --- Individual stateful tags -------------------------------------------------
# Every pattern matches the tag WITH its leading backslash and captures the
# argument in a named group. Boolean tags accept the bare-letter "on" form.
BOOL_TAGS = {
    r"\i": "italic", r"\b": "bold",
    r"\u": "underline", r"\s": "strikeout",
}
BOOL_RE = re.compile(r"\\(?P<tag>[ibus])(?P<val>0|1)?(?![A-Za-z0-9])")

VALUE_TAGS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\\fn(?P<v>[^\\}]+)"), "fontname"),
    (re.compile(r"\\fs(?P<v>\d+(?:\.\d+)?)"), "fontsize"),
    (re.compile(r"\\fscx(?P<v>-?\d+(?:\.\d+)?)"), "scalex"),
    (re.compile(r"\\fscy(?P<v>-?\d+(?:\.\d+)?)"), "scaley"),
    (re.compile(r"\\fsp(?P<v>-?\d+(?:\.\d+)?)"), "spacing"),
    (re.compile(r"\\frz(?P<v>-?\d+(?:\.\d+)?)"), "angle"),
    (re.compile(r"\\fr(?P<v>-?\d+(?:\.\d+)?)"), "angle"),
    (re.compile(r"\\bord(?P<v>\d+(?:\.\d+)?)"), "outline"),
    (re.compile(r"\\shad(?P<v>\d+(?:\.\d+)?)"), "shadow"),
    (re.compile(r"\\xbord(?P<v>\d+(?:\.\d+)?)"), "outline"),
    (re.compile(r"\\ybord(?P<v>\d+(?:\.\d+)?)"), "outline"),
    (re.compile(r"\\xshad(?P<v>\d+(?:\.\d+)?)"), "shadow"),
    (re.compile(r"\\yshad(?P<v>\d+(?:\.\d+)?)"), "shadow"),
]
# Visual-only effects that don't change any SSAStyle field we fingerprint.
BLUR_RE = re.compile(r"\\(?:be|blur)\d*(?:\.\d+)?")

# \1c/\1a .. \4c/\4a primary/secondary/outline/back colour+alpha, plus legacy
# \c (== \1c) and \alpha (applies alpha to every colour).
COLOR_INDEX = {"1": "primarycolor", "2": "secondarycolor",
               "3": "outlinecolor", "4": "backcolor"}
COLOR_RE = re.compile(
    r"\\(?:(?P<idx>[1-4])?(?P<c>c)|(?P<aidx>[1-4])?(?P<a>a))"
    r"(?P<v>&H[0-9A-Fa-f]+&?)")
ALPHA_ALL_RE = re.compile(r"\\alpha(?P<v>&H[0-9A-Fa-f]+&?)")
RESET_RE = re.compile(r"\\r(?P<name>[A-Za-z_0-9 ]*)")

# Tags whose effect is tied to wall-clock time, drawing mode, screen position,
# line layout or karaoke fills.  Splitting an event while one of these is active
# cannot be reconstructed without the original renderer clock, so such cuts are
# unresolvable and must be reported with their exact position.
UNSAFE_TAGS = re.compile(
    r"\\(?:[kK][of]?\d|t\b|t\(|fad\(|fade\(|move\(|pos\(|org\(|"
    r"p[bo]?\d|an?\d|q\d|f[eft]\(|r?clip\(|iclip\(|p\d)"
)


@dataclass
class Fragment:
    """One visible text fragment and the style it renders in."""
    text: str
    style: SSAStyle
    # True while an unportable (timed/position/drawing) tag is in force.
    unsafe: bool = False
    unsafe_reason: str | None = None
    block_span: tuple[int, int] | None = None  # offsets of the preceding block


@dataclass
class TagWalk:
    """Result of walking an event text."""
    fragments: list[Fragment] = field(default_factory=list)
    offsets: list[int] = field(default_factory=list)
    blocks: list[tuple[str, int, int, str | None]] = field(default_factory=list)


def _parse_color(raw: str) -> Color:
    s = raw.lstrip("&H").rstrip("&").zfill(8)
    x = int(s, 16)  # ASS stores &HAABBGGRR
    return Color(r=x & 0xFF, g=(x >> 8) & 0xFF,
                 b=(x >> 16) & 0xFF, a=(x >> 24) & 0xFF)


def _apply_color(m: re.Match, style: SSAStyle) -> None:
    val = _parse_color(m.group("v"))
    if m.group("a") == "a" or m.group("aidx"):
        idx = m.group("aidx") or "1"
        attr = COLOR_INDEX[idx]
        old = getattr(style, attr)
        setattr(style, attr, Color(old.r, old.g, old.b, val.a))
    else:
        idx = m.group("idx") or "1"
        attr = COLOR_INDEX[idx]
        old = getattr(style, attr)
        setattr(style, attr, Color(val.r, val.g, val.b, old.a))


def apply_stateful_tags(block_text: str, style: SSAStyle) -> bool:
    """Mutate ``style`` per all non-reset tags in one block. Return changed."""
    changed = False
    for m in BOOL_RE.finditer(block_text):
        attr = BOOL_TAGS["\\" + m.group("tag")]
        setattr(style, attr, m.group("val") != "0")
        changed = True
    for pat, attr in VALUE_TAGS:
        for m in pat.finditer(block_text):
            val = m.group("v").strip()
            if attr == "fontname":
                style.fontname = val
            else:
                setattr(style, attr, float(val))
            changed = True
    for m in COLOR_RE.finditer(block_text):
        _apply_color(m, style)
        changed = True
    for m in ALPHA_ALL_RE.finditer(block_text):
        alpha = _parse_color(m.group("v")).a
        for attr in COLOR_INDEX.values():
            col = getattr(style, attr)
            setattr(style, attr, Color(col.r, col.g, col.b, alpha))
        changed = True
    return changed


def _unsafe_reason(block_text: str) -> str | None:
    m = UNSAFE_TAGS.search(block_text)
    if m:
        return f"unportable tag {m.group(0)!r}"
    # Strip every tag we model; any non-space residue is unrecognised and makes
    # the block unsafe to move across a cut rather than being silently dropped.
    leftover = block_text
    for pat in [BOOL_RE, *[p for p, _ in VALUE_TAGS], BLUR_RE,
                COLOR_RE, ALPHA_ALL_RE, RESET_RE]:
        leftover = pat.sub("", leftover)
    if leftover.strip():
        return f"unrecognised tag content {leftover.strip()!r}"
    return None


def walk_event_text(text: str, line_style: SSAStyle,
                    named_styles: dict[str, SSAStyle]) -> TagWalk:
    """
    Split an event text into fragments with fully resolved styles.

    ``named_styles`` maps style names as referenced by ``\\rName`` to style
    objects (the merged document's renamed table).  A bare ``\\r`` resets to
    ``line_style``.
    """
    walk = TagWalk()
    running = line_style.copy()
    pos = 0
    unsafe_active = False
    unsafe_reason: str | None = None

    for m in OVERRIDE_BLOCK.finditer(text):
        start, end = m.span()
        walk.fragments.append(Fragment(text[pos:start], running.copy(),
                                       unsafe_active, unsafe_reason,
                                       block_span=(start, end)))
        walk.offsets.append(pos)

        block_text = m.group(1)
        reason = _unsafe_reason(block_text)
        walk.blocks.append((block_text, start, end, reason))

        m_reset = RESET_RE.search(block_text)
        if m_reset is not None:
            name = m_reset.group("name")
            if name == "":
                running = line_style.copy()
            elif name in named_styles:
                running = named_styles[name].copy()
            else:
                raise KeyError(name)
            # Tags sharing the block with the reset apply on top of the reset.
            rest = block_text[:m_reset.start()] + block_text[m_reset.end():]
            apply_stateful_tags(rest, running)
            unsafe_active = False
            unsafe_reason = None
        else:
            apply_stateful_tags(block_text, running)

        if reason is not None:
            unsafe_active = True
            unsafe_reason = reason
        pos = end

    walk.fragments.append(Fragment(text[pos:], running.copy(),
                                   unsafe_active, unsafe_reason))
    walk.offsets.append(pos)
    return walk


# --- Materialisation ----------------------------------------------------------

def _color_hex(col: Color) -> str:
    return f"&H{(col.a << 24) | (col.b << 16) | (col.g << 8) | col.r:08X}"


def materialize_style(style: SSAStyle, base: SSAStyle) -> str:
    """
    Build an override block reproducing ``style`` when applied on top of
    ``base`` (the line style).  Only fields that differ from the base are
    emitted, keeping cut-prefix blocks minimal.
    """
    tags: list[str] = []
    tags.append(r"\i1" if style.italic else (r"\i0" if base.italic else ""))
    tags.append(r"\b1" if style.bold else (r"\b0" if base.bold else ""))
    tags.append(r"\u1" if style.underline else (r"\u0" if base.underline else ""))
    tags.append(r"\s1" if style.strikeout else (r"\s0" if base.strikeout else ""))
    if style.fontname != base.fontname:
        tags.append(rf"\fn{style.fontname}")
    if style.fontsize != base.fontsize:
        tags.append(rf"\fs{style.fontsize:g}")
    if style.scalex != base.scalex:
        tags.append(rf"\fscx{style.scalex:g}")
    if style.scaley != base.scaley:
        tags.append(rf"\fscy{style.scaley:g}")
    if style.spacing != base.spacing:
        tags.append(rf"\fsp{style.spacing:g}")
    if style.angle != base.angle:
        tags.append(rf"\frz{style.angle:g}")
    if style.outline != base.outline:
        tags.append(rf"\bord{style.outline:g}")
    if style.shadow != base.shadow:
        tags.append(rf"\shad{style.shadow:g}")
    for idx, attr in COLOR_INDEX.items():
        cur, old = getattr(style, attr), getattr(base, attr)
        if cur != old:
            tags.append(rf"\{idx}c" + _color_hex(cur))
    body = "".join(t for t in tags if t)
    return "{" + body + "}" if body else ""


def effective_fragments(text: str, line_style: SSAStyle,
                        named_styles: dict[str, SSAStyle]) -> list[Fragment]:
    """Public helper: fragments with resolved styles (used by the verifier)."""
    return walk_event_text(text, line_style, named_styles).fragments
