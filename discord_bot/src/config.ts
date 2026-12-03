import { discord } from './server.ts';
import { githubAppConfig } from './github-app.ts';

function required(name: string): string {
  const value = process.env[name]?.trim();
  if (!value) throw new Error(`Set ${name} before starting DDO Offline.`);
  return value;
}

function snowflake(name: string, optional = false): string | undefined {
  if (optional && !process.env[name]?.trim()) return undefined;
  const value = required(name);
  if (!/^\d{17,20}$/.test(value)) throw new Error(`${name} must be a Discord ID.`);
  return value;
}

function boundedInt(name: string, fallback: number, min: number, max: number): number {
  const value = process.env[name]?.trim() || String(fallback);
  if (!/^\d+$/.test(value) || Number(value) < min || Number(value) > max) {
    throw new Error(`${name} must be an integer from ${min} to ${max}.`);
  }
  return Number(value);
}

export function loadConfig() {
  const githubApp = githubAppConfig();
  return {
    discordToken: required('DISCORD_TOKEN'),
    guild: snowflake('DISCORD_GUILD_ID')!,
    staffRole: discord.roles.support,
    ticketCategory: discord.categories.support,
    staffChannel: snowflake('DISCORD_STAFF_CHANNEL_ID', true),
    githubToken: githubApp ? process.env.GITHUB_TOKEN?.trim() ?? '' : required('GITHUB_TOKEN'),
    githubApp,
    databaseUrl: required('DATABASE_URL'),
    redisUrl: process.env.REDIS_URL?.trim(),
    reportPoints: boundedInt('BUG_REPORT_POINTS', 10, 1, 10_000),
    contributionPoints: boundedInt('MERGED_PR_POINTS', 25, 1, 10_000),
    pollSeconds: boundedInt('GITHUB_POLL_SECONDS', 120, 60, 3600),
  };
}

