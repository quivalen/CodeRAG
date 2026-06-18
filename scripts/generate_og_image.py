#!/usr/bin/env python3
"""Generate the social-share (Open Graph / Twitter) card from existing brand assets.

Social platforms (Slack, Discord, LinkedIn, Facebook, X, iMessage) render link
previews from a single ``og:image``. Best practice is a 1200x630 (1.91:1) PNG/JPEG
on an *opaque* background — transparent square logos get letterboxed or composited
onto an unpredictable black/white field. This script composes the existing logo
onto the brand's dark-navy gradient with the wordmark and tagline, so the card is
reproducible from source rather than a hand-edited binary.

The generated PNG is committed, so this is a build-time-only tool — Pillow is
deliberately NOT a project dependency (it would otherwise pull a heavy, CVE-prone
image library into the audited dependency closure). Install it ad-hoc to re-run::

    pip install pillow
    python scripts/generate_og_image.py

Output: ``coderag/surfaces/static/og-image.png`` (served at ``/static/og-image.png``).
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# --- canvas + brand palette (mirrors static/app.css dark theme) ---
W, H = 1200, 630
BG_INNER = (18, 36, 68)  # #122444 — radial-gradient core (--bg-grad dark)
BG_OUTER = (11, 19, 34)  # #0b1322 — page bg (--bg dark)
INK = (233, 239, 250)  # near-white body text
INK_DIM = (138, 155, 184)  # #8a9bb8 — muted subtext (--ink-3-ish)
CYAN = (52, 206, 226)  # #34cee2 — brand accent (--accent dark)

_REPO = Path(__file__).resolve().parent.parent
_LOGO = _REPO / "assets" / "logo" / "logo-2-transparent.png"
_OUT = _REPO / "coderag" / "surfaces" / "static" / "og-image.png"
_FONTS = Path("/mnt/skills/examples/canvas-design/canvas-fonts")


def _font(name: str, size: int) -> ImageFont.FreeTypeFont:
    """Load a bundled font, falling back to DejaVu so the script runs anywhere."""
    for path in (_FONTS / name, Path("/usr/share/fonts/truetype/dejavu") / name):
        if path.exists():
            return ImageFont.truetype(str(path), size)
    fallback = "DejaVuSans-Bold.ttf" if "Bold" in name else "DejaVuSans.ttf"
    return ImageFont.truetype(
        str(Path("/usr/share/fonts/truetype/dejavu") / fallback), size
    )


def _radial_background() -> Image.Image:
    """Dark radial gradient (bright core high-center) matching the UI's --bg-grad."""
    cx, cy = W * 0.5, H * -0.18  # off-canvas top centre, like the CSS gradient
    max_d = ((W * 0.62) ** 2 + (H * 0.95) ** 2) ** 0.5
    bg = Image.new("RGB", (W, H))
    px = bg.load()
    for y in range(H):
        for x in range(W):
            t = min(1.0, (((x - cx) ** 2 + (y - cy) ** 2) ** 0.5) / max_d)
            px[x, y] = tuple(
                round(BG_INNER[i] + (BG_OUTER[i] - BG_INNER[i]) * t) for i in range(3)
            )
    return bg


def main() -> None:
    img = _radial_background()
    draw = ImageDraw.Draw(img)

    # Logo on the left, vertically centred, with a soft cyan glow plate behind it so
    # the dark logo reads against the dark background.
    logo = Image.open(_LOGO).convert("RGBA")
    target = 360
    logo = logo.resize((target, target), Image.LANCZOS)
    lx, ly = 90, (H - target) // 2

    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    pad = 26
    gdraw.rounded_rectangle(
        (lx - pad, ly - pad, lx + target + pad, ly + target + pad),
        radius=48,
        fill=(*CYAN, 28),
    )
    img.paste(Image.alpha_composite(img.convert("RGBA"), glow).convert("RGB"), (0, 0))
    img.paste(logo, (lx, ly), logo)
    draw = ImageDraw.Draw(img)

    # Right column: wordmark, tagline, feature line, repo URL.
    tx = lx + target + 70
    wordmark = _font("JetBrainsMono-Bold.ttf", 92)

    # "Code" in white, "RAG" in cyan — same split as the UI's .brand-accent.
    y = 150
    cw = draw.textlength("Code", font=wordmark)
    draw.text((tx, y), "Code", font=wordmark, fill=INK)
    draw.text((tx + cw, y), "RAG", font=wordmark, fill=CYAN)

    tagline = _font("Outfit-Bold.ttf", 40)
    draw.text((tx, y + 130), "Local-first semantic", font=tagline, fill=INK)
    draw.text((tx, y + 182), "code search", font=tagline, fill=INK)

    sub = _font("Outfit-Regular.ttf", 24)
    draw.text(
        (tx, y + 252),
        "Hybrid vector + keyword retrieval",
        font=sub,
        fill=INK_DIM,
    )
    draw.text(
        (tx, y + 286),
        "path:line citations · no API key",
        font=sub,
        fill=INK_DIM,
    )

    # Accent rule + repo URL at the bottom.
    repo_font = _font("JetBrainsMono-Regular.ttf", 22)
    by = H - 70
    draw.line((tx, by - 18, tx + 44, by - 18), fill=CYAN, width=4)
    draw.text((tx, by), "github.com/Neverdecel/CodeRAG", font=repo_font, fill=INK_DIM)

    _OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(_OUT, "PNG", optimize=True)
    print(f"wrote {_OUT} ({_OUT.stat().st_size // 1024} KB, {W}x{H})")


if __name__ == "__main__":
    main()
