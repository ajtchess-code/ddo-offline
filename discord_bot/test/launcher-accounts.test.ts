import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { createServer, type Server } from 'node:http';
import { test } from 'node:test';
import { LauncherAccounts, RateLimiter, accountPattern, clientIp, isPrivateLan, joinAddress, reservedAccounts } from '../src/launcher-accounts.ts';

test('account names follow the launcher rules', () => {
  for (const ok of ['Thorgrim', 'ab_c', 'Z9-x', 'a'.repeat(20)]) assert.match(ok, accountPattern);
  for (const bad of ['ab', '9lives', 'has space', 'a'.repeat(21), '', 'é_name']) assert.doesNotMatch(bad, accountPattern);
});

test('guests behind the same router are sent to the host LAN address', () => {
  const host = { host_ip: '198.51.100.7', lan_ip: '192.168.1.20' };
  assert.equal(joinAddress('198.51.100.7', host), '192.168.1.20');
  assert.equal(joinAddress('203.0.113.5', host), '198.51.100.7');
  assert.equal(joinAddress('198.51.100.7', { host_ip: '198.51.100.7', lan_ip: null }), '198.51.100.7');
});

test('the names every install uses for its own save are reserved', () => {
  assert.ok(reservedAccounts.has('ddo_offline_sub'));
  assert.ok(reservedAccounts.has('offline_hero'));
});

test('behind a proxy the client address is the one the proxy added', () => {
  const req = { headers: { 'x-forwarded-for': '6.6.6.6, 203.0.113.9' }, socket: { remoteAddress: '10.0.0.2' } };
  assert.equal(clientIp(req as never, true), '203.0.113.9');
  assert.equal(clientIp(req as never, false), '10.0.0.2');
});

test('only real private IPv4 addresses are kept as LAN addresses', () => {
  assert.equal(isPrivateLan('192.168.1.20'), true);
  assert.equal(isPrivateLan('10.evil.example'), false);
  assert.equal(isPrivateLan('8.8.8.8'), false);
});

test('the rate limiter resets every window', () => {
  const limiter = new RateLimiter(2, 1000);
  assert.equal(limiter.allow('a', 0), true);
  assert.equal(limiter.allow('a', 10), true);
  assert.equal(limiter.allow('a', 20), false);
  assert.equal(limiter.allow('b', 20), true);
  assert.equal(limiter.allow('a', 1000), true);
});

// --- Against a real PostgreSQL (set DDO_TEST_PSQL to psql connection args, e.g. "-h /tmp/pg -p 5432 -U postgres") ---

const psqlArgs = process.env.DDO_TEST_PSQL?.split(' ').filter(Boolean);

function literal(v: unknown): string {
  if (v === null || v === undefined) return 'NULL';
  if (typeof v === 'boolean' || typeof v === 'number') return String(v);
  return `'${String(v).replaceAll("'", "''")}'`;
}

function parseCsv(text: string): Record<string, unknown>[] {
  const lines = text.split('\n').filter(Boolean);
  if (!lines.length) return [];
  const split = (line: string) => line.split(',');
  const head = split(lines[0]);
  return lines.slice(1).map(line => Object.fromEntries(split(line).map((v, i) => [head[i], v === 't' ? true : v === 'f' ? false : v === '' ? null : v])));
}

function psqlDb(db: string) {
  return {
    async query(text: string, values: unknown[] = []) {
      const sql = text.replace(/\$(\d+)/g, (_, n) => literal(values[Number(n) - 1]));
      try {
        const out = execFileSync('psql', [...psqlArgs!, '-d', db, '-X', '-q', '-v', 'ON_ERROR_STOP=1', '--csv', '-c', sql], { encoding: 'utf8' });
        const rows = parseCsv(out);
        return { rows: rows as any[], rowCount: rows.length };
      } catch (error) {
        const msg = String((error as { stderr?: string }).stderr ?? '');
        throw Object.assign(new Error(msg), { code: /duplicate key/.test(msg) ? '23505' : undefined });
      }
    },
  };
}

