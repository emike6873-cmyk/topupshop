"""Generate high-resolution dark-theme SVG product artwork for TOPUPSHOP."""

from __future__ import annotations

from pathlib import Path

ART_SPECS = [
    ("pubg.svg", "#ff2e54", "#ff8a00", "PUBG", "UC", "BATTLEGROUNDS"),
    ("freefire.svg", "#ff1e42", "#ff4da6", "FREE FIRE", "GEMS", "DIAMONDS TOP-UP"),
    ("mlbb.svg", "#ff3b6b", "#7c3aed", "MOBILE", "MLBB", "DIAMONDS"),
    ("cod.svg", "#ef4444", "#f97316", "CALL OF DUTY", "CP", "COD POINTS"),
    ("roblox.svg", "#ff2e54", "#ec4899", "ROBLOX", "R$", "ROBUX & CARDS"),
    ("steam.svg", "#1d4ed8", "#ff2e54", "STEAM", "STEAM", "WALLET CODE"),
    ("psn.svg", "#2563eb", "#ec4899", "PLAYSTATION", "PSN", "GIFT CARD"),
    ("xbox.svg", "#16a34a", "#0ea5e9", "XBOX", "XBOX", "GAME PASS & CODE"),
    ("gplay.svg", "#10b981", "#ff2e54", "GOOGLE PLAY", "PLAY", "GIFT CARD"),
    ("apple.svg", "#fb7185", "#a855f7", "APPLE", "APP", "ITUNES & STORE"),
    ("telegram.svg", "#0ea5e9", "#ec4899", "TELEGRAM", "TG", "PREMIUM"),
    ("discord.svg", "#6366f1", "#ff2e54", "DISCORD", "NITRO", "BOOST & SUB"),
    ("digital.svg", "#ff2e54", "#9333ea", "TOPUPSHOP", "VIP", "DIGITAL GOODS"),
    ("default.svg", "#ff2e54", "#ec4899", "TOPUPSHOP", "DIGITAL", "INSTANT ACCESS"),
]

TEMPLATE = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 400" width="640" height="400">
  <defs>
    <linearGradient id="bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#09090f"/>
      <stop offset="55%" stop-color="#14111d"/>
      <stop offset="100%" stop-color="#1e0c18"/>
    </linearGradient>
    <linearGradient id="glow" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{c1}" stop-opacity="0.95"/>
      <stop offset="100%" stop-color="{c2}" stop-opacity="0.95"/>
    </linearGradient>
    <radialGradient id="orb" cx="72%" cy="28%" r="55%">
      <stop offset="0%" stop-color="{c1}" stop-opacity="0.42"/>
      <stop offset="55%" stop-color="{c2}" stop-opacity="0.14"/>
      <stop offset="100%" stop-color="#09090f" stop-opacity="0"/>
    </radialGradient>
  </defs>
  <rect width="640" height="400" rx="28" fill="url(#bg)"/>
  <rect width="640" height="400" rx="28" fill="url(#orb)"/>
  <circle cx="520" cy="90" r="140" fill="none" stroke="{c1}" stroke-opacity="0.16" stroke-width="2"/>
  <circle cx="520" cy="90" r="95" fill="none" stroke="{c2}" stroke-opacity="0.22" stroke-width="2"/>
  <path d="M0 320 Q190 250 370 320 T640 285 L640 400 L0 400 Z" fill="url(#glow)" fill-opacity="0.13"/>
  <rect x="36" y="34" width="110" height="30" rx="15" fill="{c1}" fill-opacity="0.2" stroke="{c1}" stroke-opacity="0.55"/>
  <text x="91" y="54" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="13" font-weight="800" fill="#ffe4ea" letter-spacing="1.2">TOPUPSHOP</text>
  <rect x="420" y="108" width="166" height="166" rx="34" fill="#0d0d16" fill-opacity="0.88" stroke="url(#glow)" stroke-width="3"/>
  <text x="503" y="205" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="40" font-weight="900" fill="url(#glow)">{badge}</text>
  <text x="40" y="195" font-family="Segoe UI, Arial, sans-serif" font-size="42" font-weight="900" fill="#ffffff" letter-spacing="0.5">{title}</text>
  <text x="40" y="236" font-family="Segoe UI, Arial, sans-serif" font-size="18" font-weight="700" fill="{c2}" letter-spacing="2.5">{sub}</text>
  <rect x="40" y="268" width="96" height="5" rx="2.5" fill="url(#glow)"/>
  <text x="40" y="348" font-family="Segoe UI, Arial, sans-serif" font-size="14" font-weight="600" fill="#a1a1b5">VERIFIED DIGITAL MARKETPLACE • ETHIOPIA &amp; GLOBAL</text>
</svg>
"""


def ensure_product_artwork(static_dir: Path) -> None:
    out_dir = static_dir / "img" / "products"
    out_dir.mkdir(parents=True, exist_ok=True)
    for filename, c1, c2, title, badge, sub in ART_SPECS:
        target = out_dir / filename
        target.write_text(
            TEMPLATE.format(c1=c1, c2=c2, title=title, badge=badge, sub=sub),
            encoding="utf-8",
        )


if __name__ == "__main__":
    ensure_product_artwork(Path(__file__).resolve().parent / "static")
