import { randomBytes } from 'node:crypto';
import { ChannelType, escapeMarkdown, PermissionFlagsBits, type Guild } from 'discord.js';
import { GitHub, UserError, hasLinkCode, mergedBy, reportMarker, repoUrl } from './github.ts';
import type { loadConfig } from './config.ts';
import { Store, type Bounty, type Report, type Ticket } from './store.ts';
import { ticketCategories } from './workflow-data.ts';
import { installationToken } from './github-app.ts';

export const noMentions = { parse: [] as never[] };

export class Community {
  readonly config: ReturnType<typeof loadConfig>;
  readonly store: Store;
  readonly github: GitHub;

  constructor(config: ReturnType<typeof loadConfig>) {
    this.config = config;
    this.store = new Store(config.databaseUrl, config.redisUrl, config.guild);
    this.github = config.githubApp ? new GitHub(installationToken(config.githubApp), config.githubApp.id) : new GitHub(config.githubToken);
  }

  async openTicket(guild: Guild, member: string, subject: string, description: string, kind = 'other'): Promise<string> {
    if (!(ticketCategories as readonly string[]).includes(kind)) throw new UserError('Choose a support category.');
    return this.store.lock(`ticket:${member}`, async db => {
      const previous = await db.query<Ticket>('SELECT * FROM tickets WHERE opener = $1 AND closed_at IS NULL', [member]);
      const ticket = previous.rows[0] ?? (await db.query<Ticket>(
        'INSERT INTO tickets (opener, subject, description, category, routed_role) VALUES ($1,$2,$3,$4,$5) RETURNING *',
        [member, subject, description, kind, process.env[`DDO_TICKET_ROLE_${kind.toUpperCase()}`]?.match(/^\d{17,20}$/)?.[0] ?? null],
      )).rows[0];
      const category = await guild.channels.fetch(this.config.ticketCategory);
      if (category?.type !== ChannelType.GuildCategory) throw new UserError('The support category is unavailable. Contact staff.');
      const role = await guild.roles.fetch(this.config.staffRole);
      const bot = guild.members.me;
      if (!role || role.id === guild.id || !bot) throw new UserError('Support permissions need staff attention.');
      const routed = ticket.routed_role && ticket.routed_role !== role.id && ticket.routed_role !== guild.id
        ? await guild.roles.fetch(ticket.routed_role) : null;
      const topic = `DDO Offline ticket ${ticket.id}`;
      let previousChannel = ticket.channel ? await guild.channels.fetch(ticket.channel).catch(error => {
        if ((error as { code?: number }).code === 10003) return null;
        throw error;
      }) : null;
      if (!previousChannel && previous.rows[0]) {
        const channels = await guild.channels.fetch();
        previousChannel = channels.find(channel => channel?.type === ChannelType.GuildText && channel.topic === topic) ?? null;
      }
      if (previousChannel?.type === ChannelType.GuildText) {
        const overwrites = previousChannel.permissionOverwrites.cache;
        const readers = [member, role.id, bot.id, routed?.id];
        const privateChannel = previousChannel.topic === topic
          && overwrites.get(guild.id)?.deny.has(PermissionFlagsBits.ViewChannel)
          && overwrites.get(member)?.allow.has(PermissionFlagsBits.ViewChannel)
          && !overwrites.some(overwrite => overwrite.allow.has(PermissionFlagsBits.ViewChannel) && !readers.includes(overwrite.id));
        if (!privateChannel) throw new UserError('Staff need to review the permissions on your existing ticket.');
        if (ticket.intro_sent && ticket.channel === previousChannel.id) return `Your support ticket is <#${previousChannel.id}>.`;
      }
      const channel = previousChannel?.type === ChannelType.GuildText ? previousChannel : await guild.channels.create({
        name: `ticket-${ticket.id}`, type: ChannelType.GuildText, parent: category.id, topic,
        permissionOverwrites: [
          { id: guild.id, type: 0, deny: ['ViewChannel'] },
          { id: role.id, type: 0, allow: ['ViewChannel', 'SendMessages', 'ReadMessageHistory', 'AttachFiles'] },
          ...(routed ? [{ id:routed.id, type:0 as const, allow:['ViewChannel','SendMessages','ReadMessageHistory','AttachFiles'] as const }] : []),
          { id: member, type: 1, allow: ['ViewChannel', 'SendMessages', 'ReadMessageHistory', 'AttachFiles'], deny: ['CreatePublicThreads', 'CreatePrivateThreads'] },
          { id: bot.id, type: 1, allow: ['ViewChannel', 'SendMessages', 'ReadMessageHistory', 'ManageChannels', 'ManageRoles'] },
        ],
      });
      if (ticket.channel !== channel.id) {
        await db.query('UPDATE tickets SET channel = $2, intro_sent = false WHERE id = $1', [ticket.id, channel.id]);
      }
      if (!ticket.intro_sent || ticket.channel !== channel.id) {
        const text = `**Support ticket ${ticket.id} · ${ticket.category}** · <@${member}>\n**Subject** ${ticket.subject}\n\n${ticket.description}`;
        await channel.send({ content: text, allowedMentions: noMentions, nonce: `ddo-ticket-${ticket.id}`, enforceNonce: true });
        await db.query('UPDATE tickets SET intro_sent = true WHERE id = $1', [ticket.id]);
      }
      return `Your support ticket is <#${channel.id}>.`;
    });
  }

