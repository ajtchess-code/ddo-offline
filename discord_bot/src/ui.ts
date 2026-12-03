import {
  ActionRowBuilder, ApplicationCommandOptionType as Option, ButtonBuilder, ButtonStyle,
  ContainerBuilder, LabelBuilder, ModalBuilder, SeparatorBuilder, StringSelectMenuBuilder, TextDisplayBuilder, TextInputBuilder,
  TextInputStyle, type APIApplicationCommandBasicOption, type RESTPostAPIChatInputApplicationCommandsJSONBody,
} from 'discord.js';
import { discord, rankFor, roadmapStages } from './server.ts';
import { UserError } from './github.ts';
import type { Score } from './store.ts';
import { difficulties, labelFor, reportCategories, reviewStates, ticketCategories } from './workflow-data.ts';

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
const sub = (name: string, description: string, options: APIApplicationCommandBasicOption[] = []) => ({
  type: Option.Subcommand as const, name, description, options,
});
const choices = (name: string, values: readonly string[], required = true) => ({ ...string(name, `Filter or set ${name}`, required), choices: values.map(value => ({name: labelFor(value), value})) });
const attachment = { type: Option.Attachment as const, name: 'file', description: 'Private log or screenshot up to 2 MB', required: true };
const partner = { type: Option.User as const, name: 'member', description: 'Discord community member', required: true };
const ticket = number('ticket', 'Private support ticket number');

