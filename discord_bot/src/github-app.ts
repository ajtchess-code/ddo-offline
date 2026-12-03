import { createSign } from 'node:crypto';

export type GithubAppConfig = { id: string; installation: string; key: string };

export function githubAppConfig(): GithubAppConfig | undefined {
  const id = process.env.GITHUB_APP_ID?.trim();
  const installation = process.env.GITHUB_APP_INSTALLATION_ID?.trim();
  const key = process.env.GITHUB_APP_PRIVATE_KEY_BASE64?.trim();
  if (!id && !installation && !key) return;
  if (!/^\d+$/.test(id ?? '') || !/^\d+$/.test(installation ?? '') || !key) {
    throw new Error('Set all three GITHUB_APP credentials or use GITHUB_TOKEN.');
  }
  return { id: id!, installation: installation!, key: Buffer.from(key,'base64').toString('utf8') };
}

const encode = (value: object) => Buffer.from(JSON.stringify(value)).toString('base64url');

export function installationToken(app: GithubAppConfig) {
  let token: string;
  let validUntil = 0;
  let flight: Promise<string> | undefined;
  async function renew(): Promise<string> {
    const time = Math.floor(Date.now()/1000);
    const unsigned = `${encode({alg:'RS256',typ:'JWT'})}.${encode({iss:app.id,iat:time-60,exp:time+540})}`;
    const jwt = `${unsigned}.${createSign('RSA-SHA256').update(unsigned).sign(app.key,'base64url')}`;
    const response = await fetch(`https://api.github.com/app/installations/${app.installation}/access_tokens`,{
      method:'POST',redirect:'error',signal:AbortSignal.timeout(8000),headers:{Authorization:`Bearer ${jwt}`,Accept:'application/vnd.github+json','X-GitHub-Api-Version':'2022-11-28','User-Agent':'DDO-Offline-Discord'},
    });
    if (!response.ok) throw new Error(`GitHub API ${response.status} getting the installation token`);
    const result = await response.json() as {token:string;expires_at:string};
    token = result.token;
    validUntil = Date.parse(result.expires_at)-120_000;
    return token;
  }
  return async () => {
    if (Date.now()<validUntil) return token;
    flight ??= renew().finally(() => { flight = undefined; });
    return flight;
  };
}
