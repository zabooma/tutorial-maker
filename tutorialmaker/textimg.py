"""Render text overlays to transparent PNGs.

The preview and the export both use these images, so text looks identical in
both. Position (style x/y) is applied when compositing, not baked in.
"""
import hashlib
import json
import os

from PIL import Image, ImageDraw, ImageFont

_WINFONTS = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "Fonts")
FONT_CANDIDATES = {
    False: ["/System/Library/Fonts/Supplemental/Arial.ttf",
            os.path.join(_WINFONTS, "arial.ttf"),
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/TTF/DejaVuSans.ttf",
            "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf"],
    True: ["/System/Library/Fonts/Supplemental/Arial Bold.ttf",
           os.path.join(_WINFONTS, "arialbd.ttf"),
           "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
           "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
           "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf"],
}


def font_path(bold):
    env = os.environ.get("TM_FONT_BOLD" if bold else "TM_FONT")
    if env and os.path.isfile(env):
        return env
    for p in FONT_CANDIDATES[bool(bold)]:
        if os.path.isfile(p):
            return p
    return None


def _font(size, bold):
    p = font_path(bold)
    if p:
        return ImageFont.truetype(p, int(round(size)))
    return ImageFont.load_default(size=int(round(size)))


def _hex(c, alpha=255):
    c = c.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), alpha)


def _wrap(text, font, max_w):
    lines = []
    for para in text.split("\n"):
        words = para.split(" ")
        cur = ""
        for w in words:
            trial = w if not cur else cur + " " + w
            if cur and font.getlength(trial) > max_w:
                lines.append(cur)
                cur = w
            else:
                cur = trial
        lines.append(cur)
    return lines


def cache_key(clip, width, height):
    st = {k: v for k, v in clip["style"].items() if k not in ("x", "y")}
    raw = json.dumps([clip["text"], st, width, height, font_path(st.get("bold"))], sort_keys=True)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def render(clip, width, height, cache_dir):
    """Return (png_path, w, h) for a text clip, rendering it if not cached."""
    key = cache_key(clip, width, height)
    out = os.path.join(cache_dir, f"text_{key}.png")
    meta = out + ".json"
    if os.path.isfile(out) and os.path.isfile(meta):
        with open(meta, encoding="utf-8") as f:
            w, h = json.load(f)
        return out, w, h

    st = clip["style"]
    font = _font(st["size"], st.get("bold"))
    pad = st["padding"]
    max_w = max(st["size"], st["maxWidth"] * width - 2 * pad)
    lines = _wrap(clip["text"].strip("\n") or " ", font, max_w)
    line_h = st["size"] * 1.25
    widths = [font.getlength(l) for l in lines]
    box_w = int(round(max(widths) + 2 * pad))
    box_h = int(round(len(lines) * line_h + 2 * pad))
    img = Image.new("RGBA", (max(1, box_w), max(1, box_h)), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if st["bgOpacity"] > 0:
        d.rounded_rectangle([0, 0, box_w - 1, box_h - 1], radius=st["radius"],
                            fill=_hex(st["bg"], int(round(st["bgOpacity"] * 255))))
    color = _hex(st["color"])
    for i, (line, lw) in enumerate(zip(lines, widths)):
        if st["align"] == "left":
            x = pad
        elif st["align"] == "right":
            x = box_w - pad - lw
        else:
            x = (box_w - lw) / 2
        y = pad + line_h * (i + 0.5)
        d.text((x, y), line, font=font, fill=color, anchor="lm")
    img.save(out)
    with open(meta, "w", encoding="utf-8") as f:
        json.dump([box_w, box_h], f)
    return out, box_w, box_h


def position(clip, w, h, width, height):
    """Top-left corner of the text image: centred on style x/y, kept inside the frame.
    (web/js/player.js textBox() does the same for the preview.)"""
    st = clip["style"]
    x = int(round(st["x"] * width - w / 2))
    y = int(round(st["y"] * height - h / 2))
    x = max(0, min(x, width - w)) if w <= width else (width - w) // 2
    y = max(0, min(y, height - h)) if h <= height else (height - h) // 2
    return x, y