  async closeTicket(guild: Guild, channelId: string, actor: string, staff: boolean, reason: string) {
    const { rows } = await this.store.db.query<Ticket>('SELECT * FROM tickets WHERE channel = $1 AND closed_at IS NULL', [channelId]);
    const ticket = rows[0];
    if (!ticket) throw new UserError('Use this command inside an open support ticket.');
    if (ticket.opener !== actor && !staff) throw new UserError('Only staff or the ticket opener can close it.');
    return this.store.lock(`ticket:${ticket.opener}`, async db => {
      const current = await db.query('SELECT 1 FROM tickets WHERE id = $1 AND closed_at IS NULL', [ticket.id]);
      if (!current.rowCount) return 'This ticket is already closed.';
      const channel = await guild.channels.fetch(channelId);
      if (channel?.type !== ChannelType.GuildText) throw new UserError('The ticket channel no longer exists.');
      try {
        const member = await guild.members.fetch(ticket.opener);
        await channel.permissionOverwrites.edit(member, { SendMessages: false, CreatePublicThreads: false, CreatePrivateThreads: false, SendMessagesInThreads: false, AddReactions: false });
      } catch (error) {
        if ((error as { code?: number }).code !== 10007) throw error;
        await channel.permissionOverwrites.delete(ticket.opener);
      }
      await channel.setName(`closed-ticket-${ticket.id}`);
      await db.query('UPDATE tickets SET closed_at = now(), closed_by = $2, close_reason = $3 WHERE id = $1', [ticket.id, actor, reason]);
      const lines = [`Ticket #${ticket.id}: ${ticket.subject}`,`Category: ${ticket.category}`,ticket.description,`Closure: ${reason}`];
      if (process.env.DDO_FULL_TRANSCRIPTS === 'true') {
        const messages = await channel.messages.fetch({limit:100}).catch(() => null);
        for (const message of [...(messages?.values() ?? [])].reverse()) {
          if (message.content) lines.push(`[${message.createdAt.toISOString()}] ${message.author.username}: ${message.content}`);
        }
      }
      const days = Math.max(1, Math.min(90, Number(process.env.DDO_TRANSCRIPT_DAYS) || 30));
      await db.query(`INSERT INTO ticket_transcripts VALUES($1,$2,now()+make_interval(days=>$3))
        ON CONFLICT(ticket) DO UPDATE SET transcript=excluded.transcript,expires_at=excluded.expires_at`,[ticket.id,lines.join('\n'),days]);
      return `Ticket ${ticket.id} closed. Its history stays in this channel.`;
    });
  }

