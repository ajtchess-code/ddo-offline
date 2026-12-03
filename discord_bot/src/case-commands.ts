import { escapeMarkdown, MessageFlags, type ChatInputCommandInteraction, type InteractionEditReplyOptions } from 'discord.js';
import type { Casework } from './casework.ts';
import { repo, repoUrl, UserError } from './github.ts';
import { card, requiredText } from './ui.ts';

const reviewReplies: Record<string, string> = {
  missing_steps: 'Could you add the steps from launch or zone entry until the issue occurs, plus your DDO Offline release?',
  unsupported_version: 'Can you reproduce this on the current DDO Offline release? Please confirm the release and game client build.',
  confirmed: 'Staff reproduced this and recorded it for investigation. Thanks for the report.',
};

export async function runCaseCommand(cases: Casework, interaction: ChatInputCommandInteraction, staff: boolean): Promise<string | InteractionEditReplyOptions> {
  const { options, user } = interaction;
  const action = options.getSubcommand();
  const db = cases.db;
  if (action === 'mine' || action === 'queue') {
    if (action === 'queue' && !staff) throw new UserError('Staff access is required.');
    const { rows } = action === 'mine'
      ? await db.query('SELECT id,title,category,review_state,status,updated_at FROM reports WHERE reporter=$1 ORDER BY id DESC LIMIT 12',[user.id])
      : await db.query(`SELECT id,title,category,review_state,status,priority,updated_at FROM reports
        WHERE ($1::text IS NULL OR review_state=$1) AND ($2::text IS NULL OR category=$2)
          AND ($3::integer IS NULL OR updated_at<=now()-make_interval(hours=>$3))
          AND ($4::text IS NULL OR priority=$4) AND review_state<>'intake' AND ($1 IS NOT NULL OR status IN ('pending','publishing'))
        ORDER BY CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END,updated_at LIMIT 12`,
      [options.getString('state'),options.getString('category'),options.getInteger('age-hours'),options.getString('priority')]);
    return {flags:MessageFlags.IsComponentsV2,components:[card(action === 'mine' ? 'Your bug reports' : 'Staff triage',rows.map(row =>
      `**#${row.id}** ${escapeMarkdown(row.title).slice(0,110)} · ${row.category} · ${row.review_state} · ${row.status}${row.priority ? ` · ${row.priority}` : ''} · <t:${Math.floor(row.updated_at.getTime()/1000)}:R>`).join('\n') || 'No reports match.') ]};
  }
  if (action === 'known') {
    const issue = options.getInteger('issue',true);
    const { rows } = await db.query<{ count:string; versions:string[] }>('SELECT count(*),array_agg(DISTINCT version) AS versions FROM reproductions WHERE repo=$1 AND issue=$2',[repo,issue]);
    const workaround=await db.query<{body:string}>('SELECT body FROM known_bug_workarounds WHERE issue=$1',[issue]);
    return `GitHub #${issue} has ${rows[0].count} confirmation(s). ${rows[0].versions?.slice(0,6).map(version=>escapeMarkdown(version)).join(', ') ?? ''}\n${repoUrl}/issues/${issue}${workaround.rows[0] ? `\n**Workaround** ${workaround.rows[0].body}` : ''}`;
  }
  if (action==='watch' || action==='workaround') {
    const issue=options.getInteger('issue',true);
    if (action==='workaround' && !staff) throw new UserError('Staff access is required.');
    await cases.verifyKnownIssue(issue);
    if (action==='watch') {
      const result=await db.query('INSERT INTO known_bug_follows VALUES($1,$2) ON CONFLICT DO NOTHING',[issue,user.id]);
      if (!result.rowCount) await db.query('DELETE FROM known_bug_follows WHERE issue=$1 AND member=$2',[issue,user.id]);
      return `Issue #${issue} notifications ${result.rowCount?'enabled':'disabled'}.`;
    }
    await db.query('INSERT INTO known_bug_workarounds VALUES($1,$2,$3) ON CONFLICT(issue) DO UPDATE SET body=excluded.body,actor=excluded.actor',[issue,options.getString('body',true),user.id]);
    return `Added a workaround for issue #${issue}.`;
  }
  const id = options.getInteger('report',true);
  const item = await cases.case(id,user.id,staff);
  if (action==='finish') {
    await cases.followup(id,user.id);
    return `Report #${id} was sent to staff.`;
  }
  if (action === 'view') {
    const evidence = await db.query<{ id:string; filename:string }>('SELECT id,filename FROM case_evidence WHERE report=$1 ORDER BY id',[id]);
    const questions = await db.query<{ note:string }>("SELECT note FROM case_events WHERE report=$1 AND action='question' ORDER BY id DESC LIMIT 1",[id]);
    const dupes = staff ? await db.query<{ total:string }>('SELECT count(DISTINCT reporter) AS total FROM reports WHERE duplicate_of=$1',[id]) : null;
    return {flags:MessageFlags.IsComponentsV2,components:[card(`Private report #${id}`, [
      `**${escapeMarkdown(item.title)}** · ${item.category} · ${item.review_state} · ${item.status}`,
      `**Version** ${item.version}${item.client_build ? ` · **Client build** ${item.client_build}` : ''}`,
      item.details, item.expected && `**Expected** ${item.expected}`, item.actual && `**Actual** ${item.actual}`,
      item.steps && `**Steps** ${item.steps}`, item.game_context && `**In-game context** ${item.game_context}`,
      item.duplicate_of && `Duplicate of case #${item.duplicate_of}`,
      item.issue && `https://github.com/${item.linked_repo}/issues/${item.issue}`,
      item.github_state && `GitHub: ${item.github_state.state ?? 'unknown'} · Labels: ${item.github_state.labels?.map(label=>typeof label==='string'?label:label.name).join(', ') || 'none'} · Assigned: ${item.github_state.assignees?.join(', ') || 'none'}`,
      item.fixed_release && `Fixed in **${escapeMarkdown(item.fixed_release)}**`,
      item.reason && `**Review note** ${item.reason}`,
      questions.rows[0] && `**Latest staff question** ${questions.rows[0].note}`,
      evidence.rows.length && `**Private evidence** ${evidence.rows.map(row => `#${row.id} ${escapeMarkdown(row.filename)}`).join(', ')}`,
      dupes && `**Distinct duplicate reporters** ${dupes.rows[0].total}`,
    ].filter(Boolean).map(line=>String(line).slice(0,600)).join('\n\n').slice(0,3950))]};
  }
  if (action === 'attach') {
    await cases.evidence(id,user.id,staff,options.getAttachment('file',true));
    return `Added private evidence to report #${id}.`;
  }
  if (action === 'evidence') return {files:[await cases.download(id,options.getInteger('evidence',true),user.id,staff)]};
  if (action === 'follow') {
    const result = await db.query(`WITH inserted AS (INSERT INTO case_followers(report,member) VALUES($1,$2) ON CONFLICT DO NOTHING RETURNING member)
      SELECT EXISTS(SELECT 1 FROM inserted) AS followed`,[id,user.id]);
    if (!result.rows[0].followed) await db.query('DELETE FROM case_followers WHERE report=$1 AND member=$2',[id,user.id]);
    return result.rows[0].followed ? 'Private report notifications enabled.' : 'Private report notifications disabled.';
  }
  if (!staff) throw new UserError('Staff access is required.');
  if (action === 'reject') {
    const reason = requiredText(options.getString('reason',true));
    const result = await db.query(`WITH changed AS (UPDATE reports SET status='rejected',reason=$3,reviewed_by=$2,updated_at=now()
      WHERE id=$1 AND status='pending' RETURNING id) INSERT INTO case_events(report,actor,action,note) SELECT id,$2,'rejected',$3 FROM changed`,[id,user.id,reason]);
    if (!result.rowCount) throw new UserError('Only pending reports can be rejected.');
    return `Report #${id} rejected. The reporter can read the reason with \`/bug view\`.`;
  }
  if (action === 'state') {
    await cases.transition(id,user.id,options.getString('state',true),options.getString('note') ?? '');
    return `Updated report #${id}.`;
  }
  if (action === 'priority') {
    const priority = options.getString('priority',true);
    await db.query(`WITH changed AS (UPDATE reports SET priority=$3,updated_at=now() WHERE id=$1 RETURNING id)
      INSERT INTO case_events(report,actor,action,note) SELECT id,$2,'priority',$3 FROM changed`,[id,user.id,priority]);
    return `Set report #${id} to ${priority} priority.`;
  }
  if (action === 'ask' || action === 'reply') {
    const message = action === 'ask' ? requiredText(options.getString('question',true)) : reviewReplies[options.getString('template',true)];
    if (action === 'reply' && options.getString('template') === 'confirmed') {
      await cases.transition(id,user.id,'confirmed',message);
    } else await cases.ask(id,user.id,message);
    return `Saved your response to report #${id}.`;
  }
  if (action === 'duplicate') {
    await cases.duplicate(id,options.getInteger('canonical',true),user.id);
    return `Linked duplicate report #${id}.`;
  }
  if (action === 'link') {
    await cases.link(id,user.id,options.getInteger('issue',true));
    return `Linked report #${id} and recorded reporter credit.`;
  }
  if (action === 'audit') {
    const { rows } = await db.query('SELECT actor,action,note,happened_at FROM case_events WHERE report=$1 ORDER BY id DESC LIMIT 12',[id]);
    return rows.map(row=>`<t:${Math.floor(row.happened_at.getTime()/1000)}:R> **${row.action}** · <@${row.actor}>${row.note ? ` · ${row.note.slice(0,100)}` : ''}`).join('\n').slice(0,1900) || 'No case events have been recorded.';
  }
  throw new UserError('That report action is unavailable.');
}
