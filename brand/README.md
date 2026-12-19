# RepoProof brand

Assets are derived by `make_brand.py` from the source artwork in
`generated/` (`media-generation-repoproof-icon-c-*.webp`, 1600x1600).

**Mark.** A field of mint nodes, a few amber nodes, and one bold check,
on a dark near-black ground.

**Palette**

| Role | Hex |
|---|---|
| Background | `#050515` |
| Primary (mint) | `#67FFCA` |
| Accent (amber) | `#FFB86B` |
| Text | `#ECF1EE` |
| Muted | `#969EAF` |

**Type.** Inter Tight SemiBold display, Inter body, JetBrains Mono for
numbers. System fallbacks on the site.

**Marketplace.** 128x128 PNG (`vscode-extension/images/icon.png`),
full-bleed dark background, wired via `package.json` `icon` and
`galleryBanner` dark `#050515`.

Files: `icon-128/256/512.png`, `og.png` 1200x630. Site copies:
`site/icon-192/512.png`, `site/apple-touch-icon.png` (180),
`site/favicon-32.png`, `site/og.png`. Regenerate with
`python3 brand/make_brand.py`.
