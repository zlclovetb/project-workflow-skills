const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { test } = require('node:test');

const script = path.join(__dirname, 'playwright-auth.cjs');
const target = 'http://localhost:3000/admin';
const ready = '#ready';
const identity = createHash('sha256').update(JSON.stringify([target, ready, 'default', undefined])).digest('hex');

function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'playwright-auth-test-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const a = path.join(root, 'a');
  const b = path.join(root, 'b');
  fs.mkdirSync(a);
  fs.mkdirSync(b);
  const preload = path.join(root, 'fake-playwright.cjs');
  fs.writeFileSync(preload, `
const assert = require('node:assert/strict');
const fs = require('node:fs');
const Module = require('node:module');
require('node:os').homedir = () => process.env.LOCALAPPDATA;
const resolve = Module._resolveFilename;
const load = Module._load;
// Model a filesystem alias without requiring junction privileges in the test sandbox.
if (process.env.FAKE_PROJECT_ALIAS) {
  const realpath = fs.promises.realpath;
  fs.promises.realpath = file => realpath(file === process.env.FAKE_PROJECT_ALIAS ? process.env.FAKE_PROJECT_REAL : file);
}
Module._resolveFilename = function(name, ...args) {
  return name === 'playwright' ? 'fixture:playwright' : resolve.call(this, name, ...args);
};
Module._load = function(name, ...args) {
  if (name !== 'fixture:playwright') return load.call(this, name, ...args);
  let current;
  const page = {
    async goto(url) {
      current = new URL(url).pathname === '/login' && process.env.FAKE_LOGIN_DESTINATION
        ? process.env.FAKE_LOGIN_DESTINATION : process.env.FAKE_URL || url;
      return { status: () => url === '${target}' ? Number(process.env.FAKE_STATUS || 200) : 200 };
    },
    url() { return current; },
    async waitForURL(predicate) {
      if (!predicate(new URL(current))) { const e = new Error('Wrong page'); e.name = 'TimeoutError'; throw e; }
    },
    locator() { return { async waitFor() { assert.equal(current, '${target}'); } }; },
    signIn() { current = '${target}'; },
  };
  return { chromium: { async launch() { return {
    async newContext(options) {
      if (options.storageState) assert.deepEqual(options.storageState, { cookies: [], origins: [] });
      return { async newPage() { return page; }, async storageState() { return { cookies: [], origins: [] }; } };
    },
    async close() {},
  }; } } };
};
`);
  const loginModule = path.join(root, 'login.cjs');
  fs.writeFileSync(loginModule, `module.exports = {
    prepareSeed() { return async () => {}; },
    async login(page, url) {
      if (process.env.LOGIN_MARKER) require('node:fs').writeFileSync(process.env.LOGIN_MARKER, 'called');
      require('node:assert/strict').equal(url.pathname, '/login');
      if (process.env.FAKE_LOGIN_FAIL) return false;
      page.signIn();
      return true;
    },
  };`);
  const acceptance = path.join(root, 'acceptance.cjs');
  fs.writeFileSync(acceptance, `module.exports = async page => require('node:assert/strict').equal(page.url(), '${target}');`);
  function config(directory, extra = {}) {
    const file = path.join(directory, 'auth.json');
    fs.writeFileSync(file, JSON.stringify({ url: target, ready, ...extra }));
    return file;
  }
  function run(cwd, mode, args = [], env = {}) {
    return spawnSync(process.execPath, ['--require', preload, script, mode, ...args], {
      cwd, encoding: 'utf8', env: { ...process.env, LOCALAPPDATA: root, ...env },
    });
  }
  return { root, a, b, config, run, loginModule, acceptance };
}

function statePath(result) {
  assert.equal(result.status, 0, result.stdout + result.stderr);
  return result.stdout.match(/^STATE_PATH=(.+)$/m)[1].trim();
}

test('fallback states are isolated by canonical project cwd and ignore the old global state', t => {
  const f = fixture(t);
  const args = ['--url', target, '--ready', ready];
  const dataDir = process.platform === 'win32' ? f.root : path.join(f.root, '.local', 'share');
  const oldPath = path.join(dataDir, 'project-workflow', 'auth', identity + '.json');
  fs.mkdirSync(path.dirname(oldPath), { recursive: true });
  fs.writeFileSync(oldPath, JSON.stringify({ cookies: [], origins: [] }));
  assert.equal(f.run(f.a, 'check', args).status, 2);
  const first = statePath(f.run(f.a, 'seed', args));
  assert.equal(statePath(f.run(f.a, 'check', args)), first);
  assert.equal(f.run(f.b, 'check', args).status, 2);
  const second = statePath(f.run(f.b, 'seed', args));
  assert.notEqual(first, second);
  assert.equal(path.basename(first), identity + '.json');
  assert.equal(statePath(f.run(f.b, 'check', args, {
    FAKE_PROJECT_ALIAS: f.b, FAKE_PROJECT_REAL: f.a,
  })), first);
});

