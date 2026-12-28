"""Live video passed on from the camera, and pictures decoded from it only when wanted."""

import http.server
import io
import threading
import time
import unittest

import av
from PIL import Image

import printer_video
from printer_camera import CameraError, CameraHub, moonraker_source, rtsp_source
from printer_moonraker import Moonraker
from printer_video import TIMESCALE, Pace, VideoBuffer, mp4_header, nal_units

try:
    from sample_camera import RtspCamera, h264_pictures
except ImportError:  # run as tests.test_printer_video from the repository root
    from tests.sample_camera import RtspCamera, h264_pictures

CODE = 'Ab12Cd34'
PICTURES = h264_pictures()


def shown(data):
    """(time in seconds, width, height) of every picture a player finds in this MP4."""
    with av.open(io.BytesIO(data)) as video:
        return [(float(f.pts * f.time_base), f.width, f.height) for f in video.decode(video=0)]


def until(what, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = what()
        if found:
            return found
        time.sleep(0.02)
    raise AssertionError('Nothing happened in time.')


class BufferTests(unittest.TestCase):
    def fill(self, video, count, start=0):
        for n in range(start, start + count):
            video.add(PICTURES[n % len(PICTURES)][0], n / 30, 320, 180)

    def test_a_player_can_read_it(self):
        video = VideoBuffer(clock=lambda: 0)
        self.fill(video, 31)
        session, last, data, begins = video.read()
        self.assertTrue(begins and session)
        self.assertEqual(last, 30)  # The newest waits until its length is known.
        self.assertRegex(video.codec, r'^avc1\.[0-9a-f]{6}$')
        found = shown(data)
        self.assertEqual(len(found), 30)
        self.assertEqual(found[0], (0.0, 320, 180))
        for n, (at, _, _) in enumerate(found):
            self.assertAlmostEqual(at, n / 30, places=3)
        # Later pieces continue it: nothing twice, nothing missing, no second header.
        self.fill(video, 10, start=31)
        same, newer, more, begins = video.read(session, last)
        self.assertEqual((same, newer, begins), (session, 40, False))
        self.assertEqual(len(shown(data + more)), 40)
        self.assertEqual(video.read(session, newer)[2], b'')

    def test_starting_late_and_falling_behind(self):
        video = VideoBuffer(clock=lambda: 0)
        self.fill(video, 10, start=5)  # No picture yet that stands on its own.
        self.assertEqual(video.read()[2], b'')
        self.fill(video, 400, start=15)
        self.assertLess(len(video.pieces), 200)  # About four seconds and the run they belong to.
        self.assertGreater(len(video.pieces), 4 * 30)
        self.assertTrue(video.pieces[0][2])
        self.assertEqual(video.size, sum(len(p[3]) for p in video.pieces))
        session = video.session
        for asked in (('', 0), ('another', video.last), (session, 1)):
            _, last, data, begins = video.read(*asked)
            self.assertTrue(begins, asked)
            self.assertEqual(last, video.last)
            self.assertLessEqual(len(shown(data)), 30)  # Begins at the latest good start.

    def test_memory_is_bounded(self):
        video = VideoBuffer(clock=lambda: 0, max_bytes=20000)
        self.fill(video, 300)
        self.assertLessEqual(video.size, 20000)
        self.assertEqual(video.size, sum(len(p[3]) for p in video.pieces))
        video.clear()
        self.assertEqual((video.size, video.read()[2]), (0, b''))

    def test_a_camera_that_changes_shape_starts_over(self):
        video = VideoBuffer(clock=lambda: 0)
        self.fill(video, 5)
        first = video.session
        for data, _ in h264_pictures(5, 640, 360):
            video.add(data, None, 640, 360)
        self.assertNotEqual(video.session, first)
        _, _, data, begins = video.read(first, 4)
        self.assertTrue(begins)
        self.assertEqual(shown(data)[0][1:], (640, 360))

    def test_damaged_data_is_ignored(self):
        video = VideoBuffer(clock=lambda: 0)
        for junk in (b'', b'\0\0\1', b'\0\0\0\1\x67', b'\0\0\1\x67\x64\0\0\1\x68\0\0\1\x65abc', b'nonsense'):
            video.add(junk, None, 320, 180)
        self.assertEqual(video.read()[2], b'')
        self.assertEqual(nal_units(b'\0\0\0\1ab\0\0\1c\0\0\0'), [b'ab', b'c\0\0\0'])
        self.assertTrue(mp4_header(b'\x67\x64\x00\x1f', b'\x68', 2, 2).startswith(b'\0\0\0\x1cftyp'))


class PaceTests(unittest.TestCase):
    def run_pace(self, times):
        now = [0.0]
        pace = Pace(lambda: now[0])
        out = []
        for arrives, stamp in times:
            now[0] = arrives
            out.append(pace.next(stamp) / TIMESCALE)
        self.assertEqual(out, sorted(set(out)))  # Always forward.
        return pace, out

    def test_the_cameras_own_times_hide_uneven_delivery(self):
        late = lambda n: 0.4 if n % 50 < 12 else 0
        _, out = self.run_pace([(n / 30 + late(n), 100 + n / 30) for n in range(900)])
        self.assertAlmostEqual(out[-1], 899 / 30, places=2)
        self.assertLess(max(b - a for a, b in zip(out, out[1:])), 0.04)

    def test_a_burst_at_the_start_and_a_hold_up_are_forgiven(self):
        times = [(0.01 * n if n < 150 else max(1.5, n / 30 - 3.5), n / 30) for n in range(1500)]
        times = [(max(at, 30) if 20 < at < 30 else at, stamp) for at, stamp in times]
        pace, _ = self.run_pace(times)
        self.assertFalse(pace.off_since)

    def test_without_times_or_with_wrong_ones_the_clock_decides(self):
        for stamps in (lambda n: None, lambda n: 5.0, lambda n: n / 90):
            pace, out = self.run_pace([(n / 15 + (n % 3) * 0.02, stamps(n)) for n in range(900)])
            self.assertAlmostEqual(out[-1] - out[-301], 20, delta=0.2)
            steps = [b - a for a, b in zip(out[-200:], out[-199:])]
            self.assertLess(max(steps), 0.1)
            self.assertGreater(min(steps), 0.04)


class RtspTests(unittest.TestCase):
    def setUp(self):
        self.camera = RtspCamera(CODE, PICTURES)
        self.addCleanup(self.camera.close)
        self.stop = threading.Event()
        self.addCleanup(self.stop.set)

    def hub(self, code=CODE):
        def factory(row, kind):
            video = VideoBuffer()

            def source(stop):
                return rtsp_source('127.0.0.1', code, stop, port=self.camera.port, video=video)

            source.video = video
            return source

        hub = CameraHub(fake=False, idle_stop=1, source_factory=factory)
        self.addCleanup(hub.stop)
        return hub

    row = {'id': 'h2d', 'name': 'H2D', 'host': '192.0.2.9', 'access_code': CODE, 'preset': 'h2d'}

    def test_every_picture_arrives_and_nothing_is_decoded(self):
        hub = self.hub()
        session, last, data, begins = until(lambda: (r := hub.video(self.row))[2] and r)
        self.assertTrue(begins)
        ends = time.monotonic() + 3
        while time.monotonic() < ends:
            time.sleep(0.2)
            same, last, more, begins = hub.video(self.row, session=session, after=last)
            self.assertEqual((same, begins), (session, False))
            data += more
        times = [at for at, _, _ in shown(data)]
        self.assertGreater(len(times), 80)
        # The first picture carries no time of its own; from there on the camera's pace is kept exactly.
        for a, b in zip(times[1:], times[2:]):
            self.assertAlmostEqual(b - a, 1 / 30, places=3)
        stream = hub.streams['h2d']
        self.assertIsNone(stream.frame)
        # A picture for the print history comes from the same connection.
        picture = hub.snapshot(self.row)
        self.assertEqual(Image.open(io.BytesIO(picture)).size, (320, 180))
        self.assertEqual(self.camera.opened, 1)
        # Everything is let go once nobody watches.
        until(lambda: not stream.running)
        self.assertEqual((stream.video.size, stream.video.pieces), (0, printer_video.collections.deque()))

    def test_wrong_code_is_explained_without_showing_it(self):
        hub = self.hub(code='Wrong999')

        def refused():
            try:
                hub.video(self.row)
            except CameraError as exc:
                return str(exc)

        self.assertEqual(until(refused), 'The camera refused the access code.')

    def test_picture_cameras_say_so(self):
        hub = CameraHub(fake=False, source_factory=lambda row, kind: lambda stop: iter(()))
        self.addCleanup(hub.stop)
        self.assertIsNone(hub.video({**self.row, 'preset': 'p1s'}))
        self.assertEqual(hub.streams['h2d'].upstreams, 0)


class U1VideoTests(unittest.TestCase):
    """Community firmware serves H.264 without any times beside its snapshot."""

    def serve(self, video=True):
        asked = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                asked.append(self.path)
                if self.path == '/webcam/snapshot.jpg':
                    out = io.BytesIO()
                    Image.new('RGB', (32, 18)).save(out, 'JPEG')
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(out.getvalue())
                elif self.path == '/webcam/stream.h264' and video:
                    self.send_response(200)
                    self.send_header('Content-Type', 'video/h264')
                    self.end_headers()
                    try:
                        for n in range(600):
                            self.wfile.write(PICTURES[n % 60][0])
                            time.sleep(1 / 30)
                    except OSError:
                        pass
                else:
                    self.send_error(404)

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = Moonraker('127.0.0.1', timeout=3)
        client.camera_path = lambda: ('/webcam/snapshot.jpg', server.server_port)
        return client, asked

    def test_video(self):
        client, _ = self.serve()
        video, stop = VideoBuffer(), threading.Event()
        frames = moonraker_source(client, stop, video=video)
        for _ in range(90):
            self.assertIsNone(next(frames))
        found = shown(video.read()[2])
        self.assertGreater(len(found), 5)
        self.assertEqual(found[0][1:], (320, 180))
        video.want_pictures()
        self.assertTrue(next(frame for frame in frames if frame).startswith(b'\xff\xd8'))
        frames.close()

    def test_pictures_when_there_is_no_video(self):
        client, asked = self.serve(video=False)
        video = VideoBuffer()
        frames = moonraker_source(client, threading.Event(), pause=0.01, video=video)
        self.assertTrue(next(frames).startswith(b'\xff\xd8'))
        self.assertTrue(video.unsupported)
        self.assertIn('/webcam/stream.h264', asked)


if __name__ == '__main__':
    unittest.main()
