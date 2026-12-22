"""The building blocks of the neural network, made of nothing but NumPy.

Every layer can do two things:
    forward(inputs)   calculate the output, and remember what is needed for the way back
    backward(blame)   take the blame of its output, work out the slopes of its own knobs,
                      and return the blame of its input

"Blame" is how much the loss goes up when a number goes up. Pictures are tables with
four directions: (picture, row, column, channel).
"""

import numpy as np


class Dense:
    """Every output looks at every input: output = input @ weights + bias."""

    def __init__(self, inputs, outputs, random, dtype=np.float32):
        # "He" starting values: random, and smaller when there are more inputs.
        self.weights = random.normal(0, np.sqrt(2 / inputs), (inputs, outputs)).astype(dtype)
        self.bias = np.zeros(outputs, dtype)

    def forward(self, inputs):
        self.inputs = inputs
        return inputs @ self.weights + self.bias

    def backward(self, blame):
        self.slopes = [self.inputs.T @ blame, blame.sum(axis=0)]
        return blame @ self.weights.T

    @property
    def knobs(self):
        return [self.weights, self.bias]


class Conv:
    """Slides small windows of 3 x 3 pixels over the picture. Each window looks for one pattern."""

    SIZE = 3

    def __init__(self, channels, patterns, random, dtype=np.float32):
        inputs = self.SIZE * self.SIZE * channels
        self.weights = random.normal(0, np.sqrt(2 / inputs), (inputs, patterns)).astype(dtype)
        self.bias = np.zeros(patterns, dtype)

    def places(self):
        """The 9 places inside the window."""
        return [(y, x) for y in range(self.SIZE) for x in range(self.SIZE)]

    def forward(self, pictures):
        self.shape = count, height, width, channels = pictures.shape
        edged = np.zeros((count, height + 2, width + 2, channels), pictures.dtype)
        edged[:, 1:-1, 1:-1] = pictures
        # For every pixel, put the 9 pixels around it next to each other in one long row.
        # Then a window is nothing else than a Dense layer that looks at such a row.
        self.rows = np.stack([edged[:, y:y + height, x:x + width] for y, x in self.places()], axis=3)
        self.rows = self.rows.reshape(count * height * width, -1)
        return (self.rows @ self.weights + self.bias).reshape(count, height, width, -1)

    def backward(self, blame):
        count, height, width, channels = self.shape
        blame = blame.reshape(count * height * width, -1)
        self.slopes = [self.rows.T @ blame, blame.sum(axis=0)]
        # The way back: each pixel was used in 9 windows, so it collects blame from 9 windows.
        parts = (blame @ self.weights.T).reshape(count, height, width, -1, channels)
        edged = np.zeros((count, height + 2, width + 2, channels), blame.dtype)
        for i, (y, x) in enumerate(self.places()):
            edged[:, y:y + height, x:x + width] += parts[:, :, :, i]
        return edged[:, 1:-1, 1:-1]

    @property
    def knobs(self):
        return [self.weights, self.bias]


class ReLU:
    """Keeps positive numbers and turns negative ones into 0."""

    knobs = ()

    def forward(self, inputs):
        self.positive = inputs > 0
        return inputs * self.positive

    def backward(self, blame):
        return blame * self.positive


class Pool:
    """Makes a picture half as small: of every 2 x 2 pixels, only the highest stays."""

    knobs = ()

    def forward(self, pictures):
        count, height, width, channels = pictures.shape
        blocks = pictures.reshape(count, height // 2, 2, width // 2, 2, channels)
        highest = blocks.max(axis=(2, 4), keepdims=True)
        self.winners = blocks == highest
        return highest.reshape(count, height // 2, width // 2, channels)

    def backward(self, blame):
        count, height, width, channels = blame.shape
        # Only the pixel that won passed on its number, so only that one gets the blame.
        blocks = self.winners * blame.reshape(count, height, 1, width, 1, channels)
        return blocks.reshape(count, height * 2, width * 2, channels)


class Flatten:
    """Lays a picture out as one long row."""

    knobs = ()

    def forward(self, pictures):
        self.shape = pictures.shape
        return pictures.reshape(len(pictures), -1)

    def backward(self, blame):
        return blame.reshape(self.shape)


def softmax(scores):
    """Turn each row of scores into chances that add up to 1."""
    # Taking away the highest score changes nothing in the answer, but keeps exp() from overflowing.
    powers = np.exp(scores - scores.max(axis=1, keepdims=True))
    return powers / powers.sum(axis=1, keepdims=True)


def cross_entropy(chances, labels):
    """How wrong the chances are, as one number. 0 is perfect."""
    right = chances[np.arange(len(labels)), labels]
    return float(-np.log(np.maximum(right, 1e-12)).mean())


def first_blame(chances, labels):
    """The blame of the scores. For softmax with cross-entropy it is simply: chance - right answer."""
    blame = chances.copy()
    blame[np.arange(len(labels)), labels] -= 1
    return blame / len(labels)
