import {
  ChannelType, Client, escapeMarkdown, Events, GatewayIntentBits, MessageFlags,
  PermissionFlagsBits, type ChatInputCommandInteraction, type Interaction,
} from 'discord.js';
import { Community, noMentions } from './community.ts';
import { loadConfig } from './config.ts';
import { Dashboard } from './dashboard.ts';
import { repoUrl, UserError } from './github.ts';
import { startLocalRedis } from './local-redis.ts';
import { CommunityRoles } from './roles.ts';
import { discord, roadmapStages } from './server.ts';
import type { Bounty, Report } from './store.ts';
import { accountLinkCard, bugForm, commands, leaderboardCard, projectForm, publishForm, requiredText, ticketForm, verifyForm } from './ui.ts';

const config = loadConfig();
const community = new Community(config);
const { store } = community;
const dashboard = new Dashboard(community);
const roles = new CommunityRoles(store);
const client = new Client({ intents: [GatewayIntentBits.Guilds], allowedMentions: noMentions, rest: { timeout: 8_000 } });
const v2 = MessageFlags.IsComponentsV2;
const timers: NodeJS.Timeout[] = [];
const localRedisShutdown = new AbortController();

function isStaff(interaction: Interaction): boolean {
  if (interaction.memberPermissions?.has(PermissionFlagsBits.Administrator)) return true;
  const roles = interaction.member?.roles;
  return Boolean(roles && (Array.isArray(roles) ? roles.includes(config.staffRole) : roles.cache.has(config.staffRole)));
}

function requireStaff(interaction: Interaction) {
  if (!isStaff(interaction)) throw new UserError('This action is restricted to DDO Offline staff.');
}

function logError(context: string, error: unknown) {
  const cause = error as { name?: string; code?: string | number; message?: string };
  console.error(context, cause?.name ?? 'Error', cause?.code ?? '', cause?.message?.startsWith('GitHub API ') ? cause.message : '');
}

function guildOf(interaction: Interaction) {
  if (!interaction.guild) throw new UserError('The Discord server is temporarily unavailable.');
  return interaction.guild;
}

async function notifyStaff(message: string) {
  if (!config.staffChannel) return;
  try {
    const guild = client.guilds.cache.get(config.guild);
    const channel = await guild?.channels.fetch(config.staffChannel);
    if (channel?.type === ChannelType.GuildText && !channel.permissionsFor(channel.guild.roles.everyone).has('ViewChannel')) {
      await channel.send({ content: message, allowedMentions: noMentions });
    }
  } catch (error) {
    logError('Staff notification failed', error);
  }
}

function reportLine(report: Report) {
  const linkedIssue = report.issue ? ` · <${repoUrl}/issues/${report.issue}>` : '';
  return `**#${report.id}** · ${escapeMarkdown(report.title).slice(0, 100)} · ${report.status}${linkedIssue}`;
}

async function bugCommand(interaction: ChatInputCommandInteraction, sub: string): Promise<string> {
  const member = interaction.user.id;
  if (sub === 'mine' || sub === 'queue') {
    if (sub === 'queue') requireStaff(interaction);
    const result = sub === 'mine'
      ? await store.db.query<Report>('SELECT * FROM reports WHERE reporter = $1 ORDER BY id DESC LIMIT 10', [member])
      : await store.db.query<Report>("SELECT * FROM reports WHERE status IN ('pending','publishing') ORDER BY id LIMIT 10");
    return result.rows.map(reportLine).join('\n') || 'There are no reports to display.';
  }
  const id = interaction.options.getInteger('report', true);
  if (sub === 'view') {
    const report = (await store.db.query<Report>('SELECT * FROM reports WHERE id = $1', [id])).rows[0];
    if (!report || (report.reporter !== member && !isStaff(interaction))) throw new UserError('That report is unavailable.');
    const reason = report.reason ? `\n**Review note** ${report.reason}` : '';
    const header = `${reportLine(report)}\n**Version** ${report.version}\n\n`;
    return `${header}${report.details.slice(0, 1980 - header.length - reason.length)}${reason}`;
  }
  requireStaff(interaction);
  if (sub === 'resume') return community.publishReport(id, member);
  const reason = requiredText(interaction.options.getString('reason', true));
  const result = await store.db.query("UPDATE reports SET status = 'rejected', reason = $2, reviewed_by = $3 WHERE id = $1 AND status = 'pending'", [id, reason, member]);
  if (!result.rowCount) throw new UserError('Only pending reports can be rejected.');
  return `Report #${id} rejected. The reporter can see your reason with \`/bug view\`.`;
}

