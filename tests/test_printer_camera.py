import http.client
import socket
import ssl
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path

from printer_camera import (
    CameraError,
    CameraHub,
    CameraStream,
    auth_packet,
    jpeg_source,
    read_frame,
    rtsp_source,
)
from printer_fixtures import camera_frame

try:
    from test_printer_status import make_tls_context
except ImportError:  # run as tests.test_printer_camera from the repository root
    from tests.test_printer_status import make_tls_context

CODE = 'Ab12Cd34'


def jpeg(n):
    return b'\xff\xd8' + bytes([n]) * (100 + n) + b'\xff\xd9'


class FakeCamera:
    """A local TLS server speaking the port 6000 picture protocol."""

    def __init__(self, frames, header_tail=b'\x00' * 12):
        self.frames, self.header_tail = frames, header_tail
        self.logins = []
        self.context = make_tls_context()
        self.server = socket.socket()
        self.server.bind(('127.0.0.1', 0))
        self.server.listen(5)
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                raw, _ = self.server.accept()
            except OSError:
                return
            try:
                s = self.context.wrap_socket(raw, server_side=True)
                login = b''
                while len(login) < 80:
                    chunk = s.recv(80 - len(login))
                    if not chunk:
                        break
                    login += chunk
                self.logins.append(login)
                for frame in self.frames:
                    s.sendall(struct.pack('<I', len(frame)) + self.header_tail + frame)
                s.close()
            except (OSError, ssl.SSLError):
                pass

    def close(self):
        self.server.close()


class Pipe:
    def __init__(self, data):
        self.data = data

    def recv(self, n):
        chunk, self.data = self.data[:n], self.data[n:]
        return chunk


class CameraProtocolTests(unittest.TestCase):
    def test_auth_packet_bytes(self):
        packet = auth_packet(CODE)
        self.assertEqual(len(packet), 80)
        self.assertEqual(packet[:16], bytes.fromhex('40000000003000000000000000000000'))
        self.assertEqual(packet[16:48], b'bblp' + b'\0' * 28)
        self.assertEqual(packet[48:80], CODE.encode() + b'\0' * 24)
        with self.assertRaises(CameraError) as error:
            auth_packet('x' * 33)
        self.assertNotIn('x' * 33, str(error.exception))

    def test_frame_parser(self):
        frame = jpeg(7)
        self.assertEqual(read_frame(Pipe(struct.pack('<I', len(frame)) + b'\x01' * 12 + frame)), frame)
        for bad in (
            struct.pack('<I', 0) + b'\0' * 12,
            struct.pack('<I', 50_000_000) + b'\0' * 12,
            struct.pack('<I', 4) + b'\0' * 12 + b'abcd',
            struct.pack('<I', 100) + b'\0' * 12 + frame[:10],
            b'\x10\x00',
        ):
            with self.assertRaises(CameraError):
                read_frame(Pipe(bad))

    def test_fake_camera_login_and_frames(self):
        frames = [jpeg(1), jpeg(2), camera_frame('test', 320, 180)]
        camera = FakeCamera(frames, header_tail=b'\x07' * 12)
        try:
            stop = threading.Event()
            got = []
            with self.assertRaises(CameraError) as error:
                for frame in jpeg_source('127.0.0.1', CODE, stop, port=camera.port):
                    got.append(frame)
            self.assertEqual(got, frames)
            self.assertEqual(camera.logins, [auth_packet(CODE)])
            self.assertNotIn(CODE, str(error.exception))
        finally:
            camera.close()

    def test_errors_never_contain_the_access_code(self):
        closed = socket.socket()
        closed.bind(('127.0.0.1', 0))
        port = closed.getsockname()[1]
        closed.close()
        stop = threading.Event()
        for source in (jpeg_source, rtsp_source):
            with self.assertRaises(CameraError) as error:
                next(iter(source('127.0.0.1', CODE, stop, port=port)))
            self.assertNotIn(CODE, str(error.exception))
            self.assertIsNone(error.exception.__cause__)
            self.assertTrue(error.exception.__suppress_context__)

    def test_rtsps_uses_tls_against_a_self_signed_server(self):
        # PyAV's bundled FFmpeg must speak TLS for rtsps:// and accept the printer's self-signed certificate.
        context = make_tls_context()
        server = socket.socket()
        server.bind(('127.0.0.1', 0))
        server.listen(1)
        seen = {}

        def serve():
            raw, _ = server.accept()
            try:
                s = context.wrap_socket(raw, server_side=True)
                seen['tls'] = True
                seen['request'] = s.recv(4096)
                s.close()
            except (OSError, ssl.SSLError) as exc:
                seen['error'] = type(exc).__name__

        threading.Thread(target=serve, daemon=True).start()
        try:
            with self.assertRaises(CameraError) as error:
                next(iter(rtsp_source('127.0.0.1', CODE, threading.Event(), port=server.getsockname()[1])))
            self.assertNotIn(CODE, str(error.exception))
        finally:
            server.close()
        self.assertTrue(seen.get('tls'), seen)


