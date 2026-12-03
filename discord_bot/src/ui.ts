import {
  ActionRowBuilder, ApplicationCommandOptionType as Option, ButtonBuilder, ButtonStyle,
  ContainerBuilder, LabelBuilder, ModalBuilder, SeparatorBuilder, TextDisplayBuilder, TextInputBuilder,
  TextInputStyle, type RESTPostAPIChatInputApplicationCommandsJSONBody,
} from 'discord.js';
import { discord, rankFor, roadmapStages } from './server.ts';
import { UserError } from './github.ts';
import type { Score } from './store.ts';

const number = (name: string, description: string, max = 2_147_483_647) => ({
  type: Option.Integer as const, name, description, required: true, min_value: 1, max_value: max,
});
const string = (name: string, description: string, required = true) => ({
  type: Option.String as const, name, description, required, max_length: 400,
});
const issue = number('issue', 'GitHub issue number');
const pr = number('pr', 'GitHub pull request number');
const report = number('report', 'Discord bug report number');
const stage = () => ({ ...string('stage', 'Roadmap stage'), choices: [...roadmapStages] });
const roadmapItem = number('item', 'Roadmap item number');
const sub = (name: string, description: string, options = [] as (ReturnType<typeof number> | ReturnType<typeof string> | ReturnType<typeof stage>)[]) => ({
  type: Option.Subcommand as const, name, description, options,
});

export const commands: RESTPostAPIChatInputApplicationCommandsJSONBody[] = [
  { name: 'bug', description: 'Report and triage DDO Offline bugs', options: [
    sub('report', 'Open the private bug report form'),
    sub('mine', 'See your latest reports and their status'),
    sub('queue', 'Staff: view pending publications and new reports'),
    sub('view', 'View a bug report', [report]),
    sub('accept', 'Staff: prepare a public GitHub issue and award reporter points', [report]),
    sub('resume', 'Staff: retry an interrupted GitHub publication', [report]),
    sub('reject', 'Staff: reject or mark a report as a duplicate', [report, string('reason', 'Reason visible to the reporter')]),
  ] },
  { name: 'ticket', description: 'Open or close a private support ticket', options: [
    sub('open', 'Open the private support form'),
    sub('close', 'Close the ticket from inside its channel', [string('reason', 'Closure reason', false)]),
  ] },
  { name: 'bounty', description: 'Find and complete GitHub bug bounties', options: [
    sub('list', 'See open, claimed, and submitted bounties'),
    sub('create', 'Staff: offer a bounty for an open GitHub issue', [issue, number('points', 'Points for completing the bounty', 10_000)]),
    sub('claim', 'Claim an available bounty', [issue]),
    sub('submit', 'Submit your pull request for a claimed bounty', [issue, pr]),
    sub('release', 'Release your claim or return a submission for revision', [issue]),
    sub('cancel', 'Staff: cancel a bounty', [issue]),
    sub('approve', 'Staff: verify a merged fix and pay the bounty', [issue]),
  ] },
  { name: 'github', description: 'Verify your GitHub account and collect contribution points', options: [
    sub('link', 'Generate a GitHub profile verification code'),
    sub('verify', 'Verify the code in your GitHub profile bio'),
    sub('status', 'See your linked account and contribution points'),
    sub('credit', 'Collect points for one of your merged pull requests', [pr]),
  ] },
  { name: 'leaderboard', description: 'See DDO Offline community points', options: [
    sub('show', 'Show the top ten Bug Hunters'),
    sub('community', 'Show the top contributors across all categories'),
    sub('publish', 'Staff: refresh the leaderboard in the configured channel'),
  ] },
  { name: 'support-panel', description: 'Staff: refresh the panel in the configured support channel' },
  { name: 'roadmap', description: 'Browse and update the DDO Offline project roadmap', options: [
    sub('show', 'Show the current roadmap'),
    sub('add', 'Staff: add a planned roadmap item'),
    sub('edit', 'Staff: edit the title and details of a roadmap item', [roadmapItem]),
    sub('move', 'Staff: move an item between stages', [roadmapItem, stage()]),
  ] },
  { name: 'changelog', description: 'Project releases and development updates', options: [
    sub('show', 'Show the latest releases and development updates'),
    sub('post', 'Staff: add a development update'),
  ] },
  { name: 'ddo-setup', description: 'Staff: refresh the configured Discord panels and rank roles' },
];

type Field = { id: string; label: string; max: number; paragraph?: boolean; description?: string };

export function form(id: string, title: string, fields: Field[], note?: string): ModalBuilder {
  const modal = new ModalBuilder().setCustomId(id).setTitle(title);
  if (note) modal.addTextDisplayComponents(new TextDisplayBuilder().setContent(note));
  for (const field of fields) {
    const input = new TextInputBuilder().setCustomId(field.id).setRequired(true).setMaxLength(field.max)
      .setStyle(field.paragraph ? TextInputStyle.Paragraph : TextInputStyle.Short);
    const label = new LabelBuilder().setLabel(field.label).setTextInputComponent(input);
    if (field.description) label.setDescription(field.description);
    modal.addLabelComponents(label);
  }
  return modal;
}