test('fallback config identity uses its canonical parent independent of cwd', t => {
  const f = fixture(t);
  const a = f.config(f.a);
  const b = f.config(f.b);
  const first = statePath(f.run(f.a, 'seed', ['--config', a]));
  assert.equal(statePath(f.run(f.b, 'check', ['--config', a])), first);
  assert.equal(f.run(f.a, 'check', ['--config', b]).status, 2);
  assert.notEqual(statePath(f.run(f.a, 'seed', ['--config', b])), first);
  assert.equal(statePath(f.run(f.a, 'check', ['--config', b], {
    FAKE_PROJECT_ALIAS: f.b, FAKE_PROJECT_REAL: f.a,
  })), first);
});

test('explicit stateDirectory keeps the existing session path and rejects absolute paths', t => {
  const f = fixture(t);
  const config = f.config(f.a, { stateDirectory: 'state' });
  const expected = path.join(f.a, 'state', identity + '.json');
  fs.mkdirSync(path.dirname(expected));
  fs.writeFileSync(expected, JSON.stringify({ cookies: [], origins: [] }));
  assert.equal(statePath(f.run(f.b, 'check', ['--config', config])), expected);
  f.config(f.a, { stateDirectory: f.root });
  assert.equal(f.run(f.b, 'seed', ['--config', config]).status, 1);
});

test('query-bearing relative and absolute same-origin login URLs invoke login and continue run', t => {
  const f = fixture(t);
  for (const loginPath of ['/login?return=%2Fadmin', 'http://localhost:3000/login?return=%2Fadmin']) {
    const config = f.config(f.a, { loginPath, loginModule: f.loginModule, stateDirectory: 'state' });
    const result = f.run(f.b, 'run', ['--config', config, '--test', f.acceptance], {
      FAKE_URL: 'http://localhost:3000/login?return=%2Fother',
    });
    statePath(result);
    assert.match(result.stdout, /PLAYWRIGHT_AUTH_SIGNED_IN/);
    assert.match(result.stdout, /PLAYWRIGHT_ACCEPTANCE_OK/);
  }
});

test('query login without saved credentials or with refused login returns 2 without acceptance', t => {
  const f = fixture(t);
  const config = f.config(f.a, { loginPath: '/login?next=admin', stateDirectory: 'state' });
  statePath(f.run(f.a, 'seed', ['--config', config]));
  const env = { FAKE_URL: 'http://localhost:3000/login?next=other' };
  let result = f.run(f.a, 'run', ['--config', config, '--test', f.acceptance], env);
  assert.equal(result.status, 2, result.stdout + result.stderr);
  assert.match(result.stdout, /PLAYWRIGHT_AUTH_NOT_VERIFIED/);
  assert.doesNotMatch(result.stdout, /PLAYWRIGHT_ACCEPTANCE_OK/);
  f.config(f.a, { loginPath: '/login?next=admin', loginModule: f.loginModule, stateDirectory: 'state' });
  result = f.run(f.a, 'run', ['--config', config, '--test', f.acceptance], { ...env, FAKE_LOGIN_FAIL: '1' });
  assert.equal(result.status, 2, result.stdout + result.stderr);
  assert.doesNotMatch(result.stdout, /PLAYWRIGHT_ACCEPTANCE_OK/);
});

test('cross-origin login configuration and redirects cannot trigger automatic login', t => {
  const f = fixture(t);
  const config = f.config(f.a, {
    loginPath: 'http://localhost:3001/login?next=admin', loginModule: f.loginModule,
  });
  assert.equal(f.run(f.a, 'check', ['--config', config]).status, 1);
  f.config(f.a, { loginPath: '/login?next=admin', loginModule: f.loginModule });
  const result = f.run(f.a, 'run', ['--config', config, '--test', f.acceptance], {
    FAKE_URL: 'http://localhost:3001/login?next=admin',
  });
  assert.equal(result.status, 1, result.stdout + result.stderr);
  assert.doesNotMatch(result.stdout, /PLAYWRIGHT_AUTH_SIGNED_IN|PLAYWRIGHT_ACCEPTANCE_OK/);
});

test('401 recovery invokes the login module only on the configured login page', t => {
  const f = fixture(t);
  const config = f.config(f.a, { loginPath: '/login', loginModule: f.loginModule });
  const marker = path.join(f.root, 'login-called');
  for (const destination of ['http://localhost:3001/login', 'http://localhost:3000/maintenance']) {
    const result = f.run(f.a, 'run', ['--config', config, '--test', f.acceptance], {
      FAKE_STATUS: '401', FAKE_LOGIN_DESTINATION: destination, LOGIN_MARKER: marker,
    });
    assert.equal(fs.existsSync(marker), false, 'Unexpected login module invocation');
    assert.equal(result.status, 1, result.stdout + result.stderr);
    assert.doesNotMatch(result.stdout, /PLAYWRIGHT_AUTH_SIGNED_IN|PLAYWRIGHT_ACCEPTANCE_OK/);
  }
  statePath(f.run(f.a, 'run', ['--config', config, '--test', f.acceptance], {
    FAKE_STATUS: '401', LOGIN_MARKER: marker,
  }));
  assert.equal(fs.existsSync(marker), true);
});
