"""Read-only printer cameras, shared by every viewer.

P1/A1-series printers stream JPEG pictures over TLS on port 6000 after an
80-byte login packet. H2D, H2S and X1 printers serve RTSPS on port 322, read
here with PyAV (FFmpeg linked into the Python package, with TLS), so the access
code never appears on a command line. Their video goes to browsers as it is; see
printer_video. The Snapmaker U1 serves single pictures over HTTP, and video too on
community firmware; see moonraker_source.

One upstream per printer is opened on demand and closed about 30 seconds after
the last viewer leaves. Error messages are written here and never include the
access code or a URL containing it.
"""

import logging
import os
import re
import socket
import ssl
import struct
import threading
import time

from printer_moonraker import KeyRefused, Moonraker, NotFound, Unreachable
from printer_status import RTSP_PRESETS
from printer_video import VideoBuffer, read_video

log = logging.getLogger('forma.cameras')

JPEG_PORT = 6000
RTSP_PORT = 322
USERNAME = 'bblp'
MAX_FRAME = 4 * 1024 * 1024
IDLE_STOP = 30  # seconds an unwatched camera stays open
FPS = 6  # still pictures per second decoded from a video stream, while somebody wants them
MAX_WIDTH = 1280
MAX_VIEWERS = max(1, int(os.environ.get('FORMA_CAMERA_VIEWERS', '6')))
MAX_STREAM_SECONDS = 30 * 60  # long streams end; the page reconnects
BOUNDARY = 'formaframe'
WAKE_EVERY = 10  # seconds between requests to keep a U1's camera pictures coming
WAKE_GIVE_UP = 15  # seconds without a new picture before a U1's camera counts as unavailable


class CameraError(Exception):
    """A camera problem described for the person using Forma (no secrets)."""


def auth_packet(code, username=USERNAME):
    """The 80-byte login for the port 6000 JPEG stream."""
    user, secret = username.encode('ascii'), code.encode('ascii')
    if len(user) > 32 or len(secret) > 32:
        raise CameraError('The access code is too long for the camera login.')
    return struct.pack('<IIII', 0x40, 0x3000, 0, 0) + user.ljust(32, b'\0') + secret.ljust(32, b'\0')


def read_exact(sock, size):
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise CameraError('The camera closed the connection.')
        data += chunk
    return bytes(data)


def read_frame(sock):
    """One JPEG: a 16-byte header whose first four bytes are the little-endian length, then the picture."""
    header = read_exact(sock, 16)
    length = int.from_bytes(header[:4], 'little')
    if not 0 < length <= MAX_FRAME:
        raise CameraError('The camera sent an unexpected picture size.')
    frame = read_exact(sock, length)
    if not (frame.startswith(b'\xff\xd8') and frame.endswith(b'\xff\xd9')):
        raise CameraError('The camera sent something that is not a JPEG picture.')
    return frame


def tls_context():
    # Printer certificates are self-signed: always encrypted, never verifiable.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def jpeg_source(host, code, stop, port=JPEG_PORT):
    """Yield JPEG pictures from a P1/A1-series camera."""
    try:
        raw = socket.create_connection((host, port), timeout=8)
    except OSError as exc:
        raise CameraError('Can’t reach the camera on port ' + str(port) + ' (' + type(exc).__name__ + ').') from None
    try:
        sock = tls_context().wrap_socket(raw, server_hostname=None)
    except (OSError, ssl.SSLError):
        raw.close()
        raise CameraError('The camera’s secure connection failed.') from None
    try:
        sock.settimeout(12)
        sock.sendall(auth_packet(code))
        while not stop.is_set():
            try:
                yield read_frame(sock)
            except socket.timeout:
                raise CameraError('The camera stopped sending pictures. Check the access code.') from None
            except (OSError, ssl.SSLError):
                raise CameraError('The camera connection dropped.') from None
    finally:
        sock.close()


