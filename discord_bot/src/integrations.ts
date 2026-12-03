import { createHash, randomBytes } from 'node:crypto';
import { validWebhook } from './webhook-signature.ts';
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http';
import type { Client } from 'discord.js';
import type { Community } from './community.ts';
import { redact } from './casework.ts';
import { repo, repoUrl, UserError } from './github.ts';
import { reportCategories } from './workflow-data.ts';
import { LauncherAccounts, LauncherError } from './launcher-accounts.ts';

const hash = (value: string) => createHash('sha256').update(value).digest('hex');
const random = () => randomBytes(32).toString('base64url');
const tokenPattern = /^[A-Za-z0-9_-]{43}$/;
const html = (value: string) => value.replace(/[&<>"']/g, letter => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[letter]!));

async function readBody(req: IncomingMessage, limit: number) {
  const chunks: Buffer[] = [];
  let size=0;
  for await (const chunk of req) {
    const data=Buffer.from(chunk);
    size+=data.length;
    if (size>limit) throw new UserError('Request is too large.');
    chunks.push(data);
  }
  return Buffer.concat(chunks);
}

function page(res: ServerResponse, title: string, content: string, status=200) {
  res.writeHead(status,{'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-store','Referrer-Policy':'no-referrer',
    'Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"});
  res.end(`<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>${html(title)} · DDO Offline</title><style>body{background:#161621;color:#f4eee8;font:16px system-ui;margin:38px auto;padding:0 20px;max-width:650px}a{color:#f5c774}label{display:block;margin:16px 0 5px}input,textarea,select{box-sizing:border-box;width:100%;padding:9px;font:inherit}textarea{height:100px}button{margin-top:20px;padding:10px;font:inherit}pre{white-space:pre-wrap;max-height:220px;overflow:auto}</style><main><h1>${html(title)}</h1>${content}</main></html>`);
}

type LauncherPayload = {version:string;build:string;platform:string;device?:string;log?:string};
type Delivery = { repository:string;number?:number;tag?:string;action?:string };

export class Integrations {
  readonly community: Community;
  readonly base: string;
  private readonly client: Client;
  private readonly server;
  readonly accounts: LauncherAccounts;

  constructor(community: Community, client: Client) {
    this.community=community;
    this.client=client;
    const url=process.env.DDO_PUBLIC_URL?.trim();
    if (url) {
      const value=new URL(url);
      if (value.protocol!=='https:' || value.username || value.password || value.pathname!=='/' || value.search || value.hash) {
        throw new Error('DDO_PUBLIC_URL must be an HTTPS origin.');
      }
      this.base=value.origin;
    } else this.base='';
    this.accounts=new LauncherAccounts({
      db:community.store.db,
      trustProxy:process.env.DDO_TRUST_PROXY==='true',
      authorize:async subject=>{
        try { return await this.authorize('discord',subject); }
        catch (error) { throw new LauncherError(error instanceof UserError ? error.message : 'Discord login is unavailable.',503); }
      },
      discordUser:async id=>{
        const user=await client.users.fetch(id);
        return { id:user.id, username:user.globalName ?? user.username, avatar:user.displayAvatarURL({ size:64 }) };
      },
    });
    this.server=createServer({requestTimeout:15000,headersTimeout:10000},(req,res)=>{
      void this.route(req,res).catch(error=>{
        if (res.headersSent) { res.end(); return; }
        page(res,'Request unavailable',`<p>${html(error instanceof UserError ? error.message : 'Please return to DDO Offline and start the request again.')}</p>`,error instanceof UserError ? 400 : 500);
      });
    });
  }

  start() {
    const port=Number(process.env.DDO_HTTP_PORT);
    if (!Number.isInteger(port) || port<1 || port>65535) return;
    this.server.on('error',()=>console.warn('DDO Offline integration listener could not start. Discord commands remain available.'));
    this.server.listen(port,'0.0.0.0');
  }

  close() { this.server.close(); }

  githubOAuthEnabled() { return Boolean(this.base && process.env.DDO_HTTP_PORT && process.env.GITHUB_OAUTH_CLIENT_ID && process.env.GITHUB_OAUTH_CLIENT_SECRET); }

  async githubLinkUrl(member: string): Promise<string | undefined> {
    if (!this.githubOAuthEnabled()) return;
    return this.authorize('github',member);
  }

  private async authorize(flow: 'github'|'discord', subject: string) {
    const github=flow==='github';
    const id=github ? process.env.GITHUB_OAUTH_CLIENT_ID : process.env.DISCORD_OAUTH_CLIENT_ID;
    const secret=github ? process.env.GITHUB_OAUTH_CLIENT_SECRET : process.env.DISCORD_OAUTH_CLIENT_SECRET;
    if (!this.base || !id || !secret) throw new UserError('This account login has not been configured.');
    const state=random();
    const verifier=github ? random() : null;
    await this.community.store.db.query(`INSERT INTO oauth_states(token_hash,flow,subject,verifier,expires_at)
      VALUES($1,$2,$3,$4,now()+interval '10 minutes')`,[hash(state),flow,subject,verifier]);
    const url=new URL(github ? 'https://github.com/login/oauth/authorize' : 'https://discord.com/oauth2/authorize');
    url.search=new URLSearchParams({client_id:id,redirect_uri:`${this.base}/oauth/${flow}`,state,response_type:'code',
      ...(github && verifier ? {code_challenge:createHash('sha256').update(verifier).digest('base64url'),code_challenge_method:'S256'} : {scope:'identify'}) }).toString();
    return url.href;
  }

  private async callback(flow: 'github'|'discord', url: URL, res: ServerResponse) {
    const code=url.searchParams.get('code'), state=url.searchParams.get('state');
    if (!code || !state || !tokenPattern.test(state)) throw new UserError('Authorization was cancelled or expired.');
    const db=this.community.store.db;
    const { rows }=await db.query<{subject:string;verifier:string|null}>(`DELETE FROM oauth_states WHERE token_hash=$1 AND flow=$2 AND expires_at>now() RETURNING subject,verifier`,[hash(state),flow]);
    if (!rows[0]) throw new UserError('Authorization expired. Start again.');
    const github=flow==='github';
    const response=await fetch(github ? 'https://github.com/login/oauth/access_token' : 'https://discord.com/api/v10/oauth2/token',{
      method:'POST',redirect:'error',signal:AbortSignal.timeout(8000),headers:{Accept:'application/json','Content-Type':'application/x-www-form-urlencoded'},
      body:new URLSearchParams({grant_type:'authorization_code',code,redirect_uri:`${this.base}/oauth/${flow}`,
        client_id:(github ? process.env.GITHUB_OAUTH_CLIENT_ID : process.env.DISCORD_OAUTH_CLIENT_ID) ?? '',
        client_secret:(github ? process.env.GITHUB_OAUTH_CLIENT_SECRET : process.env.DISCORD_OAUTH_CLIENT_SECRET) ?? '',
        ...(rows[0].verifier ? {code_verifier:rows[0].verifier} : {})}),
    });
    const token=await response.json() as {access_token?:string};
    if (!response.ok || !token.access_token) throw new UserError('The provider did not authorize this connection.');
    const identity=await fetch(github ? 'https://api.github.com/user' : 'https://discord.com/api/v10/users/@me',{
      headers:{Authorization:`Bearer ${token.access_token}`,Accept:'application/json','User-Agent':'DDO-Offline-Discord'},redirect:'error',signal:AbortSignal.timeout(8000),
    });
    const user=await identity.json() as {id?:number|string;login?:string};
    if (!identity.ok || !/^\d+$/.test(String(user.id))) throw new UserError('The account identity could not be verified.');
    if (!github && rows[0].subject.startsWith('device:')) {
      // Launcher ACCOUNT button: remember which Discord account this launcher install belongs to.
      await db.query(`INSERT INTO launcher_devices(token_hash,member) VALUES($1,$2)
        ON CONFLICT(token_hash) DO UPDATE SET member=excluded.member,linked_at=now()`,[rows[0].subject.slice(7),String(user.id)]);
      page(res,'Discord linked',`<p>Your DDO Offline launcher is now linked to your Discord account. You can close this page and return to the launcher.</p>`);
      return;
    }
    if (github) {
      if (!user.login) throw new UserError('GitHub did not return a username.');
      const result=await db.query(`WITH linked AS (INSERT INTO github_links(member,github_id,login) VALUES($1,$2,$3) ON CONFLICT DO NOTHING RETURNING member)
        INSERT INTO account_audit(member,action) SELECT member,'OAuth link' FROM linked`,[rows[0].subject,String(user.id),user.login]);
      if (!result.rowCount) throw new UserError('This Discord or GitHub account is already linked. Unlink first to change accounts.');
      page(res,'GitHub linked',`<p>${html(user.login)} is linked. You can close this page and return to Discord.</p>`);
      return;
    }
    const guild=this.client.guilds.cache.get(this.community.config.guild);
    const member=await guild?.members.fetch(String(user.id)).catch(()=>null);
    if (!member) throw new UserError('Join the DDO Offline Discord server before submitting reports.');
    const result=await db.query(`UPDATE launcher_intake SET member=$2 WHERE token_hash=$1 AND member IS NULL AND expires_at>now()`,[hash(rows[0].subject),String(user.id)]);
    if (!result.rowCount) throw new UserError('This launcher report session has expired.');
    res.writeHead(303,{Location:`/launcher/report/${rows[0].subject}`,'Referrer-Policy':'no-referrer','Cache-Control':'no-store'}).end();
  }

  private async route(req: IncomingMessage,res: ServerResponse) {
    const url=new URL(req.url ?? '/',this.base || 'http://localhost');
    const db=this.community.store.db;
    if (await this.accounts.handle(req,res,url.pathname)) return;
    if (req.method==='POST' && url.pathname==='/github/webhook') {
      const secret=process.env.GITHUB_WEBHOOK_SECRET ?? '';
      if (!secret) { res.writeHead(404).end(); return; }
      const raw=await readBody(req,1024*1024);
      if (!validWebhook(raw,String(req.headers['x-hub-signature-256'] ?? ''),secret)) { res.writeHead(401).end(); return; }
      const received=JSON.parse(raw.toString('utf8'));
      const repository=received.repository?.full_name;
      const event=String(req.headers['x-github-event'] ?? '');
      const id=String(req.headers['x-github-delivery'] ?? '');
      if (event==='ping') { res.writeHead(204).end(); return; }
      const configured=[repo,process.env.GITHUB_SECONDARY_REPO].filter(Boolean);
      if (!configured.includes(repository) || !/^[a-z0-9-]{10,80}$/i.test(id) || !['issues','pull_request','pull_request_review','release'].includes(event)) { res.writeHead(204).end(); return; }
      const payload:Delivery={repository,number:received.issue?.number ?? received.pull_request?.number,tag:received.release?.tag_name,action:received.action};
      await db.query('INSERT INTO github_deliveries(id,event,payload) VALUES($1,$2,$3) ON CONFLICT DO NOTHING',[id,event,JSON.stringify(payload)]);
      res.writeHead(202).end();
      return;
    }
    if (!this.base) { res.writeHead(404).end(); return; }
    if (req.method==='GET' && ['/oauth/github','/oauth/discord'].includes(url.pathname)) return this.callback(url.pathname.endsWith('github') ? 'github':'discord',url,res);
    if (req.method==='POST' && url.pathname==='/launcher/intake') {
      if (!process.env.DISCORD_OAUTH_CLIENT_SECRET) throw new UserError('Launcher linking is unavailable.');
      const raw=JSON.parse((await readBody(req,64*1024)).toString('utf8'));
      if (!tokenPattern.test(String(raw.device ?? ''))) throw new UserError('Launcher device key missing.');
      const fresh=await db.query<{ count:string }>("SELECT count(*) FROM launcher_intake WHERE expires_at>now() AND report IS NULL");
      if (Number(fresh.rows[0].count)>300) throw new UserError('Launcher intake is busy. Submit through Discord.');
      const device=hash(raw.device);
      const linked=await db.query<{member:string}>('SELECT member FROM launcher_devices WHERE token_hash=$1',[device]);
      const payload:LauncherPayload={ device,version:String(raw.version ?? '').slice(0,100),build:String(raw.build ?? '').slice(0,100),
        platform:String(raw.platform ?? '').slice(0,100),log:typeof raw.log==='string' ? redact(raw.log.slice(0,32768)) : undefined };
      const token=random();
      await db.query(`INSERT INTO launcher_intake(token_hash,payload,expires_at,member) VALUES($1,$2,now()+interval '15 minutes',$3)`,[hash(token),JSON.stringify(payload),linked.rows[0]?.member]);
      res.writeHead(201,{'Content-Type':'application/json','Cache-Control':'no-store'}).end(JSON.stringify({url:`${this.base}/launcher/report/${token}`}));
      return;
    }
    const match=/^\/launcher\/report\/([A-Za-z0-9_-]{43})$/.exec(url.pathname);
    if (!match) { res.writeHead(404).end(); return; }
    const key=hash(match[1]);
    const { rows }=await db.query<{payload:LauncherPayload;member:string|null;report:number|null}>(`SELECT payload,member,report FROM launcher_intake WHERE token_hash=$1 AND expires_at>now()`,[key]);
    const session=rows[0];
    if (!session) throw new UserError('This launcher report session has expired.');
    if (session.report) { page(res,'Report received',`<p>Private report #${session.report} was saved. Add evidence or check updates with <code>/bug mine</code> in Discord.</p>`); return; }
    if (!session.member) {
      if (req.method!=='GET') { res.writeHead(405).end(); return; }
      res.writeHead(303,{Location:await this.authorize('discord',match[1]),'Cache-Control':'no-store','Referrer-Policy':'no-referrer'}).end(); return;
    }
    if (req.method==='GET') {
      const meta=session.payload;
      page(res,'Report a DDO Offline bug',`<p>Your Discord account is connected. This report goes to the DDO Offline staff.</p><p>Release ${html(meta.version || 'unknown')} · Client ${html(meta.build || 'unknown')} · ${html(meta.platform)}</p><form method="post"><label>Title</label><input name="title" required maxlength="120"><label>Category</label><select name="category">${reportCategories.map(category=>`<option>${category}</option>`).join('')}</select><label>What happened?</label><textarea name="actual" required maxlength="1400"></textarea><label>What did you expect?</label><textarea name="expected" maxlength="800"></textarea><label>Steps to reproduce, if known</label><textarea name="steps" maxlength="1200"></textarea>${meta.log ? `<details><summary>Preview proposed log</summary><pre>${html(meta.log)}</pre></details><label><input style="width:auto" type="checkbox" name="log" value="yes"> Include this log with the private report</label>` : ''}<label><input style="width:auto" type="checkbox" name="pair" value="yes" checked> Remember this launcher’s Discord link</label><button>Submit private report</button></form>`);
      return;
    }
    if (req.method!=='POST') { res.writeHead(405).end(); return; }
    if (req.headers.origin!==this.base) { res.writeHead(403).end(); return; }
    const data=new URLSearchParams((await readBody(req,12000)).toString('utf8'));
    const title=data.get('title')?.trim().slice(0,120), actual=data.get('actual')?.trim().slice(0,1400), category=data.get('category') ?? '';
    if (!title || !actual || !(reportCategories as readonly string[]).includes(category)) throw new UserError('Enter a title, category and a brief description.');
    const id=await this.community.store.transaction(async tx=>{
      const locked=await tx.query<{report:number|null;member:string}>('SELECT report,member FROM launcher_intake WHERE token_hash=$1 AND expires_at>now() FOR UPDATE',[key]);
      if (!locked.rows[0]?.member) throw new UserError('The launcher session expired.');
      if (locked.rows[0].report) return locked.rows[0].report;
      const actor=locked.rows[0].member;
      const created=await tx.query<{id:number}>(`INSERT INTO reports(interaction_id,reporter,title,version,client_build,details,actual,expected,steps,category)
        VALUES($1,$2,$3,$4,$5,$6,$6,$7,$8,$9) RETURNING id`,[`launcher:${key}`,actor,title,session.payload.version || 'Unknown',session.payload.build,actual,data.get('expected')?.slice(0,800),data.get('steps')?.slice(0,1200),category]);
      const report=created.rows[0].id;
      await tx.query("INSERT INTO case_events(report,actor,action) VALUES($1,$2,'launcher report submitted')",[report,actor]);
      if (session.payload.log && data.get('log')==='yes') await tx.query("INSERT INTO case_evidence(report,uploader,filename,media_type,content) VALUES($1,$2,'launcher.log','text/plain',$3)",[report,actor,Buffer.from(session.payload.log)]);
      if (session.payload.device && data.get('pair')==='yes') await tx.query('INSERT INTO launcher_devices(token_hash,member) VALUES($1,$2) ON CONFLICT(token_hash) DO NOTHING',[session.payload.device,actor]);
      await tx.query("UPDATE launcher_intake SET report=$2,payload='{}' WHERE token_hash=$1",[key,report]);
      return report;
    });
    page(res,'Report received',`<p>Private report #${id} was saved. Use <code>/bug mine</code> in Discord to follow up.</p>`);
  }

  async processGithub(sync: () => Promise<void>) {
    const { store,github }=this.community;
    await store.tryLock('github-deliveries',async db=>{
      const { rows }=await db.query<{id:string;event:string;payload:Delivery}>(`SELECT id,event,payload FROM github_deliveries WHERE processed_at IS NULL
        AND next_attempt<=now() AND attempts<12 ORDER BY received_at LIMIT 15`);
      for (const item of rows) {
        const {repository,number}=item.payload;
        try {
          if (item.event==='issues' && Number.isInteger(number)) {
            const issue=await github.lookup(repository,'issue',number!) as Awaited<ReturnType<typeof github.issue>>;
            await db.query(`UPDATE reports SET github_state=$3 WHERE issue=$1 AND linked_repo=$2`,[number,repository,JSON.stringify({state:issue.state,labels:issue.labels,assignees:issue.assignees?.map(user=>user.login)})]);
            if (repository===repo && ['closed','reopened'].includes(item.payload.action ?? '')) await db.query(`INSERT INTO notification_queue(member,body,dedupe)
              SELECT member,$2,$3 || ':' || member FROM known_bug_follows WHERE issue=$1 ON CONFLICT DO NOTHING`,
              [number,`DDO Offline issue #${number} is ${issue.state}. ${repoUrl}/issues/${number}`,`issue-event:${item.id}`]);
          } else if (item.event.startsWith('pull_request') && repository===repo) {
            await this.community.pollMerges();
            await this.community.pollApprovals();
          } else if (item.event==='release' && repository===repo) await sync();
          await db.query('UPDATE github_deliveries SET processed_at=now() WHERE id=$1',[item.id]);
        } catch {
          await db.query("UPDATE github_deliveries SET attempts=attempts+1,next_attempt=now()+interval '2 minutes' WHERE id=$1",[item.id]);
        }
      }
      return true;
    });
  }

  async cleanup() {
    const db=this.community.store.db;
    await db.query(`DELETE FROM launcher_intake WHERE expires_at<now(); DELETE FROM oauth_states WHERE expires_at<now();
      DELETE FROM github_deliveries WHERE received_at<now()-interval '14 days'; DELETE FROM ticket_transcripts WHERE expires_at<now();`);
    await this.accounts.cleanup();
  }
}
