// Opening a model link when the library arrives before the last scripts have loaded.
const fs = require('node:fs'),
  path = require('node:path'),
  assert = require('node:assert/strict'),
  { JSDOM } = require('jsdom');
const root = path.resolve(__dirname, '..'),
  dom = new JSDOM(fs.readFileSync(path.join(root, 'static/index.html'), 'utf8'), {
    url: 'http://forma.test/models/a',
    runScripts: 'outside-only',
  }),
  w = dom.window,
  $ = (s) => w.document.querySelector(s),
  settle = () => new Promise((done) => setTimeout(done, 30)),
  // Like separate script tags: each file sees what earlier ones declared.
  run = (name) =>
    new (require('node:vm').Script)(fs.readFileSync(path.join(root, 'static', name), 'utf8')).runInContext(
      dom.getInternalVMContext()
    );
w.matchMedia = () => ({ matches: false, addEventListener() {} });
w.scrollTo = () => {};
const model = {
  id: 'a',
  title: 'Bracket',
  creator: '',
  source_url: '',
  description: '',
  license: '',
  tags: [],
  collection: '',
  collections: [],
  status: 'Saved',
  favorite: 0,
  cover_id: '',
  created_at: '2026-12-27T00:00:00Z',
  files: [],
};
w.fetch = async (url) => ({
  ok: true,
  status: 200,
  json: async () => (url === '/api/models' ? [model] : url === '/api/watch' ? { pending: 0 } : []),
});
(async () => {
  await settle();
  // The page is parsed, but the scripts after app.js are still on their way.
  let state = 'interactive';
  Object.defineProperty(w.document, 'readyState', { get: () => state });
  run('app.js');
  await settle();
  assert.equal($('#detail').hidden, true);
  run('catalog.js');
  run('source.js');
  state = 'complete';
  w.document.dispatchEvent(new w.Event('DOMContentLoaded'));
  await settle();
  assert.equal($('#detail').hidden, false);
  assert.ok($('#catalog-model-details'));
  assert.ok($('#source-import-panel'));
  console.log('PASS: a model link opens complete however fast the library arrives.');
  dom.window.close();
})().catch((e) => {
  console.error(e);
  dom.window.close();
  process.exitCode = 1;
});