def open_video(*args, **kwargs):
    try:
        import av
    except ImportError:
        raise CameraError('Camera streaming needs the PyAV package.') from None
    return av.open(*args, **kwargs)


def rtsp_source(host, code, stop, port=RTSP_PORT, fps=FPS, max_width=MAX_WIDTH, video=None):
    """Read an RTSPS camera (H2D, H2S, X1) into `video`. Yields JPEG pictures while they are
    wanted, scaled and rate-limited, and None otherwise."""
    if video is None:
        video = VideoBuffer()
        video.pictures_until = float('inf')
    url = 'rtsps://' + USERNAME + ':' + code + '@' + host + ':' + str(port) + '/streaming/live/1'
    try:
        container = open_video(
            url,
            options={'rtsp_transport': 'tcp', 'timeout': '8000000', 'tls_verify': '0', 'analyzeduration': '2000000'},
            timeout=(10, 10),
        )
    except CameraError:
        raise
    except Exception as exc:
        # FFmpeg error text repeats the URL, which holds the access code: never pass it on.
        if 'Unauthorized' in str(exc) or '401' in str(exc):
            raise CameraError('The camera refused the access code.') from None
        raise CameraError('Can’t open the camera stream on port ' + str(port) + '.') from None
    del url
    try:
        yield from read_video(container, video, stop, fps, max_width)
    except Exception:
        raise CameraError('The camera stream stopped.') from None
    finally:
        try:
            container.close()
        except Exception:
            pass


def moonraker_video(client, place, video, stop):
    """The H.264 stream community firmware serves beside its snapshot, if it is there."""
    path, port = place
    reply = client.open_stream(re.sub(r'snapshot\.jpg$', 'stream.h264', path), port)
    if not reply:
        return
    with reply:
        try:
            container = open_video(reply, format='h264', options={'analyzeduration': '2000000'})
        except Exception:
            return
        try:
            yield from read_video(container, video, stop, FPS, MAX_WIDTH, timed=False)
        except Exception as exc:
            log.warning('U1 video stopped (%s)', type(exc).__name__)
        finally:
            container.close()


def moonraker_source(client, stop, pause=1.0, video=None):
    """Read a Snapmaker U1's camera. Yields JPEG pictures, or None while video is enough.

    Community firmware offers video and a ready-made snapshot. Factory firmware only has a
    picture file that its camera service renews for a while after being asked to.
    """
    try:
        place = client.camera_path()
        if place and video and place[0].endswith('/snapshot.jpg'):
            played = False
            for frame in moonraker_video(client, place, video, stop):
                played = True
                yield frame
            if played:
                raise CameraError('The camera stream stopped.')
        if video:
            video.unsupported = True
        while place and not stop.is_set():
            frame = client.picture(*place)
            if not frame:
                raise CameraError('The camera sent something that is not a picture.')
            yield frame
            stop.wait(pause / 5)
        asked, changed = float('-inf'), time.monotonic()
        last, first = None, True
        while not stop.is_set():
            now = time.monotonic()
            if first:
                # A picture left over from an earlier print must not pass for a live one.
                last, first = monitor_picture(client), False
            if now - asked >= WAKE_EVERY:
                asked = now
                client.wake_camera()
            stop.wait(pause)
            frame = monitor_picture(client)
            if frame and frame != last:
                last, changed = frame, time.monotonic()
                yield frame
            elif time.monotonic() - changed > WAKE_GIVE_UP:
                raise CameraError('The printer is not sending new camera pictures.')
    except Unreachable as exc:
        raise CameraError(str(exc)) from None


def monitor_picture(client):
    try:
        return client.picture('/server/files/camera/monitor.jpg', client.port or client.ports[0])
    except KeyRefused:
        raise
    except NotFound:
        return None  # No picture has been taken yet.


def fake_source(label):
    def source(stop):
        from printer_fixtures import camera_frame

        while not stop.is_set():
            yield camera_frame(label)
            stop.wait(0.5)

    return source


