"""Generate web/assets/dark.css from the light stylesheets.

Every declaration that sets a colour is copied under html[data-theme="dark"] with the colour's lightness reversed
and its hue kept. Prefixing every selector the same way keeps the light cascade: the same rules win in the same
order. Run this after changing a stylesheet; tests/test_dark_theme.py fails while dark.css is out of date.

    python scripts/build_dark_theme.py
"""
import math
import re
import sys
from pathlib import Path

ASSETS = Path(__file__).resolve().parents[1] / "web" / "assets"
SOURCES = ("styles.css", "workflow.css", "accounts.css", "voyager.css", "tripplan.css")  # page load order
OUTPUT = ASSETS / "dark.css"
DARK = 'html[data-theme="dark"]'

COLOR = re.compile(r"#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)|\b(?:white|black)\b")
SHADOWS = ("box-shadow", "text-shadow")
BACKGROUNDS = ("background", "background-color", "background-image")
# Photos and map tiles keep their colours, so text drawn on a photo keeps its light colour.
ON_PHOTO = re.compile(r"hero|open-place|place-label|\.coast|place-photo|map-number|pen-line")

# Lightness in OKLab: white becomes the dark page (0.19), the darkest ink becomes light text (0.94).
PAGE, INK, INK_IN = 0.19, 0.94, 0.30


def parse(token):
    token = token.lower()
    if token == "white":
        return 1.0, 1.0, 1.0, 1.0
    if token == "black":
        return 0.0, 0.0, 0.0, 1.0
    if token.startswith("#"):
        h = token[1:]
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h)
        if len(h) not in (6, 8):
            return None
        alpha = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
        return int(h[0:2], 16) / 255, int(h[2:4], 16) / 255, int(h[4:6], 16) / 255, alpha
    parts = [p for p in re.split(r"[\s,/]+", token[token.index("(") + 1:-1].strip()) if p]
    if len(parts) < 3 or any(p.startswith("var") for p in parts):
        return None
    def channel(p):
        return float(p[:-1]) / 100 if p.endswith("%") else float(p) / 255
    alpha = parts[3] if len(parts) > 3 else "1"
    alpha = float(alpha[:-1]) / 100 if alpha.endswith("%") else float(alpha)
    return channel(parts[0]), channel(parts[1]), channel(parts[2]), alpha


def to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def to_srgb(c):
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def oklab(r, g, b):
    r, g, b = map(to_linear, (r, g, b))
    l = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
            1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
            0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s)


def rgb(L, a, b):
    l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    return (to_srgb(4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s),
            to_srgb(-1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s),
            to_srgb(-0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s))


def in_gamut(L, a, b):
    """Reduce chroma until the colour fits sRGB, keeping lightness and hue."""
    for _ in range(40):
        out = rgb(L, a, b)
        if all(-0.0005 <= c <= 1.0005 for c in out):
            return [min(1, max(0, c)) for c in out]
        a, b = a * 0.92, b * 0.92
    return [min(1, max(0, c)) for c in rgb(L, 0, 0)]


def hexify(r, g, b, alpha):
    text = "#" + "".join(f"{round(c * 255):02x}" for c in (r, g, b))
    return text + (f"{round(alpha * 255):02x}" if alpha < 0.999 else "")


def reverse(L):
    return min(0.97, max(0.12, PAGE + (INK - PAGE) * (1 - L) / (1 - INK_IN)))


def dark(token, prop, on_photo):
    parsed = parse(token)
    if not parsed:
        return token
    r, g, b, alpha = parsed
    L, A, B = oklab(r, g, b)
    if on_photo:
        return token
    if prop in SHADOWS or "drop-shadow" in prop:
        return hexify(0, 0, 0, min(1.0, alpha * 2)) if L < 0.6 else hexify(*in_gamut(reverse(L), A, B), alpha)
    if prop in BACKGROUNDS and alpha >= 0.2 and L < 0.4 and alpha < 1:
        return token  # A dark scrim over content stays a scrim.
    return hexify(*in_gamut(reverse(L), A * 0.9, B * 0.9), alpha)


def strip_comments(css):
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def blocks(css):
    """Yield (prelude, body) for each top-level block, keeping nested text intact."""
    i, n = 0, len(css)
    while i < n:
        start = css.find("{", i)
        if start < 0:
            return
        depth, j = 1, start + 1
        while j < n and depth:
            depth += {"{": 1, "}": -1}.get(css[j], 0)
            j += 1
        yield css[i:start].strip(), css[start + 1:j - 1]
        i = j


def scope(selectors):
    out = []
    for sel in (s.strip() for s in selectors.split(",")):
        if sel.startswith(":root"):
            out.append(DARK + sel[len(":root"):])
        elif sel == "html" or sel.startswith(("html ", "html.", "html[", "html:")):
            out.append(DARK + sel[4:])
        else:
            out.append(f"{DARK} {sel}")
    return ",".join(out)


def declarations(body, on_photo):
    out = []
    for decl in body.split(";"):
        if ":" not in decl:
            continue
        prop, value = (part.strip() for part in decl.split(":", 1))
        prop_l = prop.lower()
        if prop_l == "color-scheme":
            out.append("color-scheme:dark")
            continue
        if not COLOR.search(value) or prop_l.startswith("--") and not COLOR.fullmatch(value.replace("!important", "").strip()):
            continue
        shadowy = "drop-shadow" if "drop-shadow" in value else prop_l
        new = COLOR.sub(lambda m: dark(m.group(0), shadowy, on_photo), value)
        if new != value:
            out.append(f"{prop}:{new}")
    return ";".join(out)


def convert(css):
    out = []
    for prelude, body in blocks(css):
        if prelude.startswith(("@keyframes", "@font-face", "@import", "@charset")):
            continue
        if prelude.startswith("@"):
            inner = convert(body)
            if inner:
                out.append(f"{prelude}{{{inner}}}")
            continue
        decls = declarations(body, bool(ON_PHOTO.search(prelude)))
        if decls:
            out.append(f"{scope(prelude)}{{{decls}}}")
    return "\n".join(out)


def build():
    parts = ["/* Generated by scripts/build_dark_theme.py from the light stylesheets. Do not edit by hand. */",
             f"{DARK}{{color-scheme:dark}}"]
    for name in SOURCES:
        parts.append(f"/* {name} */")
        parts.append(convert(strip_comments((ASSETS / name).read_text(encoding="utf-8"))))
    return "\n".join(parts) + "\n"


if __name__ == "__main__":
    text = build()
    if "--check" in sys.argv:
        sys.exit(0 if OUTPUT.exists() and OUTPUT.read_text(encoding="utf-8") == text else 1)
    OUTPUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"Wrote {OUTPUT.relative_to(ASSETS.parents[1])} ({text.count(chr(10))} lines).")
