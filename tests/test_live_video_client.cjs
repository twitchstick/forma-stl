// The camera player: feeding, keeping a steady reserve, starting over, and falling back to pictures.
const fs = require('node:fs'),
  path = require('node:path'),
  assert = require('node:assert/strict'),
  { JSDOM } = require('jsdom');
const root = path.resolve(__dirname, '..'),
  { window: w } = new JSDOM('<video></video>', { url: 'http://forma.test/', runScripts: 'outside-only' }),
  video = w.document.querySelector('video');
const settle = async () => {
  for (let i = 0; i < 12; i++) await new Promise(setImmediate);
};
// A browser's player, as far as this file uses it. Each byte of "video" is a tenth of a second.
let buffers = [],
  playable = true,
  refusePlay = false;
class Media extends w.EventTarget {
  static isTypeSupported = (type) => playable && /^video\/mp4; codecs="avc1\.[0-9a-f]{6}"$/.test(type);
  constructor() {
    super();
    setImmediate(() => this.dispatchEvent(new w.Event('sourceopen')));
  }
  addSourceBuffer(type) {
    const buffer = new w.EventTarget();
    Object.assign(buffer, { type, updating: false, appended: [], removed: [], from: 100, to: 100 });
    buffer.buffered = { get length() { return buffer.to > buffer.from ? 1 : 0 }, start: () => buffer.from, end: () => buffer.to }; // prettier-ignore
    buffer.appendBuffer = (data) => {
      assert.equal(buffer.updating, false);
      buffer.appended.push(data.byteLength);
      buffer.to += data.byteLength / 10;
      buffer.dispatchEvent(new w.Event('updateend'));
    };
    buffer.remove = (from, to) => {
      buffer.removed.push(to);
      buffer.from = to;
      buffer.dispatchEvent(new w.Event('updateend'));
    };
    buffers.push(buffer);
    return buffer;
  }
}
w.MediaSource = Media;
w.URL.createObjectURL = () => 'blob:test';
w.URL.revokeObjectURL = () => {};
let paused = true,
  time = 0;
Object.defineProperty(video, 'paused', { get: () => paused });
Object.defineProperty(video, 'currentTime', { get: () => time, set: (t) => (time = t) });
video.load = () => (paused = true);
video.play = async () => {
  if (refusePlay) throw Object.assign(new Error('no'), { name: 'NotAllowedError' });
  paused = false;
};
// Questions are asked when the test says so.
let next = null,
  asked = [],
  reply = null;
w.setTimeout = (run) => ((next = run), 1);
w.clearTimeout = () => (next = null);
w.fetch = async (url) => {
  asked.push(url);
  if (reply instanceof Error) throw reply;
  const { status = 200, bytes = 0, session = 's1', last = 0, codec, error } = reply;
  const headers = { 'X-Forma-Session': session, 'X-Forma-Last': String(last), 'X-Forma-Codec': codec ?? null };
  return {
    status,
    ok: status < 400,
    headers: { get: (name) => headers[name] },
    arrayBuffer: async () => new ArrayBuffer(bytes),
    json: async () => ({ error }),
  };
};
const answer = async (r) => {
  reply = r;
  const run = next;
  next = null;
  run?.();
  await settle();
};
w.eval(fs.readFileSync(path.join(root, 'static/live-video.js'), 'utf8') + ';window.LiveVideo = LiveVideo;');
const open = async (first) => {
  const told = [];
  asked = [];
  buffers = [];
  next = null;
  reply = first;
  const live = new w.LiveVideo(video, '/video', {
    onPlaying: () => told.push('playing'),
    onPictures: (always) => told.push('pictures' + (always ? ' always' : '')),
    onProblem: (message) => told.push(message),
  });
  await settle();
  return { live, told };
};
(async () => {
  assert.equal(w.LiveVideo.supported(), true);
  // Waits for a small reserve, then starts just behind the newest picture.
  let { live, told } = await open({ status: 204 });
  assert.equal(video.muted, true);
  await answer({ bytes: 5, last: 5, codec: 'avc1.640028' });
  assert.equal(buffers.length, 1);
  assert.equal(paused, true);
  await answer({ bytes: 30, last: 35 });
  assert.deepEqual(asked, ['/video?session=&after=0', '/video?session=&after=0', '/video?session=s1&after=5']);
  assert.deepEqual(buffers[0].appended, [5, 30]);
  assert.equal(paused, false);
  assert.ok(Math.abs(time - (103.5 - 0.7)) < 0.001);
  video.dispatchEvent(new w.Event('playing'));
  video.dispatchEvent(new w.Event('playing'));
  assert.deepEqual(told, ['playing']);
  // Speeds up or slows down by a few percent to keep the reserve; jumps only when far behind.
  await answer({ bytes: 10, last: 45 });
  assert.equal(video.playbackRate, 1.06);
  time = 104.5 - 0.7;
  await answer({ status: 204 });
  assert.equal(video.playbackRate, 1);
  time = 104.5 - 0.2;
  await answer({ status: 204 });
  assert.equal(video.playbackRate, 0.95);
  await answer({ bytes: 80, last: 125 });
  assert.ok(Math.abs(time - (112.5 - 0.7)) < 0.001);
  assert.equal(video.playbackRate, 1);
  // Running dry makes the reserve larger, up to a limit.
  video.dispatchEvent(new w.Event('waiting'));
  assert.ok(Math.abs(live.reserve - 1.1) < 0.001);
  for (let i = 0; i < 20; i++) video.dispatchEvent(new w.Event('waiting'));
  assert.equal(live.reserve, 3);
  // What was watched is let go.
  time = 125;
  buffers[0].to = 126;
  await answer({ bytes: 10, last: 135 });
  assert.deepEqual(buffers[0].removed, [117]);
  // The camera connected again: a new player, without telling the page anything is wrong.
  await answer({ bytes: 40, session: 's2', last: 40, codec: 'avc1.64001f' });
  assert.equal(buffers.length, 2);
  assert.match(buffers[1].type, /64001f/);
  // The same video after a gap goes on in the same player.
  await answer({ bytes: 40, session: 's2', last: 400, codec: 'avc1.64001f' });
  assert.equal(buffers.length, 2);
  // A few lost answers are survived; more are reported.
  for (let i = 0; i < 5; i++) await answer(new Error('offline'));
  assert.deepEqual(told, ['playing']);
  await answer(new Error('offline'));
  assert.deepEqual(told, ['playing', 'Forma is not answering.']);
  assert.equal(video.hasAttribute('src'), false);
  assert.equal(next, null);
  // Problems and fallbacks.
  ({ told } = await open({ status: 503, error: 'The camera refused the access code.' }));
  assert.deepEqual(told, ['The camera refused the access code.']);
  ({ told } = await open({ status: 409 }));
  assert.deepEqual(told, ['pictures always']);
  ({ told } = await open({ bytes: 5, last: 5, codec: 'hvc1.1' }));
  assert.deepEqual(told, ['pictures']);
  refusePlay = true;
  ({ told } = await open({ bytes: 30, last: 5, codec: 'avc1.640028' }));
  assert.deepEqual(told, ['pictures']);
  refusePlay = false;
  // Stopping ends the questions and says nothing more.
  ({ live, told } = await open({ status: 204 }));
  live.stop();
  live.stop();
  assert.equal(next, null);
  assert.deepEqual(told, []);
  playable = false;
  assert.equal(w.LiveVideo.supported(), false);
  console.log(
    'PASS: camera player (steady reserve, speed, jumps, clean-up, new session, lost network, fallbacks, stop)'
  );
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