  async publishReport(id: number, staff: string, draft?: { title: string; body: string }): Promise<string> {
    return this.store.lock(`report:${id}`, async db => {
      let report = (await db.query<Report>('SELECT * FROM reports WHERE id = $1', [id])).rows[0];
      if (!report) throw new UserError('That report does not exist.');
      if (report.status === 'accepted') return `Already published as ${repoUrl}/issues/${report.issue}.`;
      if (report.status === 'rejected') throw new UserError('This report was rejected.');
      const firstPublication = report.status === 'pending';
      if (firstPublication) {
        if (!draft) throw new UserError('Use `/bug accept` to write the public version first.');
        if (report.reporter === staff) throw new UserError('Ask another staff member to review your report.');
        report = (await db.query<Report>(`UPDATE reports SET status = 'publishing', public_title = $2,
          public_body = $3, publishing_at = now(), reviewed_by = $4 WHERE id = $1 AND status = 'pending' AND review_state<>'intake' RETURNING *`,
        [id, draft.title, draft.body, staff])).rows[0];
        if (!report) throw new UserError('The report changed during review.');
      }
      const marker = reportMarker(this.config.guild, id);
      const stamp = new Date(report.publishing_at!.getTime() - 60_000);
      const existing = firstPublication ? undefined : await this.github.findReportIssue(marker, stamp);
      const issue = existing ?? await this.github.createIssue(report.public_title!, `${report.public_body}\n\n${marker}`);
      await db.query(`WITH accepted AS (
        UPDATE reports SET status = 'accepted', review_state='confirmed', updated_at=now(), issue = $2
        WHERE id = $1 AND status = 'publishing' RETURNING reporter
      ), awards AS (INSERT INTO point_awards (kind, source, member, points)
        SELECT 'report', $1, reporter, $3 FROM accepted ON CONFLICT DO NOTHING),
      logged AS (INSERT INTO case_events(report,actor,action,note) SELECT $1,$4,'published',$2::text FROM accepted)
      INSERT INTO notification_queue(member,body,dedupe)
        SELECT f.member,'Report #' || $1::int || ' was published as GitHub issue #' || $2::int || '.',
        'report-published:' || $1::int || ':' || f.member FROM accepted JOIN case_followers f ON f.report=$1 ON CONFLICT DO NOTHING`,
      [id, issue.number, this.config.reportPoints, staff]);
      this.store.invalidateScores();
      return `Published ${repoUrl}/issues/${issue.number} and awarded ${this.config.reportPoints} reporter points.`;
    });
  }

  async startLink(member: string): Promise<{ instructions: string; pending: boolean }> {
    const found = await this.store.db.query('SELECT 1 FROM github_links WHERE member = $1', [member]);
    if (found.rowCount) return { instructions: 'Your account is already linked. Check it with `/github status`.', pending: false };
    const code = `ddo-link-${randomBytes(12).toString('hex')}`;
    await this.store.db.query(`INSERT INTO github_challenges VALUES ($1,$2,now() + interval '20 minutes')
      ON CONFLICT (member) DO UPDATE SET code = excluded.code, expires_at = excluded.expires_at`, [member, code]);
    return { instructions: `Add this code as a separate word in your public GitHub profile bio, then select **Verify GitHub** within 20 minutes.\n\n\`${code}\``, pending: true };
  }

  async verifyLink(member: string, login: string): Promise<string> {
    const profile = await this.github.user(login);
    return this.store.transaction(async db => {
      const { rows } = await db.query<{ code: string }>(
        'SELECT code FROM github_challenges WHERE member = $1 AND expires_at > now() FOR UPDATE', [member],
      );
      if (!rows[0]) throw new UserError('Run `/github link` to get a verification code.');
      if (!hasLinkCode(profile, rows[0].code)) throw new UserError('The verification code was missing from that public bio.');
      const result = await db.query('INSERT INTO github_links (member, github_id, login) VALUES ($1,$2,$3) ON CONFLICT DO NOTHING', [member, String(profile.id), profile.login]);
      if (!result.rowCount) throw new UserError('This Discord or GitHub account is already linked.');
      await db.query('DELETE FROM github_challenges WHERE member = $1', [member]);
      await db.query("INSERT INTO account_audit(member,action) VALUES($1,'bio link')",[member]);
      return `Linked GitHub account **${escapeMarkdown(profile.login)}**. You can remove the code from your bio.`;
    });
  }

