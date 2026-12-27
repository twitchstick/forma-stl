"""The one place that decodes pictures from outside: uploads, websites and model files.

A few kilobytes can unpack into a picture that needs hundreds of megabytes, so only
one is decoded at a time, and only the formats Forma offers are ever tried.
"""

import io
import threading
from contextlib import contextmanager

FORMATS = ('PNG', 'JPEG', 'WEBP', 'GIF')
MAX_PIXELS = 32_000_000
_ONE_AT_A_TIME = threading.Lock()


@contextmanager
def open_picture(body):
    """The picture in body, the right way up. Raises ValueError when it cannot be used."""
    from PIL import Image, ImageOps

    with _ONE_AT_A_TIME:
        try:
            picture = Image.open(io.BytesIO(body), formats=FORMATS)
        except (OSError, SyntaxError, Image.DecompressionBombError):
            raise ValueError('This is not a PNG, JPG, WebP or GIF picture Forma can read.') from None
        with picture:
            if picture.width * picture.height > MAX_PIXELS:
                raise ValueError('This picture is too large. Use one under 32 megapixels.')
            ImageOps.exif_transpose(picture, in_place=True)
            yield picture
