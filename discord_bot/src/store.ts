import { execFile } from 'node:child_process';
import { readFile } from 'node:fs/promises';
import pg, { type PoolClient } from 'pg';
import { createClient } from 'redis';
import { UserError } from './github.ts';

export type Report = {
  id: number; reporter: string; title: string; version: string; details: string; status: string;
  issue: number | null; public_title: string | null; public_body: string | null; publishing_at: Date | null;
  reason: string | null;
};
export type Ticket = { id: number; opener: string; subject: string; description: string; channel: string | null; intro_sent: boolean };
export type Link = { member: string; github_id: string; login: string };
export type Bounty = { issue: number; title: string; points: number; status: string; claimant: string | null; github_id: string | null; pr: number | null };
export type Score = { member: string; report: string; contribution: string; bounty: string; total: string };

export class Store {
  readonly db: pg.Pool;
  private readonly redis?: ReturnType<typeof createClient>;
  private redisUnavailable = false;
  private readonly scoreKey: string;

  constructor(databaseUrl: string, redisUrl: string | undefined, guild: string) {
    this.db = new pg.Pool({ connectionString: databaseUrl, connectionTimeoutMillis: 4_000, statement_timeout: 8_000 });
    this.db.on('error', () => console.error('An idle PostgreSQL connection failed.'));
    this.scoreKey = `ddo-offline:${guild}:leaderboard`;
    if (redisUrl) {
      this.redis = createClient({ url: redisUrl, disableOfflineQueue: true, socket: { connectTimeout: 2_000 } });
      let checkLocalBinary = ['localhost', '127.0.0.1', '[::1]'].includes(new URL(redisUrl).hostname.toLowerCase());
      this.redis.on('error', error => {
        this.warnRedisUnavailable(error);
        if (!checkLocalBinary) return;
        checkLocalBinary = false;
        execFile('redis-server', ['--version'], { timeout: 2_000 }, failure => {
          if (failure?.code === 'ENOENT') console.warn('redis-server was not found on the bot container PATH.');
          if (!failure) console.info('redis-server is available in the bot container. Start it before the bot to use local Redis.');
        });
      });
      this.redis.on('ready', () => {
        if (this.redisUnavailable) console.info('Redis reconnected. Leaderboard caching is active.');
        this.redisUnavailable = false;
      });
    }
  }

  async init(guild: string) {
    const schema = await readFile(new URL('./schema.sql', import.meta.url), 'utf8');
    await this.transaction(async client => {
      await client.query('SELECT pg_advisory_xact_lock(881122)');
      await client.query(schema);
      await client.query("INSERT INTO settings VALUES ('guild', $1) ON CONFLICT DO NOTHING", [guild]);
      const result = await client.query<{ value: string }>("SELECT value FROM settings WHERE key = 'guild'");
      if (result.rows[0]?.value !== guild) throw new Error('Use a dedicated database for each Discord server.');
    });
    if (this.redis) void this.redis.connect().catch(error => this.warnRedisUnavailable(error));
  }

  private warnRedisUnavailable(error: unknown) {
    if (this.redisUnavailable) return;
    this.redisUnavailable = true;
    const code = (error as { code?: unknown } | null)?.code;
    const detail = typeof code === 'string' && /^[A-Z0-9_]{1,32}$/.test(code) ? ` (${code})` : '';
    console.warn(`Redis unavailable${detail}. Leaderboard requests can use PostgreSQL.`);
  }

  async transaction<T>(work: (client: PoolClient) => Promise<T>): Promise<T> {
    const client = await this.db.connect();
    try {
      await client.query('BEGIN');
      const result = await work(client);
      await client.query('COMMIT');
      return result;
    } catch (error) {
      await client.query('ROLLBACK').catch(() => undefined);
      throw error;
    } finally {
      client.release();
    }
  }

  async tryLock<T>(key: string, work: (client: PoolClient) => Promise<T>): Promise<T | undefined> {
    const client = await this.db.connect();
    let locked = false;
    let discard = false;
    try {
      const result = await client.query<{ locked: boolean }>('SELECT pg_try_advisory_lock(hashtextextended($1, 0)) AS locked', [key]);
      locked = result.rows[0].locked;
      if (locked) return await work(client);
    } finally {
      if (locked) {
        await client.query('SELECT pg_advisory_unlock(hashtextextended($1, 0))', [key]).catch(() => { discard = true; });
      }
      client.release(discard);
    }
  }

  async lock<T>(key: string, work: (client: PoolClient) => Promise<T>): Promise<T> {
    const result = await this.tryLock(key, work);
    if (result === undefined) throw new UserError('That request is already being processed. Try again shortly.');
    return result;
  }

  async setting(key: string, connection: pg.Pool | PoolClient = this.db): Promise<string | undefined> {
    return (await connection.query<{ value: string }>('SELECT value FROM settings WHERE key = $1', [key])).rows[0]?.value;
  }

  async saveSetting(key: string, value: string, connection: pg.Pool | PoolClient = this.db) {
    await connection.query('INSERT INTO settings VALUES ($1, $2) ON CONFLICT (key) DO UPDATE SET value = excluded.value', [key, value]);
  }

  async link(member: string): Promise<Link> {
    const { rows } = await this.db.query<Link>('SELECT * FROM github_links WHERE member = $1', [member]);
    if (!rows[0]) throw new UserError('Link your GitHub account with `/github link` first.');
    return rows[0];
  }

  async creditContribution(pr: number, githubId: string, points: number, connection: pg.Pool | PoolClient = this.db) {
    const result = await connection.query(`INSERT INTO point_awards (kind, source, member, points)
      SELECT 'contribution', $1, member, $3 FROM github_links WHERE github_id = $2
      ON CONFLICT DO NOTHING`, [pr, githubId, points]);
    if (result.rowCount) this.invalidateScores();
    return Boolean(result.rowCount);
  }

  invalidateScores() {
    if (this.redis?.isReady) void this.redis.del([`${this.scoreKey}:bug`, `${this.scoreKey}:community`]).catch(() => undefined);
  }

  async scores(connection: pg.Pool | PoolClient = this.db, category: 'bug' | 'community' = 'bug'): Promise<Score[]> {
    const key = `${this.scoreKey}:${category}`;
    if (this.redis?.isReady) {
      const payload = await Promise.race([
        this.redis.get(key).catch(() => null),
        new Promise<null>(resolve => setTimeout(() => resolve(null), 125)),
      ]);
      if (payload) {
        try { return JSON.parse(payload) as Score[]; } catch { /* Refresh an incompatible cache entry. */ }
      }
    }
    const { rows } = await connection.query<Score>(`SELECT member,
      COALESCE(SUM(points) FILTER (WHERE kind = 'report'), 0) AS report,
      COALESCE(SUM(points) FILTER (WHERE kind = 'contribution'), 0) AS contribution,
      COALESCE(SUM(points) FILTER (WHERE kind = 'bounty'), 0) AS bounty,
      SUM(points) AS total FROM point_awards WHERE ($1::boolean OR kind IN ('report','bounty'))
      GROUP BY member ORDER BY total DESC, member LIMIT 10`, [category === 'community']);
    if (this.redis?.isReady) void this.redis.set(key, JSON.stringify(rows), { EX: 15 }).catch(() => undefined);
    return rows;
  }

  async close() {
    if (this.redis?.isOpen) this.redis.destroy();
    await this.db.end();
  }
}
