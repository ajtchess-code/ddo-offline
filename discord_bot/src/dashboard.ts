import { createHash } from 'node:crypto';
import { ChannelType, escapeMarkdown, MessageFlags, type ContainerBuilder, type Guild } from 'discord.js';
import { noMentions, type Community } from './community.ts';
import { repoUrl, UserError, type Release } from './github.ts';
import { discord, roadmapStages, type RoadmapStatus } from './server.ts';
import type { Bounty } from './store.ts';
import { card, leaderboardCard, reportsPanel, supportPanel } from './ui.ts';

type Panel = keyof typeof discord.channels;
type PanelState = { message: string; hash: string; checked: number };
type KnownBug = { number: number; title: string };
type Changelog = { title: string; details: string };
export type RoadmapItem = { id: number; title: string; details: string; status: RoadmapStatus };

function plain(text: string, max: number): string {
  const oneLine = text.replace(/\s+/g, ' ');
  return escapeMarkdown(oneLine.length > max ? `${oneLine.slice(0, max - 1)}…` : oneLine);
}

export class Dashboard {
  readonly community: Community;

  constructor(community: Community) {
    this.community = community;
  }

  async syncGitHub() {
    const { store, github } = this.community;
    const results = await Promise.allSettled([
      store.tryLock('dashboard-known-bugs', async db => {
        const { rows } = await db.query<{ issue: number }>("SELECT issue FROM reports WHERE status = 'accepted' AND issue IS NOT NULL");
        const approved = new Set(rows.map(row => row.issue));
        const open: KnownBug[] = [];
        for await (const issue of github.openIssues()) {
          const bugLabel = issue.labels?.some(label => /^(?:type:\s*)?bug$/i.test(typeof label === 'string' ? label : label.name));
          if (!issue.pull_request && (approved.has(issue.number) || bugLabel)) open.push({ number: issue.number, title: issue.title });
          if (open.length === 10) break;
        }
        await store.saveSetting('known_bugs', JSON.stringify(open), db);
        return true;
      }),
      store.tryLock('dashboard-releases', async db => {
        await store.saveSetting('recent_releases', JSON.stringify(await github.releases()), db);
        return true;
      }),
    ]);
    for (const result of results) if (result.status === 'rejected') console.warn('A GitHub dashboard feed could not refresh.');
  }

