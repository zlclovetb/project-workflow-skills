const { createHash, randomUUID } = require('node:crypto');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { parseArgs } = require('node:util');

async function main() {
  const { positionals, values: cli } = parseArgs({
    allowPositionals: true,
    options: {
      url: { type: 'string' },
      ready: { type: 'string' },
      role: { type: 'string' },
      channel: { type: 'string' },
      config: { type: 'string' },
      test: { type: 'string' },
      headed: { type: 'boolean' },
    },
  });
  const [mode] = positionals;
  const config = cli.config ? JSON.parse(await fs.readFile(cli.config, 'utf8')) : {};
  const values = { role: 'default', ...config, ...cli };
  if (positionals.length !== 1 || !['seed', 'check', 'run'].includes(mode) ||
      !values.url || !values.ready || (mode === 'run' && !cli.test)) {
    console.error('Usage: playwright-auth.cjs seed|check|run --config FILE [--test MODULE] [--headed]');
    process.exitCode = 1;
    return;
  }

  const target = new URL(values.url);
  if (!['http:', 'https:'].includes(target.protocol) || target.username || target.password ||
      !['localhost', '127.0.0.1', '[::1]'].includes(target.hostname)) {
    throw new Error('Use a loopback test URL without embedded credentials.');
  }
  const identity = createHash('sha256')
    .update(JSON.stringify([target.href, values.ready, values.role, values.channel]))
    .digest('hex');
  const dataDir = process.platform === 'win32' && process.env.LOCALAPPDATA
    ? process.env.LOCALAPPDATA : path.join(os.homedir(), '.local', 'share');
  if (values.stateDirectory !== undefined &&
      (!cli.config || typeof values.stateDirectory !== 'string' || !values.stateDirectory.trim() ||
       path.isAbsolute(values.stateDirectory))) {
    throw new Error('stateDirectory must be a nonempty path relative to the project configuration.');
  }
  let directory;
  if (values.stateDirectory) {
    directory = path.resolve(path.dirname(cli.config), values.stateDirectory);
  } else {
    const projectDirectory = await fs.realpath(cli.config ? path.dirname(path.resolve(cli.config)) : process.cwd());
    const projectIdentity = createHash('sha256').update(projectDirectory).digest('hex');
    directory = path.join(dataDir, 'project-workflow', 'auth', projectIdentity);
  }
  const statePath = path.join(directory, identity + '.json');

  const loginUrl = values.loginPath ? new URL(values.loginPath, target) : null;
  if (values.loginModule && (!cli.config || !loginUrl || loginUrl.origin !== target.origin)) {
    throw new Error('A login module requires a configured same-origin login path.');
  }
  const loginModule = values.loginModule && require(path.resolve(path.dirname(cli.config), values.loginModule));
  const seedPath = path.join(directory, identity + '.seed');

  async function saveState(context) {
    const snapshot = await context.storageState({ indexedDB: true });
    snapshot.cookies = snapshot.cookies.filter(cookie =>
      (cookie.domain.startsWith('.') ? cookie.domain.slice(1) : cookie.domain) ===
        (target.hostname.startsWith('[') ? target.hostname.slice(1, -1) : target.hostname));
    snapshot.origins = snapshot.origins.filter(entry => entry.origin === target.origin);
    await fs.mkdir(directory, { recursive: true, mode: 0o700 });
    const temporary = statePath + '.' + randomUUID() + '.tmp';
    try {
      await fs.writeFile(temporary, JSON.stringify(snapshot), { mode: 0o600, flag: 'wx' });
      await fs.rename(temporary, statePath);
    } finally {
      await fs.rm(temporary, { force: true });
    }
  }

  let state;
  if (mode !== 'seed') {
    try {
      state = JSON.parse(await fs.readFile(statePath, 'utf8'));
    } catch (error) {
      if (error.code !== 'ENOENT' && !(error instanceof SyntaxError)) throw error;
      if (!loginModule) {
        process.exitCode = 2;
        console.log('PLAYWRIGHT_AUTH_SEED_REQUIRED');
        return;
      }
    }
  }

  const { chromium } = require(require.resolve('playwright', { paths: [process.cwd(), __dirname] }));
  const browser = await chromium.launch({ headless: !(mode === 'seed' || values.headed === true), channel: values.channel });
  try {
    const context = await browser.newContext({ storageState: state });
    const page = await context.newPage();
    const saveSeed = mode === 'seed' && loginModule?.prepareSeed(page, loginUrl, seedPath);
    const response = await page.goto(target.href, { waitUntil: 'domcontentloaded' });
    const atTarget = url => url.origin === target.origin && url.pathname === target.pathname;
    const needsLogin = url => loginUrl && url.origin === loginUrl.origin &&
      url.origin === target.origin && url.pathname === loginUrl.pathname;
    const ready = page.locator(values.ready);
    if (mode === 'seed') {
      console.log('Sign in in the opened browser and return to the protected test page.');
      await page.waitForURL(atTarget, { waitUntil: 'domcontentloaded', timeout: 180_000 });
      await ready.waitFor({ state: 'visible', timeout: 180_000 });
      if (!atTarget(new URL(page.url()))) throw new Error('The browser left the protected test page.');

      if (saveSeed) await saveSeed();
      await saveState(context);
      console.log('PLAYWRIGHT_AUTH_SEEDED');
    } else {
      const signInRequired = response?.status() === 401 || needsLogin(new URL(page.url()));
      let signedIn = false;
      if (signInRequired && loginModule) {
        if (!needsLogin(new URL(page.url()))) {
          await page.goto(loginUrl.href, { waitUntil: 'domcontentloaded' });
        }
        if (!needsLogin(new URL(page.url()))) throw new Error('Configured login page was not reached.');
        signedIn = Boolean(await loginModule.login(page, loginUrl, seedPath));
      }
      try {
        if (signInRequired && !signedIn) throw new Error('Sign-in required.');
        if (!signedIn && response?.status() >= 400) throw new Error('Protected page request failed.');
        if (signedIn) await page.waitForURL(atTarget, { waitUntil: 'domcontentloaded', timeout: 8_000 });
        await page.waitForURL(url => atTarget(url) || needsLogin(url), { waitUntil: 'domcontentloaded', timeout: 8_000 });
        await ready.waitFor({ state: 'visible', timeout: 8_000 });
        if (!atTarget(new URL(page.url()))) throw new Error('Protected page redirected.');
        if (signedIn) {
          await saveState(context);
          console.log('PLAYWRIGHT_AUTH_SIGNED_IN');
        }
      } catch (error) {
        const url = new URL(page.url());
        if (response?.status() !== 401 && !needsLogin(url) &&
            (values.loginPath || error.name !== 'TimeoutError')) throw error;
        process.exitCode = 2;
        console.log('PLAYWRIGHT_AUTH_NOT_VERIFIED');
        return;
      }
      console.log('PLAYWRIGHT_AUTH_OK');
      if (mode === 'run') {
        const acceptance = require(path.resolve(cli.test));
        await acceptance(page);
        console.log('PLAYWRIGHT_ACCEPTANCE_OK');
      }
    }
    console.log('STATE_PATH=' + statePath);
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  // Playwright errors can include navigation data. Report only the error category.
  console.error('PLAYWRIGHT_AUTH_ERROR ' + (error.code || error.name));
  process.exitCode = 1;
});