class CameraHubTests(unittest.TestCase):
    def row(self, id='p1'):
        return {'id': id, 'name': 'P1S', 'host': '192.0.2.9', 'access_code': CODE, 'preset': 'p1s'}

    def counting_source(self, opened):
        def factory(row, kind):
            def source(stop):
                opened.append((row['id'], kind))
                n = 0
                while not stop.is_set():
                    n += 1
                    yield jpeg(n % 200)
                    stop.wait(0.02)

            return source

        return factory

    def test_one_shared_upstream_idle_stop_and_viewer_cap(self):
        opened = []
        hub = CameraHub(fake=False, max_viewers=2, idle_stop=0.3, source_factory=self.counting_source(opened))
        try:
            self.assertTrue(hub.snapshot(self.row()).startswith(b'\xff\xd8'))
            self.assertTrue(hub.acquire())
            first = hub.mjpeg(self.row())
            self.assertTrue(hub.acquire())
            second = hub.mjpeg(self.row())
            self.assertFalse(hub.acquire())  # Capped.
            a, b = iter(first), iter(second)
            part = next(a)
            self.assertTrue(part.startswith(b'--formaframe\r\nContent-Type: image/jpeg\r\nContent-Length: '))
            next(b)
            self.assertEqual(opened, [('p1', 'jpeg')])  # One upstream for every viewer.
            first.close()
            second.close()
            second.close()  # Closing twice frees one slot only once.
            self.assertEqual(hub.viewers, 0)
            stream = hub.streams['p1']
            self.assertEqual(stream.viewers, 0)
            deadline = time.time() + 3
            while stream.running and time.time() < deadline:
                time.sleep(0.05)
            self.assertFalse(stream.running)  # Closed after the idle time.
            # Coming back reopens the camera, with a new picture.
            hub.snapshot(self.row())
            self.assertEqual(len(opened), 2)
            # A never-iterated body still frees its slot.
            self.assertTrue(hub.acquire())
            hub.mjpeg(self.row()).close()
            self.assertEqual(hub.viewers, 0)
            # H2D presets use RTSP.
            hub.snapshot({**self.row('p2'), 'preset': 'h2d'})
            self.assertEqual(opened[-1], ('p2', 'rtsp'))
        finally:
            hub.stop()

    def test_camera_failure_message(self):
        def factory(row, kind):
            def source(stop):
                raise CameraError('The camera refused the access code.')
                yield b''

            return source

        hub = CameraHub(fake=False, source_factory=factory)
        try:
            with self.assertRaises(CameraError) as error:
                hub.snapshot(self.row(), wait=1)
            self.assertIn('refused', str(error.exception))
        finally:
            hub.stop()

    def test_stream_wait_frame_times_out(self):
        stream = CameraStream(('h', 'c', 'jpeg'), lambda stop: iter(()), idle_stop=0)
        self.assertIsNone(stream.wait_frame(0, 0.05))


