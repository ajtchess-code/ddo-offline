import { escapeMarkdown, type ChatInputCommandInteraction } from 'discord.js';
import type { Community } from './community.ts';
import { repoUrl, UserError } from './github.ts';

function utc(value: string): Date {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?Z$/.test(value) || !Number.isFinite(Date.parse(value))) {
    throw new UserError('Use an ISO UTC date such as `2026-12-20T18:00Z`.');
  }
  return new Date(value);
}

export async function runBountyWorkflow(community: Community, interaction: ChatInputCommandInteraction, staff: boolean): Promise<string> {
  const { options,user }=interaction;
  const action=options.getSubcommand();
  const db=community.store.db;
  if (action==='first' || action==='history') {
    const { rows }=await db.query(`SELECT * FROM bounties WHERE ${action==='first' ? "status='open' AND good_first" : "status='completed'"}
      ORDER BY ${action==='first' ? 'issue DESC' : 'completed_at DESC NULLS LAST, issue DESC'} LIMIT 6`);
    return rows.map(row=>`[#${row.issue}](${repoUrl}/issues/${row.issue}) ${escapeMarkdown(row.title).slice(0,70)} · **${row.points} pts**${row.pr ? ` · [PR #${row.pr}](${repoUrl}/pull/${row.pr})` : ''}${row.fixed_release ? ` · ${escapeMarkdown(row.fixed_release)}` : ''}`).join('\n').slice(0,1900) || 'No bounties match.';
  }
  const issue=options.getInteger('issue',true);
  if (action==='review') {
    const { rows }=await db.query<{pr:number|null;feedback:string|null;status:string;difficulty:string;scope:string|null;acceptance:string|null;test_plan:string|null;skills:string|null}>(
      'SELECT pr,feedback,status,difficulty,scope,acceptance,test_plan,skills FROM bounties WHERE issue=$1',[issue]);
    const row=rows[0];
    if (!row) throw new UserError('That bounty is unavailable.');
    const summary=[`Bounty #${issue} · ${row.status} · ${row.difficulty}`,row.scope && `Scope: ${row.scope}`,row.acceptance && `Acceptance: ${row.acceptance}`,row.test_plan && `Test plan: ${row.test_plan}`,row.skills && `Skills: ${row.skills}`,row.feedback && `Feedback: ${row.feedback}`].filter(Boolean).join('\n');
    if (!row.pr) return summary;
    const pull=await community.github.pull(row.pr);
    const approved=Boolean(pull.merged_at) || await community.github.approvedByMaintainer(pull,new Map());
    return `${summary}\n${repoUrl}/pull/${row.pr}\n${pull.merged_at ? 'Merged' : approved ? 'Review approved' : 'Awaiting approval'}\n${escapeMarkdown(await community.github.pullChecks(pull))}`.slice(0,1900);
  }
  if (action==='extend') {
    const result=await db.query("UPDATE bounties SET extension_requested=now() WHERE issue=$1 AND claimant=$2 AND status='claimed' AND extension_requested IS NULL",[issue,user.id]);
    if (!result.rowCount) throw new UserError('You need an active claim with no pending extension request.');
    return 'Extension requested. The original deadline still applies until staff grant it.';
  }
  if (!staff) throw new UserError('Staff access is required.');
  if (action==='approve') return community.store.lock(`bounty:${issue}`,async()=>community.approveBounty(issue,user.id));
  if (action==='schedule') {
    const opens=utc(options.getString('opens',true));
    const closes=utc(options.getString('closes',true));
    if (opens.getTime()<=Date.now() || closes<=opens) throw new UserError('The opening must be in the future, before the closing date.');
    const result=await db.query("UPDATE bounties SET status='scheduled',opens_at=$2,closes_at=$3 WHERE issue=$1 AND status IN ('open','scheduled')",[issue,opens,closes]);
    if (!result.rowCount) throw new UserError('Only an unclaimed bounty can be scheduled.');
    return `Bounty #${issue} will open <t:${Math.floor(opens.getTime()/1000)}:F>.`;
  }
  if (action==='difficulty') {
    const difficulty=options.getString('difficulty',true);
    const result=await db.query('UPDATE bounties SET difficulty=$2,good_first=($2=\'beginner\') WHERE issue=$1',[issue,difficulty]);
    if (!result.rowCount) throw new UserError('That bounty is unavailable.');
    return `Bounty #${issue} difficulty set to ${difficulty}.`;
  }
  if (action==='extend-grant') {
    const result=await db.query(`UPDATE bounties SET claim_expires=LEAST(GREATEST(now(),claim_expires)+make_interval(hours=>$2),closes_at),
      extension_requested=NULL,reminded_at=NULL WHERE issue=$1 AND status='claimed'`,[issue,options.getInteger('hours',true)]);
    if (!result.rowCount) throw new UserError('That bounty has no active claim.');
    return `Extended bounty #${issue} within its closing date.`;
  }
  if (action==='partner') {
    const partner=options.getUser('member',true);
    const points=options.getInteger('points',true);
    if (partner.bot) throw new UserError('Choose a linked community member.');
    await community.store.link(partner.id);
    await community.store.lock(`bounty:${issue}`,async tx=>{
      const result=await tx.query(`INSERT INTO bounty_partners(issue,member,points)
        SELECT b.issue,$2,$3 FROM bounties b WHERE b.issue=$1 AND b.status IN ('claimed','submitted') AND b.claimant<>$2
        AND b.points>($3+COALESCE((SELECT SUM(points) FROM bounty_partners WHERE issue=$1 AND member<>$2),0))
        ON CONFLICT(issue,member) DO UPDATE SET points=excluded.points`,[issue,partner.id,points]);
      if (!result.rowCount) throw new UserError('The split must leave points for the main claimant on an active bounty.');
      return true;
    });
    return `Recorded a ${points}-point split for <@${partner.id}>.`;
  }
  if (['changes','retest','verified'].includes(action)) {
    const feedback=options.getString('feedback');
    const result=await db.query<{ claimant:string }>(`UPDATE bounties SET
      status=CASE $2 WHEN 'changes' THEN 'claimed' WHEN 'retest' THEN 'needs_retest' ELSE 'submitted' END,
      pr=CASE WHEN $2='changes' THEN NULL ELSE pr END,
      claim_expires=CASE WHEN $2='changes' THEN LEAST(now()+interval '7 days',closes_at) ELSE claim_expires END,
      feedback=COALESCE($3,feedback),retested_by=CASE WHEN $2='verified' THEN $4 ELSE NULL END
      WHERE issue=$1 AND claimant<>$4 AND NOT EXISTS(SELECT 1 FROM bounty_partners WHERE issue=$1 AND member=$4)
        AND status=CASE WHEN $2='verified' THEN 'needs_retest' ELSE 'submitted' END RETURNING claimant`,[issue,action,feedback,user.id]);
    if (!result.rowCount) throw new UserError('That bounty is not in the required review stage. A different staff member must review it.');
    await db.query('INSERT INTO notification_queue(member,body,dedupe) VALUES($1,$2,$3) ON CONFLICT DO NOTHING',
    [result.rows[0].claimant,`Bounty #${issue}: ${action}${feedback ? ` — ${feedback}` : ''}`,`bounty-action:${interaction.id}`]);
    return `Updated bounty #${issue}.`;
  }
  if (action==='release-note') {
    const tag=options.getString('tag',true);
    await community.github.release(tag);
    const result=await db.query("UPDATE bounties SET fixed_release=$2 WHERE issue=$1 AND status='completed'",[issue,tag]);
    if (!result.rowCount) throw new UserError('Choose a paid bounty.');
    return `Bounty #${issue} is linked to release ${escapeMarkdown(tag)}.`;
  }
  throw new UserError('That bounty action is unavailable.');
}

export async function sweepBounties(community: Community) {
  await community.store.db.query(`WITH expired AS (
    UPDATE bounties SET status=CASE WHEN closes_at<=now() THEN 'cancelled' ELSE 'open' END,
      claimant=NULL,github_id=NULL,pr=NULL,extension_requested=NULL,reminded_at=NULL
    WHERE (status='claimed' AND claim_expires<=now() AND (extension_requested IS NULL OR extension_requested<=now()-interval '24 hours'))
      OR (status IN ('open','scheduled') AND closes_at<=now()) RETURNING issue
  ) DELETE FROM bounty_partners WHERE issue IN (SELECT issue FROM expired)`);
  await community.store.db.query("UPDATE bounties SET status='open' WHERE status='scheduled' AND opens_at<=now() AND closes_at>now()");
  await community.store.db.query(`WITH due AS (
    UPDATE bounties SET reminded_at=now() WHERE status='claimed' AND reminded_at IS NULL AND claim_expires>now()
      AND claim_expires<=now()+interval '24 hours' RETURNING issue,claimant,claim_expires
  ) INSERT INTO notification_queue(member,body,dedupe)
    SELECT claimant,'Your bounty #' || issue || ' claim expires soon. Use /bounty extend if you need more time.',
      'bounty-reminder:' || issue || ':' || extract(epoch FROM claim_expires) FROM due ON CONFLICT DO NOTHING`);
}
