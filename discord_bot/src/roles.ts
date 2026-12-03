import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { type Guild, type Role } from 'discord.js';
import { discord, rankFor, rankName, ranks } from './server.ts';
import type { Store } from './store.ts';

const iconRoles = [
  { id: discord.roles.bot, icon: 'ddo-offline-bot' },
  { id: discord.roles.support, icon: 'support-staff' },
  { id: discord.roles.administrator, icon: 'project-administrator' },
  { id: discord.roles.developer, icon: 'project-developer' },
] as const;

const rankKey = (icon: string) => `rank_role:${icon}`;
const iconAsset = (name: string) => readFile(new URL(`../assets/roles/${name}.png`, import.meta.url));
const fingerprint = (asset: Buffer) => createHash('sha256').update(asset).digest('hex');

export class CommunityRoles {
  readonly store: Store;
  private readonly deniedIconEdits = new Map<string, string>();

  constructor(store: Store) {
    this.store = store;
  }

  async provision(guild: Guild, retryDeniedIcons = false): Promise<string[]> {
    return this.store.lock('ddo-role-provision', async db => {
      const roles = await guild.roles.fetch();
      const gradients = guild.features.some(feature => feature === 'ENHANCED_ROLE_COLORS');
      const icons = guild.features.some(feature => feature === 'ROLE_ICONS');
      const warnings: string[] = [];
      if (!gradients) warnings.push('Enhanced Role Styles are disabled. Bug Hunter roles use their primary colors.');
      if (!icons) warnings.push('Role Icons are disabled for this server. PNGs are bundled with the bot.');
      for (const rank of ranks) {
        const name = rankName(rank.title);
        const savedId = await this.store.setting(rankKey(rank.icon), db);
        let role = savedId ? roles.get(savedId) : undefined;
        role ??= roles.find(candidate => candidate.name === name && candidate.editable && candidate.permissions.bitfield === 0n);
        if (role && (!role.editable || role.permissions.bitfield !== 0n)) {
          warnings.push(`${name} needs a role with zero permissions below the bot.`);
          continue;
        }
        const colors = { primaryColor: rank.primary, ...(gradients ? { secondaryColor: rank.secondary } : {}) };
        const icon = icons ? await iconAsset(rank.icon) : undefined;
        if (!role) {
          role = await guild.roles.create({ name, colors, ...(icon ? { icon } : {}), permissions: [], reason: 'DDO Offline Bug Hunter ranks' });
          await this.store.saveSetting(rankKey(rank.icon), role.id, db);
          if (icon) await this.store.saveSetting(`role_art:${role.id}`, `${fingerprint(icon)}:${role.icon}`, db);
          continue;
        }
        const art = icon ? await this.store.setting(`role_art:${role.id}`, db) : undefined;
        const iconChanged = icon && art !== `${fingerprint(icon)}:${role.icon}`;
        if (role.name !== name || role.colors.primaryColor !== rank.primary || (gradients && role.colors.secondaryColor !== rank.secondary) || iconChanged) {
          role = await role.edit({ name, colors, ...(iconChanged ? { icon } : {}), reason: 'Sync DDO Offline Bug Hunter rank' });
          if (icon) await this.store.saveSetting(`role_art:${role.id}`, `${fingerprint(icon)}:${role.icon}`, db);
        }
        if (savedId !== role.id) await this.store.saveSetting(rankKey(rank.icon), role.id, db);
      }
      if (icons) {
        for (const target of iconRoles) {
          const role = roles.get(target.id);
          if (!role) {
            warnings.push(`Missing Discord role for ${target.icon}.`);
            continue;
          }
          if (!role.editable) {
            if (!role.icon) warnings.push(`The ${target.icon} role icon requires a manual upload in Discord.`);
            continue;
          }
          const asset = await iconAsset(target.icon);
          const hash = fingerprint(asset);
          if (await this.store.setting(`role_art:${role.id}`, db) === `${hash}:${role.icon}`) continue;
          const signature = `${hash}:${role.icon}:${role.position}:${guild.members.me?.roles.highest.position}`;
          const denied = `Discord blocked the ${target.icon} icon edit. An administrator can upload the PNG directly.`;
          if (!retryDeniedIcons && this.deniedIconEdits.get(role.id) === signature) {
            warnings.push(denied);
            continue;
          }
          try {
            const updated = await role.edit({ icon: asset, reason: 'DDO Offline role icon' });
            this.deniedIconEdits.delete(role.id);
            await this.store.saveSetting(`role_art:${role.id}`, `${hash}:${updated.icon}`, db);
          } catch (error) {
            const code = (error as { code?: number }).code;
            if (![50001, 50013, 50035].includes(code ?? 0)) throw error;
            this.deniedIconEdits.set(role.id, signature);
            warnings.push(denied);
          }
        }
      }
      return warnings;
    });
  }

