import { ActionRowBuilder, ButtonBuilder, ButtonStyle, MessageFlags, escapeMarkdown, type ChatInputCommandInteraction, type InteractionEditReplyOptions } from 'discord.js';
import type { Community } from './community.ts';
import { repo, repoUrl, UserError, type Issue } from './github.ts';
import { discord, rankFor, ranks, roadmapStages } from './server.ts';
import { card, requiredText } from './ui.ts';

export async function communityAction(community: Community, interaction: ChatInputCommandInteraction, staff: boolean): Promise<string|InteractionEditReplyOptions|undefined> {
  const { options,user,commandName }=interaction;
  const action=options.getSubcommand(false);
  const { store,github }=community;
  const db=store.db;
  const requireStaff=()=>{if (!staff) throw new UserError('Staff access is required.');};
  const cards=(title:string,body:string):InteractionEditReplyOptions=>({flags:MessageFlags.IsComponentsV2,components:[card(title,body)]});
  if (commandName==='start-here') {
    return {flags:MessageFlags.IsComponentsV2,components:[card('Start playing DDO Offline',`[Latest download](${repoUrl}/releases/latest) · [Setup guide](${repoUrl}#quick-start)\n<#${discord.channels.knownBugs}> · <#${discord.channels.support}>`)
      .addActionRowComponents(new ActionRowBuilder<ButtonBuilder>().addComponents(
        new ButtonBuilder().setCustomId('ddo:open-report').setLabel('Report a bug').setStyle(ButtonStyle.Primary),
        new ButtonBuilder().setCustomId('ddo:open-ticket').setLabel('Open a support ticket').setStyle(ButtonStyle.Secondary),
      ))]};
  }
  if (commandName==='help') {
    if (action==='commands') return cards('DDO Offline help',[
      '**Players** `/start-here`, `/help troubleshoot`, `/bug report`, `/ticket open`',
      '**Contributors** `/github link`, `/bounty first`, `/profile`, `/tester list`',
      staff && '**Staff** `/bug queue`, `/bug ask`, `/bug accept`, `/bounty configure`, `/roadmap move`',
    ].filter(Boolean).join('\n'));
    if (action==='article') {
      requireStaff();
      const slug=options.getString('slug',true).trim().toLowerCase();
      if (!/^[a-z0-9-]{2,30}$/.test(slug)) throw new UserError('Use two to thirty lowercase letters, digits, or hyphens for the article ID.');
      await db.query(`INSERT INTO help_articles VALUES($1,$2,$3,$4) ON CONFLICT(slug) DO UPDATE SET
        category=excluded.category,title=excluded.title,body=excluded.body`,[slug,options.getString('category',true),options.getString('title',true),options.getString('body',true)]);
      return 'Help article saved.';
    }
    const topic=options.getString('topic');
    const query=options.getString('query');
    const result=topic ? await db.query('SELECT title,body FROM help_articles WHERE category=$1 ORDER BY slug LIMIT 5',[topic]) :
      await db.query(`SELECT title,body FROM help_articles WHERE to_tsvector('simple',title || ' ' || body) @@ plainto_tsquery('simple',$1) ORDER BY slug LIMIT 5`,[query]);
    const builtIn:Record<string,string>={launcher:'Open the launcher menu and read the server log. Update to the current release, then try launching again.',installation:'Use the current release and set the game folder to the directory containing the unmodified game client.',loading:'Check the Known Bugs channel for the affected quest or zone. Record the release and the point where loading stopped.'};
    return cards('Troubleshooting',`${result.rows.map(row=>`**${escapeMarkdown(row.title)}**\n${row.body}`).join('\n\n') || builtIn[topic ?? ''] || 'No help article matched. Try different keywords.'}\n\n[Setup guide](${repoUrl}#quick-start) · <#${discord.channels.support}>`);
  }
  if (commandName==='github') {
    if (action==='lookup') {
      const repository=options.getString('repository')==='secondary' ? process.env.GITHUB_SECONDARY_REPO : repo;
      if (!repository) throw new UserError('A secondary support repository has not been configured.');
      const kind=options.getString('kind',true)==='pull' ? 'pull':'issue';
      const item=await github.lookup(repository,kind,options.getInteger('number',true));
      return `${item.state ?? 'Tracked'} · https://github.com/${repository}/${kind==='issue'?'issues':'pull'}/${item.number}`;
    }
    if (action==='unlink') {
      if (options.getString('confirmation')!=='UNLINK') throw new UserError('Type UNLINK to confirm.');
      await store.transaction(async tx=>{
        const removed=await tx.query('DELETE FROM github_links WHERE member=$1 RETURNING member',[user.id]);
        if (!removed.rowCount) throw new UserError('No GitHub account is currently linked.');
        await tx.query('DELETE FROM github_challenges WHERE member=$1',[user.id]);
        await tx.query("INSERT INTO account_audit(member,action) VALUES($1,'unlink')",[user.id]);
      });
      return 'GitHub account unlinked. Your previous point awards stay in your history.';
    }
    if (action==='sync') {
      const cursor=await store.setting('github_poll_cursor');
      const { rows }=await db.query<{ pending:string }>('SELECT count(*) AS pending FROM github_deliveries WHERE processed_at IS NULL AND attempts<12');
      return `Last successful merge poll: ${cursor ? `<t:${Math.floor(Date.parse(cursor)/1000)}:R>` : 'none yet'}. GitHub events waiting: ${rows[0].pending}.`;
    }
    if (action==='reconcile') {
      requireStaff();
      const number=options.getInteger('pr',true);
      const pull=await github.pull(number);
      if (!pull.merged_at || pull.user?.type!=='User') throw new UserError('Choose a merged pull request with an author.');
      const { rows }=await db.query<{member:string}>(`SELECT member FROM github_links WHERE github_id=$1`,[String(pull.user.id)]);
      if (!rows[0]) return 'That GitHub author has no linked Discord account.';
      const existing=await db.query("SELECT 1 FROM point_awards WHERE kind='contribution' AND source=$1",[number]);
      if (options.getString('mode')!=='apply') return `Preview for PR #${number}: ${existing.rowCount ? 'already credited' : `would award ${community.config.contributionPoints} points to <@${rows[0].member}>`}.`;
      const awarded=await store.creditContribution(number,String(pull.user.id),community.config.contributionPoints);
      return awarded ? `Credited PR #${number}.` : `PR #${number} is already credited.`;
    }
    if (action==='reconcile-issue') {
      requireStaff();
      const repository=options.getString('repository')==='secondary' ? process.env.GITHUB_SECONDARY_REPO : repo;
      if (!repository) throw new UserError('A secondary support repository has not been configured.');
      const issue=await github.lookup(repository,'issue',options.getInteger('issue',true)) as Issue;
      if (issue.pull_request) throw new UserError('Choose a GitHub issue number.');
      const snapshot=JSON.stringify({state:issue.state,labels:issue.labels,assignees:issue.assignees?.map(person=>person.login)});
      const args=[repository,issue.number,snapshot];
      if (options.getString('mode')==='preview') {
        const { rows }=await db.query<{count:string}>('SELECT count(*) FROM reports WHERE linked_repo=$1 AND issue=$2 AND github_state IS DISTINCT FROM $3::jsonb',args);
        return `Preview: ${rows[0].count} report(s) would refresh from ${repository}#${issue.number}.`;
      }
      const result=await db.query('UPDATE reports SET github_state=$3 WHERE linked_repo=$1 AND issue=$2 AND github_state IS DISTINCT FROM $3::jsonb',args);
      return `Refreshed ${result.rowCount} report(s) from ${repository}#${issue.number}.`;
    }
  }
  if (commandName==='profile') {
    const { rows }=await db.query<{kind:string;total:string}>('SELECT kind,SUM(points) AS total FROM score_events WHERE member=$1 GROUP BY kind',[user.id]);
    const points=rows.filter(row=>row.kind!=='contribution').reduce((total,row)=>total+Number(row.total),0);
    const rank=rankFor(points), next=ranks.find(row=>row.points>points);
    const recent=await db.query('SELECT points,reason FROM score_events WHERE member=$1 ORDER BY awarded_at DESC LIMIT 4',[user.id]);
    return cards('Your DDO Offline profile',`${rank?.title ?? 'Unranked'} · **${points} Bug Hunter points**\n${next ? `${next.points-points} points to ${next.title}` : 'Highest rank earned'}\n${rows.map(row=>`${row.kind}: ${row.total}`).join(' · ')}\n\n${recent.rows.map(row=>`${row.points>0?'+':''}${row.points} · ${escapeMarkdown(row.reason)}`).join('\n')}`);
  }
  if (commandName==='leaderboard') {
    if (action==='guide') return cards('Bug Hunter rank guide',ranks.map(rank=>`**${rank.title}** · ${rank.points} Bug Hunter points · [Badge](${repoUrl}/blob/feat/ddo-offline-discord-bot/discord_bot/assets/roles/${rank.icon}.png)`).join('\n')+'\nAccepted reports and completed bounty awards count toward these ranks.');
    if (action==='history') {
      const { rows }=await db.query('SELECT points,reason,awarded_at FROM score_events WHERE member=$1 ORDER BY awarded_at DESC LIMIT 12',[user.id]);
      return cards('Your points history',rows.map(row=>`${row.points>0?'+':''}${row.points} · ${escapeMarkdown(row.reason).slice(0,140)} · <t:${Math.floor(row.awarded_at.getTime()/1000)}:d>`).join('\n') || 'No awards yet.');
    }
    if (action==='monthly' || action==='position') {
      const kind=options.getString('activity');
      const monthly=action==='monthly';
      const { rows }=await db.query(`WITH totals AS (SELECT member,sum(points) AS total FROM score_events
        WHERE ($1::text IS NULL AND kind IN ('report','bounty') OR kind=$1)
          AND (NOT $2::boolean OR awarded_at>=date_trunc('month',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')
        GROUP BY member HAVING SUM(points)>0), ranked AS (SELECT member,total,RANK() OVER(ORDER BY total DESC) AS position FROM totals)
        SELECT * FROM ranked WHERE $2 OR member=$3 ORDER BY position,member LIMIT 10`,[kind,monthly,user.id]);
      return cards(monthly ? `This month · ${kind}` : 'Your standings',rows.map(row=>`**#${row.position}** <@${row.member}> · ${row.total} points`).join('\n') || 'No qualifying points yet.');
    }
    if (action==='rank-alerts') {
      await store.saveSetting(`rank_alert:${user.id}`,options.getString('visibility',true));
      return 'Saved your rank-up notification preference.';
    }
    if (action==='rank-preview') {
      requireStaff();
      const rank=ranks[options.getInteger('rank',true)-1];
      const points=options.getInteger('points',true);
      const { rows }=await db.query<{ gain:string;lose:string }>(`WITH scores AS(SELECT SUM(points) AS total FROM score_events WHERE kind IN ('report','bounty') GROUP BY member)
        SELECT count(*) FILTER(WHERE total>=$2 AND total<$1) AS gain,count(*) FILTER(WHERE total>=$1 AND total<$2) AS lose FROM scores`,[rank.points,points]);
      return `Preview for ${rank.title}: ${rank.points} → ${points}. ${rows[0].gain} would cross the new threshold and ${rows[0].lose} would fall below it.`;
    }
    if (action==='adjust' || action==='bonus') {
      requireStaff();
      const bonus=action==='bonus';
      const report=bonus ? options.getInteger('report',true) : undefined;
      const reason=requiredText(options.getString('reason',true));
      const member=bonus ? (await db.query<{reporter:string}>("SELECT reporter FROM reports WHERE id=$1 AND status='accepted'",[report])).rows[0]?.reporter : options.getUser('member',true).id;
      const kind=bonus?'report':options.getString('activity',true);
      const defaultBonus:Record<string,number>={regression:5,reproduction:3,verification:3};
      const points=bonus?Number(process.env[`DDO_BONUS_${reason.toUpperCase()}`] ?? defaultBonus[reason]):options.getInteger('points',true);
      if (!member || member===user.id || !Number.isInteger(points) || !points || (bonus && points<0) || Math.abs(points)>10000) throw new UserError('Choose a valid award for a different member.');
      const award=await db.query('INSERT INTO point_adjustments(interaction_id,member,activity,points,reason,actor) VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT DO NOTHING',
        [bonus?`bonus:${report}:${reason}`:interaction.id,member,kind,points,bonus?`Report #${report} ${reason} bonus`:reason,user.id]);
      store.invalidateScores();
      return award.rowCount ? `Recorded an audited adjustment of ${points} points.` : 'That award already exists.';
    }
  }
  if (commandName==='roadmap' && action && ['link','follow','vote','move'].includes(action)) {
    const item=options.getInteger('item',true);
    if (action==='follow' || action==='vote') {
      const column=action==='follow'?'following':'voted';
      const { rows }=await db.query(`INSERT INTO roadmap_interest(item,member,${column}) SELECT id,$2,true FROM roadmap WHERE id=$1
        ON CONFLICT(item,member) DO UPDATE SET ${column}=NOT roadmap_interest.${column} RETURNING ${column} AS active`,[item,user.id]);
      if (!rows[0]) throw new UserError('That roadmap item is unavailable.');
      return `${action==='vote'?'Vote':'Subscription'} ${rows[0].active ? 'added':'removed'} for item #${item}.`;
    }
    requireStaff();
    if (action==='link') {
      const source=options.getString('url',true);
      const url=new URL(source);
      const parts=url.pathname.split('/').slice(1);
      if (url.origin!=='https://github.com' || url.username || url.password || ![repo,process.env.GITHUB_SECONDARY_REPO].includes(parts.slice(0,2).join('/')) ||
          parts.length!==4 || !['issues','pull','milestone'].includes(parts[2]) || !/^\d+$/.test(parts[3])) throw new UserError('Use a project GitHub issue, pull request, or milestone URL.');
      const result=await db.query('UPDATE roadmap SET github_url=$2,updated_at=now() WHERE id=$1',[item,url.href]);
      if (!result.rowCount) throw new UserError('That roadmap item is unavailable.');
      return `Linked roadmap item #${item}.`;
    }
    const stage=roadmapStages.find(row=>row.value===options.getString('stage',true));
    if (!stage) throw new UserError('Choose a stage.');
    const result=await db.query(`WITH changed AS (UPDATE roadmap SET status=$2,updated_by=$3,updated_at=now()
      WHERE id=$1 AND status<>$2 RETURNING id,title) INSERT INTO notification_queue (member,body,dedupe)
      SELECT f.member,'DDO Offline roadmap item #'||changed.id||' moved to '||$4||'.','roadmap:'||$5||':'||f.member
      FROM changed JOIN roadmap_interest f ON f.item=changed.id WHERE f.following ON CONFLICT DO NOTHING`,[item,stage.value,user.id,stage.name,interaction.id]);
    return `Moved roadmap item #${item} to ${stage.name}${result.rowCount ? ` and queued ${result.rowCount} notifications` : ''}.`;
  }
  if (commandName==='changelog' && action && ['fixed','release'].includes(action)) {
    requireStaff();
    const tag=options.getString('tag',true);
    await github.release(tag);
    if (action==='fixed') {
      const report=options.getInteger('report',true);
      const result=await db.query(`WITH changed AS (UPDATE reports SET fixed_release=$2,review_state='fixed',updated_at=now() WHERE id=$1 AND issue IS NOT NULL AND fixed_release IS NULL RETURNING id),
        audit AS (INSERT INTO case_events(report,actor,action,note) SELECT id,$3,'fixed in release',$2 FROM changed RETURNING report)
        INSERT INTO notification_queue(member,body,dedupe) SELECT f.member,'DDO Offline report #'||f.report||' was fixed in release '||$2||'.','release:'||f.report||':'||f.member FROM audit JOIN case_followers f ON f.report=audit.report ON CONFLICT DO NOTHING`,
      [report,tag,user.id]);
      return `Recorded release ${escapeMarkdown(tag)} for report #${report}${result.rowCount ? ` and queued ${result.rowCount} notifications` : ''}.`;
    }
    const section=options.getString('section',true);
    await db.query(`INSERT INTO release_sections(tag,section,summary,updated_by) VALUES($1,$2,$3,$4)
      ON CONFLICT(tag,section) DO UPDATE SET summary=excluded.summary,updated_by=excluded.updated_by`,[tag,section,options.getString('summary',true),user.id]);
    return `Saved ${section.replaceAll('_',' ')} notes for ${escapeMarkdown(tag)}.`;
  }
  if (commandName==='tester') {
    if (action==='list') {
      const { rows }=await db.query('SELECT id,title,areas FROM test_campaigns WHERE active ORDER BY id DESC LIMIT 8');
      return cards('Test campaigns',rows.map(row=>`**#${row.id} ${escapeMarkdown(row.title)}**\n${row.areas.map((area:string)=>escapeMarkdown(area)).join(', ')}`).join('\n\n') || 'No active test campaigns.');
    }
    if (action==='join') {
      const area=requiredText(options.getString('area',true));
      const result=await db.query(`INSERT INTO test_signups(campaign,member,area) SELECT id,$2,candidate FROM test_campaigns,
        unnest(areas) AS candidate WHERE id=$1 AND active AND lower(candidate)=lower($3) ON CONFLICT DO NOTHING`,[options.getInteger('campaign',true),user.id,area]);
      return result.rowCount ? `Signed up to test ${escapeMarkdown(area)}.` : 'The test area was unavailable or you already signed up.';
    }
    requireStaff();
    const areas=[...new Set(options.getString('areas',true).split(',').map(area=>area.trim()).filter(Boolean))];
    if (!areas.length || areas.length>12 || areas.some(area=>area.length>50)) throw new UserError('Enter one to twelve test areas of up to 50 characters each.');
    const { rows }=await db.query('INSERT INTO test_campaigns(title,areas,created_by) VALUES($1,$2,$3) RETURNING id',[options.getString('title',true),areas,user.id]);
    return `Published test campaign #${rows[0].id}. Members can sign up with \`/tester join\`.`;
  }
}
