"""Put the layers in a row, and you have a neural network."""

import numpy as np

from . import ANSWERS
from .layers import Conv, Dense, Flatten, Pool, ReLU, first_blame, softmax


def plain_layers(random, dtype):
    """A plain network. Every neuron looks at the whole picture."""
    return [Flatten(),
            Dense(784, 256, random, dtype), ReLU(),
            Dense(256, 128, random, dtype), ReLU(),
            Dense(128, ANSWERS, random, dtype)]


def window_layers(random, dtype):
    """A convolutional network. It finds small patterns first, and patterns of patterns after that."""
    return [Conv(1, 16, random, dtype), ReLU(), Pool(),        # 28 x 28 -> 14 x 14, 16 patterns
            Conv(16, 32, random, dtype), ReLU(), Pool(),       # 14 x 14 ->  7 x 7, 32 patterns
            Flatten(),
            Dense(7 * 7 * 32, 96, random, dtype), ReLU(),
            Dense(96, ANSWERS, random, dtype)]


KINDS = {"plain": plain_layers, "windows": window_layers}


class Network:
    def __init__(self, kind="windows", seed=0, dtype=np.float32):
        self.kind = kind
        self.layers = KINDS[kind](np.random.default_rng(seed), dtype)

    @property
    def knobs(self):
        """All the numbers that training may change."""
        return [knob for layer in self.layers for knob in layer.knobs]

    def predict(self, pictures):
        """The chances for the 11 answers, one row for each picture."""
        for layer in self.layers:
            pictures = layer.forward(pictures)
        return softmax(pictures)

    def backward(self, chances, labels):
        """Backpropagation: send the blame back through all layers. Returns one slope for every knob."""
        blame = first_blame(chances, labels)
        for layer in reversed(self.layers):
            blame = layer.backward(blame)
        return [slope for layer in self.layers if layer.knobs for slope in layer.slopes]

    def save(self, path):
        np.savez_compressed(path, kind=self.kind, **{f"knob{i}": knob for i, knob in enumerate(self.knobs)})

    @classmethod
    def load(cls, path):
        with np.load(path) as file:
            network = cls(str(file["kind"]))
            for i, knob in enumerate(network.knobs):
                knob[...] = file[f"knob{i}"]
        return network


def to_input(pictures):
    """Pictures of 28 x 28 bytes become numbers from 0 to 1, with one channel."""
    return pictures.reshape(-1, 28, 28, 1).astype(np.float32) / 255
