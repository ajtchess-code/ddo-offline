import { createHash, randomBytes } from 'node:crypto';
import type { IncomingMessage, ServerResponse } from 'node:http';
import { isIP } from 'node:net';

/**
 * Launcher accounts and Co-Op for DDO Offline.
 *
 * Every launcher install has a private device key (the same one launcher bug reports use). Only its
 * SHA-256 is stored. With it the launcher can:
 *  - claim a unique account name (how players find each other for Co-Op),
 *  - link the install to a Discord account through Discord OAuth (ACCOUNT button),
 *  - keep a list of players allowed to join its Co-Op session, and see whose sessions it may join,
 *  - announce that it is hosting (presence), and
 *  - get one-time join tickets that a host verifies before it lets a guest in.
 * A host's address is only ever given to players that host added.
 */

export const accountPattern = /^[A-Za-z][A-Za-z0-9_-]{2,19}$/;
/** Names every install uses locally (the default save subscription and account): a player with one of
 * these names would be mistaken for the host's own save on the host's PC. */
export const reservedAccounts = new Set(['ddo_offline_sub', 'offline_hero']);
const devicePattern = /^[A-Za-z0-9_-]{43}$/;
const ticketPattern = /^[A-Za-z0-9_-]{43}$/;
export const ONLINE_SECONDS = 180;
const MAX_COOP_MEMBERS = 100;

export const hashKey = (value: string) => createHash('sha256').update(value).digest('hex');
const random = () => randomBytes(32).toString('base64url');

export class LauncherError extends Error {
  readonly status: number;
  constructor(message: string, status = 400) { super(message); this.status = status; }
}


type Db = { query: <R = any>(text: string, values?: unknown[]) => Promise<{ rows: R[]; rowCount: number | null }> };
type DiscordUser = { id: string; username: string; avatar?: string };

export type AccountsDeps = {
  db: Db;
  /** Discord OAuth authorize URL for a subject (Integrations.authorize). */
  authorize: (subject: string) => Promise<string>;
  /** Look up a Discord user for display (null when unknown). */
  discordUser: (id: string) => Promise<DiscordUser | null>;
  trustProxy?: boolean;
};

export function clientIp(req: IncomingMessage, trustProxy = false): string {
  let ip = '';
  // The proxy appends the address it saw; earlier entries come from the client and can be forged.
  if (trustProxy) ip = String(req.headers['x-forwarded-for'] ?? '').split(',').pop()?.trim() ?? '';
  if (!isIP(ip)) ip = req.socket.remoteAddress ?? '';
  return ip.startsWith('::ffff:') ? ip.slice(7) : ip;
}

/** The address a guest should use: the host's LAN address when both are behind the same router. */
export function joinAddress(guestIp: string, host: { host_ip: string | null; lan_ip: string | null }) {
  if (host.lan_ip && isIP(host.lan_ip) && guestIp && guestIp === host.host_ip) return host.lan_ip;
  return host.host_ip ?? '';
}

export function isPrivateLan(ip: string) {
  return isIP(ip) === 4 && /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(ip);
}

/** Small fixed-window limiter so the public endpoints can't be hammered. */
export class RateLimiter {
  private readonly hits = new Map<string, { start: number; count: number }>();
  private readonly limit: number;
  private readonly windowMs: number;
  constructor(limit: number, windowMs: number) { this.limit = limit; this.windowMs = windowMs; }
  allow(key: string, now = Date.now()) {
    const cur = this.hits.get(key);
    if (!cur || now - cur.start >= this.windowMs) {
      if (this.hits.size > 10_000) this.hits.clear();
      this.hits.set(key, { start: now, count: 1 });
      return true;
    }
    cur.count += 1;
    return cur.count <= this.limit;
  }
}

async function readJson(req: IncomingMessage, limit = 16 * 1024): Promise<Record<string, unknown>> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of req) {
    const data = Buffer.from(chunk);
    size += data.length;
    if (size > limit) throw new LauncherError('Request is too large.', 413);
    chunks.push(data);
  }
  try {
    const value = JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}');
    if (value && typeof value === 'object' && !Array.isArray(value)) return value as Record<string, unknown>;
  } catch { /* fall through */ }
  throw new LauncherError('Send a JSON object.');
}

function json(res: ServerResponse, status: number, body: unknown) {
  res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' }).end(JSON.stringify(body));
}

