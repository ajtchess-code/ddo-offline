import { ActionRowBuilder, AttachmentBuilder, ButtonBuilder, ButtonStyle, ChannelType, escapeMarkdown, type Attachment, type Client } from 'discord.js';
import { UserError, repo, repoUrl, type Issue } from './github.ts';
import type { Community } from './community.ts';
import type { Report } from './store.ts';
import { card } from './ui.ts';
import { duplicateSuggestions, redact } from './case-rules.ts';
export { redact } from './case-rules.ts';
import { reportCategories, reviewStates } from './workflow-data.ts';

export const evidenceLimit = 2 * 1024 * 1024;
const mentionPolicy = { parse: [] as never[] };

type Case = Report & {
  category: string; review_state: string; priority: string; updated_at: Date; client_build: string | null;
  actual: string | null; expected: string | null; steps: string | null; game_context: string | null;
  duplicate_of: number | null; linked_repo: string; fixed_release: string | null;
  github_state?: {state?:string;labels?:Array<string|{name:string}>;assignees?:string[]};
};
type ReportInput = { key: string; member: string; title: string; version: string; category: string; details: string; build?: string; draft?:boolean };

export class Casework {
  constructor(privateCommunity: Community) { this.community = privateCommunity; }
  private readonly community: Community;
  get db() { return this.community.store.db; }

  async submit(input: ReportInput): Promise<number> {
    if (!(reportCategories as readonly string[]).includes(input.category)) throw new UserError('Choose a report category.');
    const result = await this.db.query<{ id: number }>(`WITH inserted AS (
      INSERT INTO reports(interaction_id,reporter,title,version,details,category,client_build,review_state)
      VALUES ($1,$2,$3,$4,$5,$6,$7,CASE WHEN $8 THEN 'intake' ELSE 'submitted' END) ON CONFLICT(interaction_id) DO NOTHING RETURNING id
    ), logged AS (INSERT INTO case_events(report,actor,action) SELECT id,$2,CASE WHEN $8 THEN 'draft saved' ELSE 'submitted' END FROM inserted)
    SELECT id FROM inserted UNION ALL SELECT id FROM reports WHERE interaction_id=$1`,
    [input.key, input.member, input.title, input.version, input.details, input.category, input.build ?? null, input.draft ?? false]);
    if (!result.rows[0]) throw new UserError('The report was received. Check `/bug mine` before submitting again.');
    return result.rows[0].id;
  }

  async case(id: number, member: string, staff: boolean): Promise<Case> {
    const result = await this.db.query<Case>('SELECT * FROM reports WHERE id=$1 AND (reporter=$2 OR $3)', [id, member, staff]);
    if (!result.rows[0]) throw new UserError('That report is unavailable.');
    return result.rows[0];
  }

  async suggestions(query: string) {
    const open = await this.community.store.setting('issue_similarity');
    const items = open ? JSON.parse(open) as { number: number; title: string }[] : [];
    return duplicateSuggestions(query, items);
  }

  async verifyKnownIssue(issue: number) { return this.community.github.issue(issue); }

  async watchIssue(issue:number,member:string) {
    await this.verifyKnownIssue(issue);
    const inserted=await this.db.query('INSERT INTO known_bug_follows VALUES($1,$2) ON CONFLICT DO NOTHING',[issue,member]);
    if (!inserted.rowCount) await this.db.query('DELETE FROM known_bug_follows WHERE issue=$1 AND member=$2',[issue,member]);
    return `Issue #${issue} notifications ${inserted.rowCount?'enabled':'disabled'}.`;
  }

  async workaround(issue:number) {
    const {rows}=await this.db.query<{body:string}>('SELECT body FROM known_bug_workarounds WHERE issue=$1',[issue]);
    return `**Known issue #${issue}**\n${rows[0]?.body ?? 'Staff haven’t added a workaround yet.'}\n${repoUrl}/issues/${issue}`;
  }

  prompt(id: number, suggestions: { number: number; title: string }[] = [], category = '') {
    const hints = suggestions.map(item => `[#${item.number}](${repoUrl}/issues/${item.number}) ${escapeMarkdown(item.title).slice(0, 130)}`).join('\n');
    return card(`Private report draft #${id}`, [
      'Send the report with optional reproduction details. Select **Send without steps** if you can’t reproduce it.',
      ['quest','combat','character','loot'].includes(category) && 'For an in-game issue, include the quest or zone, difficulty, class, and NPC if you know them.',
      hints && `**Possible matches**\n${hints}\nUse \`/bug reproduce\` if an existing issue matches.`,
    ].filter(Boolean).join('\n\n')).addActionRowComponents(new ActionRowBuilder<ButtonBuilder>().addComponents(
      new ButtonBuilder().setCustomId(`ddo:case-more:${id}`).setLabel('Add reproduction details').setStyle(ButtonStyle.Primary),
      new ButtonBuilder().setCustomId(`ddo:case-skip:${id}`).setLabel('Send without steps').setStyle(ButtonStyle.Secondary),
    ));
  }

