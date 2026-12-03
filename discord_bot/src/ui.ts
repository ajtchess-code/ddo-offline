import {
  ActionRowBuilder, ApplicationCommandOptionType as Option, ButtonBuilder, ButtonStyle,
  ContainerBuilder, LabelBuilder, ModalBuilder, SeparatorBuilder, TextDisplayBuilder, TextInputBuilder,
  TextInputStyle, type RESTPostAPIChatInputApplicationCommandsJSONBody,
} from 'discord.js';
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
const sub = (name: string, description: string, options = [] as (ReturnType<typeof number> | ReturnType<typeof string>)[]) => ({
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
    sub('credit', 'Collect points for one of your merged pull requests', [pr]),
  ] },
  { name: 'leaderboard', description: 'See DDO Offline community points', options: [
    sub('show', 'Show the top ten community contributors'),
    sub('publish', 'Staff: publish or move the automatically updated leaderboard'),
  ] },
  { name: 'support-panel', description: 'Staff: post the support and contributions panel in this channel' },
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

function card(heading: string, body: string) {
  return new ContainerBuilder().setAccentColor(0xd9a441)
    .addTextDisplayComponents(new TextDisplayBuilder().setContent(`## ${heading}`))
    .addSeparatorComponents(new SeparatorBuilder())
    .addTextDisplayComponents(new TextDisplayBuilder().setContent(body));
}

export function supportPanel(): ContainerBuilder {
  const actions = new ActionRowBuilder<ButtonBuilder>().addComponents(
    new ButtonBuilder().setCustomId('ddo:open-report').setLabel('Report a bug').setStyle(ButtonStyle.Primary),
    new ButtonBuilder().setCustomId('ddo:open-ticket').setLabel('Open a ticket').setStyle(ButtonStyle.Secondary),
    new ButtonBuilder().setCustomId('ddo:open-board').setLabel('Leaderboard').setStyle(ButtonStyle.Secondary),
  );
  return card('DDO Offline', 'Report gameplay and launcher bugs, or open a private ticket for help. Browse rewards with `/bounty list` and verify your GitHub account with `/github link`.')
    .addActionRowComponents(actions);
}

export function leaderboardCard(scores: Score[]): ContainerBuilder {
  const body = scores.length ? scores.map((score, index) => (
    `**${index + 1}.** <@${score.member}> � **${score.total} pts**\n` +
    `-# Reports ${score.report} � GitHub ${score.contribution} � Bounties ${score.bounty}`
  )).join('\n') : 'Points appear here after the first accepted report, merged pull request, or completed bounty.';
  return card('DDO Offline Leaderboard', body);
}

export function requiredText(value: string): string {
  const trimmed = value.trim();
  if (!trimmed) throw new UserError('Fill in all required fields.');
  return trimmed;
}
