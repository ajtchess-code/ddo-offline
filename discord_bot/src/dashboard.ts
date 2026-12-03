import { createHash } from 'node:crypto';
import { ActionRowBuilder, ButtonBuilder, ButtonStyle, ChannelType, escapeMarkdown, MessageFlags, type ContainerBuilder, type Guild } from 'discord.js';
import { noMentions, type Community } from './community.ts';
import { repo, repoUrl, UserError, type Issue, type Release } from './github.ts';
import { discord, roadmapStages, type RoadmapStatus } from './server.ts';
import type { Bounty } from './store.ts';
import { card, leaderboardCard, reportsPanel, supportPanel } from './ui.ts';

type Panel = keyof typeof discord.channels;
type PanelState = { message: string; hash: string; checked: number };
type KnownBug = { number: number; title: string };
type Changelog = { title: string; details: string };
export type RoadmapItem = { id: number; title: string; details: string; status: RoadmapStatus; github_url: string | null; votes: string };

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
        const recent: KnownBug[] = [];
        const snapshot = async (stream: AsyncIterable<Issue>, closed: boolean) => {
          let seen=0;
          for await (const issue of stream) {
            if (++seen>120) break;
            if (issue.pull_request) continue;
            const bugLabel=issue.labels?.some(label=>/^(?:type:\s*)?bug$/i.test(typeof label==='string'?label:label.name));
            if (approved.has(issue.number)) await db.query('UPDATE reports SET github_state=$3 WHERE issue=$1 AND linked_repo=$2 AND github_state IS DISTINCT FROM $3',
              [issue.number,repo,JSON.stringify({state:issue.state,labels:issue.labels,assignees:issue.assignees?.map(user=>user.login)})]);
            if (approved.has(issue.number) || bugLabel) (closed ? recent : open).push({number:issue.number,title:issue.title});
          }
        };
        await snapshot(github.openIssues(),false);
        await snapshot(github.recentClosedIssues(),true);
        await store.saveSetting('known_bugs', JSON.stringify(open.slice(0,10)), db);
        await store.saveSetting('issue_similarity', JSON.stringify([...open,...recent]), db);
        return true;
      }),
      store.tryLock('dashboard-releases', async db => {
        const releases=await github.releases();
        for (const release of [...releases].reverse()) {
          if (release.prerelease) continue;
          const issues=[...(release.body ?? '').matchAll(/\b(?:fix(?:es|ed)?|clos(?:es|ed)|resolv(?:es|ed))\s+#(\d+)/gi)].map(match=>Number(match[1])).filter(Number.isSafeInteger);
          if (!issues.length) continue;
          await db.query(`WITH changed AS (
            UPDATE reports SET fixed_release=$1,review_state='fixed',updated_at=now() WHERE issue=ANY($2::int[]) AND linked_repo=$3
            AND fixed_release IS NULL AND github_state->>'state'='closed' RETURNING id
          ), logged AS (INSERT INTO case_events(report,actor,action,note) SELECT id,'system','fixed in release',$1 FROM changed)
          INSERT INTO notification_queue(member,body,dedupe)
          SELECT f.member,'Report #'||changed.id||' was fixed in DDO Offline release '||$1||'.','release:'||changed.id||':'||f.member
          FROM changed JOIN case_followers f ON f.report=changed.id ON CONFLICT DO NOTHING`,[release.tag_name,issues,repo]);
        }
        await store.saveSetting('recent_releases', JSON.stringify(releases.map(({body,...rest})=>rest)), db);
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
      const panel=card('Known Bugs', `${items || empty}\n\n[Browse all GitHub issues](${repoUrl}/issues) · <#${discord.channels.reports}>`, 0xe68948);
      for (const issue of rows.slice(0,3)) panel.addActionRowComponents(new ActionRowBuilder<ButtonBuilder>().addComponents(
        new ButtonBuilder().setCustomId(`ddo:known-repro:${issue.number}`).setLabel(`Reproduce #${issue.number}`).setStyle(ButtonStyle.Secondary),
        new ButtonBuilder().setCustomId(`ddo:known-watch:${issue.number}`).setLabel(`Watch #${issue.number}`).setStyle(ButtonStyle.Secondary),
        new ButtonBuilder().setCustomId(`ddo:known-view:${issue.number}`).setLabel(`Workaround #${issue.number}`).setStyle(ButtonStyle.Secondary),
      ));
      return [panel];
    }
    if (panel === 'bounties') {
      const { rows } = await store.db.query<Bounty>("SELECT * FROM bounties WHERE status IN ('scheduled','open','claimed','submitted','needs_retest') ORDER BY (status = 'open') DESC, issue LIMIT 10");
      const items = rows.map(bounty => `• [#${bounty.issue}](${repoUrl}/issues/${bounty.issue}) ${plain(bounty.title, 75)} · **${bounty.points} pts** · ${bounty.status.replaceAll('_',' ')}\n-# ${bounty.good_first ? 'Good first bounty' : bounty.difficulty}${bounty.skills ? ` · ${plain(bounty.skills,70)}` : ''}${bounty.status==='scheduled' && bounty.opens_at ? ` · Opens <t:${Math.floor(bounty.opens_at.getTime()/1000)}:f>` : ''}`).join('\n');
      return [card('Bug Bounty Board', `${items || 'No active bounties right now.'}\n\nUse \`/github link\` to verify your account, then \`/bounty claim\` and \`/bounty submit\`.`, 0xd9ac52)];
    }
    if (panel === 'changelog') {
      const cached = await store.setting('recent_releases');
      const releases: Release[] = cached ? JSON.parse(cached) : [];
      const { rows } = await store.db.query<Changelog>('SELECT title, details FROM changelog_posts ORDER BY id DESC LIMIT 3');
      const sections=await store.db.query<{tag:string;section:string;summary:string}>('SELECT tag,section,summary FROM release_sections WHERE tag=ANY($1) ORDER BY section',[releases.map(release=>release.tag_name)]);
      const tags = releases.map(release => `• [${plain(release.name || release.tag_name, 100)}](${repoUrl}/releases/tag/${encodeURIComponent(release.tag_name)})${release.prerelease ? ' · Preview' : ''} · ${release.published_at?.slice(0, 10)}${sections.rows.filter(row=>row.tag===release.tag_name).map(row=>`\n-# ${row.section.replaceAll('_',' ')} · ${plain(row.summary,125)}`).join('')}`).join('\n');
      const updates = rows.map(item => `**${plain(item.title, 100)}**\n${plain(item.details, 280)}`).join('\n\n');
      const releaseCard = card('DDO Offline Changelog', `${tags || (cached ? 'No GitHub releases have been published.' : 'GitHub releases are syncing.')}\n\n[Full release notes](${repoUrl}/releases)`, 0x8d8df3);
      return updates ? [releaseCard, card('Development Updates', updates, 0x8d8df3)] : [releaseCard];
    }
    const { rows } = await store.db.query<RoadmapItem & { count: string }>(`SELECT id,title,details,status,count,github_url,votes FROM (
      SELECT id,title,details,status,github_url,(SELECT count(*) FROM roadmap_interest WHERE item=roadmap.id AND voted) AS votes,
      ROW_NUMBER() OVER (PARTITION BY status ORDER BY updated_at DESC, id DESC) AS lane_position,
      COUNT(*) OVER (PARTITION BY status) AS count FROM roadmap
    ) items WHERE lane_position <= 4 ORDER BY lane_position`);
    return roadmapStages.map((stage, index) => {
      const entries = rows.filter(row => row.status === stage.value);
      const items = entries.map(item => `**#${item.id} ${plain(item.title, 100)}**\n${plain(item.details, 145)}${item.github_url ? ` · [GitHub](${item.github_url})` : ''} · ${item.votes} votes`).join('\n\n');
      const extra = Number(entries[0]?.count ?? 0) - entries.length;
      return card(index === 0 ? 'DDO Offline Roadmap · Planned' : stage.name,
        `${items || 'No items in this stage.'}${extra > 0 ? `\n\n-# ${extra} older items in this stage.` : ''}`, [0x647aec,0xe5ae41,0x967dea,0xe45656,0x8996ac,0x45b986][index]);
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
