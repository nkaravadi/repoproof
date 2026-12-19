#!/usr/bin/env python3
"""RepoProof brand assets.

Source artwork: brand/generated/media-generation-repoproof-icon-c-*.webp.
This script derives every shipped size
from that source so the brand is reproducible: brand icons, VS Code
Marketplace icon, site favicon/apple-touch/manifest icons, and og.png.
Palette sampled from the artwork: bg #050515, mint #67FFCA, amber #FFB86B.
"""
from PIL import Image, ImageDraw, ImageFont
import glob
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BG = (5, 5, 21); MINT = (103, 255, 202); AMBER = (255, 184, 107)
TEXT = (236, 241, 238); MUTED = (150, 158, 175)
SANS_B = "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"
SANS = "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"
MONO_B = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"


def source():
    hits = sorted(glob.glob(os.path.join(
        ROOT, "brand", "generated", "media-generation-repoproof-icon-c-*.webp")))
    if not hits:
        raise SystemExit("source artwork webp not found in brand/generated/")
    return Image.open(hits[0]).convert("RGB")


def icon(src, size):
    return src.resize((size, size), Image.LANCZOS)


def og(src):
    W, H, ss = 1200, 630, 2
    img = Image.new("RGB", (W * ss, H * ss), BG)
    S = lambda v: v * ss
    # new mark as a large panel bleeding off the right edge
    panel = icon(src, S(520))
    img.paste(panel, (S(760), S(55)))
    d = ImageDraw.Draw(img)
    # wordmark with small mark
    img.paste(icon(src, S(52)), (S(80), S(56)))
    d = ImageDraw.Draw(img)
    d.text((S(148), S(60)), "RepoProof", font=ImageFont.truetype(SANS_B, S(36)), fill=TEXT)
    d.text((S(148), S(104)), "Powered by SubQ Savant",
           font=ImageFont.truetype(SANS, S(19)), fill=MUTED)
    # headline
    f = ImageFont.truetype(SANS_B, S(56))
    d.text((S(80), S(196)), "The refactor tool that", font=f, fill=TEXT)
    d.text((S(80), S(264)), "reads the whole repo", font=f, fill=TEXT)
    d.text((S(80), S(332)), "before touching a line.", font=f, fill=MINT)
    # stat block bottom-left, mono tabular
    fl = ImageFont.truetype(SANS, S(22))
    d.text((S(80), S(470)), "Every occurrence decided. Every edit", font=fl, fill=MINT)
    d.text((S(80), S(502)), "checked. Nothing changes until you approve.", font=fl, fill=MINT)
    d.text((S(80), S(560)), "Scope: the files you include, together when they fit.",
           font=ImageFont.truetype(SANS, S(19)), fill=MUTED)
    return img.resize((W, H), Image.LANCZOS)


if __name__ == "__main__":
    src = source()
    brand = os.path.join(ROOT, "brand")
    ext_img = os.path.join(ROOT, "vscode-extension", "images")
    site = os.path.join(ROOT, "site")
    for d in (brand, ext_img, site):
        os.makedirs(d, exist_ok=True)
    for size in (128, 256, 512):
        icon(src, size).save(os.path.join(brand, f"icon-{size}.png"), optimize=True)
    icon(src, 128).save(os.path.join(ext_img, "icon.png"), optimize=True)
    icon(src, 512).save(os.path.join(site, "icon-512.png"), optimize=True)
    icon(src, 192).save(os.path.join(site, "icon-192.png"), optimize=True)
    icon(src, 180).save(os.path.join(site, "apple-touch-icon.png"), optimize=True)
    icon(src, 32).save(os.path.join(site, "favicon-32.png"), optimize=True)
    card = og(src)
    card.save(os.path.join(brand, "og.png"), optimize=True)
    card.save(os.path.join(site, "og.png"), optimize=True)
    print("brand assets written")
