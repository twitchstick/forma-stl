import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import file_plates
import projects
from file_plates import file_plates as read_plates
from printer_status import printing_plate
from tests.test_print_history import CANCEL, RecorderCase


def png(size=(64, 64), color=(200, 80, 40)):
    from PIL import Image

    out = io.BytesIO()
    Image.new('RGB', size, color).save(out, 'PNG')
    return out.getvalue()


def plate_xml(number, name='', objects=(1,)):
    parts = ''.join(f'<model_instance><metadata key="object_id" value="{o}"/></model_instance>' for o in objects)
    return f'<plate><metadata key="plater_id" value="{number}"/><metadata key="plater_name" value="{name}"/>{parts}</plate>'


SETTINGS = (
    '<?xml version="1.0" encoding="UTF-8"?><config>'
    '<object id="1"><metadata key="name" value="base.stl"/><part id="1"><metadata key="name" value="inner"/></part></object>'
    '<object id="2"><metadata key="name" value="arm"/></object>'
    + plate_xml(1)
    + plate_xml(2, 'Arms &amp; clips', (2, 2))
    + plate_xml(3, '', (1, 2))
    + plate_xml(4, 'Nothing here', ())
    + '</config>'
)
SLICED = (
    '<config><plate><metadata key="index" value="1"/><metadata key="prediction" value="3600"/></plate>'
    '<plate><metadata key="index" value="3"/><metadata key="prediction" value="61"/></plate></config>'
)


def three_mf(settings=SETTINGS, sliced=SLICED, pictures=(1, 2, 3)):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('3D/3dmodel.model', '<model/>')
        if settings is not None:
            z.writestr('Metadata/model_settings.config', settings)
        if sliced is not None:
            z.writestr('Metadata/slice_info.config', sliced)
        for n in pictures:
            z.writestr(f'Metadata/plate_{n}.png', png())
            z.writestr(f'Metadata/plate_{n}_small.png', png())
    return out.getvalue()


class ReadingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'x.3mf'

    def tearDown(self):
        self.temp.cleanup()

    def read(self, *args, **kwargs):
        self.path.write_bytes(three_mf(*args, **kwargs))
        return read_plates(self.path)

    def test_names_times_and_pictures(self):
        self.assertEqual(
            self.read(),
            [
                {'index': 1, 'title': 'Plate 1 – base', 'minutes': 60, 'picture': True},
                {'index': 2, 'title': 'Plate 2 – Arms & clips', 'minutes': None, 'picture': True},
                {'index': 3, 'title': 'Plate 3', 'minutes': 2, 'picture': True},
            ],
        )

    def test_missing_or_damaged_parts(self):
        self.assertEqual([p['index'] for p in self.read(settings=None)], [1, 3])
        self.assertEqual([p['index'] for p in self.read(settings=None, sliced=None)], [1, 2, 3])
        self.assertEqual(self.read(settings=None, sliced=None, pictures=()), [])
        self.assertEqual([p['index'] for p in self.read(settings='<config><plate>')], [1, 3])
        self.assertEqual(len(self.read(sliced='broken')), 3)
        entity = '<!DOCTYPE c [<!ENTITY a "b">]>' + '<config/>'
        self.assertEqual(self.read(settings=entity, sliced=None, pictures=()), [])
        self.path.write_bytes(b'not a zip')
        self.assertEqual(read_plates(self.path), [])
        self.assertEqual(read_plates(self.path.with_name('gone.3mf')), [])

    def test_reads_are_bounded(self):
        with patch.object(file_plates, 'MAX_MODEL_SETTINGS', 50):
            self.assertEqual([p['title'] for p in self.read()], ['Plate 1', 'Plate 3'])
        with patch.object(file_plates, 'MAX_ZIP_ENTRIES', 2):
            self.assertEqual(self.read(), [])
        many = '<config>' + ''.join(plate_xml(n) for n in range(1, 400)) + '</config>'
        self.assertEqual(len(self.read(settings=many)), file_plates.MAX_FILE_PLATES)

    def test_which_plate_the_printer_is_printing(self):
        for report, number in (
            ({'gcode_file': '/data/Metadata/plate_12.gcode', 'plate_idx': 1}, 12),
            ({'gcode_file': 'lamp.gcode.3mf', 'plate_idx': 3}, 3),
            ({'gcode_file': 'lamp.gcode.3mf', 'plate_idx': '2'}, 2),
            ({'gcode_file': 5, 'plate_idx': 0}, None),
            ({}, None),
        ):
            self.assertEqual(printing_plate(report), number, report)


