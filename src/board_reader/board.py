"""Read the board number written in a board-number cell."""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from .board_cell import handwriting
from .number_reader import NumberReader

MODEL = Path(__file__).resolve().parent / "english.npz"
SURE = 0.8          # a reading counts as sure when the chance that every digit is right is at least this (chosen on
                    # build/tune cells: most readings that skip the review, without more readings that agree with a wrong board)
MOST_DIGITS = 3     # board numbers are never longer
MARGIN = 3          # pixels of paper added below the cell


@dataclass(frozen=True)
class BoardReading:
    text: str                 # what was read; "?" stands for a part that is not a digit; "" when nothing was found
    value: int | None         # the number, or None when the reading is not a whole board number
    confidence: float         # the chance that every digit is right (0 when there is no number)

    @property
    def sure(self):
        return self.value is not None and self.confidence >= SURE

    def public(self):
        return {"text": self.text, "value": self.value, "confidence": round(self.confidence, 3), "sure": self.sure}


@lru_cache(maxsize=2)
def _reader(path=MODEL):
    return NumberReader("english", Path(path))


def read_ink(ink, path=MODEL):
    # The cell is cut tightly, so the tail of a digit often reaches its lower edge. The reader drops ink that runs
    # off a photo, so a margin of paper is added below. Ink at the other edges is mostly print or a cut-off digit.
    digits = _reader(path).read_ink(np.pad(ink, ((0, MARGIN), (0, 0))))
    text = _reader(path).text(digits)
    if not digits or "?" in text or len(digits) > MOST_DIGITS:
        return BoardReading(text, None, 0.0)
    confidence = float(np.prod([digit.confidence * (1 - digit.chances[-1]) for digit in digits]))
    value = int(text)
    return BoardReading(text, value if value > 0 else None, confidence if value > 0 else 0.0)


def read_board(gray, marks=None, path=MODEL):
    """Read the cell (a 2-D table of grey values). `marks` are the printed marks of its PDF, see printed_marks."""
    return read_ink(handwriting(gray, marks), path)