export class LauncherAccounts {
  private readonly limiter = new RateLimiter(120, 60_000);
  private readonly deps: AccountsDeps;
  constructor(deps: AccountsDeps) { this.deps = deps; }

  /** Handle `/launcher/account` and `/coop`. Returns false for other paths. */
  async handle(req: IncomingMessage, res: ServerResponse, path: string): Promise<boolean> {
    if (path !== '/launcher/account' && path !== '/coop') return false;
    try {
      if (req.method !== 'POST') throw new LauncherError('Use POST.', 405);
      const ip = clientIp(req, this.deps.trustProxy);
      if (!this.limiter.allow(ip)) throw new LauncherError('Too many requests. Try again in a minute.', 429);
      const body = await readJson(req);
      const device = String(body.device ?? '');
      if (!devicePattern.test(device)) throw new LauncherError('Launcher device key missing.', 401);
      const self = hashKey(device);
      const action = String(body.action ?? '');
      const result = path === '/coop' ? await this.coop(action, self, ip, body) : await this.account(action, self, body);
      json(res, 200, result);
    } catch (error) {
      const known = error instanceof LauncherError;
      if (!known) console.warn('Launcher account request failed.', error instanceof Error ? error.message : error);
      json(res, known ? error.status : 500, { error: known ? error.message : 'The DDO Offline service had a problem. Try again shortly.' });
    }
    return true;
  }

  private async accountName(self: string): Promise<string | null> {
    const { rows } = await this.deps.db.query<{ account: string }>('SELECT account FROM launcher_accounts WHERE device_hash=$1', [self]);
    return rows[0]?.account ?? null;
  }

  private async requireAccount(self: string) {
    const name = await this.accountName(self);
    if (!name) throw new LauncherError('Choose an account name first (ACCOUNT button in the launcher).', 403);
    return name;
  }

  private async account(action: string, self: string, body: Record<string, unknown>) {
    const db = this.deps.db;
    if (action === 'me') {
      const account = await this.accountName(self);
      const { rows } = await db.query<{ member: string }>('SELECT member FROM launcher_devices WHERE token_hash=$1', [self]);
      const member = rows[0]?.member;
      const user = member ? await this.deps.discordUser(member).catch(() => null) : null;
      return {
        account: account ?? '',
        discord: member ? {
          id: member,
          username: user?.username ?? 'Discord user',
          avatar: user?.avatar ?? '',
        } : null,
      };
    }
    if (action === 'claim') {
      const name = String(body.account ?? '').trim();
      if (!accountPattern.test(name)) throw new LauncherError('Account names are 3-20 letters, numbers, _ or -, starting with a letter.');
      if (reservedAccounts.has(name.toLowerCase())) throw new LauncherError(`The account name ${name} is reserved. Choose another.`, 409);
      const taken = await db.query<{ device_hash: string }>('SELECT device_hash FROM launcher_accounts WHERE lower(account)=lower($1)', [name]);
      if (taken.rows[0] && taken.rows[0].device_hash !== self) throw new LauncherError(`The account name ${name} is taken. Choose another.`, 409);
      try {
        await db.query(`INSERT INTO launcher_accounts(device_hash,account) VALUES($1,$2)
          ON CONFLICT(device_hash) DO UPDATE SET account=excluded.account`, [self, name]);
      } catch (error) {
        if ((error as { code?: string }).code === '23505') throw new LauncherError(`The account name ${name} is taken. Choose another.`, 409);
        throw error;
      }
      return { ok: true, account: name };
    }
    if (action === 'link') {
      return { url: await this.deps.authorize(`device:${self}`) };
    }
    if (action === 'unlink') {
      await db.query('DELETE FROM launcher_devices WHERE token_hash=$1', [self]);
      return { ok: true };
    }
    throw new LauncherError('Unknown account action.');
  }

  private async findAccount(name: string) {
    if (!accountPattern.test(name)) throw new LauncherError('That isn’t a valid account name.');
    const { rows } = await this.deps.db.query<{ device_hash: string; account: string; hosting: boolean; host_ip: string | null; host_port: number | null; lan_ip: string | null; online: boolean }>(
      `SELECT device_hash,account,hosting,host_ip,host_port,lan_ip,
        (hosting AND last_seen > now()-make_interval(secs=>$2)) AS online
       FROM launcher_accounts WHERE lower(account)=lower($1)`, [name, ONLINE_SECONDS]);
    if (!rows[0]) throw new LauncherError(`No player named ${name} was found.`, 404);
    return rows[0];
  }