  async followup(id: number, member: string, details?: { expected: string; actual: string; steps: string; context: string }) {
    const result = await this.db.query(`WITH changed AS (
      UPDATE reports SET expected=COALESCE($3,expected),actual=COALESCE($4,actual),steps=COALESCE($5,steps),
        game_context=COALESCE($6,game_context),updated_at=now(),
        review_state=CASE WHEN review_state IN ('needs_info','intake') THEN 'submitted' ELSE review_state END
      WHERE id=$1 AND reporter=$2 RETURNING id
    ) INSERT INTO case_events(report,actor,action) SELECT id,$2,$7 FROM changed`,
    [id, member, details?.expected, details?.actual, details?.steps, details?.context, details ? 'reproduction added' : 'finished without steps']);
    if (!result.rowCount) throw new UserError('That report is unavailable.');
  }

  async audit(id: number, actor: string, action: string, note?: string) {
    await this.db.query('INSERT INTO case_events(report,actor,action,note) VALUES ($1,$2,$3,$4)', [id, actor, action, note ?? null]);
  }

  async transition(id: number, actor: string, state: string, note: string) {
    if (!(reviewStates as readonly string[]).includes(state) || state === 'duplicate') throw new UserError('Use `/bug duplicate` to link a duplicate case.');
    const result = await this.db.query(`WITH changed AS (
      UPDATE reports SET review_state=$3,updated_at=now() WHERE id=$1 AND review_state<>$3 AND duplicate_of IS NULL RETURNING id,reporter
    ), logged AS (INSERT INTO case_events(report,actor,action,note) SELECT id,$2,$3,$4 FROM changed RETURNING id)
      INSERT INTO notification_queue(member,body,dedupe)
      SELECT follower.member,$5,'case:' || changed.id || ':' || logged.id || ':' || follower.member FROM changed CROSS JOIN logged
      JOIN case_followers follower ON follower.report=changed.id ON CONFLICT DO NOTHING`,
    [id, actor, state, note, `Your DDO Offline report #${id} is now **${state.replaceAll('_',' ')}**. Use \`/bug view\` for details.`]);
    return result.rowCount ?? 0;
  }

  async ask(id: number, actor: string, question: string) {
    const entry = await this.case(id, actor, true);
    if (entry.duplicate_of) throw new UserError('Ask for details on the canonical report.');
    await this.community.store.transaction(async db => {
      await db.query("UPDATE reports SET review_state='needs_info',updated_at=now() WHERE id=$1", [id]);
      const event = await db.query<{ id: string }>("INSERT INTO case_events(report,actor,action,note) VALUES($1,$2,'question',$3) RETURNING id", [id,actor,question]);
      await db.query(`INSERT INTO notification_queue(member,body,dedupe) VALUES ($1,$2,$3)`,
      [entry.reporter, `Staff requested details for DDO Offline report #${id}: ${question}\nUse \`/bug details report:${id}\` to reply.`, `case-question:${event.rows[0].id}`]);
    });
  }

  async link(id: number, actor: string, issue: number, repository:string=repo) {
    const target=await this.community.github.lookup(repository,'issue',issue) as Issue;
    if (target.pull_request) throw new UserError('Choose a GitHub issue number.');
    const result = await this.db.query(`WITH changed AS (
      UPDATE reports SET issue=$3,linked_repo=$4,status='accepted',review_state='confirmed',updated_at=now(),reviewed_by=$2
      WHERE id=$1 AND reporter<>$2 AND status='pending' AND duplicate_of IS NULL RETURNING id,reporter
    ), awarded AS (INSERT INTO point_awards(kind,source,member,points) SELECT 'report',id,reporter,$5 FROM changed ON CONFLICT DO NOTHING)
    INSERT INTO case_events(report,actor,action,note) SELECT id,$2,'linked',$4 || '#' || $3::text FROM changed`, [id,actor,issue,repository,this.community.config.reportPoints]);
    if (!result.rowCount) throw new UserError('Only an unpublished report from another member can be linked.');
    this.community.store.invalidateScores();
  }