  async createBounty(issueNumber: number, points: number, actor: string, details: {scope:string;acceptance:string;testPlan:string;skills:string}): Promise<string> {
    const issue = await this.github.issue(issueNumber);
    if (issue.state !== 'open') throw new UserError('Bounties require an open GitHub issue.');
    const result = await this.store.db.query(`INSERT INTO bounties (issue,title,points,created_by,scope,acceptance,test_plan,skills)
      VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
      ON CONFLICT (issue) DO UPDATE SET title = excluded.title, points = excluded.points,
        created_by=excluded.created_by,status='open',claimant=NULL,github_id=NULL,pr=NULL,
        scope=excluded.scope,acceptance=excluded.acceptance,test_plan=excluded.test_plan,skills=excluded.skills,
        opens_at=NULL,closes_at=NULL,claim_expires=NULL,extension_requested=NULL,feedback=NULL,retested_by=NULL
      WHERE bounties.status = 'cancelled'`, [issueNumber,issue.title,points,actor,details.scope,details.acceptance,details.testPlan,details.skills]);
    if (!result.rowCount) throw new UserError('That issue already has a bounty.');
    return `Opened a ${points}-point bounty for ${repoUrl}/issues/${issueNumber}.`;
  }

  async claimBounty(issue: number, member: string): Promise<string> {
    const link = await this.store.link(member);
    if ((await this.github.issue(issue)).state !== 'open') throw new UserError('That GitHub issue is closed.');
    const cap = Math.max(1, Math.min(20, Number(process.env.DDO_BOUNTY_CLAIM_CAP) || 3));
    await this.store.lock(`bounty-member:${member}`, async db => {
      const existing = await db.query<{ active:string }>("SELECT count(*) AS active FROM bounties WHERE claimant=$1 AND status IN ('claimed','submitted','needs_retest')",[member]);
      if (Number(existing.rows[0].active)>=cap) throw new UserError(`You already have ${cap} active bounties.`);
      const result = await db.query(`UPDATE bounties SET claimant=$2,github_id=$3,status='claimed',
        claim_expires=LEAST(now()+interval '7 days',closes_at),extension_requested=NULL,reminded_at=NULL,feedback=NULL
        WHERE issue=$1 AND status='open' AND (closes_at IS NULL OR closes_at>now())`,[issue,member,link.github_id]);
      if (!result.rowCount) throw new UserError('That bounty is unavailable.');
      return true;
    });
    return `Claimed bounty #${issue}. Use \`/bounty submit\` when your pull request is ready for review.`;
  }

  async submitBounty(issue: number, pr: number, member: string): Promise<string> {
    const link = await this.store.link(member);
    const pull = await this.github.pull(pr);
    if (pull.user?.type !== 'User' || String(pull.user.id) !== link.github_id) {
      throw new UserError('Submit a pull request authored by your linked GitHub account.');
    }
    try {
      const result = await this.store.db.query(`UPDATE bounties SET pr = $2, status = 'submitted'
        WHERE issue = $1 AND claimant = $3 AND github_id = $4 AND status = 'claimed'`, [issue, pr, member, link.github_id]);
      if (!result.rowCount) throw new UserError('You need an active claim on this bounty.');
    } catch (error) {
      if ((error as { code?: string }).code === '23505') throw new UserError('This pull request already belongs to another bounty.');
      throw error;
    }
    return `Submitted ${repoUrl}/pull/${pr} for staff review on bounty #${issue}.`;
  }

  async releaseBounty(issue: number, actor: string, staff: boolean): Promise<string> {
    const { rows } = await this.store.db.query<Bounty>(`UPDATE bounties SET
      status = CASE WHEN status = 'submitted' AND $3 THEN 'claimed' ELSE 'open' END,
      claimant = CASE WHEN status = 'submitted' AND $3 THEN claimant END,
      github_id = CASE WHEN status = 'submitted' AND $3 THEN github_id END, pr = NULL, claim_expires=now()+interval '7 days', reminded_at=NULL
      WHERE issue = $1 AND status IN ('claimed','submitted') AND (claimant = $2 OR $3) RETURNING *`, [issue, actor, staff]);
    if (!rows[0]) throw new UserError('There is no claim you can release on that bounty.');
    if (!rows[0].claimant) await this.store.db.query('DELETE FROM bounty_partners WHERE issue=$1 AND EXISTS(SELECT 1 FROM bounties WHERE issue=$1 AND status=\'open\')',[issue]);
    return rows[0].status === 'claimed' ? 'Returned the submission to its claimant for revision.' : 'Released the claim. The bounty is open again.';
  }

