import { AttachmentBuilder, ChannelType, PermissionFlagsBits, type ChatInputCommandInteraction, type InteractionEditReplyOptions } from 'discord.js';
import type { Casework } from './casework.ts';
import type { Community } from './community.ts';
import { UserError } from './github.ts';
import type { Ticket } from './store.ts';
import { requiredText } from './ui.ts';

type TicketState = Ticket & { closed_at: Date | null };

export async function runTicketCommand(community: Community, cases: Casework, interaction: ChatInputCommandInteraction,
  staff: boolean): Promise<string | InteractionEditReplyOptions> {
  const { guild, options, user } = interaction;
  if (!guild) throw new UserError('Use this command in the DDO Offline server.');
  const db = community.store.db;
  const action = options.getSubcommand();
  if (action === 'close') return community.closeTicket(guild, interaction.channelId, user.id, staff, options.getString('reason')?.trim() || 'Closed in Discord.');
  const num = options.getInteger('ticket');
  const row = (await db.query<TicketState>(`SELECT * FROM tickets WHERE ($1::int IS NOT NULL AND id=$1)
    OR ($1::int IS NULL AND channel=$2)`,[num,interaction.channelId])).rows[0];
  if (!row || (!staff && row.opener !== user.id)) throw new UserError('That private support ticket is unavailable.');
  if (action === 'transcript') {
    const { rows } = await db.query<{ transcript: string }>('SELECT transcript FROM ticket_transcripts WHERE ticket=$1 AND expires_at>now()',[row.id]);
    if (!rows[0]) throw new UserError('There is no saved transcript within the retention window.');
    return {files:[new AttachmentBuilder(Buffer.from(rows[0].transcript),{name:`ticket-${row.id}.txt`})]};
  }
  if (action === 'reopen') {
    if (!row.closed_at || Date.now()-row.closed_at.getTime()>7*86_400_000 || !row.channel) throw new UserError('That ticket is outside the seven-day reopen window.');
    return community.store.lock(`ticket:${row.opener}`, async connection => {
      const current = await connection.query('SELECT id FROM tickets WHERE opener=$1 AND closed_at IS NULL',[row.opener]);
      if (current.rowCount) throw new UserError('This member already has an open ticket.');
      const channel = await guild.channels.fetch(row.channel!);
      if (channel?.type !== ChannelType.GuildText) throw new UserError('The original ticket channel is unavailable.');
      if (!channel.permissionOverwrites.cache.get(guild.id)?.deny.has(PermissionFlagsBits.ViewChannel)) {
        throw new UserError('Staff must restore the channel’s private permissions before reopening the ticket.');
      }
      const member = await guild.members.fetch(row.opener);
      await channel.permissionOverwrites.edit(member,{ViewChannel:true,SendMessages:true,AttachFiles:true});
      try {
        await connection.query("UPDATE tickets SET closed_at=NULL,closed_by=NULL,close_reason=NULL,waiting_for='staff' WHERE id=$1",[row.id]);
      } catch (error) {
        await channel.permissionOverwrites.edit(member,{SendMessages:false}).catch(()=>undefined);
        throw error;
      }
      await channel.setName(`ticket-${row.id}`).catch(()=>undefined);
      return `Reopened <#${channel.id}>.`;
    });
  }
  if (row.closed_at) throw new UserError('Reopen the ticket first.');
  if (action === 'status') {
    const waiting = options.getString('waiting_for',true);
    if (waiting === 'player' && !staff) throw new UserError('Only staff can mark a ticket waiting on the player.');
    await db.query('UPDATE tickets SET waiting_for=$2 WHERE id=$1 AND closed_at IS NULL',[row.id,waiting]);
    return `Support ticket #${row.id} is waiting on ${waiting}.`;
  }
  if (action === 'convert') {
    if (!staff) throw new UserError('Only staff can convert support evidence to a bug report.');
    const report = await cases.submit({ key:interaction.id,member:row.opener,title:requiredText(options.getString('title',true)),
      version:'From support ticket',category:'other',details:requiredText(options.getString('evidence',true)) });
    await cases.audit(report,user.id,'converted support ticket',`Ticket #${row.id}`);
    return `Created private report #${report}. The ticket stays open for support.`;
  }
  throw new UserError('That ticket action is unavailable.');
}
