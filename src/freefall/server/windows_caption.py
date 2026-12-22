"""Visual landmarks for small Windows caption buttons in a shared JPEG.

No application names, window enumeration, stored coordinates or input. The
planner must still identify the intended window and issue an ordinary click.
"""

from io import BytesIO
import re

from PIL import Image, ImageChops


def requested(task):
    return re.search(r"关闭|关掉|关上|关了|关一下|叉掉|右上角|\bclose\b", task, re.I)


def landmarks(frame):
    try:
        with Image.open(BytesIO(frame.jpeg)) as image:
            return _landmarks(frame, image)
    except (ValueError, OSError):
        return []


def _landmarks(frame, image):
    try:
        import numpy as np
    except ImportError:
        return []
    try:
        if image.size != (frame.width, frame.height):
            return []
        grey = np.asarray(image.convert("L"), dtype=np.int16)
    except (ValueError, OSError):
        return []
    h, w = grey.shape
    if h < 22 or w < 60:
        return []

    # On both light and dark themes the two diagonals differ from the four
    # axes. Reject text and isolated X icons unless the adjacent glyphs
    # form the horizontal minimize / maximize or restore / close group.
    def at(dx, dy):
        return grey[10 + dy : h - 10 + dy, 48 + dx : w - 10 + dx]

    bg = (at(-4, 0) + at(4, 0) + at(0, -4) + at(0, 4)) // 4
    center = at(0, 0) - bg
    mask = np.abs(center) >= 44
    for dx, dy in ((-2, -2), (-2, 2), (2, -2), (2, 2)):
        delta = at(dx, dy) - bg
        mask &= np.where(center > 0, delta > 12, delta < -12)
    for dx, dy in ((-9, 0), (0, -9), (0, 9), (9, 0)):
        mask &= np.abs(at(dx, dy) - bg) < 24
    ys, xs = np.nonzero(mask)
    if len(xs) > 2000:
        return []
    found = []
    for i in np.argsort(-np.abs(center[ys, xs])):
        x, y = int(xs[i]) + 48, int(ys[i]) + 10
        if any(abs(x - a) < 10 and abs(y - b) < 10 for a, b in found):
            continue
        left = max(0, x - 176)
        # A thin horizontal dash with blank space above and below it.
        strip = grey[y - 7 : y + 8, left : x - 30]
        contrast = (strip[:-6] + strip[6:]) // 2 - strip[3:-3]
        runs = np.lib.stride_tricks.sliding_window_view(contrast, 5, axis=1)
        row, col = np.nonzero((runs.min(axis=2) > 32) | (runs.max(axis=2) < -32))
        for r, c in zip(row[:64], col[:64]):
            dash = left + int(c) + 2
            if x - dash < 36:
                continue
            mid = (dash + x) // 2
            cy = y + (int(r) - 4) // 2
            # Two vertical edges with a hollow centre at roughly half the spacing.
            box = grey[cy - 2 : cy + 3, mid - 9 : mid + 10]
            edges = box.mean(axis=0) - box[:, 9].mean()
            if not (
                (edges[:8].min() < -24 and edges[11:].min() < -24) or (edges[:8].max() > 24 and edges[11:].max() > 24)
            ):
                continue
            found.append((x, y))
            break
        if len(found) > 8:
            return []
    return sorted(found, key=lambda p: p[1])


def hint(points, frame, space):
    def position(x, y):
        if space == "norm1000":
            x, y = round((x + 0.5) * 1000 / frame.width), round((y + 0.5) * 1000 / frame.height)
        return f"({x}, {y})"

    locations = ", ".join(position(*p) for p in points)
    return (
        (f"Possible title-bar X centers in the current full image ({space}): {locations}. " if points else "")
        + "Only use these hints if asked to close a window. Identify the requested window visually. "
        "Its X is beside minimize and maximize, not a tab or pane X. "
        "Use only a matching visible control. If unclear inspect that title bar, then use the full image coordinates. "
        "For a requested close, click the center once and wait for a new frame. Check that the intended window "
        "disappeared. A tray app may keep running. Never repeat on a newly exposed window or dismiss a save prompt."
    )


def review(before, after, point):
    """Veto a claimed success when the group remains or only the X changed on hover."""
    if (before.width, before.height) != (after.width, after.height) or any(
        before.meta.get(k) != after.meta.get(k) for k in ("display", "region", "scale", "hold_generation")
    ):
        return "unverified"
    x, y = point
    try:
        # Reuse this JPEG for the comparison only when the landmark is gone.
        with Image.open(BytesIO(after.jpeg)) as new:
            if any(abs(a - x) <= 6 and abs(b - y) <= 6 for a, b in _landmarks(after, new)):
                return "still_visible"
            box = (max(0, x - 140), y - 10, x - 24, y + 11)
            with Image.open(BytesIO(before.jpeg)) as old:
                diff = ImageChops.difference(old.crop(box).convert("L"), new.crop(box).convert("L"))
                return "changed" if sum(diff.histogram()[32:]) >= 16 else "unverified"
    except (OSError, ValueError):
        return "unverified"
