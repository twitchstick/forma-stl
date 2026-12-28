"""Stand-in cameras for tests and previews: a small moving picture as H.264, served like the printers do."""

import base64
import socket
import struct
import threading
import time
from fractions import Fraction

try:
    from test_printer_status import make_tls_context
except ImportError:  # run as tests.<module> from the repository root
    from tests.test_printer_status import make_tls_context


def h264_pictures(count=60, width=320, height=180, fps=30, every=30):
    """[(bytes, is a keyframe)], start codes included, like a camera's encoder makes them."""
    import av
    import numpy

    codec = av.CodecContext.create('libx264', 'w')
    codec.width, codec.height, codec.pix_fmt = width, height, 'yuv420p'
    codec.framerate, codec.time_base = fps, Fraction(1, fps)
    codec.options = {'preset': 'veryfast', 'tune': 'zerolatency', 'x264-params': f'keyint={every}:scenecut=0:bframes=0'}
    found = []
    y, x = numpy.mgrid[0:height, 0:width]
    for n in range(count + 1):
        picture = numpy.zeros((height, width, 3), 'uint8')
        picture[..., 0] = x * 90 // width + 30
        picture[..., 1] = y * 90 // height + 60
        picture[..., 2] = 110
        # One sweep per run of pictures, so the sample can repeat without a jump.
        left = round((width - width // 8) * abs(1 - 2 * (n % count) / count))
        picture[height // 3 : 2 * height // 3, left : left + width // 8] = (255, 190, 90)
        frame = av.VideoFrame.from_ndarray(picture, format='rgb24').reformat(format='yuv420p') if n < count else None
        if frame:
            frame.pts = n
        found += [(bytes(packet), packet.is_keyframe) for packet in codec.encode(frame)]
    return found


def units(data):
    return [u for u in data.replace(b'\0\0\0\1', b'\0\0\1').split(b'\0\0\1') if u]


class RtspCamera:
    """A TLS RTSP server like the one in an H2D, playing `pictures` over and over at `fps`."""

    def __init__(self, code, pictures, fps=30, port=0, hiccup=None):
        self.code, self.pictures, self.fps = code, pictures, fps
        self.hiccup = hiccup or (lambda n: 0)
        self.opened = 0
        self.context = make_tls_context()
        self.server = socket.create_server(('127.0.0.1', port))
        self.port = self.server.getsockname()[1]
        self.stopped = threading.Event()
        threading.Thread(target=self.accept, daemon=True).start()

    def close(self):
        self.stopped.set()
        self.server.close()

    def accept(self):
        while not self.stopped.is_set():
            try:
                raw, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(raw,), daemon=True).start()

    def serve(self, raw):
        try:
            with self.context.wrap_socket(raw, server_side=True) as s:
                waiting = b''
                while True:
                    while b'\r\n\r\n' not in waiting:
                        piece = s.recv(4096)
                        if not piece:
                            return
                        waiting += piece
                    head, waiting = waiting.split(b'\r\n\r\n', 1)
                    lines = head.decode().split('\r\n')
                    method, sequence = lines[0].split()[0], next(x for x in lines if x.lower().startswith('cseq'))
                    login = base64.b64encode(f'bblp:{self.code}'.encode()).decode()
                    if method != 'OPTIONS' and login not in head.decode():
                        s.sendall(
                            f'RTSP/1.0 401 Unauthorized\r\n{sequence}\r\nWWW-Authenticate: Basic realm="x"\r\n\r\n'.encode()
                        )
                        continue
                    extra, body = '', ''
                    if method == 'OPTIONS':
                        extra = 'Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN\r\n'
                    elif method == 'DESCRIBE':
                        body = (
                            'v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=x\r\nc=IN IP4 0.0.0.0\r\nt=0 0\r\nm=video 0 RTP/AVP 96\r\n'
                            'a=rtpmap:96 H264/90000\r\na=fmtp:96 packetization-mode=1\r\na=control:track1\r\n'
                        )
                        extra = f'Content-Type: application/sdp\r\nContent-Length: {len(body)}\r\n'
                    elif method == 'SETUP':
                        extra = 'Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\nSession: 1\r\n'
                    s.sendall(f'RTSP/1.0 200 OK\r\n{sequence}\r\n{extra}\r\n{body}'.encode())
                    if method == 'PLAY':
                        self.opened += 1
                        return self.play(s)
        except OSError:
            pass

    def play(self, s):
        number, n, began = 0, 0, time.monotonic()
        while not self.stopped.is_set():
            stamp = (1000 + n * 90000 // self.fps) & 0xFFFFFFFF
            found = units(self.pictures[n % len(self.pictures)][0])
            out = b''
            for i, unit in enumerate(found):
                parts = [unit]
                if len(unit) > 1300:
                    chunks = [unit[at : at + 1300] for at in range(1, len(unit), 1300)]
                    parts = [
                        bytes([unit[0] & 0x60 | 28, (k == 0) << 7 | (k == len(chunks) - 1) << 6 | unit[0] & 31]) + c
                        for k, c in enumerate(chunks)
                    ]
                for k, part in enumerate(parts):
                    last = i == len(found) - 1 and k == len(parts) - 1
                    rtp = struct.pack('>BBHII', 0x80, 96 | last << 7, number & 0xFFFF, stamp, 7) + part
                    out += b'$\0' + struct.pack('>H', len(rtp)) + rtp
                    number += 1
            s.sendall(out)
            n += 1
            wait = began + n / self.fps + self.hiccup(n) - time.monotonic()
            if wait > 0:
                time.sleep(wait)
