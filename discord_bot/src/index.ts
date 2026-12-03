import {
  ActionRowBuilder, ButtonBuilder, ButtonStyle, ChannelType, Client, escapeMarkdown, Events, GatewayIntentBits, MessageFlags,
  PermissionFlagsBits, type ChatInputCommandInteraction, type Interaction, type InteractionEditReplyOptions,
} from 'discord.js';
import { Community, noMentions } from './community.ts';
import { Casework, redact } from './casework.ts';
import { runCaseCommand } from './case-commands.ts';
import { runTicketCommand } from './ticket-commands.ts';
import { runBountyWorkflow, sweepBounties } from './bounty-workflows.ts';
import { communityAction } from './community-actions.ts';
import { loadConfig } from './config.ts';
import { Dashboard } from './dashboard.ts';
import { repo, repoUrl, UserError } from './github.ts';
import { Integrations } from './integrations.ts';
import { startLocalRedis } from './local-redis.ts';
import { CommunityRoles } from './roles.ts';
import { discord, roadmapStages } from './server.ts';
import type { Bounty } from './store.ts';
import { accountLinkCard, bountyForm, bugForm, card, caseDetailsForm, commands, confirmationForm, leaderboardCard, projectForm, publishForm, requiredText, ticketForm, verifyForm } from './ui.ts';

const config = loadConfig();
const community = new Community(config);
const cases = new Casework(community);
const { store } = community;
const dashboard = new Dashboard(community);
const roles = new CommunityRoles(store);
const client = new Client({ intents: [GatewayIntentBits.Guilds, ...(process.env.DDO_FULL_TRANSCRIPTS === 'true' ? [GatewayIntentBits.MessageContent] : [])], allowedMentions: noMentions, rest: { timeout: 8_000 } });
const integrations = new Integrations(community,client);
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
  const result = await store.db.query(`WITH changed AS (UPDATE bounties SET status='cancelled',pr=NULL,claimant=NULL,github_id=NULL
    WHERE issue=$1 AND status IN ('scheduled','open','claimed','submitted','needs_retest') RETURNING issue),
    cleared AS (DELETE FROM bounty_partners WHERE issue IN (SELECT issue FROM changed)) SELECT issue FROM changed`,[issue]);
  if (!result.rows[0]) throw new UserError('Only active bounties can be cancelled.');
  return `Bounty #${issue} cancelled.`;
}