  async syncMembers(guild: Guild) {
    await this.store.tryLock('ddo-member-roles', async db => {
      const settings = await db.query<{ key: string; value: string }>("SELECT key, value FROM settings WHERE key LIKE 'rank_role:%'");
      const rankIds = new Map(settings.rows.map(row => [row.key, row.value]));
      const rankRoles = new Map<string, Role>();
      for (const rank of ranks) {
        const id = rankIds.get(rankKey(rank.icon));
        const role = id ? guild.roles.cache.get(id) : undefined;
        if (role?.editable && role.permissions.bitfield === 0n) rankRoles.set(rank.icon, role);
      }
      const contributor = guild.roles.cache.get(discord.roles.contributor);
      const { rows } = await db.query<{ member: string; points: string; contributor: boolean; observed_at: Date }>(`WITH award AS (
        SELECT member, SUM(points) AS points, MAX(awarded_at) AS changed FROM score_events
        WHERE kind IN ('report','bounty') GROUP BY member
      ), approved AS (
        SELECT l.member, GREATEST(l.linked_at, MAX(a.recognized_at)) AS changed FROM github_links l
        JOIN contributor_acceptances a ON a.github_id = l.github_id GROUP BY l.member, l.linked_at
      ) SELECT COALESCE(a.member, p.member) AS member, COALESCE(a.points, 0) AS points,
        p.member IS NOT NULL AS contributor, now() AS observed_at
      FROM award a FULL JOIN approved p USING (member)
      LEFT JOIN discord_role_sync s ON s.member = COALESCE(a.member, p.member)
      WHERE (s.retry_after IS NULL OR s.retry_after <= now()) AND
        (s.checked_at IS NULL OR s.checked_at < GREATEST(a.changed, p.changed) OR s.checked_at < now() - interval '12 hours')
      ORDER BY s.checked_at NULLS FIRST, COALESCE(a.member, p.member) LIMIT 25`);
      for (const row of rows) {
        let retry = false;
        try {
          const member = await guild.members.fetch({ user: row.member, force: true });
          const rank = rankFor(Number(row.points));
          const desired = rank ? rankRoles.get(rank.icon) : undefined;
          if (row.contributor && !member.roles.cache.has(discord.roles.contributor)) {
            if (contributor?.editable) await member.roles.add(contributor.id, 'GitHub pull request approved or merged');
            else retry = true;
          }
          if (rank && !desired) retry = true;
          if (desired || !rank) {
            if (desired && rank && !member.roles.cache.has(desired.id)) {
              const previous=ranks.findLast(item=>{
                const existing=rankRoles.get(item.icon);
                return existing && member.roles.cache.has(existing.id);
              });
              await member.roles.add(desired.id, 'DDO Offline Bug Hunter rank');
              const alert=await this.store.setting(`rank_alert:${row.member}`,db);
              if ((!previous || previous.points<rank.points) && (alert==='public' || alert==='private')) {
                await db.query('INSERT INTO notification_queue(member,body,dedupe,channel) VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING',
                  [row.member,`<@${row.member}> reached **${rank.title}** in DDO Offline.`,`rank-up:${row.member}:${rank.icon}`,alert==='public' ? discord.channels.leaderboard : null]);
              }
            }
            for (const role of rankRoles.values()) {
              if (role.id !== desired?.id && member.roles.cache.has(role.id)) await member.roles.remove(role.id, 'DDO Offline Bug Hunter rank updated');
            }
          }
        } catch (error) {
          retry = true;
          if ((error as { code?: number }).code !== 10007) console.warn(`Role sync failed for Discord member ${row.member}.`);
        }
        await db.query(`INSERT INTO discord_role_sync (member, checked_at, retry_after)
          VALUES ($1, CASE WHEN $3 THEN 'epoch'::timestamptz ELSE $2::timestamptz END,
            CASE WHEN $3 THEN now() + interval '5 minutes' END)
          ON CONFLICT (member) DO UPDATE SET checked_at = excluded.checked_at, retry_after = excluded.retry_after`,
        [row.member, row.observed_at, retry]);
      }
      return true;
    });
  }
}
