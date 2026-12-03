import {
  ChannelType, Client, escapeMarkdown, Events, GatewayIntentBits, MessageFlags,
  PermissionFlagsBits, type ChatInputCommandInteraction, type Interaction,
} from 'discord.js';
import { Community, noMentions } from './community.ts';
import { loadConfig } from './config.ts';
import { repoUrl, UserError } from './github.ts';
import type { Bounty, Report } from './store.ts';
import { bugForm, commands, leaderboardCard, publishForm, requiredText, supportPanel, ticketForm, verifyForm } from './ui.ts';

const config = loadConfig();
const community = new Community(config);
const { store } = community;
const client = new Client({ intents: [GatewayIntentBits.Guilds], allowedMentions: noMentions, rest: { timeout: 8_000 } });
const v2 = MessageFlags.IsComponentsV2;
const timers: NodeJS.Timeout[] = [];

function isStaff(interaction: Interaction): boolean {
  if (interaction.memberPermissions?.has(PermissionFlagsBits.Administrator)) return true;
  if (config.staffRole === config.guild) return false;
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
  const linkedIssue = report.issue ? ` � <${repoUrl}/issues/${report.issue}>` : '';
  return `**#${report.id}** � ${escapeMarkdown(report.title).slice(0, 100)} � ${report.status}${linkedIssue}`;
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
      const pull = bounty.pr ? ` � [PR #${bounty.pr}](${repoUrl}/pull/${bounty.pr})` : '';
      return `[#${bounty.issue}](${repoUrl}/issues/${bounty.issue}) ${escapeMarkdown(bounty.title).slice(0, 58)} � **${bounty.points} pts** � ${bounty.status}${pull}`;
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

async function publishBoard(interaction: ChatInputCommandInteraction) {
  const guild = guildOf(interaction);
  const channel = interaction.channel;
  if (channel?.type !== ChannelType.GuildText) throw new UserError('Use this command in a server text channel.');
  return store.lock('leaderboard-message', async db => {
    const saved = await store.setting('leaderboard_message', db);
    const [oldChannel, oldMessage] = saved?.split(':') ?? [];
    const components = [leaderboardCard(await store.scores(db))];
    if (oldChannel && oldMessage) {
      try {
        const previous = await guild.channels.fetch(oldChannel);
        if (previous?.type === ChannelType.GuildText) {
          if (oldChannel === channel.id) {
            await previous.messages.edit(oldMessage, { components, allowedMentions: noMentions });
            return 'Updated the existing leaderboard in this channel.';
          }
        }
      } catch (error) {
        if (![10003, 10008].includes((error as { code: number }).code)) throw error;
      }
    }
    const message = await channel.send({ flags: v2, components, allowedMentions: noMentions });
    await store.saveSetting('leaderboard_message', `${channel.id}:${message.id}`, db);
    if (oldChannel && oldChannel !== channel.id && oldMessage) {
      try {
        const previous = await guild.channels.fetch(oldChannel);
        if (previous?.type === ChannelType.GuildText) await previous.messages.delete(oldMessage);
      } catch (error) { logError('Previous leaderboard could not be removed', error); }
    }
    return `Leaderboard published in <#${channel.id}>.`;
  });
}

async function refreshBoard() {
  await store.tryLock('leaderboard-message', async db => {
    const saved = await store.setting('leaderboard_message', db);
    if (!saved) return false;
    const [channelId, messageId] = saved.split(':');
    const scores = await store.scores(db);
    const snapshot = JSON.stringify(scores);
    if (await store.setting('leaderboard_snapshot', db) === `${saved}:${snapshot}`) return false;
    try {
      const channel = await client.channels.fetch(channelId);
      if (channel?.type !== ChannelType.GuildText || channel.guildId !== config.guild) return false;
      await channel.messages.edit(messageId, { components: [leaderboardCard(scores)], allowedMentions: noMentions });
      await store.saveSetting('leaderboard_snapshot', `${saved}:${snapshot}`, db);
    } catch (error) {
      if (![10003, 10008].includes((error as { code: number }).code)) throw error;
      await db.query("DELETE FROM settings WHERE key IN ('leaderboard_message','leaderboard_snapshot')");
    }
    return true;
  });
}

async function dispatch(interaction: Interaction) {
  if (interaction.guildId !== config.guild) return;
  if (interaction.isButton()) {
    if (interaction.customId === 'ddo:open-report') return interaction.showModal(bugForm());
    if (interaction.customId === 'ddo:open-ticket') return interaction.showModal(ticketForm());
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
  if (command === 'leaderboard' && sub === 'show') {
    await interaction.deferReply();
    return interaction.editReply({ flags: v2, components: [leaderboardCard(await store.scores())], allowedMentions: noMentions });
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
    case 'github':
      content = sub === 'link' ? await community.startLink(interaction.user.id)
        : await community.creditPull(interaction.options.getInteger('pr', true), interaction.user.id);
      break;
    case 'leaderboard':
      requireStaff(interaction);
      content = await publishBoard(interaction);
      break;
    case 'support-panel': {
      requireStaff(interaction);
      const channel = interaction.channel;
      if (channel?.type !== ChannelType.GuildText) throw new UserError('Use this command in a server text channel.');
      await channel.send({ flags: v2, components: [supportPanel()], allowedMentions: noMentions });
      content = 'Posted the DDO Offline support panel.';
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
      console.error('Set DISCORD_STAFF_ROLE_ID to a staff role and DISCORD_TICKET_CATEGORY_ID to a category in the configured server.');
      await shutdown(1);
      return;
    }
    await guild.commands.set(commands);
    periodic('GitHub contribution sync failed', config.pollSeconds, () => community.pollMerges());
    periodic('Leaderboard refresh failed', 30, refreshBoard);
    console.log(`DDO Offline connected as ${ready.user.tag}.`);
  })().catch(async error => {
    logError('Bot setup failed', error);
    await shutdown(1);
  });
});

for (const signal of ['SIGINT', 'SIGTERM'] as const) process.once(signal, () => void shutdown());
try {
  await store.init(config.guild);
  await client.login(config.discordToken);
} catch (error) {
  logError('Bot startup failed', error);
  await shutdown(1);
}
