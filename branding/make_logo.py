"""Draw the GZ Studios logo as solid shapes and write the SVG, PNG and
icon files. The ones the UI shows also go to webui/wwwroot/brand.

  python branding/make_logo.py        (needs shapely and pillow)

The G is a hex nut, seen as a cube too, with a solder pad on its open end.
The Z sits inside it. The letters of the name are drawn here, not from a font.
"""
import os
import shutil

from PIL import Image, ImageDraw
from shapely import affinity
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

HERE = os.path.dirname(os.path.abspath(__file__))
ORANGE, LIGHT, DARK, GROUND = "#f4743b", "#eef1f6", "#171b22", "#12151b"


def line(points, width, closed=False):
    if closed:
        shape = Polygon(points)
        return (shape.buffer(width / 2, join_style="mitre")
                .difference(shape.buffer(-width / 2, join_style="mitre")))
    return LineString(points).buffer(width / 2, cap_style="flat", join_style="mitre", mitre_limit=8)


W = 20
PAD = Point(61, -64.8)
# For small icons: heavier, and without the pad
SMALL_G = line([(61, -64.8), (0, -100), (-86.6, -50), (-86.6, 50), (0, 100), (86.6, 50), (86.6, 2), (50, 2)], 28)
SMALL_Z = line([(-44, -34), (22, -34), (-28, 34), (38, 34)], 26)
nut = line([(61, -64.8), (0, -100), (-86.6, -50), (-86.6, 50), (0, 100), (86.6, 50), (86.6, 0), (42, 0)], W)
G = nut.union(PAD.buffer(18, 32)).difference(PAD.buffer(7.5, 32))
Z = line([(-46, -36), (22, -36), (-28, 36), (40, 36)], W)

C = 15
LETTERS = {
    "G": [([(62, C), (62 - C, 0), (C, 0), (0, C), (0, 100 - C), (C, 100), (62 - C, 100), (62, 100 - C), (62, 52), (32, 52)], 0)],
    "Z": [([(-5, 0), (60, 0), (2, 100), (67, 100)], 0)],
    "S": [([(62, C + 6), (62, C), (62 - C, 0), (C, 0), (0, C), (0, 50 - C), (C, 50), (62 - C, 50), (62, 50 + C),
            (62, 100 - C), (62 - C, 100), (C, 100), (0, 100 - C), (0, 94 - C)], 0)],
    "T": [([(-7, 0), (69, 0)], 0), ([(31, 0), (31, 107)], 0)],
    "U": [([(0, -7), (0, 100 - C), (C, 100), (62 - C, 100), (62, 100 - C), (62, -7)], 0)],
    "D": [([(0, 0), (62 - C, 0), (62, C), (62, 100 - C), (62 - C, 100), (0, 100)], 1)],
    "I": [([(0, -7), (0, 107)], 0)],
    "O": [([(C, 0), (62 - C, 0), (62, C), (62, 100 - C), (62 - C, 100), (C, 100), (0, 100 - C), (0, C)], 1)],
}


def word(text, width=14, gap=24):
    shapes, x = [], 0
    for letter in text:
        shape = unary_union([line(points, width, closed) for points, closed in LETTERS[letter]])
        low, _, high, _ = shape.bounds
        shapes.append(affinity.translate(shape, x - low))
        x += high - low + gap
    return unary_union(shapes)


def fit(shape, x, y, height):
    """Scale to a height, with the top left corner at x, y."""
    low, top, _, bottom = shape.bounds
    k = height / (bottom - top)
    return affinity.affine_transform(shape, (k, 0, 0, k, x - low * k, y - top * k))


def path(shape, colour):
    rings = [r for p in getattr(shape, "geoms", [shape]) for r in (p.exterior, *p.interiors)]
    d = "".join("M" + "L".join(f"{x:.2f} {y:.2f}" for x, y in r.coords[:-1]) + "Z" for r in rings)
    return f'<path fill="{colour}" fill-rule="evenodd" d="{d}"/>'