class ProjectPlateTests(RecorderCase):
    """Files on the board, and prints ticking off the right plate."""

    def setUp(self):
        super().setUp()
        self.board = self.project()

    def lamp(self, title='Desk lamp', filename='lamp v2.3mf', body=None):
        id = self.c.post('/api/models', json={'title': title}, headers=self.h).json['id']
        r = self.c.post(
            f'/api/models/{id}/files', data={'files': (io.BytesIO(body or three_mf()), filename)}, headers=self.h
        )
        self.assertEqual(r.status_code, 200, r.json)
        return id, r.json['files'][0]['id']

    def add(self, status=201, project=None, **payload):
        r = self.c.post(f'/api/projects/{project or self.board}/file-plates', json=payload, headers=self.h)
        self.assertEqual(r.status_code, status, r.json)
        return r.json

    def plates(self):
        found = [pl for pr in self.c.get('/api/projects').json for pl in pr['plates']]
        return sorted(found, key=lambda pl: (pl['file_plate'] or 0, pl['title']))

    def stages(self):
        return {pl['file_plate']: pl['stage'] for pl in self.plates()}

    def print_plate(self, id, name, number, finish='FINISH', **values):
        self.start_print(id, name, gcode_file=f'/data/Metadata/plate_{number}.gcode', print_error=0)
        during = self.stages()
        self.report(id, gcode_state=finish, **values)
        for _ in range(4):
            self.look()
        return during

    def test_api_lists_plates_and_pictures(self):
        _, file = self.lamp()
        found = self.c.get(f'/api/files/{file}/plates').json['plates']
        self.assertEqual([p['index'] for p in found], [1, 2, 3])
        r = self.c.get(f'/api/files/{file}/plates/2/picture')
        self.assertEqual((r.status_code, r.mimetype), (200, 'image/png'))
        self.assertEqual(r.headers['Cache-Control'], 'private, no-cache')
        r.close()
        for path in (
            f'/api/files/{file}/plates/9/picture',
            '/api/files/none/plates',
            '/api/files/none/plates/1/picture',
        ):
            self.assertEqual(self.c.get(path).status_code, 404, path)
        m = self.model('Hook', 'hook.stl')
        stl = self.c.get('/api/models').json
        stl = next(x for x in stl if x['id'] == m)['files'][0]['id']
        self.assertEqual(self.c.get(f'/api/files/{stl}/plates').json, {'plates': []})
        self.assertEqual(self.c.get(f'/api/files/{stl}/plates/1/picture').status_code, 404)

    def test_adding_every_plate_or_some_and_never_twice(self):
        model, file = self.lamp()
        self.assertEqual(self.add(file_id=file, plates=[2]), {'added': 1, 'skipped': 0})
        self.assertEqual(self.add(file_id=file), {'added': 2, 'skipped': 1})
        plates = self.plates()
        self.assertEqual([pl['title'] for pl in plates], ['Plate 1 – base', 'Plate 2 – Arms & clips', 'Plate 3'])
        self.assertEqual([pl['print_minutes'] for pl in plates], [60, None, 2])
        self.assertEqual({pl['model_id'] for pl in plates}, {model})
        self.assertEqual(self.stages(), {1: 'Ready', 2: 'Ready', 3: 'Ready'})
        for bad in (
            {},
            {'file_id': file, 'plates': [9]},
            {'file_id': file, 'plates': []},
            {'file_id': file, 'plates': [True]},
            {'file_id': file, 'plates': '1'},
            {'file_id': file, 'stage': 'Elsewhere'},
            {'file_id': file, 'replace': 'nope'},
        ):
            self.add(400, **bad)
        self.add(404, file_id='missing')
        self.add(404, project='missing', file_id=file)
        with patch.object(projects, 'MAX_PLATES', 4):
            _, other = self.lamp('Other')
            self.add(400, file_id=other)
        self.assertEqual(len(self.plates()), 3)

    def test_plate_number_follows_its_file(self):
        model, file = self.lamp()
        self.add(file_id=file, plates=[2])
        (plate,) = self.plates()
        path = '/api/plates/' + plate['id']
        self.c.patch(path, json={'title': 'Clips', 'file_id': file}, headers=self.h)
        self.assertEqual(self.plates()[0]['file_plate'], 2)
        self.assertEqual(self.c.patch(path, json={'file_plate': 0}, headers=self.h).status_code, 400)
        self.c.patch(path, json={'file_id': None}, headers=self.h)
        self.assertIsNone(self.plates()[0]['file_plate'])

    def test_splitting_a_card_keeps_what_was_printed(self):
        id = self.printer()
        model, file = self.lamp()
        card = self.plate(self.board, 'Desk lamp', model_id=model, stage='Queued', printer_id=id, notes='Black PETG')
        (listed,) = self.plates()
        self.assertEqual((listed['file_plates'], listed['source_file_id']), (3, file))
        self.idle(id)
        self.print_plate(id, 'Desk lamp', 2)
        self.assertEqual(self.stage(card), 'Done')
        self.assertEqual(self.add(file_id=file, replace=card), {'added': 3, 'skipped': 0})
        self.assertEqual(self.stages(), {1: 'Ready', 2: 'Done', 3: 'Ready'})
        for pl in self.plates():
            self.assertEqual((pl['printer_id'], pl['notes']), (id, 'Black PETG'))
        self.assertEqual(self.plates()[1]['printed']['printer'], 'Shelf P1S')
        self.add(400, file_id=file, replace=card)

    def test_listing_reads_each_file_once(self):
        model, _ = self.lamp()
        self.plate(self.board, 'Lamp', model_id=model)
        with patch.object(projects, 'file_plates', wraps=read_plates) as reader:
            self.plates()
            self.plates()
        self.assertEqual(reader.call_count, 1)

    def test_each_print_ticks_its_own_plate(self):
        id = self.printer()
        _, file = self.lamp()
        self.add(file_id=file)
        self.idle(id)
        # The same job name every time, as Bambu Studio sends it; only the plate number differs.
        during = self.print_plate(id, 'lamp v2', 3)
        self.assertEqual(during, {1: 'Ready', 2: 'Ready', 3: 'Printing'})
        self.assertEqual(self.stages(), {1: 'Ready', 2: 'Ready', 3: 'Done'})
        self.print_plate(id, 'lamp v2_plate_1', 1, 'FAILED')
        self.assertEqual(self.stages()[1], 'Failed')
        self.print_plate(id, 'lamp v2', 1)  # Printed again after failing.
        self.print_plate(id, 'lamp v2', 2, 'FAILED', print_error=CANCEL)
        self.assertEqual(self.stages(), {1: 'Done', 2: 'Ready', 3: 'Done'})
        # Printing a finished plate again must not tick the one that is left.
        self.print_plate(id, 'lamp v2', 3)
        self.assertEqual(self.stages(), {1: 'Done', 2: 'Ready', 3: 'Done'})
        self.assertEqual([j['plate_number'] for j in self.jobs()], [3, 2, 1, 1, 3])

    def test_without_a_number_nothing_is_guessed(self):
        id = self.printer()
        _, file = self.lamp()
        self.add(file_id=file, plates=[1, 2])
        self.idle(id)
        self.start_print(id, 'lamp v2', gcode_file='lamp v2.gcode.3mf')
        self.assertEqual(self.stages(), {1: 'Ready', 2: 'Ready'})

    def test_two_models_with_the_same_plate_numbers(self):
        id = self.printer()
        _, lamp = self.lamp()
        _, shelf = self.lamp('Shelf', 'shelf.3mf')
        self.add(file_id=lamp, plates=[1])
        self.add(file_id=shelf, plates=[1])
        self.idle(id)
        self.print_plate(id, 'shelf', 1)
        done = {pl['model_title']: pl['stage'] for pl in self.plates()}
        self.assertEqual(done, {'Desk lamp': 'Ready', 'Shelf': 'Done'})
        self.print_plate(id, 'Something else', 1)
        done = {pl['model_title']: pl['stage'] for pl in self.plates()}
        self.assertEqual(done['Desk lamp'], 'Ready')

    def test_linking_a_print_once_teaches_its_name(self):
        id = self.printer()
        model, file = self.lamp()
        self.add(file_id=file)
        self.idle(id)
        # MakerWorld names prints after the print profile, not the model.
        self.print_plate(id, '0.2mm layer, 2 walls', 1)
        self.assertEqual(self.stages()[1], 'Ready')
        job = self.jobs()[0]
        r = self.c.patch('/api/print-jobs/' + job['id'], json={'model_id': model}, headers=self.h)
        self.assertEqual(r.status_code, 200, r.json)
        self.assertEqual(self.stages(), {1: 'Done', 2: 'Ready', 3: 'Ready'})
        self.assertEqual(self.jobs()[0]['plate_title'], 'Plate 1 – base')
        self.print_plate(id, '0.2mm layer, 2 walls', 2)
        self.assertEqual(self.stages(), {1: 'Done', 2: 'Done', 3: 'Ready'})

    def test_next_plate_after_a_gap_is_a_new_print(self):
        id = self.printer()
        _, file = self.lamp()
        self.add(file_id=file)
        self.idle(id)
        self.start_print(id, 'lamp v2', gcode_file='/data/Metadata/plate_1.gcode')
        self.run_for(id, 600, mc_percent=20)
        self.now += 7200
        self.report(id, gcode_file='/data/Metadata/plate_2.gcode', mc_percent=50)
        self.look()
        self.assertEqual([(j['plate_number'], j['state']) for j in self.jobs()], [(2, 'printing'), (1, 'unknown')])
        self.assertEqual(self.stages()[2], 'Printing')

    def test_leftover_details_do_not_hold_the_wrong_plate(self):
        id = self.printer()
        _, file = self.lamp()
        self.add(file_id=file)
        self.idle(id)
        self.report(id, gcode_state='PREPARE', subtask_name='lamp v2', gcode_file='/data/Metadata/plate_1.gcode')
        self.look()
        self.assertEqual(set(self.stages().values()), {'Ready'})  # Not until printing begins.
        self.report(id, gcode_state='RUNNING')
        self.look()
        self.report(id, gcode_file='/data/Metadata/plate_2.gcode')
        self.look()
        self.assertEqual(self.stages(), {1: 'Ready', 2: 'Printing', 3: 'Ready'})
        self.assertEqual(self.plates()[1]['live_percent'], 0)

    def test_older_database_gains_the_columns(self):
        with self.recorder.db() as c:
            for table, column in (('plates', 'file_plate'), ('print_jobs', 'plate_number')):
                self.assertIn(column, {r[1] for r in c.execute(f'PRAGMA table_info({table})')})


if __name__ == '__main__':
    unittest.main()