  async components(panel: Panel): Promise<ContainerBuilder[]> {
    const { store } = this.community;
    if (panel === 'support') return [supportPanel()];
    if (panel === 'reports') return [reportsPanel()];
    if (panel === 'leaderboard') return [leaderboardCard(await store.scores())];
    if (panel === 'knownBugs') {
      const cached = await store.setting('known_bugs');
      const rows: KnownBug[] = cached ? JSON.parse(cached) : [];
      const items = rows.map(bug => `• [#${bug.number}](${repoUrl}/issues/${bug.number}) ${plain(bug.title, 105)}`).join('\n');
      const empty = cached ? 'No open bugs are listed right now.' : 'The GitHub issue list is syncing.';
      return [card('Known Bugs', `${items || empty}\n\n[Browse all GitHub issues](${repoUrl}/issues) · <#${discord.channels.reports}>`, 0xe68948)];
    }
    if (panel === 'bounties') {
      const { rows } = await store.db.query<Bounty>("SELECT * FROM bounties WHERE status IN ('open','claimed','submitted') ORDER BY (status = 'open') DESC, issue LIMIT 10");
      const items = rows.map(bounty => `• [#${bounty.issue}](${repoUrl}/issues/${bounty.issue}) ${plain(bounty.title, 90)} · **${bounty.points} pts** · ${bounty.status}`).join('\n');
      return [card('Bug Bounty Board', `${items || 'No active bounties right now.'}\n\nUse \`/github link\` to verify your account, then \`/bounty claim\` and \`/bounty submit\`.`, 0xd9ac52)];
    }
    if (panel === 'changelog') {
      const cached = await store.setting('recent_releases');
      const releases: Release[] = cached ? JSON.parse(cached) : [];
      const { rows } = await store.db.query<Changelog>('SELECT title, details FROM changelog_posts ORDER BY id DESC LIMIT 3');
      const tags = releases.map(release => `• [${plain(release.name || release.tag_name, 100)}](${repoUrl}/releases/tag/${encodeURIComponent(release.tag_name)})${release.prerelease ? ' · Preview' : ''} · ${release.published_at?.slice(0, 10)}`).join('\n');
      const updates = rows.map(item => `**${plain(item.title, 100)}**\n${plain(item.details, 280)}`).join('\n\n');
      const releaseCard = card('DDO Offline Changelog', `${tags || (cached ? 'No GitHub releases have been published.' : 'GitHub releases are syncing.')}\n\n[Full release notes](${repoUrl}/releases)`, 0x8d8df3);
      return updates ? [releaseCard, card('Development Updates', updates, 0x8d8df3)] : [releaseCard];
    }
    const { rows } = await store.db.query<RoadmapItem & { count: string }>(`SELECT id, title, details, status, count FROM (
      SELECT id, title, details, status, ROW_NUMBER() OVER (PARTITION BY status ORDER BY updated_at DESC, id DESC) AS lane_position,
      COUNT(*) OVER (PARTITION BY status) AS count FROM roadmap
    ) items WHERE lane_position <= 4 ORDER BY lane_position`);
    return roadmapStages.map((stage, index) => {
      const entries = rows.filter(row => row.status === stage.value);
      const items = entries.map(item => `**#${item.id} ${plain(item.title, 100)}**\n${plain(item.details, 200)}`).join('\n\n');
      const extra = Number(entries[0]?.count ?? 0) - entries.length;
      return card(index === 0 ? 'DDO Offline Roadmap · Planned' : stage.name,
        `${items || 'No items in this stage.'}${extra > 0 ? `\n\n-# ${extra} older items in this stage.` : ''}`, [0x647aec, 0xe5ae41, 0x45b986][index]);
    });
  }

  async publish(guild: Guild, panel: Panel, force = false): Promise<boolean> {
    const { store } = this.community;
    const components = await this.components(panel);
    const hash = createHash('sha256').update(JSON.stringify(components.map(component => component.toJSON()))).digest('hex');
    const key = `dashboard:${panel}`;
    const result = await store.tryLock(key, async db => {
      const saved = await store.setting(key, db);
      const state: PanelState | undefined = saved ? JSON.parse(saved) : undefined;
      if (!force && state?.hash === hash && Date.now() - state.checked < 600_000) return true;
      const channel = await guild.channels.fetch(discord.channels[panel]);
      if (channel?.type !== ChannelType.GuildText) throw new UserError(`Configured ${panel} channel is unavailable.`);
      let message = state?.message;
      if (!message && panel === 'leaderboard') {
        const [previousChannel, previousMessage] = (await store.setting('leaderboard_message', db))?.split(':') ?? [];
        if (previousChannel === channel.id) message = previousMessage;
      }
      if (message) {
        try {
          await channel.messages.edit(message, { components, allowedMentions: noMentions });
        } catch (error) {
          if ((error as { code?: number }).code !== 10008) throw error;
          message = undefined;
        }
      }
      if (!message) {
        const sent = await channel.send({ flags: MessageFlags.IsComponentsV2, components, allowedMentions: noMentions,
          nonce: `ddo-dashboard-${panel}`, enforceNonce: true });
        message = sent.id;
      }
      await store.saveSetting(key, JSON.stringify({ message, hash, checked: Date.now() }), db);
      return true;
    });
    return result ?? false;
  }

  async refresh(guild: Guild, force = false): Promise<string[]> {
    const names = Object.keys(discord.channels) as Panel[];
    const results = await Promise.allSettled(names.map(panel => this.publish(guild, panel, force)));
    return results.flatMap((result, index) => result.status === 'fulfilled' ? [] : [`Could not update <#${discord.channels[names[index]]}>.`]);
  }
}
