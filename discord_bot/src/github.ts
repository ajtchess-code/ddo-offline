export const repo = 'ajtchess-code/ddo-offline';
export const repoUrl = `https://github.com/${repo}`;

export class UserError extends Error {}

export type GitHubUser = { id: number; login: string; type: string; bio?: string | null };
export type Issue = { number: number; title: string; body: string | null; state: string; user: GitHubUser | null; pull_request?: unknown; labels?: Array<{ name: string } | string> };
export type Pull = { number: number; merged_at: string | null; updated_at: string; user: GitHubUser | null; draft?: boolean };
export type Review = { state: string; user: GitHubUser | null };
export type Release = { tag_name: string; name: string | null; draft: boolean; prerelease: boolean; published_at: string | null };

const repoPath = `/repos/${repo}`;

export function githubLogin(value: string): string {
  const login = value.trim();
  if (!/^[a-z\d](?:[a-z\d-]{0,37}[a-z\d])?$/i.test(login)) {
    throw new UserError('Enter your GitHub username.');
  }
  return login;
}

export function reportMarker(guild: string, report: number): string {
  return `<!-- ddo-offline-discord:${guild}:${report} -->`;
}

export function hasLinkCode(profile: GitHubUser, code: string): boolean {
  return profile.type === 'User' && (profile.bio ?? '').split(/\s+/).includes(code);
}

export function mergedBy(pull: Pull, githubId: string): boolean {
  return Boolean(pull.merged_at && pull.user?.type === 'User' && String(pull.user.id) === githubId);
}

export function approvingReviewers(reviews: Review[], authorId: number): GitHubUser[] {
  const active = new Map<number, GitHubUser>();
  for (const review of reviews) {
    if (review.user?.type !== 'User' || review.user.id === authorId) continue;
    if (review.state === 'APPROVED') active.set(review.user.id, review.user);
    if (['CHANGES_REQUESTED', 'DISMISSED'].includes(review.state)) active.delete(review.user.id);
  }
  return [...active.values()];
}

export class GitHub {
  private readonly token: string;
  private publisherId?: number;

  constructor(token: string) {
    this.token = token;
  }

  private async request<T>(path: string, body?: object): Promise<{ data: T; more: boolean }> {
    const response = await fetch(`https://api.github.com${path}`, {
      method: body ? 'POST' : 'GET',
      redirect: 'error',
      headers: {
        Authorization: `Bearer ${this.token}`,
        Accept: 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'DDO-Offline-Discord',
        ...(body ? { 'Content-Type': 'application/json' } : {}),
      },
      body: body ? JSON.stringify(body) : undefined,
      signal: AbortSignal.timeout(8_000),
    });
    if (response.status === 404 && !body) throw new UserError('GitHub could not find that account or item.');
    if (!response.ok) throw new Error(`GitHub API ${response.status} for ${path.split('?')[0]}`);
    return { data: await response.json() as T, more: /rel="next"/.test(response.headers.get('link') ?? '') };
  }

  async user(login: string): Promise<GitHubUser> {
    return (await this.request<GitHubUser>(`/users/${githubLogin(login)}`)).data;
  }

  async issue(number: number): Promise<Issue> {
    const { data } = await this.request<Issue>(`${repoPath}/issues/${number}`);
    if (data.pull_request) throw new UserError('Choose a GitHub issue number.');
    return data;
  }

  async pull(number: number): Promise<Pull> {
    return (await this.request<Pull>(`${repoPath}/pulls/${number}`)).data;
  }

  private async *pages<T>(path: string): AsyncGenerator<T> {
    const separator = path.includes('?') ? '&' : '?';
    for (let page = 1; ; page++) {
      const result = await this.request<T[]>(`${path}${separator}per_page=100&page=${page}`);
      yield* result.data;
      if (!result.more) return;
    }
  }

  openPulls() {
    return this.pages<Pull>(`${repoPath}/pulls?state=open`);
  }

  openIssues() {
    return this.pages<Issue>(`${repoPath}/issues?state=open&sort=created&direction=desc`);
  }

  async releases(): Promise<Release[]> {
    const { data } = await this.request<Release[]>(`${repoPath}/releases?per_page=10`);
    return data.filter(release => !release.draft && release.published_at).slice(0, 5);
  }

  async approvedByMaintainer(pull: Pull, permissions: Map<number, boolean>): Promise<boolean> {
    if (pull.draft || pull.user?.type !== 'User') return false;
    const reviews: Review[] = [];
    for await (const review of this.pages<Review>(`${repoPath}/pulls/${pull.number}/reviews`)) reviews.push(review);
    for (const reviewer of approvingReviewers(reviews, pull.user.id)) {
      let mayApprove = permissions.get(reviewer.id);
      if (mayApprove === undefined) {
        try {
          const { data } = await this.request<{ permission: string }>(`${repoPath}/collaborators/${githubLogin(reviewer.login)}/permission`);
          mayApprove = ['admin', 'maintain', 'write'].includes(data.permission);
        } catch (error) {
          if (!(error instanceof UserError)) throw error;
          mayApprove = false;
        }
        permissions.set(reviewer.id, mayApprove);
      }
      if (mayApprove) return true;
    }
    return false;
  }

  async createIssue(title: string, body: string): Promise<Issue> {
    return (await this.request<Issue>(`${repoPath}/issues`, { title, body })).data;
  }

  async findReportIssue(marker: string, since: Date): Promise<Issue | undefined> {
    this.publisherId ??= (await this.request<GitHubUser>('/user')).data.id;
    for (let page = 1; ; page++) {
      const results = await this.request<Issue[]>(`${repoPath}/issues?state=all&per_page=100&page=${page}&since=${encodeURIComponent(since.toISOString())}`);
      const match = results.data.find(issue => !issue.pull_request && issue.user?.id === this.publisherId && issue.body?.endsWith(marker));
      if (match || !results.more) return match;
    }
  }

  async *recentMerges(since: Date): AsyncGenerator<Pull> {
    for (let page = 1; ; page++) {
      const results = await this.request<Pull[]>(`${repoPath}/pulls?state=closed&sort=updated&direction=desc&per_page=100&page=${page}`);
      for (const pull of results.data) {
        if (Date.parse(pull.updated_at) < since.getTime()) return;
        if (pull.merged_at && pull.user?.type === 'User') yield pull;
      }
      if (!results.more) return;
    }
  }
}