class CameraRouteTests(unittest.TestCase):
    """Real waitress server: several live streams open while the rest of the app still answers."""

    def test_streams_and_app_stay_responsive(self):
        import os
        from waitress.server import create_server
        from app import create_app, server_threads

        os.environ['FORMA_FAKE_PRINTERS'] = '1'
        temp = tempfile.TemporaryDirectory()
        try:
            app = create_app(Path(temp.name) / 'data', Path(temp.name) / 'library')
        finally:
            del os.environ['FORMA_FAKE_PRINTERS']
        hub = app.extensions['camera_hub']
        self.assertTrue(hub.fake)
        client, h = app.test_client(), {'X-Forma-Request': '1'}
        body = {'name': 'P1S', 'width': 1, 'depth': 1, 'height': 1, 'conn_kind': 'bambu', 'conn_enabled': True}
        body.update(host='192.0.2.5', serial='SER123', access_code=CODE)
        id = client.post('/api/printers', json=body, headers=h).json['id']
        unconnected = client.post('/api/printers', json={'name': 'U1', 'width': 1, 'depth': 1, 'height': 1}, headers=h)
        hub.max_viewers = 4
        threads = server_threads(hub.max_viewers)
        server = create_server(app, host='127.0.0.1', port=0, threads=threads)
        port = server.effective_port
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        streams = []
        try:

            def get(path):
                conn = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
                conn.request('GET', path)
                return conn, conn.getresponse()

            conn, r = get('/api/printers/' + id + '/camera.jpg')
            self.assertEqual((r.status, r.getheader('Content-Type')), (200, 'image/jpeg'))
            self.assertTrue(r.read().startswith(b'\xff\xd8'))
            conn.close()
            conn, r = get('/api/printers/' + unconnected.json['id'] + '/camera.jpg')
            self.assertEqual(r.status, 404)
            conn.close()
            # This sample camera only has pictures; asking for video says so at once.
            conn, r = get('/api/printers/' + id + '/camera/video')
            self.assertEqual(r.status, 409)
            conn.close()
            # One with video: nothing yet, then the video, then only what is new.
            real, answers = hub.video, []
            hub.video = lambda row, kind, session, after: answers.append((session, after)) or found
            for found, path, status, asked in (
                (('', 0, b'', False), '', 204, ('', 0)),
                (('s1', 7, b'abc', False), '?session=s1&after=4', 200, ('s1', 4)),
                (('s1', 7, b'abc', False), '?session=s1&after=-4', 200, ('s1', 0)),
            ):
                conn, r = get('/api/printers/' + id + '/camera/video' + path)
                self.assertEqual((r.status, answers[-1]), (status, asked))
                if status == 200:
                    self.assertEqual((r.getheader('X-Forma-Session'), r.getheader('X-Forma-Last')), ('s1', '7'))
                    self.assertEqual((r.getheader('Content-Type'), r.read()), ('video/mp4', b'abc'))
                conn.close()
            hub.video = real
            for _ in range(4):
                conn, r = get('/api/printers/' + id + '/camera.mjpeg')
                self.assertEqual(r.status, 200)
                self.assertTrue(r.getheader('Content-Type').startswith('multipart/x-mixed-replace; boundary='))
                self.assertEqual(r.readline(), b'--formaframe\r\n')
                streams.append(conn)
            conn, r = get('/api/printers/' + id + '/camera.mjpeg')
            self.assertEqual(r.status, 429)
            conn.close()
            # With every live view open, ordinary requests are still answered at once.
            for path in ('/health', '/api/printers', '/api/models', '/api/printers/' + id + '/camera.jpg'):
                started = time.monotonic()
                conn, r = get(path)
                r.read()
                conn.close()
                self.assertEqual(r.status, 200, path)
                self.assertLess(time.monotonic() - started, 2, path)
            # Leaving frees the slots.
            for conn in streams:
                conn.close()
            streams = []
            deadline = time.time() + 15
            while hub.viewers and time.time() < deadline:
                time.sleep(0.1)
            self.assertEqual(hub.viewers, 0)
        finally:
            for conn in streams:
                conn.close()
            server.close()
            hub.stop()
            app.extensions['source_imports'].executor.shutdown(wait=True)
            app.extensions['makerworld_bridge'].photo_jobs.shutdown(wait=True)
            temp.cleanup()


if __name__ == '__main__':
    unittest.main()
