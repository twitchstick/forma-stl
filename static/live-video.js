'use strict';
// Plays a printer camera's own video in a <video> element.
// The server hands over the pieces that arrived since the last question. A short reserve of
// video covers uneven network delivery, and the playing speed is nudged by a few percent to
// keep that reserve steady, so nothing has to stop and catch up.
class LiveVideo {
  static ASK_EVERY = 250; // milliseconds between questions
  static RESERVE = 0.7; // seconds of video kept ahead at first
  static MOST_RESERVE = 3; // ...and at most, on a connection that keeps running dry
  static START_WITHIN = 20; // seconds before trying pictures instead
  static source() {
    // iPhones only have the managed kind.
    return window.ManagedMediaSource || window.MediaSource;
  }
  static supported() {
    return Boolean(LiveVideo.source()?.isTypeSupported?.('video/mp4; codecs="avc1.640028"'));
  }
  // onPlaying: the first picture is on screen. onPictures: this camera or browser cannot do
  // video, so show pictures (true: it is the camera). onProblem(message): the camera cannot be reached right now.
  constructor(video, url, { onPlaying, onPictures, onProblem }) {
    Object.assign(this, { video, url, onPlaying, onPictures, onProblem });
    this.session = '';
    this.last = 0;
    this.queue = [];
    this.failures = 0;
    this.reserve = LiveVideo.RESERVE;
    this.began = Date.now();
    this.stopped = this.playing = false;
    this.request = new AbortController();
    this.listeners = { waiting: () => this.ranDry(), playing: () => this.shown(), error: () => this.restart() };
    for (const [name, run] of Object.entries(this.listeners)) video.addEventListener(name, run);
    video.muted = true;
    video.playsInline = true;
    video.disableRemotePlayback = true;
    this.ask();
  }
  stop() {
    if (this.stopped) return;
    this.stopped = true;
    clearTimeout(this.timer);
    this.request.abort();
    for (const [name, run] of Object.entries(this.listeners)) this.video.removeEventListener(name, run);
    this.release();
  }
  release() {
    if (this.address) {
      this.video.removeAttribute('src');
      this.video.load();
      URL.revokeObjectURL(this.address);
    }
    this.address = this.media = this.buffer = null;
    this.queue = [];
  }
  // Begin again at the newest video, keeping what was learned about the connection.
  restart() {
    if (this.stopped) return;
    this.release();
    this.session = '';
    this.last = 0;
    if (++this.failures > 5) this.finish(this.onPictures);
  }
  finish(tell, ...details) {
    if (this.stopped) return;
    this.stop();
    tell(...details);
  }
  async ask() {
    let pause = LiveVideo.ASK_EVERY;
    try {
      const reply = await fetch(`${this.url}?session=${this.session}&after=${this.last}`, {
        signal: this.request.signal,
      });
      if (this.stopped) return;
      if (reply.status === 409) return this.finish(this.onPictures, true);
      if (!reply.ok) {
        const { error } = await reply.json().catch(() => ({}));
        return this.finish(this.onProblem, error || 'The camera is not available right now.');
      }
      if (reply.status === 200) {
        const codec = reply.headers.get('X-Forma-Codec'),
          session = reply.headers.get('X-Forma-Session'),
          last = Number(reply.headers.get('X-Forma-Last')),
          data = await reply.arrayBuffer();
        if (this.stopped) return;
        if (codec && !this.open(codec, session)) return this.finish(this.onPictures);
        this.session = session;
        this.last = last;
        this.queue.push(data);
        this.feed();
      }
      this.missed = 0;
    } catch (error) {
      if (this.stopped) return;
      // The server may be restarting, or the network gone for a moment.
      this.missed = (this.missed || 0) + 1;
      if (this.missed > 5) return this.finish(this.onProblem, 'Forma is not answering.');
      pause = 1000;
    }
    this.steer();
    if (!this.playing && Date.now() - this.began > LiveVideo.START_WITHIN * 1000) return this.finish(this.onPictures);
    this.timer = setTimeout(() => this.ask(), pause);
  }
  open(codec, session) {
    const type = `video/mp4; codecs="${codec}"`,
      Source = LiveVideo.source();
    if (!Source.isTypeSupported(type)) return false;
    // Too far behind on the same video: what follows fits the player that is already there.
    if (this.buffer && this.session === session) return true;
    this.release();
    this.started = false;
    const media = (this.media = new Source());
    media.addEventListener(
      'sourceopen',
      () => {
        if (this.media !== media) return;
        this.buffer = media.addSourceBuffer(type);
        this.buffer.addEventListener('updateend', () => {
          this.steer();
          this.feed();
        });
        this.feed();
      },
      { once: true }
    );
    this.address = URL.createObjectURL(media);
    this.video.src = this.address;
    return true;
  }
  feed() {
    const buffer = this.buffer;
    if (!buffer || buffer.updating || this.stopped) return;
    try {
      const kept = buffer.buffered,
        now = this.video.currentTime;
      // Let go of what was watched, or a long look would fill the memory.
      if (this.started && kept.length && now - kept.start(0) > 20) return buffer.remove(0, now - 8);
      if (this.queue.length) buffer.appendBuffer(this.queue.shift());
    } catch {
      this.restart();
    }
  }
  steer() {
    const kept = this.buffer?.buffered;
    if (this.stopped || !kept?.length) return;
    const start = kept.start(kept.length - 1),
      end = kept.end(kept.length - 1),
      video = this.video;
    if (!this.started) {
      if (end - start < this.reserve) return;
      this.started = true;
      video.currentTime = end - this.reserve;
      return this.play();
    }
    const ahead = end - video.currentTime;
    if (ahead > this.reserve + 4 || video.currentTime < start) {
      video.currentTime = Math.max(start, end - this.reserve);
      video.playbackRate = 1;
    } else {
      const extra = ahead - this.reserve;
      video.playbackRate =
        extra > 0.5 ? 1.06 : extra < -0.45 * this.reserve ? 0.95 : Math.abs(extra) < 0.2 ? 1 : video.playbackRate;
    }
    if (video.paused) this.play();
  }
  play() {
    // Some phones refuse to play by themselves, for example to save battery.
    this.video.play()?.catch((error) => error.name === 'NotAllowedError' && this.finish(this.onPictures));
  }
  ranDry() {
    if (this.started && this.playing) this.reserve = Math.min(LiveVideo.MOST_RESERVE, this.reserve + 0.4);
  }
  shown() {
    this.failures = 0;
    if (this.playing) return;
    this.playing = true;
    this.onPlaying();
  }
}