export const bugForm = () => form('ddo:report', 'Report a bug', [
  { id: 'title', label: 'What went wrong?', max: 120 },
  { id: 'version', label: 'DDO Offline version', max: 100 },
  { id: 'details', label: 'Reproduction steps and what you expected', max: 1400, paragraph: true },
], 'Staff review what you send. Omit passwords, tokens, and personal information.');

export const ticketForm = () => form('ddo:ticket', 'Open a support ticket', [
  { id: 'subject', label: 'Subject', max: 120 },
  { id: 'details', label: 'How can we help?', max: 1400, paragraph: true },
], 'Your ticket is visible to you and the staff team.');

export const verifyForm = () => form('ddo:verify', 'Verify your GitHub account', [
  { id: 'login', label: 'GitHub username', max: 39 },
], 'Add the code from `/github link` to your public GitHub bio, then enter your username.');

export const publishForm = (reportId: number) => form(`ddo:publish:${reportId}`, 'Publish a GitHub issue', [
  { id: 'title', label: 'Public issue title', max: 120 },
  { id: 'details', label: 'Public issue description', max: 3500, paragraph: true },
], 'This creates a public GitHub issue. Write a version safe for anyone to read.');

export function card(heading: string, body: string, accent = 0xd9a441) {
  return new ContainerBuilder().setAccentColor(accent)
    .addTextDisplayComponents(new TextDisplayBuilder().setContent(`## ${heading}`))
    .addSeparatorComponents(new SeparatorBuilder())
    .addTextDisplayComponents(new TextDisplayBuilder().setContent(body));
}

export const projectForm = (kind: 'roadmap' | 'changelog', editId?: number) => form(
  `ddo:${kind}${editId ? `:${editId}` : ''}`, editId ? 'Edit roadmap item' : kind === 'roadmap' ? 'Add a roadmap item' : 'Post a project update', [
    { id: 'title', label: 'Public title', max: 100 },
    { id: 'details', label: 'Public details', max: 400, paragraph: true },
  ], 'This will appear in the public Discord project channel.');

export function accountLinkCard(link: { instructions: string; pending: boolean }): ContainerBuilder {
  const result = card('Link GitHub', link.instructions);
  if (link.pending) result.addActionRowComponents(new ActionRowBuilder<ButtonBuilder>().addComponents(
    new ButtonBuilder().setLabel('Edit GitHub profile').setStyle(ButtonStyle.Link).setURL('https://github.com/settings/profile'),
    new ButtonBuilder().setCustomId('ddo:github-verify').setLabel('Verify GitHub').setStyle(ButtonStyle.Primary),
  ));
  return result;
}

export function supportPanel(): ContainerBuilder {
  const actions = new ActionRowBuilder<ButtonBuilder>().addComponents(
    new ButtonBuilder().setCustomId('ddo:open-ticket').setLabel('Open a ticket').setStyle(ButtonStyle.Primary),
    new ButtonBuilder().setCustomId('ddo:github-start').setLabel('Link GitHub').setStyle(ButtonStyle.Secondary),
  );
  return card('DDO Offline Support', `Open a private ticket for installation, account, or launcher help. Use <#${discord.channels.reports}> to report a reproducible bug. Link GitHub to receive contributor credit.`)
    .addActionRowComponents(actions);
}

export function reportsPanel(): ContainerBuilder {
  return card('Report a DDO Offline Bug', `Check <#${discord.channels.knownBugs}> first. Include your version, what happened, and the steps to reproduce it. Staff review your submission privately before publishing an issue.`)
    .addActionRowComponents(new ActionRowBuilder<ButtonBuilder>().addComponents(
      new ButtonBuilder().setCustomId('ddo:open-report').setLabel('Report a bug').setStyle(ButtonStyle.Primary),
    ));
}

export function leaderboardCard(scores: Score[], category: 'bug' | 'community' = 'bug'): ContainerBuilder {
  const body = scores.length ? scores.map((score, index) => {
    const rank = rankFor(Number(score.total));
    const activity = category === 'bug' ? (rank ? `${rank.title} · ` : '') : `GitHub ${score.contribution} · `;
    return `**${index + 1}.** <@${score.member}> · **${score.total} pts**\n-# ${activity}Reports ${score.report} · Bounties ${score.bounty}`;
  }).join('\n') : 'Points appear here after the first qualifying contribution.';
  return card(category === 'bug' ? 'Bug Hunter Leaderboard' : 'DDO Offline Community Leaderboard', body);
}

export function requiredText(value: string): string {
  const trimmed = value.trim();
  if (!trimmed) throw new UserError('Fill in all required fields.');
  return trimmed;
}