export const commands: RESTPostAPIChatInputApplicationCommandsJSONBody[] = [
  { name: 'bug', description: 'Report and triage DDO Offline bugs', options: [
    sub('report', 'Open the private bug report form'),
    sub('mine', 'See your latest reports and their status'),
    sub('queue', 'Staff: filter reports by state, category or age', [choices('state',reviewStates,false),choices('category',reportCategories,false),{ ...number('age-hours','Minimum hours since activity',720),required:false },choices('priority',['low','normal','high','critical'],false)]),
    sub('view', 'View a bug report', [report]),
    sub('accept', 'Staff: prepare a public GitHub issue and award reporter points', [report]),
    sub('resume', 'Staff: retry an interrupted GitHub publication', [report]),
    sub('reject', 'Staff: reject or mark a report as a duplicate', [report, string('reason', 'Reason visible to the reporter')]),
    sub('details', 'Add expected behavior, actual behavior and reproduction steps', [report]),
    sub('finish', 'Send your private report without more steps', [report]),
    sub('attach', 'Add private evidence to an existing report', [report,attachment]),
    sub('evidence', 'Download private evidence from an authorized report', [report,number('evidence','Evidence number')]),
    sub('follow', 'Toggle notifications about your private report', [report]),
    sub('reproduce', 'Confirm an existing GitHub bug', [issue]),
    sub('known', 'See confirmations and workarounds for a known issue', [issue]),
    sub('watch', 'Toggle notifications for a known GitHub issue', [issue]),
    sub('workaround', 'Staff: save a public workaround for a known GitHub issue', [issue,string('body','Workaround for affected players')]),
    sub('state', 'Staff: set report state and record a review note', [report,choices('state',reviewStates.filter(state => state !== 'duplicate')),string('note','Review note',false)]),
    sub('priority', 'Staff: set report priority', [report,choices('priority',['low','normal','high','critical'])]),
    sub('ask', 'Staff: request details from the original reporter', [report,string('question','Question for the reporter')]),
    sub('duplicate', 'Staff: link a duplicate to a canonical report', [report,number('canonical','Canonical report number')]),
    sub('link', 'Staff: attach a report to an existing GitHub issue', [report,issue,choices('repository',['main','secondary'],false)]),
    sub('audit', 'Staff: inspect the private report history', [report]),
    sub('reply', 'Staff: send a reusable review response', [report,choices('template',['missing_steps','unsupported_version','confirmed'])]),
  ] },
  { name: 'ticket', description: 'Open or close a private support ticket', options: [
    sub('open', 'Open the private support form'),
    sub('close', 'Close the ticket from inside its channel', [string('reason', 'Closure reason', false)]),
    sub('status', 'Set who the ticket is waiting on', [choices('waiting_for',['staff','player'])]),
    sub('reopen', 'Reopen a recently closed ticket', [ticket]),
    sub('transcript', 'Download the private ticket transcript', [ticket]),
    sub('convert', 'Staff: convert selected ticket evidence to a private bug report', [string('title','Bug title'),string('evidence','Selected messages or evidence to carry over')]),
  ] },
  { name: 'bounty', description: 'Find and complete GitHub bug bounties', options: [
    sub('list', 'See open, claimed, and submitted bounties'),
    sub('create', 'Staff: offer a bounty for an open GitHub issue', [issue, number('points', 'Points for completing the bounty', 10_000)]),
    sub('claim', 'Claim an available bounty', [issue]),
    sub('submit', 'Submit your pull request for a claimed bounty', [issue, pr]),
    sub('release', 'Release your claim or return a submission for revision', [issue]),
    sub('cancel', 'Staff: cancel a bounty', [issue]),
    sub('approve', 'Staff: verify a merged fix and pay the bounty', [issue]),
    sub('configure', 'Staff: add bounty scope, acceptance criteria, testing and skills', [issue]),
    sub('schedule', 'Staff: schedule an opening and closing together with other bounties', [issue,string('opens','Opening ISO UTC date'),string('closes','Closing ISO UTC date')]),
    sub('difficulty', 'Staff: change difficulty and first-bounty visibility', [issue,choices('difficulty',difficulties)]),
    sub('first', 'Find good first bounties'),
    sub('extend', 'Request more time on your claim', [issue]),
    sub('extend-grant', 'Staff: grant additional claim hours', [issue,number('hours','Extra hours',720)]),
    sub('partner', 'Staff: allocate part of the bounty to a linked co-claimant', [issue,partner,number('points','Co-claimant share',10000)]),
    sub('changes', 'Staff: return a submission with actionable feedback', [issue,string('feedback','Requested changes')]),
    sub('retest', 'Staff: request verification in game before a bounty is paid', [issue,string('feedback','Retest instructions')]),
    sub('verified', 'Staff: record successful in-game verification', [issue]),
    sub('release-note', 'Staff: link a published GitHub release to a completed bounty', [issue,string('tag','Published release tag')]),
    sub('review', 'Show the GitHub review and check status for a submitted bounty', [issue]),
    sub('history', 'Show recently completed bounties and their fix PRs'),
  ] },
  { name: 'github', description: 'Verify your GitHub account and collect contribution points', options: [
    sub('link', 'Generate a GitHub profile verification code'),
    sub('verify', 'Verify the code in your GitHub profile bio'),
    sub('status', 'See your linked account and contribution points'),
    sub('credit', 'Collect points for one of your merged pull requests', [pr]),
    sub('unlink', 'Unlink your GitHub account after confirmation', [string('confirmation','Enter UNLINK to confirm')]),
    sub('reconcile', 'Staff: preview or reconcile a verified main-repo pull request', [pr, choices('mode',['preview','apply'])]),
    sub('reconcile-issue', 'Staff: preview or refresh linked issue state', [issue,choices('mode',['preview','apply']),choices('repository',['main','secondary'],false)]),
    sub('sync', 'Show the latest GitHub polling results'),
    sub('lookup', 'Inspect an issue or pull request in a configured project repository', [choices('kind',['issue','pull']),number('number','GitHub issue or pull request number'),choices('repository',['main','secondary'])]),
  ] },
  { name: 'leaderboard', description: 'See DDO Offline community points', options: [
    sub('show', 'Show the top ten Bug Hunters'),
    sub('community', 'Show the top contributors across all categories'),
    sub('publish', 'Staff: refresh the leaderboard in the configured channel'),
    sub('monthly', 'Show this month’s standings by activity', [choices('activity',['report','bounty','contribution'])]),
    sub('position', 'Show your position outside the top ten', [choices('activity',['report','bounty','contribution'],false)]),
    sub('history', 'View your itemized points history'),
    sub('guide', 'Show the ten Bug Hunter badges and point thresholds'),
    sub('adjust', 'Staff: record a points correction with a reason', [partner,choices('activity',['report','bounty','contribution']),{type:Option.Integer as const,name:'points',description:'Signed point correction',required:true,min_value:-10000,max_value:10000},string('reason','Why the correction is required')]),
    sub('bonus', 'Staff: give a configured report bonus', [report,choices('reason',['regression','reproduction','verification'])]),
    sub('rank-preview', 'Staff: preview a proposed rank threshold', [number('rank','Rank number',10),number('points','Proposed threshold',100000)]),
    sub('rank-alerts', 'Choose how to receive a rank-up announcement', [choices('visibility',['off','private','public'])]),
  ] },
  { name: 'support-panel', description: 'Staff: refresh the panel in the configured support channel' },
  { name: 'roadmap', description: 'Browse and update the DDO Offline project roadmap', options: [
    sub('show', 'Show the current roadmap'),
    sub('add', 'Staff: add a planned roadmap item'),
    sub('edit', 'Staff: edit the title and details of a roadmap item', [roadmapItem]),
    sub('move', 'Staff: move an item between stages', [roadmapItem, stage()]),
    sub('link', 'Staff: link a roadmap entry to a GitHub issue, PR, or milestone', [roadmapItem,string('url','GitHub project URL')]),
    sub('follow', 'Toggle updates for a roadmap item', [roadmapItem]),
    sub('vote', 'Toggle interest in a roadmap item', [roadmapItem]),
  ] },
  { name: 'changelog', description: 'Project releases and development updates', options: [
    sub('show', 'Show the latest releases and development updates'),
    sub('post', 'Staff: add a development update'),
    sub('release', 'Staff: categorize release notes or list known issues', [string('tag','Published GitHub tag'),choices('section',['player','tooling','known_issues']),string('summary','Release note summary')]),
    sub('fixed', 'Staff: link the first verified release that fixes a report', [report,string('tag','Published GitHub tag')]),
  ] },
  {name:'profile',description:'See your Bug Hunter rank, recent awards and progress'},
  {name:'help',description:'DDO Offline help and guided troubleshooting',options:[
    sub('commands','Get commands for your Discord access level'),
    sub('search','Search the support articles',[string('query','Search keywords')]),
    sub('troubleshoot','Get guided help for common problems',[choices('topic',['launcher','installation','loading'])]),
    sub('article','Staff: save or update a help article',[string('slug','Article identifier'),choices('category',['launcher','installation','loading','other']),string('title','Article title'),string('body','Troubleshooting steps')]),
  ]},
  {name:'start-here',description:'Get the current DDO Offline download, setup guide, and support'},
  {name:'tester',description:'Sign up for a DDO Offline test campaign',options:[
    sub('list','Browse active campaigns and their test areas'),
    sub('join','Sign up for a test area',[number('campaign','Test campaign number'),{...string('area','Name of the test area'),autocomplete:true}]),
    sub('create','Staff: create a campaign with selectable test areas',[string('title','Campaign name'),string('areas','Comma-separated test areas')]),
  ]},
  { name: 'ddo-setup', description: 'Staff: refresh the configured Discord panels and rank roles' },
];

