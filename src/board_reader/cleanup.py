"""Decide for every pixel of a photo: ink or paper?"""

import numpy as np
from PIL import Image, ImageFilter, ImageOps

LONGEST = 700    # larger photos are made smaller first
CONTRAST = 0.15  # ink must be at least this much darker than the paper


def find_ink(photo):
    """Return a table with True where there is ink. All False when nothing stands out."""
    image = load_gray(photo)
    values = np.asarray(image, float)
    darkest, usual, brightest = np.percentile(values, [0.2, 50, 99.8])
    if brightest - usual > usual - darkest:
        values = 255 - values  # most of a picture is paper, so this is light ink on dark paper
        image = ImageOps.invert(image)

    # A lamp or a shadow makes the paper darker at one side. How bright is the paper at each place?
    # Look for the brightest spot nearby, then smooth the result.
    small = image.copy()
    small.thumbnail((100, 100))
    paper = small.filter(ImageFilter.MaxFilter(15)).filter(ImageFilter.GaussianBlur(5)).resize(image.size)
    darkness = np.clip(1 - values / np.maximum(np.asarray(paper, float), 1), 0, 1)

    usual, ink = np.percentile(darkness, [50, 99.8])
    if ink - usual < CONTRAST:
        return np.zeros(darkness.shape, bool)
    return darkness > (usual + ink) / 2


def load_gray(photo):
    """Turn any Pillow picture into shades of gray, the right way up and not too large."""
    photo = ImageOps.exif_transpose(photo)  # phones save separately how the photo must be turned
    if "A" in photo.getbands() or "transparency" in photo.info:
        photo = photo.convert("RGBA")
        photo = Image.alpha_composite(Image.new("RGBA", photo.size, "white"), photo)
    image = photo.convert("L")
    image.thumbnail((LONGEST, LONGEST))
    return image


def find_pieces(ink):
    """Group the ink pixels that touch each other. Returns a list of tables with x, y places."""
    rows, columns = np.nonzero(ink)
    waiting = set(zip(columns.tolist(), rows.tolist()))
    pieces = []
    while waiting:
        todo = [waiting.pop()]
        piece = []
        while todo:
            x, y = todo.pop()
            piece.append((x, y))
            for place in ((x + a, y + b) for a in (-1, 0, 1) for b in (-1, 0, 1)):
                if place in waiting:
                    waiting.remove(place)
                    todo.append(place)
        pieces.append(np.array(piece))
    return pieces


def remove_dirt(pieces, shape):
    """Throw away specks, what runs off the photo, and what is above or below the number."""
    height, width = shape
    size = [np.ptp(piece, axis=0).max() + 1 for piece in pieces]
    inside = [piece for piece, long in zip(pieces, size) if long > max(shape) / 50 and piece.min() > 0
              and (piece.max(axis=0) < (width - 1, height - 1)).all()]
    pieces = inside or pieces  # a photo may also be cut so tightly that everything touches the edge
    if not pieces:
        return []
    tall = [np.ptp(piece[:, 1]) + 1 for piece in pieces]
    line = [piece[:, 1] for piece, high in zip(pieces, tall) if high > max(tall) / 2]
    top, bottom = min(y.min() for y in line), max(y.max() for y in line)
    return [piece for piece in pieces if np.ptp(piece, axis=0).max() + 1 > max(tall) / 8
            and piece[:, 1].max() >= top and piece[:, 1].min() <= bottom]