test('accounts, Discord linking and Co-Op tickets end to end', { skip: !psqlArgs && 'set DDO_TEST_PSQL to run' }, async () => {
  const db = `ddo_launcher_${process.pid}`;
  execFileSync('psql', [...psqlArgs!, '-X', '-q', '-c', `DROP DATABASE IF EXISTS ${db}`, '-c', `CREATE DATABASE ${db}`]);
  for (const f of ['schema.sql', 'workflows.sql'])
    execFileSync('psql', [...psqlArgs!, '-d', db, '-X', '-q', '-v', 'ON_ERROR_STOP=1', '-c', readFileSync(new URL(`../src/${f}`, import.meta.url), 'utf8')]);
  const authorized: string[] = [];
  const accounts = new LauncherAccounts({
    db: psqlDb(db),
    authorize: async subject => { authorized.push(subject); return 'https://discord.com/oauth2/authorize?state=x'; },
    discordUser: async id => ({ id, username: 'tester' }),
  });
  const server: Server = createServer((req, res) => {
    void accounts.handle(req, res, new URL(req.url ?? '/', 'http://x').pathname).then(done => { if (!done) res.writeHead(404).end(); });
  });
  await new Promise<void>(r => server.listen(0, '127.0.0.1', r));
  const port = (server.address() as { port: number }).port;
  const devA = 'A'.repeat(43), devB = 'B'.repeat(43), devC = 'C'.repeat(43);
  const call = async (path: string, device: string, body: Record<string, unknown>) => {
    const r = await fetch(`http://127.0.0.1:${port}${path}`, { method: 'POST', body: JSON.stringify({ device, ...body }) });
    return { status: r.status, body: await r.json() as any };
  };
  try {
    assert.equal((await call('/coop', 'short', { action: 'list' })).status, 401);
    assert.equal((await call('/coop', devA, { action: 'list' })).status, 403, 'an account name is needed first');
    assert.equal((await call('/launcher/account', devA, { action: 'claim', account: 'Alpha' })).body.account, 'Alpha');
    assert.equal((await call('/launcher/account', devB, { action: 'claim', account: 'alpha' })).status, 409, 'names are unique ignoring case');
    assert.equal((await call('/launcher/account', devB, { action: 'claim', account: 'Bravo' })).status, 200);
    assert.equal((await call('/launcher/account', devC, { action: 'claim', account: 'Charlie' })).status, 200);
    assert.equal((await call('/launcher/account', devA, { action: 'claim', account: 'Alpha2' })).body.account, 'Alpha2', 'renaming keeps the device');

    // ACCOUNT: Discord link goes through OAuth with the hashed device as subject.
    assert.match((await call('/launcher/account', devA, { action: 'link' })).body.url, /^https:\/\/discord\.com\//);
    assert.match(authorized[0], /^device:[0-9a-f]{64}$/);
    assert.equal((await call('/launcher/account', devA, { action: 'me' })).body.discord, null);
    await psqlDb(db).query('INSERT INTO launcher_devices(token_hash,member) VALUES($1,$2)', [authorized[0].slice(7), '123456789012345678']);
    const me = (await call('/launcher/account', devA, { action: 'me' })).body;
    assert.deepEqual([me.account, me.discord.id, me.discord.username], ['Alpha2', '123456789012345678', 'tester']);

    // Alpha hosts and adds Bravo; only Bravo sees Alpha and can get a ticket.
    assert.equal((await call('/coop', devA, { action: 'add', account: 'bravo' })).body.account, 'Bravo');
    assert.equal((await call('/coop', devA, { action: 'add', account: 'Nobody' })).status, 404);
    assert.equal((await call('/coop', devA, { action: 'add', account: 'Alpha2' })).status, 400);
    let list = (await call('/coop', devB, { action: 'list' })).body;
    assert.deepEqual(list.hosts, [{ account: 'Alpha2', online: false }]);
    assert.equal((await call('/coop', devB, { action: 'ticket', account: 'Alpha2' })).status, 409, 'not hosting yet');
    const pres = (await call('/coop', devA, { action: 'presence', hosting: true, port: 9010, lan: '192.168.1.20' })).body;
    assert.equal(pres.ip, '127.0.0.1');
    list = (await call('/coop', devB, { action: 'list' })).body;
    assert.deepEqual(list.hosts, [{ account: 'Alpha2', online: true }]);
    assert.deepEqual((await call('/coop', devA, { action: 'list' })).body.added, [{ account: 'Bravo', online: false }]);
    assert.equal((await call('/coop', devC, { action: 'ticket', account: 'Alpha2' })).status, 403, 'Charlie was not added');

    const t = (await call('/coop', devB, { action: 'ticket', account: 'Alpha2' })).body;
    assert.equal(t.port, 9010);
    assert.equal(t.host, '192.168.1.20', 'same public address: LAN');
    assert.equal((await call('/coop', devC, { action: 'verify', ticket: t.ticket })).status, 403, 'only the host can redeem');
    assert.equal((await call('/coop', devA, { action: 'verify', ticket: t.ticket })).body.account, 'Bravo');
    assert.equal((await call('/coop', devA, { action: 'verify', ticket: t.ticket })).status, 403, 'single use');

    await call('/coop', devA, { action: 'presence', hosting: false, port: 9010 });
    assert.deepEqual((await call('/coop', devB, { action: 'list' })).body.hosts, [{ account: 'Alpha2', online: false }]);
    await call('/coop', devA, { action: 'remove', account: 'Bravo' });
    assert.deepEqual((await call('/coop', devB, { action: 'list' })).body.hosts, []);
  } finally {
    server.close();
    execFileSync('psql', [...psqlArgs!, '-X', '-q', '-c', `DROP DATABASE IF EXISTS ${db}`]);
  }
});