type Field = { id: string; label: string; max: number; paragraph?: boolean; description?: string; optional?: boolean; value?: string };

export function form(id: string, title: string, fields: Field[], note?: string): ModalBuilder {
  const modal = new ModalBuilder().setCustomId(id).setTitle(title);
  if (note) modal.addTextDisplayComponents(new TextDisplayBuilder().setContent(note));
  for (const field of fields) {
    const input = new TextInputBuilder().setCustomId(field.id).setRequired(!field.optional).setMaxLength(field.max)
      .setStyle(field.paragraph ? TextInputStyle.Paragraph : TextInputStyle.Short);
    if (field.value) input.setValue(field.value);
    const label = new LabelBuilder().setLabel(field.label).setTextInputComponent(input);
    if (field.description) label.setDescription(field.description);
    modal.addLabelComponents(label);
  }
  return modal;
}

export const bugForm = () => form('ddo:report', 'Report a bug', [
  { id: 'title', label: 'What went wrong?', max: 120 },
  { id: 'version', label: 'DDO Offline version', max: 100 },
  { id: 'build', label: 'Game client build, if known', max: 100, optional: true },
  { id: 'details', label: 'Briefly describe what happened', max: 1000, paragraph: true },
]).addLabelComponents(categoryField(reportCategories));

