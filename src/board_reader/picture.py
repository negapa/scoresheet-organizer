"""Make every digit look like the training pictures, whether it was drawn or photographed.

The network only knows one kind of picture: white on black, 20 pixels large, with the centre
of mass in the middle of 28 x 28 pixels. That is how the MNIST digits were made in the 1990s.
"""

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

SIZE = 28        # width and height of the picture
BOX = 20         # the digit itself fits in this box
WIDTH = 2.4      # thickness of the lines, in pixels of the picture
DETAIL = 6       # work this many times larger, then shrink. This gives soft edges
SMALL = 0.7      # a digit lower than this part of its neighbours stays small


def center(digit):
    """Put a small picture (numbers from 0 to 1) in 28 x 28 pixels, with its centre of mass in the middle."""
    height, width = digit.shape
    space = np.zeros((height + 2 * SIZE, width + 2 * SIZE))
    space[SIZE:SIZE + height, SIZE:SIZE + width] = digit
    y, x = np.indices(space.shape)
    total = space.sum()
    top = round((space * y).sum() / total - (SIZE - 1) / 2)
    left = round((space * x).sum() / total - (SIZE - 1) / 2)
    picture = space[top:top + SIZE, left:left + SIZE]
    return (picture / picture.max() * 255).round().astype(np.uint8)


def true_size(longest, tallest):
    """The size that will fill the box.

    In Persian a zero is a small dot. Blown up it would look like a five, so when we know how
    tall the neighbours are, a small digit stays small.
    """
    return max(longest, SMALL * tallest) if tallest else longest


def strokes_to_picture(strokes, tallest=None, width=WIDTH):
    """Draw the lines of a pen (tables of x, y points) as a picture."""
    points = np.concatenate(strokes)
    low = points.min(axis=0)
    longest = max(np.ptp(points, axis=0).max(), 10)  # the 10 keeps a single dot small
    scale = (BOX - width) / true_size(longest, tallest) * DETAIL
    thick = width * DETAIL

    image = Image.new("L", (BOX * DETAIL, BOX * DETAIL))
    pen = ImageDraw.Draw(image)
    for stroke in strokes:
        line = (np.asarray(stroke, float) - low) * scale + thick / 2
        pen.line([tuple(point) for point in line], 255, round(thick))
        for x, y in line:  # round ends and corners
            pen.ellipse((x - thick / 2, y - thick / 2, x + thick / 2, y + thick / 2), 255)
    return center(np.asarray(image.reduce(DETAIL)) / 255)


def ink_to_picture(ink, tallest=None, width=WIDTH):
    """Turn a table of True (ink) and False (paper), cut out tightly, into a picture."""
    scale = BOX * DETAIL / true_size(max(ink.shape), tallest)
    size = [max(1, round(side * scale)) for side in ink.shape[::-1]]
    large = Image.fromarray(ink.astype(np.uint8) * 255).resize(size, Image.Resampling.BILINEAR)
    large = thicken(np.asarray(large) > 100, width * DETAIL)

    scale = min(1 / DETAIL, BOX / max(large.shape))
    size = [max(1, round(side * scale)) for side in large.shape[::-1]]
    small = Image.fromarray(large.astype(np.uint8) * 255).resize(size, Image.Resampling.BOX)
    return center(np.asarray(small) / 255)


def thickness(ink):
    """How thick the lines are, in pixels: twice the surface, divided by the length of the edge."""
    padded = np.pad(ink, 1)
    # An ink pixel lies on the edge when one of its four neighbours is paper.
    inside = padded[:-2, 1:-1] & padded[2:, 1:-1] & padded[1:-1, :-2] & padded[1:-1, 2:]
    return 2 * ink.sum() / max((ink & ~inside).sum(), 1)


def thicken(ink, wanted):
    """Make thin lines as thick as the lines in the training pictures."""
    grow = round((wanted - thickness(ink)) / 2)
    if grow < 1:
        return ink
    image = Image.fromarray(np.pad(ink, grow).astype(np.uint8) * 255)
    return np.asarray(image.filter(ImageFilter.MaxFilter(2 * grow + 1))) > 0
