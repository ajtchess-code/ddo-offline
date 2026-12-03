# DDO Offline Discord bot

DDO Offline uses TypeScript, PostgreSQL for durable state, and Redis for fast leaderboard reads. It connects to [ajtchess-code/ddo-offline](https://github.com/ajtchess-code/ddo-offline) and the configured Discord server. The bot uses the Discord Gateway and polls GitHub, so it only needs outbound internet access.

## Upload to a Node.js host

1. Extract the host ZIP into the server's working directory. `index.js`, `bootstrap.mjs`, `package.json`, `.env.example`, `src/`, and `assets/` should be at the top level.
2. Copy `.env.example` to `.env` and enter the Discord bot token, Discord server ID, GitHub token, and PostgreSQL connection URL. Set `REDIS_URL` if your host provides Redis. You can also set these values in the hosting panel's environment settings. Keep `.env` private.
3. Use a startup image with **Node.js 22.18 or later, npm, and Git**. Run `npm start`. For a host that asks for an entry file, use `index.js`. For a startup command, use `node index.js`. The entry point loads `.env` and runs the bootstrap, which installs runtime dependencies with npm.
4. Once the bot starts, it registers its Discord commands and posts or refreshes the configured panels. `/ddo-setup` lets staff check the panels and role artwork on demand.

On Novonode, put `index.js` beside `package.json` in `/home/container`. If the panel offers a package-manager choice, select npm, or disable its preinstall step and let the bot bootstrap install its dependencies. If the host forces `pnpm install --manage-package-manager-versions=false` and the error prevents it from ever launching `index.js`, ask Novonode to remove the unsupported flag or switch the server to a Node.js template that runs `node index.js`.

### What happens after a restart

`npm start` fetches `feat/ddo-offline-discord-bot` from GitHub, installs dependencies for a newly fetched revision, and runs the bot from that revision. Keep `DDO_UPDATE_BRANCH` pointed at the branch you deploy from. If this branch is merged and `discord_bot/` exists on `main`, you can switch `DDO_UPDATE_BRANCH` to `main`.

The launcher records a revision only after Discord login and command registration succeed. If GitHub is unavailable, dependency installation fails, or the new revision exits before reporting ready, the launcher tries the last working revision. On a first boot it can also use the source bundled in the ZIP. Use `DDO_AUTO_UPDATE=false` or `npm run start:local` to run the uploaded build. Keep `.ddo-runtime/` across restarts to preserve the cached revision. The root `.env` and PostgreSQL data are outside staged source directories. Updates to the bootstrap itself require replacing `bootstrap.mjs` on the host.

### Local Redis on Novonode

Set `REDIS_URL=redis://127.0.0.1:6379` and restart. If Redis is already listening locally, the bot uses it. Otherwise it starts an installed `redis-server` or downloads and verifies the official Redis Alpine image runtime, then caches the required files under `.ddo-runtime/redis`. This runs as the bot user on Linux x64 or arm64 and needs `tar` plus outbound Docker Hub access. It does not require root or the Docker CLI. The cache binds only to loopback, has a 32 MB Redis data limit, and keeps no Redis data on disk. PostgreSQL remains the source of truth and serves leaderboard requests while Redis is unavailable.

Use `DDO_LOCAL_REDIS=false` if you manage your own local Redis process. Use a remote URL for a managed Redis instance, or leave `REDIS_URL` blank for PostgreSQL-only operation. A first start may initially log one Redis warning while the runtime downloads. Look for `Local Redis is listening on loopback port 6379` and `Redis reconnected. Leaderboard caching is active.`

### Launcher reports, OAuth, and webhooks

The core Discord bot works with the existing Novonode configuration. For launcher reporting, allocate a port for `DDO_HTTP_PORT` and route an HTTPS origin to it. Set `DDO_PUBLIC_URL` to that origin. Configure the Discord application with the redirect `${DDO_PUBLIC_URL}/oauth/discord` and set `DISCORD_OAUTH_CLIENT_ID` and `DISCORD_OAUTH_CLIENT_SECRET` on the bot host. The launcher reads the same HTTPS origin from its `DDO_SUPPORT_URL` environment setting or the `support_api_url` property in its `config.json`. The game itself remains playable offline and reports are opt-in.

The launcher reads its release, the installed game's Windows file version, and the OS version. Its support menu offers a redacted excerpt from the local `logs/play.log`. Selecting **Yes** sends the excerpt to a 15-minute private staging session for browser preview. The excerpt is kept on the report only if the player selects **Include this log** before submitting. The launcher can remember its Discord link through a locally stored device key. Deleting `support-device.key` from `%LOCALAPPDATA%/DDOOffline` starts a fresh link.

The same origin powers the launcher's **ACCOUNT** and **CO-OP** buttons (`/launcher/account` and `/coop`): account names, Discord linking (the same Discord OAuth redirect), Co-Op player lists, hosting presence, and one-time join tickets. Set the launcher's `community_api_url` in `config.json` to `DDO_PUBLIC_URL`. If the bot sits behind a reverse proxy, set `DDO_TRUST_PROXY=true` so Co-Op sees players' real addresses from `X-Forwarded-For`; leave it unset when the port is exposed directly.

For one-click GitHub account linking, register a GitHub OAuth App with the callback `${DDO_PUBLIC_URL}/oauth/github`. Set the `GITHUB_OAUTH_CLIENT_ID` and `GITHUB_OAUTH_CLIENT_SECRET` on the bot host. The profile-code flow remains available. A GitHub App installation is separate and optional for bot API access. Set `GITHUB_APP_ID`, `GITHUB_APP_INSTALLATION_ID`, and `GITHUB_APP_PRIVATE_KEY_BASE64`, with access to Issues, Pull requests, Contents, Checks, Commit statuses, and Metadata as required for the enabled workflows. Keep `GITHUB_TOKEN` configured when using the existing personal-token path.

For GitHub webhooks, configure `${DDO_PUBLIC_URL}/github/webhook` with JSON delivery and the same `GITHUB_WEBHOOK_SECRET` on both ends. Subscribe to Issues, Pull requests, Pull request reviews, and Releases. The bot validates signatures and deduplicates delivery IDs before processing. Polling still runs on hosts without a public route. `GITHUB_SECONDARY_REPO` adds a configured secondary issue and PR lookup destination, with repository names shown in links.

Private reports support category selection, likely issue matches, optional reproduction and game context, evidence, staff review, and per-report notifications. Support tickets can route to additional specialist roles via `DDO_TICKET_ROLE_INSTALLATION`, `DDO_TICKET_ROLE_ACCOUNT`, and `DDO_TICKET_ROLE_GAMEPLAY`. You can view the closed ticket summary with `/ticket transcript`. Set `DDO_FULL_TRANSCRIPTS=true` and enable the bot's Discord Message Content intent to include up to the last 100 readable messages. `DDO_TRANSCRIPT_DAYS` controls the transcript retention window. The transcript export is available only to staff and the person who opened the ticket.

### Credentials and permissions

- Create a **DDO Offline** application in the [Discord Developer Portal](https://discord.com/developers/applications). Install it with the `bot` and `applications.commands` scopes. The bot uses no privileged intents.
- For the configured channels, grant **View Channel**, **Send Messages**, and **Read Message History**. The bot uses **Manage Channels**, **Manage Roles**, **Attach Files**, **Add Reactions**, **Create Public Threads**, **Create Private Threads**, and **Send Messages in Threads** to create and close private tickets. Its highest role must be above the contributor and Bug Hunter roles. Support Staff and server administrators can triage reports and manage project panels. Discord administrators retain access to private ticket channels.
- Give the bot **Manage Roles** and enable **Enhanced Role Styles** and **Role Icons** in Discord to display the full rank designs. If the server lacks these features, ranks still use solid primary colors and their point thresholds. For an icon the bot cannot edit because of role hierarchy or Discord management, an administrator can upload the matching PNG from `assets/roles/`.
- Create a [fine-grained GitHub token](https://github.com/settings/personal-access-tokens/new) scoped to `ajtchess-code/ddo-offline`. Set **Issues: Read and write**, **Pull requests: Read-only**, and allow repository metadata reads. Use a repository maintainer account with push access for the collaborator-permission lookup that verifies pre-merge approvals. Public issues appear under the token account. Rotate the token under the same GitHub account to retain interrupted-publication recovery.
- Use a dedicated PostgreSQL database and a database role that can create the schema. With local Docker, set `POSTGRES_PASSWORD` in `.env` to the password used in `DATABASE_URL` and run `docker compose up -d --wait`. URL-encode special characters in the connection URL. A hosted service can use its own database and Redis URLs and skip Compose. Leaving `REDIS_URL` blank uses PostgreSQL for leaderboard reads.

## Configured Discord destinations

| Purpose | Channel or category |
| --- | --- |
| Private support tickets | `1578102978261426271` |
| Support ticket creation and GitHub linking | `1578105367806615634` |
| Bug category | `1578102937249390712` |
| Known bugs | `1578105529291767878` |
| Bounty board | `1578105572862066748` |
| Report a bug | `1578105628327678094` |
| Bug Hunter leaderboard | `1578105602792493220` |
| Project changelog | `1578105909991972944` |
| Project roadmap | `1578105976719015977` |

Support Staff is `1578098609692479538`. The contributor role is `1578098611860938893`. Artwork is included for Support Staff, DDO Offline (`1578102379100897524`), Project Administrator (`1578103861015613602`), and Project Developer (`1578103911049465987`). An optional staff-only text channel can receive triage notices via `DISCORD_STAFF_CHANNEL_ID`.

## Reports, contributions, and bounties

| Activity | Workflow | Default points |
| --- | --- | ---: |
| Report a bug | Open the private form in the reporting channel. Staff review with `/bug queue` and `/bug view`. `/bug accept` asks for a publishable title and description, then creates a GitHub issue. `/bug reject` records a reason. | 10 per accepted report |
| Open a support ticket | Use **Open a ticket** or `/ticket open`. The bot creates one private ticket per member. The opener or staff can use `/ticket close` inside the ticket. | — |
| Contribute to GitHub | Select **Link GitHub** or run `/github link`. Add the one-time code to your GitHub profile bio and verify your username. The bot grants the contributor role after a linked PR receives an active approval from a reviewer with write access, or the PR is merged. Merged PRs also earn points. `/github credit` claims older PRs. | 25 per merged PR |
| Complete a bounty | Staff use `/bounty create` on an open GitHub issue. A verified contributor claims it and submits a PR. Staff use `/bounty approve` after checking that the PR was merged and fixes the issue. | Set per bounty, plus contribution credit |

Contributor recognition is retained after it is earned. GitHub polls run every two minutes by default. Discord role assignment checks every 30 seconds and retries failures. Existing merged PRs are checked for contributor-role eligibility during the first sync. `/github status` shows the linked account, role eligibility, and GitHub points. Members can remove the bio code after verification.

The Known Bugs panel displays open issues accepted by staff and open GitHub issues labeled `bug` or `type: bug`. The changelog shows published GitHub releases and accepts staff-written updates through `/changelog post`. The roadmap starts with milestones from the project README. Staff can use `/roadmap add`, `/roadmap edit`, and `/roadmap move` to maintain Planned, In Progress, and Shipped sections.

## Bug Hunter ranks

Accepted report and completed bounty points count toward Bug Hunter ranks. Members wear their highest earned rank. GitHub contribution points remain on `/leaderboard community`.

| Points | Rank | Gradient |
| ---: | --- | --- |
| 10 | Initiate | `#DFA477` to `#93613C` |
| 30 | Ranger Scout | `#B7E789` to `#42855B` |
| 60 | Rogue Inquisitive | `#B0D8FF` to `#4A69BD` |
| 100 | Crystal Diviner | `#A3F9F7` to `#359AAC` |
| 150 | Arcane Investigator | `#DFB9FF` to `#845ADE` |
| 225 | Basilisk Tracker | `#FFAAC8` to `#BB537B` |
| 325 | Dragon Slayer | `#FFB28C` to `#DD4357` |
| 450 | Dungeon Delver | `#FDF088` to `#BF8D35` |
| 650 | Archmage | `#E3C9FF` to `#708CEA` |
| 1,000 | Legend of Eberron | `#FFE8B2` to `#F38D39` |

## Verify the deployment

1. Check that all seven panels appear in their assigned channels. Run `/ddo-setup` to see setup issues, including roles Discord refused to edit.
2. Submit a report and a private ticket as a regular member. Confirm a second member cannot read them. Accept the report as staff, then run `/bug resume` to confirm a single GitHub issue and a single points award.
3. Link a regular member's GitHub account and approve one of their PRs as a reviewer with write access. Confirm the contributor role appears automatically. Merge the PR and verify its contribution points, then check a bounty payout and the corresponding Bug Hunter rank.
4. Add and move a roadmap item and publish a changelog update. Restart the service and check that it reuses existing panels. Back up PostgreSQL to preserve account links, points, and history.

Developers can run `npm install`, `npm run check`, and `npm test`. The bootstrap test uses a local Git fixture to verify revision adoption and rollback.