export const ticketForm = () => form('ddo:ticket', 'Open a support ticket', [
  { id: 'subject', label: 'Subject', max: 120 },
  { id: 'details', label: 'How can we help?', max: 1400, paragraph: true },
], 'Your ticket is visible to you and the staff team.').addLabelComponents(categoryField(ticketCategories));

function categoryField(categories: readonly string[]) {
  return new LabelBuilder().setLabel('Category').setStringSelectMenuComponent(new StringSelectMenuBuilder()
    .setCustomId('category').setRequired(true).setMinValues(1).setMaxValues(1)
    .addOptions(categories.map(value => ({ label: labelFor(value), value }))));
}

export const caseDetailsForm = (id: number) => form(`ddo:case-data:${id}`, 'Add bug report details', [
  { id:'expected', label:'What did you expect?', max:800, paragraph:true, optional:true },
  { id:'actual', label:'What actually happened?', max:800, paragraph:true, optional:true },
  { id:'steps', label:'Steps to reproduce', max:1200, paragraph:true, optional:true },
  { id:'context', label:'Quest, zone, difficulty, class, or NPC', max:400, optional:true },
]);

export const confirmationForm = (issue: number) => form(`ddo:repro:${issue}`, 'Confirm a known bug', [
  {id:'version',label:'DDO Offline release and game client build',max:100},
  {id:'platform',label:'Windows version or platform',max:80},
]);

export const verifyForm = () => form('ddo:verify', 'Verify your GitHub account', [
  { id: 'login', label: 'GitHub username', max: 39 },
], 'Add the code from `/github link` to your public GitHub bio, then enter your username.');

export const publishForm = (reportId: number, preview?: { title: string; body: string }) => form(`ddo:publish:${reportId}`, 'Publish a GitHub issue', [
  { id: 'title', label: 'Public issue title', max: 120, value: preview?.title },
  { id: 'details', label: 'Public issue description', max: 3500, paragraph: true, value: preview?.body },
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

export const bountyForm = (issue: number, points: number) => form(`ddo:bounty-edit:${issue}:${points}`, points ? 'Create a bug bounty' : 'Configure a bug bounty', [
  {id:'scope',label:'Scope of the bounty',max:900,paragraph:true},
  {id:'acceptance',label:'Acceptance criteria',max:900,paragraph:true},
  {id:'testing',label:'Test instructions',max:900,paragraph:true},
  {id:'skills',label:'Skills contributors should have',max:200},
]);

export function accountLinkCard(link: { instructions: string; pending: boolean }, oauth?: string): ContainerBuilder {
  const result = card('Link GitHub', link.instructions);
  if (link.pending) result.addActionRowComponents(new ActionRowBuilder<ButtonBuilder>().addComponents(
    ...(oauth ? [new ButtonBuilder().setLabel('Sign in to GitHub').setStyle(ButtonStyle.Link).setURL(oauth)] : []),
    new ButtonBuilder().setLabel('Edit GitHub profile').setStyle(ButtonStyle.Link).setURL('https://github.com/settings/profile'),
    new ButtonBuilder().setCustomId('ddo:github-verify').setLabel('Verify GitHub').setStyle(ButtonStyle.Primary),
  ));
  return result;
}

export function supportPanel(): ContainerBuilder {
  const actions = new ActionRowBuilder<ButtonBuilder>().addComponents(
    new ButtonBuilder().setCustomId('ddo:ticket-help').setLabel('Get help').setStyle(ButtonStyle.Primary),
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