class CameraStream:
    """One printer's camera: a background reader and the latest picture."""

    def __init__(self, key, source, idle_stop=IDLE_STOP, clock=time.monotonic):
        self.key = key
        self.source = source  # callable(stop_event) -> iterator of JPEG bytes, or None for "still going"
        self.video = getattr(source, 'video', None)  # a VideoBuffer it fills, if the camera may send video
        self.idle_stop = idle_stop
        self.clock = clock
        self.cond = threading.Condition()
        self.frame = None
        self.frame_at = 0.0
        self.seq = 0
        self.error = ''
        self.viewers = 0
        self.last_used = clock()
        self.started_at = 0.0
        self.stop_event = threading.Event()
        self.thread = None
        self.upstreams = 0  # how many times the camera was opened (tests)

    @property
    def running(self):
        return bool(self.thread and self.thread.is_alive())

    def touch(self):
        with self.cond:
            self.last_used = self.clock()
            if not self.running and not self.stop_event.is_set():
                self.started_at, self.error = self.clock(), ''
                self.thread = threading.Thread(target=self.run, name='forma-camera', daemon=True)
                self.thread.start()

    def idle(self):
        return self.viewers == 0 and self.clock() - self.last_used > self.idle_stop

    def run(self):
        delay = 2
        while not self.stop_event.is_set():
            with self.cond:
                if self.idle():
                    break
                self.upstreams += 1
            try:
                for frame in self.source(self.stop_event):
                    with self.cond:
                        self.error = ''
                        if frame is not None:
                            self.frame, self.frame_at = frame, self.clock()
                            self.seq += 1
                            self.cond.notify_all()
                        if self.idle():
                            break
                    delay = 2
                    if self.stop_event.is_set():
                        break
                else:
                    with self.cond:
                        self.error = self.error or 'The camera stopped sending pictures.'
            except CameraError as exc:
                with self.cond:
                    self.error = str(exc)
                    self.cond.notify_all()
            except Exception as exc:
                log.warning('Camera reader failed (%s)', type(exc).__name__)
                with self.cond:
                    self.error = 'The camera stopped unexpectedly.'
                    self.cond.notify_all()
            with self.cond:
                if self.idle():
                    break
            self.stop_event.wait(delay)
            delay = min(delay * 2, 30)
        with self.cond:
            self.thread = None
            self.cond.notify_all()

    def stop(self):
        self.stop_event.set()
        with self.cond:
            self.cond.notify_all()

    def wait_frame(self, after, timeout):
        """The next picture newer than seq `after`, or None after timeout."""
        if self.video:
            self.video.want_pictures()
        deadline = self.clock() + timeout
        with self.cond:
            while self.seq <= after and not self.stop_event.is_set():
                remaining = deadline - self.clock()
                if remaining <= 0:
                    return None
                self.cond.wait(remaining)
            return (self.seq, self.frame) if self.seq > after else None


