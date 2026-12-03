import { fork, spawn } from 'node:child_process';
import { access, mkdir, readFile, readdir, rename, rm, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const sourceRepo = 'https://github.com/ajtchess-code/ddo-offline.git';
const defaultBranch = 'feat/ddo-offline-discord-bot';
const validCommit = /^[a-f0-9]{40}$/;
const root = fileURLToPath(new URL('.', import.meta.url));
const runtime = join(root, '.ddo-runtime');
const releases = join(runtime, 'releases');
const lastGoodPath = join(runtime, 'last-good');
const backgroundEnv = { ...process.env, GIT_TERMINAL_PROMPT: '0' };
for (const key of ['DISCORD_TOKEN', 'GITHUB_TOKEN', 'DATABASE_URL', 'REDIS_URL', 'POSTGRES_PASSWORD',
  'DISCORD_OAUTH_CLIENT_SECRET', 'GITHUB_OAUTH_CLIENT_SECRET', 'GITHUB_WEBHOOK_SECRET', 'GITHUB_APP_PRIVATE_KEY_BASE64']) delete backgroundEnv[key];

let child;
let stopping = false;
for (const signal of ['SIGINT', 'SIGTERM']) {
  process.once(signal, () => {
    stopping = true;
    child?.kill(signal);
  });
}

async function exists(path) {
  try { await access(path); return true; } catch { return false; }
}

function run(command, args, cwd, { capture = false, shell = false, timeout = 120_000 } = {}) {
  if (stopping) throw new Error('Shutdown requested');
  return new Promise((resolveRun, reject) => {
    const proc = spawn(command, args, { cwd, env: backgroundEnv, shell, stdio: ['ignore', capture ? 'pipe' : 'inherit', 'inherit'] });
    let output = '';
    let timedOut = false;
    child = proc;
    proc.stdout?.setEncoding('utf8').on('data', data => { output += data; });
    const timer = setTimeout(() => { timedOut = true; proc.kill(); }, timeout);
    proc.once('error', error => { clearTimeout(timer); child = undefined; reject(error); });
    proc.once('close', code => {
      clearTimeout(timer);
      child = undefined;
      if (code === 0 && !timedOut) resolveRun(output.trim());
      else reject(new Error(`${command} ${timedOut ? 'timed out' : `exited ${code}`}`));
    });
  });
}

async function install(app) {
  if (await exists(join(app, '.ddo-dependencies-ready')) && await exists(join(app, 'node_modules', 'discord.js', 'package.json'))) return;
  const locked = await exists(join(app, 'package-lock.json'));
  const args = [locked ? 'ci' : 'install', '--omit=dev', '--ignore-scripts', '--no-audit', '--no-fund'];
  if (process.env.npm_execpath) await run(process.execPath, [process.env.npm_execpath, ...args], app, { timeout: 300_000 });
  else await run(process.platform === 'win32' ? 'npm.cmd' : 'npm', args, app, { shell: process.platform === 'win32', timeout: 300_000 });
  await writeFile(join(app, '.ddo-dependencies-ready'), 'ready\n');
}

async function stageUpdate() {
  const branch = process.env.DDO_UPDATE_BRANCH?.trim() || defaultBranch;
  const ref = `refs/heads/${branch}`;
  if (!/^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$/.test(branch)) throw new Error('Invalid DDO_UPDATE_BRANCH');
  const cache = join(runtime, 'cache.git');
  await mkdir(releases, { recursive: true });
  if (!(await exists(join(cache, 'HEAD')))) await run('git', ['init', '--bare', cache], root);
  await run('git', ['check-ref-format', ref], root);
  const gitArgs = [`--git-dir=${cache}`];
  await run('git', [...gitArgs, 'fetch', '--depth=1', '--no-tags', sourceRepo, ref], root);
  const commit = await run('git', [...gitArgs, 'rev-parse', 'FETCH_HEAD^{commit}'], root, { capture: true });
  if (!validCommit.test(commit)) throw new Error('GitHub returned an invalid commit ID');
  const release = join(releases, commit);
  const app = join(release, 'discord_bot');
  if (!(await exists(join(app, '.ddo-dependencies-ready')))) {
    await mkdir(release, { recursive: true });
    await run('git', [...gitArgs, `--work-tree=${release}`, 'checkout', '--force', commit, '--', 'discord_bot'], release);
    if (!(await exists(join(app, 'src', 'index.ts')))) throw new Error('The selected branch has no DDO Offline bot');
    await install(app);
  }
  await access(join(app, 'src', 'index.ts'));
  return { commit, app };
}

async function remember(commit, previous) {
  const temp = `${lastGoodPath}.${process.pid}`;
  await writeFile(temp, `${commit}\n`);
  await rename(temp, lastGoodPath);
  for (const entry of await readdir(releases, { withFileTypes: true })) {
    if (!entry.isDirectory() || !validCommit.test(entry.name) || [commit, previous].includes(entry.name)) continue;
    const path = resolve(releases, entry.name);
    if (path === join(releases, entry.name)) await rm(path, { recursive: true, force: true });
  }
}

function launch(app, commit, previous) {
  if (stopping) return Promise.resolve({ code: 0, ready: false });
  return new Promise(resolveBot => {
    const bot = fork(join(app, 'src', 'index.ts'), [], { cwd: root, env: process.env, execArgv: [] });
    let ready = false;
    child = bot;
    const timer = setTimeout(() => {
      console.error('DDO Offline did not finish startup in time.');
      bot.kill('SIGKILL');
    }, 120_000);
    bot.on('message', message => {
      if (message !== 'ddo:ready' || ready) return;
      ready = true;
      clearTimeout(timer);
      if (commit) void remember(commit, previous).catch(error => console.warn(`Could not record the working revision: ${error.message}`));
    });
    bot.once('error', error => { console.error(error.message); });
    bot.once('close', code => {
      clearTimeout(timer);
      child = undefined;
      resolveBot({ ready, code: code ?? (stopping ? 0 : 1) });
    });
  });
}

async function main() {
  const previous = await readFile(lastGoodPath, 'utf8').then(value => value.trim()).catch(() => '');
  const knownApp = validCommit.test(previous) ? join(releases, previous, 'discord_bot') : undefined;
  if (!['false', '0', 'off'].includes(process.env.DDO_AUTO_UPDATE?.toLowerCase() ?? '')) {
    try {
      const target = await stageUpdate();
      console.log(`Starting DDO Offline from GitHub revision ${target.commit.slice(0, 12)}.`);
      const result = await launch(target.app, target.commit, previous);
      if (stopping || result.ready || target.commit === previous) return result.code;
      console.warn('The GitHub revision failed to start. Trying the last working copy.');
    } catch (error) {
      console.warn(`GitHub update unavailable: ${error.message}. Trying the last working copy.`);
    }
    if (!stopping && knownApp && await exists(join(knownApp, 'src', 'index.ts'))) {
      await install(knownApp);
      console.log(`Starting the last working revision ${previous.slice(0, 12)}.`);
      return (await launch(knownApp)).code;
    }
  }
  if (stopping) return 0;
  await install(root);
  console.log('Starting the DDO Offline source bundled with this host package.');
  return (await launch(root)).code;
}

try { process.exitCode = await main(); }
catch (error) { console.error(`DDO Offline startup failed: ${error.message}`); process.exitCode = 1; }
