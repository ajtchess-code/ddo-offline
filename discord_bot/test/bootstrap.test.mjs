import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';

test('startup pulls the branch, adopts good updates and falls back on a failing update', { timeout: 60_000 }, t => {
  const temp = mkdtempSync(join(tmpdir(), 'ddo-bootstrap-test-'));
  t.after(() => rmSync(temp, { recursive: true, force: true }));
  const repo = join(temp, 'upstream');
  const host = join(temp, 'host');
  const bundle = join(temp, 'upstream.bundle');
  const entry = join(repo, 'discord_bot', 'src', 'index.ts');
  mkdirSync(join(repo, 'discord_bot', 'src'), { recursive: true });
  mkdirSync(host);
  const git = (...args) => {
    const result = spawnSync('git', ['-C', repo, ...args], { encoding: 'utf8' });
    assert.equal(result.status, 0, result.stderr);
    return result.stdout.trim();
  };
  git('init', '-b', 'feat/ddo-offline-discord-bot');
  git('config', 'user.email', 'fixture@example.test');
  git('config', 'user.name', 'DDO Offline bootstrap test');
  writeFileSync(join(repo, 'discord_bot', 'package.json'), '{"type":"module"}');
  copyFileSync(new URL('../bootstrap.mjs', import.meta.url), join(host, 'bootstrap.mjs'));
  copyFileSync(new URL('../index.js', import.meta.url), join(host, 'index.js'));
  writeFileSync(join(host, 'package.json'), '{"type":"module"}');
  writeFileSync(join(host, '.env'), 'DISCORD_TOKEN=fixture-only\n');
  const npm = join(temp, 'npm-stub.mjs');
  writeFileSync(npm, `import { mkdirSync, writeFileSync } from 'node:fs';
    if (process.env.DISCORD_TOKEN) throw new Error('A bot credential reached the dependency installer');
    mkdirSync('node_modules/discord.js', { recursive: true });
    writeFileSync('node_modules/discord.js/package.json', '{}');`);
  const env = {
    ...process.env, DDO_AUTO_UPDATE: 'true', DDO_UPDATE_BRANCH: 'feat/ddo-offline-discord-bot',
    npm_execpath: npm, GIT_CONFIG_COUNT: '1', GIT_CONFIG_KEY_0: `url.${bundle}.insteadOf`,
    GIT_CONFIG_VALUE_0: 'https://github.com/ajtchess-code/ddo-offline.git',
  };
  delete env.DISCORD_TOKEN;
  const commit = (name, body) => {
    writeFileSync(entry, body);
    git('add', '.');
    git('commit', '-m', name);
    git('bundle', 'create', bundle, 'refs/heads/feat/ddo-offline-discord-bot');
    return git('rev-parse', 'HEAD');
  };
  const good = label => `if (process.env.DISCORD_TOKEN !== 'fixture-only') throw Error('missing configuration');
    console.log('${label}'); process.send?.('ddo:ready'); setTimeout(() => process.exit(0), 250);`;
  const start = () => spawnSync(process.execPath, ['index.js'], { cwd: host, env, encoding: 'utf8', timeout: 20_000 });
  const pointer = () => readFileSync(join(host, '.ddo-runtime', 'last-good'), 'utf8').trim();
  const first = commit('initial release', good('fixture-v1'));
  const initial = start();
  assert.equal(initial.status, 0, initial.stderr);
  assert.match(initial.stdout, /fixture-v1/);
  assert.equal(pointer(), first);
  const second = commit('updated release', good('fixture-v2'));
  const updated = start();
  assert.equal(updated.status, 0, updated.stderr);
  assert.match(updated.stdout, /fixture-v2/);
  assert.equal(pointer(), second);
  commit('broken release', 'process.exit(1);');
  const rolledBack = start();
  assert.equal(rolledBack.status, 0, rolledBack.stderr);
  assert.match(rolledBack.stderr, /failed to start/);
  assert.match(rolledBack.stdout, /fixture-v2/);
  assert.equal(pointer(), second);
});