  private async coop(action: string, self: string, ip: string, body: Record<string, unknown>) {
    const db = this.deps.db;
    const me = await this.requireAccount(self);
    if (action === 'presence') {
      const port = Number(body.port);
      const lan = String(body.lan ?? '');
      await db.query(`UPDATE launcher_accounts SET hosting=$2,host_ip=$3,host_port=$4,lan_ip=$5,last_seen=now() WHERE device_hash=$1`,
        [self, body.hosting === true, isIP(ip) ? ip : null, Number.isInteger(port) && port > 0 && port < 65536 ? port : null,
          isPrivateLan(lan) ? lan : null]);
      return { ok: true, account: me, ip };
    }
    if (action === 'list') {
      const online = `(a.hosting AND a.last_seen > now()-make_interval(secs=>${ONLINE_SECONDS}))`;
      const hosts = await db.query<{ account: string; online: boolean }>(
        `SELECT a.account, ${online} AS online FROM coop_members m JOIN launcher_accounts a ON a.device_hash=m.owner
         WHERE m.member=$1 ORDER BY ${online} DESC, lower(a.account)`, [self]);
      const added = await db.query<{ account: string; online: boolean }>(
        `SELECT a.account, ${online} AS online FROM coop_members m JOIN launcher_accounts a ON a.device_hash=m.member
         WHERE m.owner=$1 ORDER BY lower(a.account)`, [self]);
      return { account: me, hosts: hosts.rows, added: added.rows };
    }
    if (action === 'add' || action === 'remove') {
      const other = await this.findAccount(String(body.account ?? ''));
      if (other.device_hash === self) throw new LauncherError('That’s you!');
      if (action === 'remove') {
        await db.query('DELETE FROM coop_members WHERE owner=$1 AND member=$2', [self, other.device_hash]);
        return { ok: true, account: other.account };
      }
      const { rows } = await db.query<{ count: string }>('SELECT count(*) FROM coop_members WHERE owner=$1', [self]);
      if (Number(rows[0]?.count ?? 0) >= MAX_COOP_MEMBERS) throw new LauncherError(`Your Co-Op list is full (${MAX_COOP_MEMBERS} players).`);
      await db.query('INSERT INTO coop_members(owner,member) VALUES($1,$2) ON CONFLICT DO NOTHING', [self, other.device_hash]);
      return { ok: true, account: other.account };
    }
    if (action === 'ticket') {
      const host = await this.findAccount(String(body.account ?? ''));
      const allowed = await db.query('SELECT 1 FROM coop_members WHERE owner=$1 AND member=$2', [host.device_hash, self]);
      if (!allowed.rowCount) throw new LauncherError(`${host.account} hasn’t added you to their Co-Op session.`, 403);
      if (!host.online || !host.host_ip || !host.host_port) throw new LauncherError(`${host.account} isn’t hosting right now.`, 409);
      const ticket = random();
      await db.query(`INSERT INTO coop_tickets(token_hash,host,guest,expires_at) VALUES($1,$2,$3,now()+interval '2 minutes')`,
        [hashKey(ticket), host.device_hash, self]);
      return { ticket, host: joinAddress(ip, host), port: Number(host.host_port), account: host.account };
    }
    if (action === 'verify') {
      const ticket = String(body.ticket ?? '');
      if (!ticketPattern.test(ticket)) throw new LauncherError('Invalid join ticket.', 403);
      const { rows } = await db.query<{ account: string }>(
        `WITH used AS (DELETE FROM coop_tickets WHERE token_hash=$1 AND host=$2 AND expires_at>now() RETURNING guest)
         SELECT a.account FROM used JOIN launcher_accounts a ON a.device_hash=used.guest`, [hashKey(ticket), self]);
      if (!rows[0]) throw new LauncherError('The join ticket was not accepted.', 403);
      return { account: rows[0].account };
    }
    throw new LauncherError('Unknown Co-Op action.');
  }

  async cleanup() {
    await this.deps.db.query('DELETE FROM coop_tickets WHERE expires_at<now()');
  }
}