async function bountyCommand(interaction: ChatInputCommandInteraction, sub: string): Promise<string> {
  const member = interaction.user.id;
  if (sub === 'list') {
    const { rows } = await store.db.query<Bounty>("SELECT * FROM bounties WHERE status IN ('open','claimed','submitted') ORDER BY (status = 'open') DESC, issue LIMIT 10");
    return rows.map(bounty => {
      const pull = bounty.pr ? ` · [PR #${bounty.pr}](${repoUrl}/pull/${bounty.pr})` : '';
      return `[#${bounty.issue}](${repoUrl}/issues/${bounty.issue}) ${escapeMarkdown(bounty.title).slice(0, 58)} · **${bounty.points} pts** · ${bounty.status}${pull}`;
    }).join('\n') || 'There are no active bounties.';
  }
  const issue = interaction.options.getInteger('issue', true);
  if (sub === 'claim') return community.claimBounty(issue, member);
  if (sub === 'submit') {
    const pr = interaction.options.getInteger('pr', true);
    const result = await community.submitBounty(issue, pr, member);
    void notifyStaff(`Bounty #${issue} was submitted with PR #${pr}. Review the fix and use \`/bounty approve\` after merge.`);
    return result;
  }
  if (sub === 'release') return community.releaseBounty(issue, member, isStaff(interaction));
  requireStaff(interaction);
  if (sub === 'create') return community.createBounty(issue, interaction.options.getInteger('points', true), member);
  if (sub === 'approve') return community.approveBounty(issue, member);
  const result = await store.db.query("UPDATE bounties SET status = 'cancelled', pr = NULL, claimant = NULL, github_id = NULL WHERE issue = $1 AND status IN ('open','claimed','submitted')", [issue]);
  if (!result.rowCount) throw new UserError('Only active bounties can be cancelled.');
  return `Bounty #${issue} cancelled.`;
}

