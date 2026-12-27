import hashlib
import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image
import trimesh
from app import create_app
from previews import cached_preview, generate_preview


def png(color):
    body = io.BytesIO()
    Image.new('RGB', (200, 150), color).save(body, 'PNG')
    return body.getvalue()


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_3mf_prefers_creator_picture_over_build_plate(self):
        model = self.root / 'project.3mf'
        with zipfile.ZipFile(model, 'w') as z:
            z.writestr('Metadata/plate_1.png', png('blue'))
            z.writestr('Auxiliaries/.thumbnails/thumbnail_3mf.png', png('red'))
        body = generate_preview(model)
        image = Image.open(io.BytesIO(body))
        self.assertEqual(image.getpixel((50, 50)), (255, 0, 0))

    def test_stl_software_render_produces_model_picture(self):
        model = self.root / 'cube.stl'
        trimesh.creation.box(extents=(10, 10, 20)).export(model)
        image = Image.open(io.BytesIO(generate_preview(model)))
        self.assertEqual(image.size, (600, 450))
        self.assertGreater(len(image.getcolors(1000000)), 20)
        self.assertNotEqual(image.getpixel((300, 225)), image.getpixel((0, 0)))

    def test_rendered_models_stand_upright_on_a_clear_background(self):
        model = self.root / 'lamp.stl'
        base = trimesh.creation.box(extents=(30, 30, 4))
        pole = trimesh.creation.box(extents=(4, 4, 40))
        pole.apply_translation((0, 0, 22))
        trimesh.util.concatenate([base, pole]).export(model)
        image = Image.open(io.BytesIO(generate_preview(model, '#5fa8dc')))
        alpha = image.getchannel('A')
        self.assertEqual(alpha.getpixel((0, 0)), 0)

        def width(y):
            return sum(alpha.getpixel((x, y)) == 255 for x in range(image.width))

        rows = [y for y in range(image.height) if width(y)]
        self.assertLess(width(rows[len(rows) // 5]), width(rows[-len(rows) // 5]))
        red, _, blue, _ = image.getpixel((300, rows[len(rows) // 5]))
        self.assertGreater(blue, red)

    def test_slicer_pictures_keep_a_clear_background(self):
        picture = io.BytesIO()
        Image.new('RGBA', (60, 40), (0, 0, 0, 0)).save(picture, 'PNG')
        model = self.root / 'clear.3mf'
        with zipfile.ZipFile(model, 'w') as z:
            z.writestr('Metadata/thumbnail.png', picture.getvalue())
        self.assertEqual(Image.open(io.BytesIO(generate_preview(model))).getpixel((5, 5))[3], 0)

    def test_a_new_picture_replaces_the_one_an_older_version_saved(self):
        model = self.root / 'cube.stl'
        trimesh.creation.box(extents=(10, 10, 10)).export(model)
        stat, cache = model.stat(), self.root / 'cache'
        cache.mkdir()
        old = cache / (hashlib.sha256(f'v2:{model}:{stat.st_size}:{stat.st_mtime_ns}'.encode()).hexdigest() + '.png')
        old.write_bytes(b'old')
        self.assertTrue(cached_preview(model, cache).is_file())
        self.assertFalse(old.exists())

    def test_zip_nested_3mf_preserves_embedded_photo(self):
        inner = io.BytesIO()
        with zipfile.ZipFile(inner, 'w') as z:
            z.writestr('Metadata/thumbnail.png', png('green'))
        model = self.root / 'download.zip'
        with zipfile.ZipFile(model, 'w') as z:
            z.writestr('../project.3mf', inner.getvalue())
        image = Image.open(io.BytesIO(generate_preview(model)))
        self.assertEqual(image.getpixel((0, 0)), (0, 128, 0))
        self.assertFalse((self.root.parent / 'project.3mf').exists())

    def test_cache_reuses_and_invalidates_on_source_change(self):
        model = self.root / 'project.3mf'
        with zipfile.ZipFile(model, 'w') as z:
            z.writestr('Metadata/thumbnail.png', png('red'))
        cache = self.root / 'cache'
        first = cached_preview(model, cache)
        self.assertEqual(first, cached_preview(model, cache))
        stat = model.stat()
        with zipfile.ZipFile(model, 'w') as z:
            z.writestr('Metadata/thumbnail.png', png('blue'))
        os.utime(model, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        self.assertNotEqual(first, cached_preview(model, cache))

    def test_existing_catalog_entry_automatically_gets_preview(self):
        library = self.root / 'library'
        library.mkdir()
        folder = library / 'My model'
        folder.mkdir()
        with zipfile.ZipFile(folder / 'project.3mf', 'w') as z:
            z.writestr('Auxiliaries/.thumbnails/thumbnail_3mf.png', png('red'))
        client = create_app(self.root / 'data', library).test_client()
        client.post('/api/scan', json={'keys': ['My model']}, headers={'X-Forma-Request': '1'})
        model = client.get('/api/models').json[0]
        self.assertEqual(model['cover_id'], '')
        with client.get('/api/models/' + model['id'] + '/thumbnail') as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, 'image/png')
            self.assertTrue(response.data.startswith(b'\x89PNG'))
        self.assertEqual(client.get('/api/models').json[0]['cover_id'], '')


if __name__ == '__main__':
    unittest.main()
