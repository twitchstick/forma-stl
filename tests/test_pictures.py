import io
import threading
import time
import unittest
from unittest.mock import patch

from PIL import Image

import pictures
from pictures import open_picture
from previews import normalize_image


def picture(format, size=(64, 48), mode='RGB', **options):
    body = io.BytesIO()
    Image.new(mode, size).save(body, format, **options)
    return body.getvalue()


class PictureTests(unittest.TestCase):
    def test_offered_formats_work(self):
        for format in ('PNG', 'JPEG', 'WEBP', 'GIF'):
            with self.subTest(format):
                self.assertTrue(normalize_image(picture(format)).startswith(b'\x89PNG'))

    def test_other_formats_are_never_decoded(self):
        for format in ('TIFF', 'BMP', 'JPEG2000', 'PPM', 'PCX', 'TGA', 'ICO', 'SGI'):
            with self.subTest(format), self.assertRaises(ValueError):
                normalize_image(picture(format))

    def test_damaged_pictures_are_refused(self):
        for body in (b'', b'not a picture', picture('PNG')[:20], b'\x89PNG\r\n\x1a\n' + b'\0' * 40):
            with self.subTest(body[:10]), self.assertRaises((ValueError, OSError)):
                normalize_image(body)

    def test_huge_pictures_are_refused_before_they_are_unpacked(self):
        for size in ((8000, 4001), (20000, 20000)):
            body = picture('PNG', size, '1')
            with (
                self.subTest(size),
                patch('PIL.ImageFile.ImageFile.load', side_effect=AssertionError('unpacked')),
                self.assertRaises(ValueError),
            ):
                normalize_image(body)

    def test_phone_photos_are_turned_the_right_way_up(self):
        exif = Image.Exif()
        exif[0x0112] = 6
        with Image.open(io.BytesIO(normalize_image(picture('JPEG', (80, 40), exif=exif)))) as image:
            self.assertEqual(image.size, (40, 80))

    def test_only_one_picture_is_unpacked_at_a_time(self):
        body, count, most, guard = picture('PNG'), [0], [0], threading.Lock()

        def look():
            with open_picture(body):
                with guard:
                    count[0] += 1
                    most[0] = max(most[0], count[0])
                time.sleep(0.01)
                with guard:
                    count[0] -= 1

        threads = [threading.Thread(target=look) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(most[0], 1)

    def test_a_bad_picture_does_not_block_the_next_one(self):
        with self.assertRaises(ValueError):
            normalize_image(b'broken')
        self.assertFalse(pictures._ONE_AT_A_TIME.locked())


if __name__ == '__main__':
    unittest.main()