async function dispatch(interaction: Interaction) {
  if (interaction.guildId !== config.guild) return;
  if (interaction.isButton()) {
    if (interaction.customId === 'ddo:open-report') return interaction.showModal(bugForm());
    if (interaction.customId === 'ddo:open-ticket') return interaction.showModal(ticketForm());
    if (interaction.customId === 'ddo:github-verify') return interaction.showModal(verifyForm());
    if (interaction.customId === 'ddo:github-start') {
      await interaction.deferReply({ flags: MessageFlags.Ephemeral });
      const link = await community.startLink(interaction.user.id);
      return interaction.editReply({ flags: v2, components: [accountLinkCard(link)] });
    }
    if (interaction.customId === 'ddo:open-board') {
      await interaction.deferReply({ flags: MessageFlags.Ephemeral });
      return interaction.editReply({ flags: v2, components: [leaderboardCard(await store.scores())] });
    }
    return;
  }
  if (interaction.isModalSubmit() && interaction.customId.startsWith('ddo:')) {
    await interaction.deferReply({ flags: MessageFlags.Ephemeral });
    const field = (id: string) => requiredText(interaction.fields.getTextInputValue(id));
    const member = interaction.user.id;
    let content: string;
    if (interaction.customId === 'ddo:report') {
      const { rows } = await store.db.query<{ id: number }>(`INSERT INTO reports (interaction_id, reporter, title, version, details)
        VALUES ($1,$2,$3,$4,$5) ON CONFLICT (interaction_id) DO UPDATE SET interaction_id = excluded.interaction_id RETURNING id`,
      [interaction.id, member, field('title'), field('version'), field('details')]);
      content = `Bug report #${rows[0].id} was sent to staff. Track it with \`/bug mine\`.`;
      void notifyStaff(`New bug report #${rows[0].id}. Use \`/bug view\` to review it.`);
    } else if (interaction.customId === 'ddo:ticket') {
      content = await community.openTicket(guildOf(interaction), member, field('subject'), field('details'));
    } else if (interaction.customId === 'ddo:verify') {
      content = await community.verifyLink(member, field('login'));
    } else if (/^ddo:(?:roadmap(?::\d+)?|changelog)$/.test(interaction.customId)) {
      requireStaff(interaction);
      const [, kind, id] = interaction.customId.split(':');
      const title = field('title');
      const details = field('details');
      if (kind === 'changelog') {
        await store.db.query(`INSERT INTO changelog_posts (interaction_id,title,details,posted_by) VALUES ($1,$2,$3,$4)
          ON CONFLICT (interaction_id) DO NOTHING`, [interaction.id, title, details, member]);
        content = `Saved the update for <#${discord.channels.changelog}>.`;
      } else if (id) {
        const result = await store.db.query('UPDATE roadmap SET title = $2, details = $3, updated_by = $4, updated_at = now() WHERE id = $1', [Number(id), title, details, member]);
        if (!result.rowCount) throw new UserError('That roadmap item does not exist.');
        content = `Updated roadmap item #${id} in <#${discord.channels.roadmap}>.`;
      } else {
        const { rows } = await store.db.query<{ id: number }>(`INSERT INTO roadmap (interaction_id,title,details,updated_by) VALUES ($1,$2,$3,$4)
          ON CONFLICT (interaction_id) DO UPDATE SET interaction_id = excluded.interaction_id RETURNING id`, [interaction.id, title, details, member]);
        content = `Added planned roadmap item #${rows[0].id} in <#${discord.channels.roadmap}>.`;
      }
      void dashboard.publish(guildOf(interaction), kind === 'roadmap' ? 'roadmap' : 'changelog').catch(error => logError('Could not refresh project panel', error));
    } else {
      const match = /^ddo:publish:(\d+)$/.exec(interaction.customId);
      if (!match) throw new UserError('That form is no longer available.');
      requireStaff(interaction);
      content = await community.publishReport(Number(match[1]), member, { title: field('title'), body: field('details') });
    }
    return interaction.editReply({ content, allowedMentions: noMentions });
  }
  if (!interaction.isChatInputCommand()) return;
  const command = interaction.commandName;
  const sub = interaction.options.getSubcommand(false) ?? '';
  if (command === 'bug' && sub === 'report') return interaction.showModal(bugForm());
  if (command === 'ticket' && sub === 'open') return interaction.showModal(ticketForm());
  if (command === 'github' && sub === 'verify') return interaction.showModal(verifyForm());
  if (command === 'bug' && sub === 'accept') {
    requireStaff(interaction);
    return interaction.showModal(publishForm(interaction.options.getInteger('report', true)));
  }
  if (command === 'roadmap' && ['add', 'edit'].includes(sub)) {
    requireStaff(interaction);
    return interaction.showModal(projectForm('roadmap', sub === 'edit' ? interaction.options.getInteger('item', true) : undefined));
  }
  if (command === 'changelog' && sub === 'post') {
    requireStaff(interaction);
    return interaction.showModal(projectForm('changelog'));
  }
  if (command === 'github' && sub === 'link') {
    await interaction.deferReply({ flags: MessageFlags.Ephemeral });
    const link = await community.startLink(interaction.user.id);
    return interaction.editReply({ flags: v2, components: [accountLinkCard(link)] });
  }
  if ((command === 'roadmap' || command === 'changelog') && sub === 'show') {
    await interaction.deferReply({ flags: MessageFlags.Ephemeral });
    return interaction.editReply({ flags: v2, components: await dashboard.components(command), allowedMentions: noMentions });
  }
  if (command === 'leaderboard' && ['show', 'community'].includes(sub)) {
    await interaction.deferReply();
    const category = sub === 'community' ? 'community' : 'bug';
    return interaction.editReply({ flags: v2, components: [leaderboardCard(await store.scores(store.db, category), category)], allowedMentions: noMentions });
  }
  await interaction.deferReply({ flags: MessageFlags.Ephemeral });
  let content: string;
  switch (command) {
    case 'bug': content = await bugCommand(interaction, sub); break;
    case 'ticket':
      content = await community.closeTicket(guildOf(interaction), interaction.channelId, interaction.user.id,
        isStaff(interaction), interaction.options.getString('reason')?.trim() || 'Closed in Discord.');
      break;
    case 'bounty': content = await bountyCommand(interaction, sub); break;
    case 'github': {
      if (sub === 'status') {
        const account = await store.link(interaction.user.id);
        const { rows } = await store.db.query<{ eligible: boolean; points: string }>(`SELECT
          EXISTS (SELECT 1 FROM contributor_acceptances WHERE github_id = $2) AS eligible,
          COALESCE((SELECT SUM(points) FROM point_awards WHERE kind = 'contribution' AND member = $1), 0) AS points`, [account.member, account.github_id]);
        content = `Linked to **${escapeMarkdown(account.login)}** · **${rows[0].points}** GitHub points.\n${rows[0].eligible ? 'Eligible for the contributor role.' : 'Your contributor role unlocks after a maintainer approves or merges one of your pull requests.'}`;
      } else content = await community.creditPull(interaction.options.getInteger('pr', true), interaction.user.id);
      break;
    }
    case 'leaderboard':
    case 'support-panel': {
      requireStaff(interaction);
      const panel = command === 'leaderboard' ? 'leaderboard' : 'support';
      const updated = await dashboard.publish(guildOf(interaction), panel, true);
      content = updated ? `Updated the panel in <#${discord.channels[panel]}>.` : 'That panel is already refreshing.';
      break;
    }
    case 'roadmap': {
      requireStaff(interaction);
      const item = interaction.options.getInteger('item', true);
      const stage = roadmapStages.find(entry => entry.value === interaction.options.getString('stage', true));
      if (!stage) throw new UserError('Choose a roadmap stage.');
      const result = await store.db.query('UPDATE roadmap SET status = $2, updated_by = $3, updated_at = now() WHERE id = $1', [item, stage.value, interaction.user.id]);
      if (!result.rowCount) throw new UserError('That roadmap item does not exist.');
      void dashboard.publish(guildOf(interaction), 'roadmap').catch(error => logError('Could not refresh the roadmap', error));
      content = `Moved roadmap item #${item} to **${stage.name}**.`;
      break;
    }
    case 'ddo-setup': {
      requireStaff(interaction);
      const guild = guildOf(interaction);
      const warnings = await dashboard.refresh(guild, true);
      try { warnings.push(...await roles.provision(guild, true)); }
      catch (error) { logError('Role setup failed', error); warnings.push('Role setup needs attention. Check the bot’s Manage Roles permission and role hierarchy.'); }
      content = ['Refreshed DDO Offline setup.', ...warnings].join('\n');
      break;
    }
    default: content = 'This command is unavailable.';
  }
  return interaction.editReply({ content: content.slice(0, 2000), allowedMentions: noMentions });
}

