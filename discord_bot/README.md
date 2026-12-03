# DDO Offline Discord bot

DDO Offline runs as a separate TypeScript service for one Discord server. PostgreSQL stores bug reports, ticket state, verified GitHub accounts, bounties, and the points ledger. Redis caches the leaderboard for up to 15 seconds. Commands acknowledge Discord before calling external services, and forms open directly in Discord.

The GitHub destination is [ajtchess-code/ddo-offline](https://github.com/ajtchess-code/ddo-offline). The bot uses the Discord Gateway and polls the GitHub API, so it needs outbound internet access and no public webhook endpoint.

## Run the bot

1. Create an application named **DDO Offline** in the [Discord Developer Portal](https://discord.com/developers/applications). Use the bot token and set the bot username to **DDO Offline** in the portal. Install it in your server with the `bot` and `applications.commands` scopes. No privileged Gateway intents are required.
2. Give the bot **View Channel**, **Send Messages**, **Read Message History**, **Manage Channels**, **Manage Roles** (for overwrites), **Attach Files**, **Add Reactions**, **Create Public Threads**, **Create Private Threads**, and **Send Messages in Threads** where it manages tickets. The bot needs these permission bits to grant or deny them in overwrites. It needs **View Channel** and **Send Messages** in the support panel, leaderboard, and optional staff notification channels. Keep the bot role above the support staff role.
3. In Discord, create a support staff role and a ticket category. If you want triage notifications, create a staff-only text channel. Enable Developer Mode to copy the server, role, category, and optional channel IDs. Only Discord administrators and the configured staff role can triage reports, manage bounty payouts, or publish panels. Discord administrators retain access to private ticket channels.
4. Create a [fine-grained GitHub personal access token](https://github.com/settings/personal-access-tokens/new) scoped to `ajtchess-code/ddo-offline`. Enable **Issues: Read and write** and **Pull requests: Read-only**. Reports appear on GitHub under the token account. Use the same GitHub account when rotating the token so interrupted publications can be recovered.
5. Use Node.js 22.18 or later. From `discord_bot`, copy `.env.example` to `.env` and enter the credentials and IDs on the host. With Docker Compose, set a fresh `POSTGRES_PASSWORD` and the same password in `DATABASE_URL`. URL-encode special characters in the connection URL. With existing PostgreSQL and Redis services, supply their connection URLs and skip Compose. Give this bot its own database and a role that can create the schema. Leave `REDIS_URL` blank to read the leaderboard directly from PostgreSQL.

```text
docker compose up -d --wait
npm install
npm run check
npm test
npm start
```

The bot registers its slash commands in the configured server on startup. In your chosen Discord channels, run `/support-panel` and `/leaderboard publish`. Use a process manager or host service to keep `npm start` running. Back up PostgreSQL to preserve points, verified links, and review history. Closed tickets stay readable to the opener and staff. Staff can clear old Discord channels when the ticket category approaches its capacity.

## Workflows and points

| Activity | Discord workflow | Default points |
|---|---|---:|
| Report a bug | Click **Report a bug** or use `/bug report`. Staff review with `/bug queue` and `/bug view`. `/bug accept` asks staff for a public title and description, then creates a GitHub issue. `/bug reject` saves a reason for duplicates or rejected reports. | 10 per accepted report |
| Get support | Click **Open a ticket** or use `/ticket open`. The bot creates one private ticket per member. The opener or staff can close it with `/ticket close` inside the ticket. | - |
| Contribute to GitHub | Use `/github link`, add the single-use code to your public GitHub bio, then use `/github verify`. After linking, the bot scans for merged PRs every two minutes by default. Use `/github credit` for older PRs or PRs merged before linking. | 25 per merged PR |
| Complete a bounty | Staff offer points on an open GitHub issue with `/bounty create`. A verified contributor uses `/bounty claim` and `/bounty submit`. Staff check that the PR fixes the issue and use `/bounty approve` after merge. Use `/bounty release` to release or return a claim, and `/bounty cancel` to cancel a bounty. | Set per bounty, plus regular contribution credit |

Configure the report and contribution rewards with `BUG_REPORT_POINTS` and `MERGED_PR_POINTS`. Points are recorded once per source. Staff review another person's report or bounty when they are the participant. `/leaderboard show` displays the top ten with a breakdown by activity. A published leaderboard checks for score changes every 30 seconds. GitHub links are one Discord account to one GitHub account and use the stable GitHub ID. People can remove the bio code after verification.

If a GitHub publication is interrupted, staff can use `/bug resume` to recover the issue and finish recording reporter points. `/bug mine` shows report status to the reporter. Ticket openings can be retried from the support panel to recover a channel created during an interrupted request.

## First-run verification

1. Open the support panel as a regular member. Submit a report and confirm another member cannot open it with `/bug view`.
2. Open a ticket and confirm the opener and staff can see it. Close it and confirm the opener can still read it. Submit a second support request to exercise reopening a fresh ticket.
3. Publish an accepted test report to GitHub. Retry `/bug resume` and verify there is one issue and one report award. Verify a rejected test report earned zero points.
4. Link a test contributor and credit one merged test PR twice. Verify a single contribution award. Create a bounty, claim and submit it, then verify only staff can approve the payout after merge. Check the leaderboard breakdown.