def frame(parts, margin, square):
    x0, y0, x1, y1 = unary_union([s for s, _ in parts]).bounds
    if square:
        side, cx, cy = max(x1 - x0, y1 - y0), (x0 + x1) / 2, (y0 + y1) / 2
        x0, y0, x1, y1 = cx - side / 2, cy - side / 2, cx + side / 2, cy + side / 2
    return x0 - margin, y0 - margin, x1 - x0 + 2 * margin, y1 - y0 + 2 * margin


def save(name, parts, margin=0, ground="", square=False, png=0):
    x0, y0, w, h = frame(parts, margin, square)
    back = f'<rect x="{x0:.2f}" y="{y0:.2f}" width="{w:.2f}" height="{h:.2f}" rx="{w * .2:.2f}" fill="{ground}"/>' if ground else ""
    with open(os.path.join(HERE, name + ".svg"), "w", encoding="utf-8", newline="\n") as f:
        f.write(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0:.2f} {y0:.2f} {w:.2f} {h:.2f}">'
                f'<title>GZ Studios</title>{back}{"".join(path(*p) for p in parts)}</svg>\n')
    if png:
        raster(parts, png, margin, ground, square).save(os.path.join(HERE, name + ".png"))


def raster(parts, width, margin=0, ground="", square=False):
    """The same picture in pixels, drawn four times too large and reduced."""
    x0, y0, w, h = frame(parts, margin, square)
    k = width * 4 / w
    size = (width * 4, round(h * k))
    image = Image.new("RGBA", size, (*Image.new("RGB", (1, 1), parts[0][1]).getpixel((0, 0)), 0))
    if ground:
        ImageDraw.Draw(image).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), size[0] * .2, ground)
    for shape, colour in parts:
        mask = Image.new("L", size, 0)
        draw = ImageDraw.Draw(mask)
        for polygon in getattr(shape, "geoms", [shape]):
            for ring, value in [(polygon.exterior, 255)] + [(r, 0) for r in polygon.interiors]:
                draw.polygon([((x - x0) * k, (y - y0) * k) for x, y in ring.coords], fill=value)
        image.paste(colour, (0, 0), mask)
    return image.resize((width, round(size[1] / 4)), Image.LANCZOS)


def main():
    top, bottom = G.bounds[1], G.bounds[3]
    for tone, ink in (("on-dark", LIGHT), ("on-light", DARK)):
        mark = [(G, ink), (Z, ORANGE)]
        save(f"gz-mark-{tone}", mark, square=True, png=1024)
        big = fit(word("GZ", 17, 20), 140, -72, 86)
        small = word("STUDIOS", 18, 36)
        width = big.bounds[2] - big.bounds[0]
        small = fit(small, 140, 34, 38)
        save(f"gz-studios-{tone}", mark + [(big, ink), (small, ORANGE)], png=2000)
        name = unary_union([word("GZ"), affinity.translate(word("STUDIOS"), 250)])
        name = fit(name, 0, bottom + 34, 36)
        save(f"gz-studios-stacked-{tone}", mark + [
            (affinity.translate(name, -(name.bounds[0] + name.bounds[2]) / 2), ink)], png=1400)
    save("gz-mark-black", [(G, "#000"), (Z, "#000")], square=True, png=1024)
    save("gz-mark-white", [(G, "#fff"), (Z, "#fff")], square=True, png=1024)
    icon, small = [(G, LIGHT), (Z, ORANGE)], [(SMALL_G, LIGHT), (SMALL_Z, ORANGE)]
    save("gz-app-icon", icon, 34, GROUND, True, png=1024)
    save("gz-app-icon-small", small, 14, GROUND, True)
    sizes = [raster(small, n, 14, GROUND, True) for n in (16, 20, 24, 32, 40)]
    sizes += [raster(icon, n, 24, GROUND, True) for n in (48, 64, 128, 256)]
    sizes[-1].save(os.path.join(HERE, "gz-studios.ico"), append_images=sizes[:-1], sizes=[i.size for i in sizes])

    brand = os.path.join(HERE, "..", "webui", "wwwroot", "brand")
    os.makedirs(brand, exist_ok=True)
    for name in ("gz-mark-on-dark", "gz-studios-on-dark", "gz-studios-stacked-on-dark", "gz-app-icon-small"):
        shutil.copy(os.path.join(HERE, name + ".svg"), brand)


if __name__ == "__main__":
    main()
