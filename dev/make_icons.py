"""Generate every binary icon from assets/logo.svg, the source of truth.

    pip install cairosvg pillow   # dev-only, not a runtime dependency
    python dev/make_icons.py

Writes:
    assets/logo-512.png                      (also the .mcpb bundle icon)
    assets/social-preview.png                (1280x640 sharing card)
    src/icloud_mcp/static/icon-512.png, icon-192.png, icon-180.png,
    src/icloud_mcp/static/icon-32.png, favicon.ico (16/32/48)
    menubar/Resources/AppIcon.icns

The logo is the landing page's mark: a white cloud outline on the
blue -> violet -> pink gradient. Keep assets/logo.svg as the only
hand-edited icon; regenerate the rest with this script.
"""
from __future__ import annotations

import io
from pathlib import Path

import cairosvg
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
LOGO = ROOT / "assets" / "logo.svg"
FONT = "-apple-system, BlinkMacSystemFont, 'SF Pro Display', 'Helvetica Neue', Helvetica, Arial, sans-serif"


def render(svg: str | Path, w: int, h: int | None = None) -> Image.Image:
    data = cairosvg.svg2png(url=str(svg) if isinstance(svg, Path) else None,
                            bytestring=svg.encode() if isinstance(svg, str) else None,
                            output_width=w, output_height=h)
    return Image.open(io.BytesIO(data)).convert("RGBA")


def social_card() -> str:
    logo = LOGO.read_text()
    inner = logo[logo.index(">") + 1:logo.rindex("</svg>")]
    inner = (inner.replace('id="bg"', 'id="logo-bg"').replace('url(#bg)', 'url(#logo-bg)')
                  .replace('id="shine"', 'id="logo-shine"').replace('url(#shine)', 'url(#logo-shine)'))
    pills = "".join(
        f'<g><rect x="{x}" y="{y}" width="{w}" height="52" rx="26" fill="#ffffff" fill-opacity="0.08" stroke="#ffffff" stroke-opacity="0.22"/>'
        f'<text x="{x + w / 2}" y="{y + 35}" text-anchor="middle" font-size="25" fill="#e5e7eb">{label}</text></g>'
        for x, y, w, label in [(500, 360, 108, "Mail"), (624, 360, 168, "Calendar"), (808, 360, 168, "Contacts"),
                               (500, 432, 190, "Reminders"), (706, 432, 112, "Notes"), (834, 432, 196, "iCloud Drive")]
    )
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 640" width="1280" height="640">
<defs><linearGradient id="cardbg" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="#101736"/><stop offset="1" stop-color="#1e1b4b"/></linearGradient></defs>
<rect width="1280" height="640" fill="url(#cardbg)"/>
<svg x="70" y="130" width="380" height="380" viewBox="0 0 512 512">{inner}</svg>
<text x="500" y="248" font-family="{FONT}" font-size="96" font-weight="700" fill="#ffffff" letter-spacing="-2">iCloud MCP</text>
<text x="503" y="318" font-family="{FONT}" font-size="30" fill="#c7d2fe">Your iCloud, in your AI. Self-hosted, approval-first.</text>
{pills}
<text x="503" y="580" font-family="{FONT}" font-size="20" fill="#9ca3af">github.com/epinethrone/icloud-mcp · Model Context Protocol server · MIT</text>
</svg>
'''


def main() -> None:
    master = render(LOGO, 1024)
    targets = [
        (ROOT / "assets" / "logo-512.png", 512),
        (ROOT / "src" / "icloud_mcp" / "static" / "icon-512.png", 512),
        (ROOT / "src" / "icloud_mcp" / "static" / "icon-192.png", 192),
        (ROOT / "src" / "icloud_mcp" / "static" / "icon-180.png", 180),
        (ROOT / "src" / "icloud_mcp" / "static" / "icon-32.png", 32),
    ]
    for path, size in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
        master.resize((size, size), Image.LANCZOS).save(path)
        print(path.relative_to(ROOT), size)

    favicon = ROOT / "src" / "icloud_mcp" / "static" / "favicon.ico"
    master.save(favicon, format="ICO", sizes=[(16, 16), (32, 32), (48, 48)])
    print(favicon.relative_to(ROOT), "16/32/48")

    icns = ROOT / "menubar" / "Resources" / "AppIcon.icns"
    icns.parent.mkdir(parents=True, exist_ok=True)
    master.save(icns, format="ICNS")
    print(icns.relative_to(ROOT))

    render(social_card(), 1280, 640).convert("RGB").save(ROOT / "assets" / "social-preview.png")
    print("assets/social-preview.png 1280x640")


if __name__ == "__main__":
    main()
