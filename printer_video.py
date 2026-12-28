"""Live video from printer cameras, passed on without re-encoding.

Cameras that send H.264 (H2D, H2S and X1 over RTSPS, and a U1 on community firmware) are
already sending what a browser can play. Each picture is wrapped in a small piece of MP4 and
kept for a few seconds. Browsers ask for the pieces they have not seen, a few times a second,
and play them back at the camera's own pace. Asking is quick, so watching holds no server
thread and none of the browser's few connections.

Still pictures (snapshots, print history, alerts) are decoded from the same connection, and
only while somebody wants them.
"""

import collections
import io
import re
import secrets
import struct
import threading
import time

TIMESCALE = 90000
MAX_BYTES = 16 * 1024 * 1024  # video kept per camera
KEEP_SECONDS = 4  # at least this much is kept, back to a picture that can be shown on its own
PICTURES_FOR = 15  # seconds of decoding after somebody asked for a still picture

# ---------- MP4 ----------


def box(name, *parts):
    body = b''.join(parts)
    return struct.pack('>I', 8 + len(body)) + name + body


def full_box(name, version, flags, *parts):
    return box(name, struct.pack('>I', version << 24 | flags), *parts)


def nal_units(data):
    """The units of one H.264 picture, whose parts are separated by start codes."""
    return [unit for unit in re.split(rb'\x00*\x00\x00\x01', data) if unit]


def codec_name(sps):
    return 'avc1.' + sps[1:4].hex()