  async approveBounty(issue: number, staff: string): Promise<string> {
    const bounty = (await this.store.db.query<Bounty>('SELECT * FROM bounties WHERE issue = $1', [issue])).rows[0];
    if (bounty?.status === 'completed') return 'This bounty has already been paid.';
    if (bounty?.status !== 'submitted' || !bounty.pr || !bounty.github_id) throw new UserError('That bounty needs a submission.');
    if (bounty.claimant === staff) throw new UserError('Ask another staff member to approve your bounty.');
    if (!mergedBy(await this.github.pull(bounty.pr), bounty.github_id)) throw new UserError('The submitted pull request must be merged and authored by the claimant.');
    const result = await this.store.db.query(`WITH completed AS (
      UPDATE bounties SET status = 'completed', completed_by = $2,completed_at=now()
      WHERE issue = $1 AND status = 'submitted' AND pr = $3 AND claimant = $4 AND github_id = $5
        AND NOT EXISTS(SELECT 1 FROM bounty_partners WHERE issue=$1 AND member=$2) RETURNING claimant, points
    ), partners AS (
      INSERT INTO bounty_partner_awards(issue,member,points) SELECT p.issue,p.member,p.points
      FROM bounty_partners p CROSS JOIN completed WHERE p.issue=$1 ON CONFLICT DO NOTHING RETURNING points
    ) INSERT INTO point_awards (kind, source, member, points)
      SELECT 'bounty', $1, claimant, points-COALESCE((SELECT SUM(points)::int FROM partners),0) FROM completed ON CONFLICT DO NOTHING`, [issue, staff, bounty.pr, bounty.claimant, bounty.github_id]);
    if (!result.rowCount) throw new UserError('The bounty changed during review. Check its current status.');
    this.store.invalidateScores();
    return `Completed bounty #${issue} and awarded ${bounty.points} bounty points.`;
  }

  async creditPull(pr: number, member: string): Promise<string> {
    const link = await this.store.link(member);
    if (!mergedBy(await this.github.pull(pr), link.github_id)) throw new UserError('Use a merged pull request authored by your linked account.');
    await this.store.db.query("INSERT INTO contributor_acceptances (pr, github_id, approval_state) VALUES ($1,$2,'merged') ON CONFLICT(pr) DO UPDATE SET approval_state='merged'", [pr, link.github_id]);
    const awarded = await this.store.creditContribution(pr, link.github_id, this.config.contributionPoints);
    return awarded ? `Awarded ${this.config.contributionPoints} contribution points for PR #${pr}.` : `PR #${pr} has already been credited.`;
  }

  async pollMerges() {
    await this.store.tryLock('github-merge-poller', async db => {
      const started = new Date();
      const cursor = await this.store.setting('github_poll_cursor', db);
      const since = new Date(cursor ? Date.parse(cursor) - 5 * 60_000 : started.getTime() - 7 * 86_400_000);
      const backfilled = await this.store.setting('github_contributor_backfilled', db);
      for await (const pull of this.github.recentMerges(backfilled ? since : new Date(0))) {
        const author = String(pull.user!.id);
        await db.query("INSERT INTO contributor_acceptances (pr, github_id, approval_state) VALUES ($1,$2,'merged') ON CONFLICT(pr) DO UPDATE SET approval_state='merged' WHERE contributor_acceptances.approval_state<>'merged'", [pull.number, author]);
        if (Date.parse(pull.updated_at) >= since.getTime()) {
          await this.store.creditContribution(pull.number, author, this.config.contributionPoints, db);
        }
      }
      await this.store.saveSetting('github_poll_cursor', started.toISOString(), db);
      await this.store.saveSetting('github_contributor_backfilled', 'true', db);
      return true;
    });
  }

  async pollApprovals() {
    await this.store.tryLock('github-approval-poller', async db => {
      const existing = await db.query<{ pr: number }>('SELECT pr FROM contributor_acceptances');
      const recognized = new Set(existing.rows.map(row => row.pr));
      const permissions = new Map<number, boolean>();
      for await (const pull of this.github.openPulls()) {
        if (recognized.has(pull.number) || !(await this.github.approvedByMaintainer(pull, permissions))) continue;
        await db.query("INSERT INTO contributor_acceptances (pr, github_id, approval_state) VALUES ($1,$2,'approved') ON CONFLICT DO NOTHING", [pull.number, String(pull.user!.id)]);
      }
      return true;
    });
  }
}