  async duplicate(id: number, canonical: number, actor: string) {
    if (canonical === id) throw new UserError('Choose a different canonical report.');
    await this.community.store.lock('case-duplicate', async db => {
      const previous = await db.query('SELECT 1 FROM reports WHERE id=$1 AND duplicate_of IS NULL', [canonical]);
      const children = await db.query('SELECT 1 FROM reports WHERE duplicate_of=$1 LIMIT 1', [id]);
      if (!previous.rowCount || children.rowCount) throw new UserError('Choose a canonical report and a case with no existing duplicates.');
      const result = await db.query(`WITH changed AS (
        UPDATE reports SET duplicate_of=$2, review_state='duplicate', status='rejected', updated_at=now()
        WHERE id=$1 AND status='pending' AND duplicate_of IS NULL RETURNING id
      ) INSERT INTO case_events(report,actor,action,note) SELECT id,$3,'duplicate',$2::text FROM changed`, [id, canonical, actor]);
      if (!result.rowCount) throw new UserError('Only unpublished reports can be marked as duplicates.');
      return true;
    });
  }

  async evidence(id: number, member: string, staff: boolean, attachment: Attachment) {
    await this.case(id, member, staff);
    const url = new URL(attachment.url);
    if (url.protocol !== 'https:' || !['cdn.discordapp.com','media.discordapp.net'].includes(url.hostname) ||
        !/\.(txt|log|json|png|jpe?g|webp)$/i.test(attachment.name) || attachment.size > evidenceLimit || attachment.size <= 0) {
      throw new UserError('Attach a Discord text log, JSON file, PNG, JPEG, or WebP up to 2 MB.');
    }
    const response = await fetch(url, { redirect: 'error', signal: AbortSignal.timeout(8_000) });
    if (!response.ok || !response.body) throw new UserError('The attachment could not be read.');
    const reader = response.body.getReader();
    const chunks: Uint8Array[] = [];
    let size = 0;
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        size += value.length;
        if (size > evidenceLimit) throw new UserError('The attachment exceeds the 2 MB limit.');
        chunks.push(value);
      }
    } finally { await reader.cancel().catch(() => undefined); }
    const raw = Buffer.concat(chunks);
    const content = /\.(txt|log|json)$/i.test(attachment.name) ? Buffer.from(redact(raw.toString('utf8'))) : raw;
    await this.saveEvidence(id, member, attachment.name, attachment.contentType ?? 'application/octet-stream', content);
  }

  async saveEvidence(id: number, member: string, name: string, type: string, content: Buffer) {
    await this.community.store.lock(`case-evidence:${id}`, async db => {
      const { rows } = await db.query<{ count: string }>('SELECT count(*) FROM case_evidence WHERE report=$1', [id]);
      if (Number(rows[0].count) >= 8 || !content.length || content.length > evidenceLimit) throw new UserError('This report has reached its evidence limit.');
      await db.query(`WITH item AS (INSERT INTO case_evidence(report,uploader,filename,media_type,content) VALUES($1,$2,$3,$4,$5) RETURNING id)
        INSERT INTO case_events(report,actor,action,note) SELECT $1,$2,'evidence added','Evidence #' || id FROM item`,
      [id,member,name.replace(/[^A-Za-z0-9_.-]/g,'_').slice(0,100),type,content]);
      return true;
    });
  }

  async download(id: number, evidence: number, member: string, staff: boolean) {
    await this.case(id, member, staff);
    const { rows } = await this.db.query<{ filename: string; content: Buffer }>('SELECT filename,content FROM case_evidence WHERE id=$2 AND report=$1', [id,evidence]);
    if (!rows[0]) throw new UserError('That evidence is unavailable.');
    return new AttachmentBuilder(rows[0].content, { name: rows[0].filename });
  }

  async notify(client: Client) {
    await this.community.store.tryLock('private-notifications', async db => {
      const { rows } = await db.query<{ id: string; member: string; body: string; channel:string|null }>(`SELECT id,member,body,channel FROM notification_queue
        WHERE sent_at IS NULL AND attempts<4 AND next_attempt<=now() ORDER BY id LIMIT 15`);
      for (const row of rows) {
        try {
          const message={content:row.body.slice(0,1900),allowedMentions:mentionPolicy,nonce:`case-${row.id}`,enforceNonce:true};
          if (row.channel) {
            const channel=await client.channels.fetch(row.channel);
            if (channel?.type!==ChannelType.GuildText || channel.guildId!==this.community.config.guild) throw new Error('Announcement channel unavailable');
            await channel.send(message);
          } else await (await client.users.fetch(row.member)).send(message);
          await db.query('UPDATE notification_queue SET sent_at=now() WHERE id=$1',[row.id]);
        } catch (error) {
          const blocked = (error as { code?: number }).code === 50007;
          await db.query("UPDATE notification_queue SET attempts=CASE WHEN $2 THEN 4 ELSE attempts+1 END,next_attempt=now()+interval '10 minutes' WHERE id=$1",[row.id,blocked]);
        }
      }
      return true;
    });
  }
}