class CameraHub:
    """All printer cameras, with a cap on simultaneous live viewers."""

    def __init__(self, fake=None, max_viewers=MAX_VIEWERS, idle_stop=IDLE_STOP, source_factory=None):
        self.fake = os.environ.get('FORMA_FAKE_PRINTERS') == '1' if fake is None else fake
        self.max_viewers = max_viewers
        self.idle_stop = idle_stop
        self.source_factory = source_factory or self.default_source
        self.streams = {}
        self.viewers = 0
        self.lock = threading.Lock()

    def default_source(self, row, kind):
        if self.fake:
            return fake_source(row['name'] + ' · test picture')
        host, code = row['host'], row['access_code']
        if kind == 'jpeg':
            return lambda stop: jpeg_source(host, code, stop)
        video = VideoBuffer()

        def source(stop):
            if kind == 'moonraker':
                return moonraker_source(Moonraker(host, code), stop, video=video)
            return rtsp_source(host, code, stop, video=video)

        source.video = video
        return source

    @staticmethod
    def kind_for(row, reported=None):
        if row.get('conn_kind') == 'moonraker':
            return 'moonraker'
        if reported in ('rtsp', 'jpeg'):
            return reported
        return 'rtsp' if (row.get('preset') or '').lower() in RTSP_PRESETS else 'jpeg'

    def stream(self, row, reported=None):
        kind = self.kind_for(row, reported)
        key = (row['host'], row['access_code'], kind)
        with self.lock:
            current = self.streams.get(row['id'])
            if current and current.key != key:
                current.stop()
                current = None
            if not current:
                current = CameraStream(key, self.source_factory(row, kind), self.idle_stop)
                self.streams[row['id']] = current
        return current

    def forget(self, keep_ids):
        with self.lock:
            for id in list(self.streams):
                if id not in keep_ids:
                    self.streams.pop(id).stop()

    def stop(self):
        self.forget(())

    def snapshot(self, row, reported=None, wait=10, fresh=10):
        """The latest picture (waiting for one if the camera was closed), or raise CameraError."""
        stream = self.stream(row, reported)
        stream.touch()
        if stream.video:
            stream.video.want_pictures()
            fresh = min(fresh, 2)  # Pictures are only made while wanted, so an older one is left over.
        with stream.cond:
            # Only a picture from the camera's current session counts as the latest.
            if stream.frame and stream.frame_at >= stream.started_at and stream.clock() - stream.frame_at < fresh:
                return stream.frame
            seq = stream.seq
        got = stream.wait_frame(seq, wait)
        if got:
            return got[1]
        raise CameraError(stream.error or 'The camera did not send a picture in time.')

    def video(self, row, reported=None, session='', after=0):
        """Video this viewer has not seen yet, as VideoBuffer.read() gives it, or None if the
        camera only sends pictures. Never waits: the browser asks again shortly."""
        stream = self.stream(row, reported)
        if not stream.video or stream.video.unsupported:
            return None
        stream.touch()
        found = stream.video.read(session, after)
        if not found[2] and stream.error:
            raise CameraError(stream.error)
        return found

    def acquire(self):
        with self.lock:
            if self.viewers >= self.max_viewers:
                return False
            self.viewers += 1
            return True

    def release(self):
        with self.lock:
            self.viewers = max(0, self.viewers - 1)

    def mjpeg(self, row, reported=None, max_seconds=MAX_STREAM_SECONDS, wait=5):
        """multipart/x-mixed-replace body. Call acquire() first; the slot is released when the viewer leaves."""
        stream = self.stream(row, reported)
        with stream.cond:
            stream.viewers += 1
        stream.touch()
        return MjpegBody(self, stream, max_seconds, wait)


class MjpegBody:
    """Iterable response body. close() (called by the server when the viewer leaves) frees the slot,
    even if the body was never iterated."""

    def __init__(self, hub, stream, max_seconds, wait):
        self.hub, self.stream, self.max_seconds, self.wait = hub, stream, max_seconds, wait
        self.closed = False
        self.lock = threading.Lock()

    def __iter__(self):
        stream, wait = self.stream, self.wait
        started = time.monotonic()
        seq, quiet = 0, 0.0
        while not self.closed and time.monotonic() - started < self.max_seconds:
            got = stream.wait_frame(seq, wait)
            if got:
                seq, frame = got
                quiet = 0.0
            else:
                quiet += wait
                if stream.stop_event.is_set() or quiet >= 30:
                    return
                # Repeat the last picture so a viewer who left is noticed and their thread freed.
                frame = stream.frame
                if frame is None:
                    continue
            yield (
                b'--'
                + BOUNDARY.encode()
                + b'\r\nContent-Type: image/jpeg\r\nContent-Length: '
                + str(len(frame)).encode()
                + b'\r\n\r\n'
                + frame
                + b'\r\n'
            )

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
        with self.stream.cond:
            self.stream.viewers -= 1
            self.stream.last_used = self.stream.clock()
        self.hub.release()
