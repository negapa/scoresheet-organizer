"""From a drawing or a photo to a number: clean up, separate, recognise."""

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import NO_DIGIT
from .cleanup import find_ink, find_pieces, remove_dirt
from .network import Network, to_input
from .picture import ink_to_picture, strokes_to_picture
from .separate import DROP, best_way, cut_wide, group_parts, possible_digits, sides

MODELS = Path(__file__).resolve().parent.parent / "models"
LANGUAGES = {"english": "0123456789", "persian": "۰۱۲۳۴۵۶۷۸۹"}
SURE = 0.8   # below this chance the program says that it is not sure
SPECK = 0.4  # an English digit that is lower than this part of its neighbours is dirt


@dataclass
class Digit:
    box: tuple            # left, top, right, bottom in the drawing or photo
    picture: np.ndarray   # the 28 x 28 pixels that the network saw
    chances: np.ndarray   # 11 numbers that add up to 1: the digits 0 to 9, and "not a digit"

    @property
    def value(self):
        return int(self.chances[:NO_DIGIT].argmax())

    @property
    def confidence(self):
        return float(self.chances[self.value])

    @property
    def is_digit(self):
        return self.chances[NO_DIGIT] < 0.5

    @property
    def is_sure(self):
        return self.confidence >= SURE


class NumberReader:
    def __init__(self, language="english", path=None):
        self.language = language
        self.network = Network.load(path or MODELS / f"{language}.npz")

    def text(self, digits):
        """Write the digits in the script of the language. Both scripts run from left to right."""
        return "".join(LANGUAGES[self.language][digit.value] if digit.is_digit else "?" for digit in digits)

    def read_strokes(self, strokes):
        """Read what was drawn with a pen or a mouse: a list of lines, each a list of x, y points."""
        parts = group_parts([[np.array(stroke, float)] for stroke in strokes if len(stroke)])
        return self.read_parts(parts, [False] * len(parts), strokes_to_picture)

    def read_photo(self, photo):
        """Read the number in a Pillow picture. Returns the digits, and the ink that was found."""
        ink = find_ink(photo)
        return self.read_ink(ink), ink

    def read_ink(self, ink):
        """Read the number in a table of True (ink) and False (paper)."""
        if not ink.any():
            return []
        pieces = remove_dirt(find_pieces(ink), ink.shape)
        parts, is_cut = [], []
        for part in group_parts([[piece] for piece in pieces]):
            slices = cut_wide(part)
            parts += slices
            is_cut += [True] * (len(slices) - 1) + [False]
        return self.read_parts(parts, is_cut, points_to_picture)

    def read_parts(self, parts, is_cut, draw):
        """Try all sensible ways to make digits of the parts, and keep the one that reads best."""
        if not parts:
            return []
        boxes = [sides(part) for part in parts]
        tallest = max(bottom - top for _, top, _, bottom in boxes)
        rows = possible_digits(parts, tallest)
        joined = [sum(parts[start:end], []) for start, end in rows]
        # Only Persian needs to know how tall the neighbours are, to tell a zero from a five.
        neighbours = tallest if self.language == "persian" and len(parts) > 1 else None
        pictures = np.array([draw(part, neighbours) for part in joined])
        chances = self.network.predict(to_input(pictures))

        digits, scores = {}, []
        for row, part, picture, chance in zip(rows, joined, pictures, chances):
            left, top, right, bottom = sides(part)
            if self.language == "english" and bottom - top < SPECK * tallest:
                scores.append(-DROP)  # too small for a digit, so it counts as dirt
            else:
                digits[row] = Digit((left, top, right, bottom), picture, chance)
                scores.append(float(np.log(max(digits[row].confidence, 1e-6))))
        return [digits[row] for row in best_way(rows, scores, is_cut) if row in digits]


def points_to_picture(part, tallest):
    """Put the ink pixels of a part back in a table, and shape it."""
    points = np.concatenate(part).astype(int)
    points = points - points.min(axis=0)
    width, height = points.max(axis=0) + 1
    ink = np.zeros((height, width), bool)
    ink[points[:, 1], points[:, 0]] = True
    return ink_to_picture(ink, tallest)
