"""Shared export encoding; detection and review assets remain untouched."""
from dataclasses import dataclass
from io import BytesIO

import cv2
import numpy as np
from PIL import Image


OUTPUT_SIZES = ('compact', 'small', 'original')


@dataclass(frozen=True)
class EncodedSheet:
    data: bytes
    width: int
    height: int
    dpi: int
    encoding: str


def encode_sheet_png(rgb, dpi=150, output_size='small', *, original_png=None):
    """Small preserves every grayscale sample, all pixels and source DPI.

    No binarization, palette reduction or resampling: faint handwriting survives.
    Original uses exactly the native exporter's previous Pillow save options.
    """
    if output_size not in OUTPUT_SIZES:
        raise ValueError('Output size must be compact, small or original')
    if type(dpi) is not int or dpi <= 0:
        raise ValueError('DPI must be a positive integer')
    rgb = np.asarray(rgb)
    if rgb.dtype != np.uint8 or rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError('Expected uint8 RGB sheet pixels')
    if output_size == 'original' and original_png is not None:
        # The legacy exporter copied existing PNGs verbatim; retain that contract.
        return EncodedSheet(original_png, rgb.shape[1], rgb.shape[0], dpi, 'original-png')
    image = Image.fromarray(rgb)
    options = {}
    encoding = 'rgb8'
    if output_size in ('compact', 'small'):
        image = Image.fromarray(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY))
        options = dict(optimize=True, compress_level=9)
        encoding = 'gray8-optimized'
        if output_size == 'compact':
            # Keep the full resolution and 16 gray levels. No dithering: noise
            # would inflate scans and obscure faint handwriting.
            indices = ((np.asarray(image).astype(np.uint16) + 8) // 17).astype(np.uint8)
            image = Image.fromarray(indices).convert('P')
            image.putpalette([v for level in range(16) for v in (level * 17,) * 3])
            options['bits'] = 4
            encoding = 'gray4-optimized'
    stream = BytesIO()
    image.save(stream, format='PNG', dpi=(dpi, dpi), **options)
    return EncodedSheet(stream.getvalue(), image.width, image.height, dpi, encoding)