client.on(Events.InteractionCreate, interaction => {
  void dispatch(interaction).catch(async error => {
    if (!(error instanceof UserError)) logError('Discord interaction failed', error);
    if (!interaction.isRepliable()) return;
    const content = error instanceof UserError ? error.message : 'DDO Offline could not finish this request. Try again or contact staff.';
    if (interaction.deferred || interaction.replied) await interaction.editReply({ content, allowedMentions: noMentions });
    else await interaction.reply({ content, flags: MessageFlags.Ephemeral, allowedMentions: noMentions });
  }).catch(error => logError('Could not deliver interaction response', error));
});

function periodic(label: string, seconds: number, task: () => Promise<void>) {
  let running = false;
  const run = async () => {
    if (running) return;
    running = true;
    try { await task(); } catch (error) { logError(label, error); } finally { running = false; }
  };
  timers.push(setInterval(() => void run(), seconds * 1000));
  void run();
}

async function shutdown(exitCode = 0) {
  for (const timer of timers) clearInterval(timer);
  localRedisShutdown.abort();
  client.destroy();
  await store.close();
  process.exitCode = exitCode;
}

client.on(Events.Error, error => logError('Discord client error', error));
client.once(Events.ClientReady, ready => {
  void (async () => {
    const guild = await ready.guilds.fetch(config.guild);
    const staffRole = await guild.roles.fetch(config.staffRole);
    const ticketCategory = await guild.channels.fetch(config.ticketCategory);
    if (!staffRole || staffRole.id === guild.id || ticketCategory?.type !== ChannelType.GuildCategory) {
      console.error('The configured server does not have the DDO Offline Support Staff role or support category.');
      await shutdown(1);
      return;
    }
    const bugs = await guild.channels.fetch(discord.categories.bugs).catch(() => null);
    if (bugs?.type !== ChannelType.GuildCategory) console.warn('The configured DDO Offline bug category is unavailable.');
    await guild.commands.set(commands);
    periodic('GitHub contribution sync failed', config.pollSeconds, () => community.pollMerges());
    periodic('GitHub review sync failed', config.pollSeconds, () => community.pollApprovals());
    periodic('GitHub dashboard sync failed', config.pollSeconds, () => dashboard.syncGitHub());
    periodic('Discord panels failed', 30, async () => {
      for (const warning of await dashboard.refresh(guild)) console.warn(warning);
    });
    periodic('Discord role setup failed', 600, async () => {
      for (const warning of await roles.provision(guild, true)) console.warn(warning);
    });
    periodic('Discord member role sync failed', 30, () => roles.syncMembers(guild));
    console.log(`DDO Offline connected as ${ready.user.tag}.`);
    process.send?.('ddo:ready');
  })().catch(async error => {
    logError('Bot setup failed', error);
    await shutdown(1);
  });
});

for (const signal of ['SIGINT', 'SIGTERM'] as const) process.once(signal, () => void shutdown());
try {
  await store.init(config.guild);
  void startLocalRedis(config.redisUrl, localRedisShutdown.signal).catch(error => {
    if (localRedisShutdown.signal.aborted) return;
    console.warn(`Could not start local Redis. The bot will use PostgreSQL for its leaderboard. ${error instanceof Error ? error.message : ''}`);
  });
  await client.login(config.discordToken);
} catch (error) {
  logError('Bot startup failed', error);
  await shutdown(1);
}
