// Signing in returns to the page that asked for it, such as a scanned spool label.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const code = fs.readFileSync(path.join(__dirname, '../static/login.js'), 'utf8');
const destination = (address) => {
  const url = new URL(address, 'http://forma.test'),
    form = {};
  return new Function('document', 'location', 'fetch', code + '; return loginDestination();')(
    { querySelector: () => form },
    url,
    () => new Promise(() => {})
  );
};

assert.equal(destination('/s/7e2dd8a2'), '/s/7e2dd8a2');
assert.equal(destination('/filament/labels?spools=a,b'), '/filament/labels?spools=a,b');
assert.equal(destination('/printers/abc-1'), '/printers/abc-1');
assert.equal(destination('/login?next=/history'), '/history');
assert.equal(destination('/stats'), '/stats');
assert.equal(destination('/login?next=//evil.test/s/1'), '/');
assert.equal(destination('/login?next=https://evil.test/filament'), '/');
assert.equal(destination('/api/models'), '/');