async function dispatch(interaction: Interaction) {
  if (interaction.guildId !== config.guild) return;
  if (interaction.isAutocomplete() && interaction.commandName==='tester') {
    const campaign=interaction.options.get('campaign')?.value;
    const search=interaction.options.getFocused().toLowerCase();
    const { rows }=typeof campaign==='number' ? await store.db.query<{areas:string[]}>('SELECT areas FROM test_campaigns WHERE id=$1 AND active',[campaign]) : {rows:[]};
    return interaction.respond((rows[0]?.areas ?? []).filter(area=>area.toLowerCase().includes(search)).map(area=>({name:area,value:area})));
  }
  if (interaction.isButton()) {
    const caseButton=/^ddo:case-(more|skip):(\d+)$/.exec(interaction.customId);
    if (caseButton) {
      const id=Number(caseButton[2]);
      if (caseButton[1]==='more') return interaction.showModal(caseDetailsForm(id));
      await interaction.deferReply({flags:MessageFlags.Ephemeral});
      await cases.followup(id,interaction.user.id);
      void notifyStaff(`Report #${id} was sent without reproduction steps.`);
      return interaction.editReply(`Report #${id} is available to staff. You can add details later with \`/bug details\`.`);
    }
    const knownButton=/^ddo:known-repro:(\d+)$/.exec(interaction.customId);
    if (knownButton) return interaction.showModal(confirmationForm(Number(knownButton[1])));
    const knownAction=/^ddo:known-(watch|view):(\d+)$/.exec(interaction.customId);
    if (knownAction) {
      await interaction.deferReply({flags:MessageFlags.Ephemeral});
      const issue=Number(knownAction[2]);
      return interaction.editReply({content:knownAction[1]==='watch' ? await cases.watchIssue(issue,interaction.user.id) : await cases.workaround(issue),allowedMentions:noMentions});
    }
    if (interaction.customId==='ddo:ticket-help') {
      const help=card('DDO Offline support',`Use \`/help troubleshoot\` for launcher, installation, and loading problems. Check <#${discord.channels.knownBugs}> for current bugs. If you still need help, open a private ticket.`)
        .addActionRowComponents(new ActionRowBuilder<ButtonBuilder>().addComponents(
          new ButtonBuilder().setCustomId('ddo:open-ticket').setStyle(ButtonStyle.Primary).setLabel('Continue to private ticket'),
        ));
      return interaction.reply({flags:[MessageFlags.IsComponentsV2,MessageFlags.Ephemeral],components:[help]});
    }
    if (interaction.customId === 'ddo:open-report') return interaction.showModal(bugForm());
    if (interaction.customId === 'ddo:open-ticket') return interaction.showModal(ticketForm());
    if (interaction.customId === 'ddo:github-verify') return interaction.showModal(verifyForm());
    if (interaction.customId === 'ddo:github-start') {
      await interaction.deferReply({ flags: MessageFlags.Ephemeral });
      const link = await community.startLink(interaction.user.id);
      return interaction.editReply({ flags: v2, components: [accountLinkCard(link,link.pending ? await integrations.githubLinkUrl(interaction.user.id) : undefined)] });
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
      const category=interaction.fields.getStringSelectValues('category')[0];
      const title=field('title');
      const id=await cases.submit({key:interaction.id,member,title,version:field('version'),category,details:field('details'),build:interaction.fields.getTextInputValue('build').trim(),draft:true});
      return interaction.editReply({flags:v2,components:[cases.prompt(id,await cases.suggestions(title),category)]});
    } else if (interaction.customId === 'ddo:ticket') {
      content = await community.openTicket(guildOf(interaction), member, field('subject'), field('details'),interaction.fields.getStringSelectValues('category')[0]);
    } else if (/^ddo:case-data:\d+$/.test(interaction.customId)) {
      const id=Number(interaction.customId.split(':')[2]);
      const value=(key:string)=>interaction.fields.getTextInputValue(key).trim();
      await cases.followup(id,member,{expected:value('expected'),actual:value('actual'),steps:value('steps'),context:value('context')});
      void notifyStaff(`Report #${id} has new reproduction details.`);
      content=`Added details to private report #${id}.`;
    } else if (/^ddo:repro:\d+$/.test(interaction.customId)) {
      const issue=Number(interaction.customId.split(':')[2]);
      await community.github.issue(issue);
      await store.db.query(`INSERT INTO reproductions(repo,issue,member,version,platform) VALUES($1,$2,$3,$4,$5)
        ON CONFLICT(repo,issue,member) DO UPDATE SET version=excluded.version,platform=excluded.platform,confirmed_at=now()`,[repo,issue,member,field('version'),field('platform')]);
      content=`Recorded your confirmation for GitHub issue #${issue}.`;
    } else if (/^ddo:bounty-edit:\d+:\d+$/.test(interaction.customId)) {
      requireStaff(interaction);
      const [, ,issueText,pointsText]=interaction.customId.split(':');
      const issue=Number(issueText), points=Number(pointsText);
      const details={scope:field('scope'),acceptance:field('acceptance'),testPlan:field('testing'),skills:field('skills')};
      if (points) content=await community.createBounty(issue,points,member,details);
      else {
        const result=await store.db.query("UPDATE bounties SET scope=$2,acceptance=$3,test_plan=$4,skills=$5 WHERE issue=$1 AND status NOT IN ('completed','cancelled')",
          [issue,details.scope,details.acceptance,details.testPlan,details.skills]);
        if (!result.rowCount) throw new UserError('That bounty is unavailable.');
        content=`Updated bounty #${issue}.`;
      }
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
      content = await community.publishReport(Number(match[1]), member, { title: redact(field('title')), body: redact(field('details')) });
    }
    return interaction.editReply({ content, allowedMentions: noMentions });
  }
  if (!interaction.isChatInputCommand()) return;
  const command = interaction.commandName;
  const sub = interaction.options.getSubcommand(false) ?? '';
  if (command === 'bug' && sub === 'report') return interaction.showModal(bugForm());
  if (command === 'bug' && sub === 'details') return interaction.showModal(caseDetailsForm(interaction.options.getInteger('report',true)));
  if (command === 'bug' && sub === 'reproduce') return interaction.showModal(confirmationForm(interaction.options.getInteger('issue',true)));
  if (command === 'bounty' && ['create','configure'].includes(sub)) {
    requireStaff(interaction);
    return interaction.showModal(bountyForm(interaction.options.getInteger('issue',true),interaction.options.getInteger('points') ?? 0));
  }
  if (command === 'ticket' && sub === 'open') return interaction.showModal(ticketForm());
  if (command === 'github' && sub === 'verify') return interaction.showModal(verifyForm());
  if (command === 'bug' && sub === 'accept') {
    requireStaff(interaction);
    const id=interaction.options.getInteger('report',true);
    const row=await Promise.race([cases.case(id,interaction.user.id,true),new Promise<undefined>(resolve=>setTimeout(()=>resolve(undefined),1200))]);
    const draft=row && {title:redact(row.title).slice(0,120),body:redact([
      `Reported release: ${row.version}${row.client_build ? `; game client ${row.client_build}` : ''}`,row.details,
      row.expected && `Expected: ${row.expected}`,row.actual && `Actual: ${row.actual}`,row.steps && `Steps: ${row.steps}`,row.game_context && `Game context: ${row.game_context}`,
    ].filter(Boolean).join('\n\n')).slice(0,3500)};
    return interaction.showModal(publishForm(id,draft));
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
    return interaction.editReply({ flags: v2, components: [accountLinkCard(link,link.pending ? await integrations.githubLinkUrl(interaction.user.id) : undefined)] });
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
  const reply=async (result:string|InteractionEditReplyOptions)=>interaction.editReply(typeof result==='string'
    ? {content:result.slice(0,2000),allowedMentions:noMentions}
    : {...result,allowedMentions:noMentions});
  const routed=await communityAction(community,interaction,isStaff(interaction));
  if (routed!==undefined) return reply(routed);
  let content: string;
  switch (command) {
    case 'bug':
      if (sub==='resume') {
        requireStaff(interaction);
        return reply(await community.publishReport(interaction.options.getInteger('report',true),interaction.user.id));
      }
      return reply(await runCaseCommand(cases,interaction,isStaff(interaction)));
    case 'ticket':
      return reply(await runTicketCommand(community,cases,interaction,isStaff(interaction)));
    case 'bounty':
      content=['list','claim','submit','release','cancel'].includes(sub) ? await bountyCommand(interaction,sub) : await runBountyWorkflow(community,interaction,isStaff(interaction));
      break;
    case 'github': {
      if (sub === 'status') {
        const account = await store.link(interaction.user.id);
        const { rows } = await store.db.query<{ eligible: boolean; points: string; approved:string; merged:string; credited:string }>(`SELECT
          EXISTS (SELECT 1 FROM contributor_acceptances WHERE github_id = $2) AS eligible,
          (SELECT count(*) FROM contributor_acceptances WHERE github_id=$2 AND approval_state='approved') AS approved,
          (SELECT count(*) FROM contributor_acceptances WHERE github_id=$2 AND approval_state='merged') AS merged,
          (SELECT count(*) FROM point_awards WHERE member=$1 AND kind='contribution') AS credited,
          COALESCE((SELECT SUM(points) FROM score_events WHERE kind = 'contribution' AND member = $1), 0) AS points`, [account.member, account.github_id]);
        content = `Linked to **${escapeMarkdown(account.login)}** · **${rows[0].points}** GitHub points.\nApproved: ${rows[0].approved} · Merged: ${rows[0].merged} · Credited: ${rows[0].credited}\n${rows[0].eligible ? 'Eligible for the contributor role.' : 'Your contributor role unlocks after a maintainer approves or merges one of your pull requests.'}`;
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
  integrations.close();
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
    periodic('GitHub webhook processing failed',15,()=>integrations.processGithub(()=>dashboard.syncGitHub()));
    periodic('Private notification delivery failed',20,()=>cases.notify(client));
    periodic('Bounty scheduling failed',60,()=>sweepBounties(community));
    periodic('Support retention cleanup failed',3600,()=>integrations.cleanup());
    periodic('Discord panels failed', 30, async () => {
      for (const warning of await dashboard.refresh(guild)) console.warn(warning);
    });
    let roleWarnings = new Set<string>();
    periodic('Discord role setup failed', 600, async () => {
      const current = new Set(await roles.provision(guild));
      for (const warning of current) if (!roleWarnings.has(warning)) console.warn(warning);
      roleWarnings = current;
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
  integrations.start();
  void startLocalRedis(config.redisUrl, localRedisShutdown.signal).catch(error => {
    if (localRedisShutdown.signal.aborted) return;
    console.warn(`Could not start local Redis. The bot will use PostgreSQL for its leaderboard. ${error instanceof Error ? error.message : ''}`);
  }).then(() => {
    if (!localRedisShutdown.signal.aborted) store.connectRedis();
  });
  await client.login(config.discordToken);
} catch (error) {
  logError('Bot startup failed', error);
  await shutdown(1);
}