def mp4_header(sps, pps, width, height):
    matrix = struct.pack('>9I', 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
    avcc = b'\x01' + sps[1:4] + b'\xff\xe1' + struct.pack('>H', len(sps)) + sps
    avcc += b'\x01' + struct.pack('>H', len(pps)) + pps
    if sps[1] in (100, 110, 122, 144):
        avcc += b'\xfd\xf8\xf8\x00'  # 4:2:0, 8 bits: what these cameras send
    picture = b'\0' * 6 + struct.pack('>H', 1) + b'\0' * 16 + struct.pack('>HH', width, height)
    picture += struct.pack('>IIIH', 0x480000, 0x480000, 0, 1) + b'\0' * 32 + struct.pack('>Hh', 24, -1)
    table = box(
        b'stbl',
        full_box(b'stsd', 0, 0, struct.pack('>I', 1), box(b'avc1', picture, box(b'avcC', avcc))),
        full_box(b'stts', 0, 0, b'\0' * 4),
        full_box(b'stsc', 0, 0, b'\0' * 4),
        full_box(b'stsz', 0, 0, b'\0' * 8),
        full_box(b'stco', 0, 0, b'\0' * 4),
    )
    source = box(b'dinf', full_box(b'dref', 0, 0, struct.pack('>I', 1), full_box(b'url ', 0, 1)))
    media = box(
        b'mdia',
        full_box(b'mdhd', 0, 0, struct.pack('>IIIIHH', 0, 0, TIMESCALE, 0, 0x55C4, 0)),
        full_box(b'hdlr', 0, 0, b'\0' * 4, b'vide', b'\0' * 12, b'Camera\0'),
        box(b'minf', full_box(b'vmhd', 0, 1, b'\0' * 8), source, table),
    )
    track = full_box(
        b'tkhd',
        0,
        3,
        struct.pack('>IIIII', 0, 0, 1, 0, 0),
        b'\0' * 16,
        matrix,
        struct.pack('>II', width << 16, height << 16),
    )
    movie = full_box(
        b'mvhd',
        0,
        0,
        struct.pack('>IIIIIH', 0, 0, TIMESCALE, 0, 0x10000, 0x100),
        b'\0' * 10,
        matrix,
        b'\0' * 24,
        struct.pack('>I', 2),
    )
    pieces = box(b'mvex', full_box(b'trex', 0, 0, struct.pack('>IIIII', 1, 1, 0, 0, 0)))
    return box(b'ftyp', b'iso5', struct.pack('>I', 512), b'iso5iso6mp41') + box(
        b'moov', movie, box(b'trak', track, media), pieces
    )


def mp4_piece(number, start, duration, key, units):
    """One picture, as a piece of MP4 the browser can add to what it has."""
    data = b''.join(struct.pack('>I', len(unit)) + unit for unit in units)
    flags = 0x02000000 if key else 0x01010000

    def head(offset):
        return box(
            b'moof',
            full_box(b'mfhd', 0, 0, struct.pack('>I', number)),
            box(
                b'traf',
                full_box(b'tfhd', 0, 0x020000, struct.pack('>I', 1)),
                full_box(b'tfdt', 1, 0, struct.pack('>Q', start)),
                full_box(b'trun', 0, 0x000701, struct.pack('>IIIII', 1, offset, duration, len(data), flags)),
            ),
        )

    return head(len(head(0)) + 8) + box(b'mdat', data)


# ---------- Timing ----------


class Pace:
    """When each picture should be shown, in 1/90000 s.

    The camera's own times are used while they keep up with the clock. Otherwise pictures are
    spread evenly at the rate they arrive, so uneven network delivery does not show as stutter.
    """

    SETTLE = 5  # seconds; a camera that has just been opened delivers in bursts

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.shown = None  # seconds
        self.began = self.arrived = self.stamp = self.off_since = None
        self.gap = 1 / 30
        self.settled, self.trusted = False, True

    def next(self, stamp=None):
        now = self.clock()
        if self.shown is None:
            self.shown, self.began, self.arrived, self.stamp = 0.0, now, now, stamp
            return 0
        self.gap += (min(max(now - self.arrived, 0.001), 1.0) - self.gap) * 0.05
        self.arrived = now
        if not self.settled and now - self.began > self.SETTLE:
            self.settled, self.began = True, now - self.shown
        behind = (now - self.began) - self.shown
        step = stamp - self.stamp if self.trusted and None not in (stamp, self.stamp) else None
        self.stamp = stamp
        if step is None or not 0 < step <= 2:
            step = max(0.001, behind if behind > 2 else self.gap + behind * 0.05)
        elif self.settled and abs(behind) > 2:
            # A short hold-up sorts itself out; times that stay wrong are not worth following.
            self.off_since = self.off_since or now
            self.trusted = now - self.off_since < 5
        else:
            self.off_since = None
        self.shown += step
        return round(self.shown * TIMESCALE)


# ---------- Pieces waiting to be collected ----------


class VideoBuffer:
    """The last few seconds of one camera's video, and whether still pictures are wanted."""

    def __init__(self, clock=time.monotonic, max_bytes=MAX_BYTES):
        self.clock, self.max_bytes = clock, max_bytes
        self.lock = threading.Lock()
        self.unsupported = False  # True once the camera turned out to have no H.264 video
        self.pictures_until = float('-inf')
        self.clear()

    def clear(self):
        with self.lock:
            self.session, self.header, self.codec = '', b'', ''
            self.pieces, self.size, self.last = collections.deque(), 0, 0
            self.sps = self.pps = self.held = None
            self.pace = Pace(self.clock)

    def want_pictures(self):
        self.pictures_until = self.clock() + PICTURES_FOR

    @property
    def pictures_wanted(self):
        return self.clock() < self.pictures_until

    def add(self, data, stamp, width, height):
        """One picture as the camera sent it. Nothing is kept until one that can start a video."""
        units = nal_units(data)
        kinds = [unit[0] & 31 for unit in units]
        sps = next((u for u, k in zip(units, kinds) if k == 7), None)
        pps = next((u for u, k in zip(units, kinds) if k == 8), None)
        key = 5 in kinds
        if (sps and self.sps and sps != self.sps) or (pps and self.pps and pps != self.pps):
            self.clear()  # The picture changed shape: browsers have to start over.
        self.sps, self.pps = sps or self.sps, pps or self.pps
        units = [unit for unit, kind in zip(units, kinds) if kind not in (7, 8, 9)]
        if not units or not self.sps or len(self.sps) < 4 or not self.pps or not width or not height:
            return
        if not self.header and not key:
            return
        start = self.pace.next(stamp)
        with self.lock:
            if not self.header:
                self.codec = codec_name(self.sps)
                self.header = mp4_header(self.sps, self.pps, width, height)
                self.session = secrets.token_hex(6)
            held, self.held = self.held, (start, key, units)
            if held:  # Its length is known now that the next one is here.
                self.keep(held, start)

    def keep(self, held, end):
        start, key, units = held
        self.last += 1
        piece = mp4_piece(self.last, start, max(1, end - start), key, units)
        self.pieces.append((self.last, start, key, piece))
        self.size += len(piece)
        # Drop whole runs, so what is left starts with a picture that can be shown on its own.
        old = end - KEEP_SECONDS * TIMESCALE
        while True:
            later = next((p for i, p in enumerate(self.pieces) if i and p[2]), None)
            if not later or later[1] > old:
                break
            while self.pieces[0] is not later:
                self.size -= len(self.pieces.popleft()[3])
        while self.size > self.max_bytes:
            self.size -= len(self.pieces.popleft()[3])

    def read(self, session='', after=0):
        """(session, last piece, bytes, whether the bytes begin a new video)."""
        with self.lock:
            if not self.pieces:
                return self.session, after, b'', False
            if session == self.session and self.pieces[0][0] <= after + 1:
                fresh = [p[3] for p in self.pieces if p[0] > after]
                return self.session, self.last, b''.join(fresh), False
            # New here, or too far behind: begin at the latest picture that stands on its own.
            begin = next((p[0] for p in reversed(self.pieces) if p[2]), None)
            if begin is None:
                return self.session, after, b'', False
            fresh = [p[3] for p in self.pieces if p[0] >= begin]
            return self.session, self.last, self.header + b''.join(fresh), True


# ---------- Reading a camera ----------


class Pictures:
    """Still pictures from the packets of a video stream, decoded only while they are wanted."""

    def __init__(self, stream, fps, max_width):
        self.codec, self.fps, self.max_width = stream.codec_context, fps, max_width
        self.codec.thread_type = 'SLICE'  # no pictures held back, and less memory
        self.run, self.size, self.decoding, self.last = [], 0, False, float('-inf')

    def take(self, packet, wanted):
        """A JPEG picture, or None."""
        if packet.is_keyframe:
            self.run, self.size = [], 0
        if packet.is_keyframe or self.run:
            self.run.append(packet)
            self.size += packet.size
        if self.size > MAX_BYTES:
            self.run, self.size = [], 0
        if not wanted:
            self.decoding = False
            return None
        if self.decoding:
            packets = [packet]
        elif self.run:
            self.codec.flush_buffers()
            packets, self.decoding = list(self.run), True
        else:
            return None
        frame = None
        for item in packets:
            for frame in self.codec.decode(item):
                pass
        now = time.monotonic()
        if frame is None or now - self.last < 1 / self.fps:
            return None
        self.last = now
        return self.jpeg(frame)

    def jpeg(self, frame):
        width, height = frame.width, frame.height
        if width > self.max_width:
            width, height = self.max_width, max(2, round(height * self.max_width / width / 2) * 2)
        out = io.BytesIO()
        frame.to_image(width=width, height=height).save(out, 'JPEG', quality=75)
        return out.getvalue()


def read_video(container, video, stop, fps, max_width, timed=True):
    """Fill `video` from an open camera. Yields a JPEG when one is wanted, otherwise None.

    `timed` says whether the stream carries real times of its own.
    """
    stream = container.streams.video[0]
    video.clear()
    video.unsupported = stream.codec_context.name != 'h264'
    pictures = Pictures(stream, fps, max_width)
    setup = stream.codec_context.extradata or b''
    try:
        for packet in container.demux(stream):
            if stop.is_set():
                return
            if not packet.size:
                continue
            if not video.unsupported:
                data = bytes(packet)
                if setup.startswith((b'\0\0\1', b'\0\0\0\1')):
                    # Some cameras send the stream's settings only once, up front.
                    data, setup = setup + data, b''
                stamp = float(packet.pts * packet.time_base) if timed and packet.pts is not None else None
                size = stream.codec_context
                video.add(data, stamp, size.width, size.height)
            yield pictures.take(packet, video.unsupported or video.pictures_wanted)
    finally:
        video.clear()
