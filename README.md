# Fixwell

Local Website Fix Coding Agent proof of concept. The React app uses same-origin `/api` calls, FastAPI owns account and ticket data, PostgreSQL stores records and queue jobs, and each agent ticket receives a fresh isolated runner. A PR is created only after the build and tests pass; the agent has no merge or main-branch push operation.

## Start locally

1. Install Docker Desktop and make sure its Linux engine is running.
2. Copy `.env.example` to `.env`.
3. Set the primary provider credentials/model. For OpenRouter, use `LLM_PROVIDER=openrouter`, `LLM_API_KEY`, `LLM_BASE_URL`, and `LLM_MODEL`. For Groq, use `LLM_PROVIDER=groq`, `GROQ_API_KEY`, and `GROQ_MODEL`; the API endpoint is selected automatically. Optionally set `LLM_FALLBACK=gemini,openrouter`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `OPENROUTER_API_KEY`, and `OPENROUTER_MODEL` to use Gemini first and OpenRouter if Gemini fails.
4. For GitHub, create/configure the GitHub App below and fill in its values in `.env`. The app can start without GitHub configured; connect a GitHub installation to add repositories.
5. Start the stack with `docker compose up --build`.
6. Open `http://localhost:5173`, sign up, and connect a GitHub installation to add a repository and create a ticket.

PostgreSQL migrations are applied at API startup. Accounts start with an empty workspace; repositories are added only from the user's GitHub App installation. User and repository ownership are checked in FastAPI on every private endpoint.

Run checkpoints always save to PostgreSQL first. An optional Upstash Redis REST cache can speed checkpoint reads: set `UPSTASH_REDIS_REST_URL` and `UPSTASH_REDIS_REST_TOKEN` from the Upstash database's REST API details. Leave either value blank to use PostgreSQL only. Cached checkpoints expire after `UPSTASH_REDIS_TTL_SECONDS` (default 1800) and are accepted only when their version matches PostgreSQL. Redis quota or connection failures pause cache access for `UPSTASH_REDIS_COOLDOWN_SECONDS` (default 60), emit one warning during that cooldown, and never fail the run. The job queue remains in PostgreSQL. Set these values on both API and worker services when deploying.

Authentication uses a signed JWT in an `httpOnly` cookie plus a revocable database session tied to the user ID. Set a persistent `JWT_SECRET` for deployments (for PowerShell, generate one with `python -c "import secrets; print(secrets.token_urlsafe(48))"`). If `COOKIE_SECURE=true`, the API requires this secret before issuing a login cookie. The Agent rules page lets each account set its fix-attempt cap (1–3), authenticated requests per minute (40–300), and session duration for future logins (1–30 days). Sign-up and login requests have a separate `AUTH_RATE_LIMIT_PER_MINUTE` cap per client address. The current in-memory rate counter is per API process, so use one API instance or move counters to shared storage before scaling horizontally.

## Create the GitHub App for localhost

In GitHub, open **Settings → Developer settings → GitHub Apps → New GitHub App**. Use these values:

| GitHub App field | Local value |
| --- | --- |
| Homepage URL | `http://localhost:5173` |
| Setup URL | `http://localhost:5173/api/github/setup-callback` |
| Callback URL / User authorization callback URL | `http://localhost:5173/api/github/callback` |
| Webhook URL | `http://localhost:5173/api/github/webhook` |
| Webhook secret | A random secret saved as `GITHUB_WEBHOOK_SECRET` |
| Webhook events | **Installation**. Repository-selection events are sent automatically to GitHub Apps. |
| Repository permissions | **Contents: Read and write**, **Pull requests: Read and write**, **Metadata: Read-only** |
| Where can this GitHub App be installed? | Any account, or only your account for a private demo |

Leave **Request user authorization (OAuth) during installation** unchecked. Fixwell starts OAuth first so an existing GitHub App installation can be linked to another Fixwell account without requiring GitHub's optional redirect-on-update setting. If the GitHub user has not installed the App, Fixwell sends them to install it; the Setup URL then resumes OAuth and verifies the exact installation against the signed-in GitHub user's `/user/installations` response. The installation ID from the browser URL is never trusted on its own. Make the shared GitHub App **public** if users outside its owner account need to install it. Users install the same App and choose only the repositories they want to allow. The API stores installation IDs and repository metadata per Fixwell user. Copy the App ID, client ID, client secret, private key, slug, and webhook secret to their `GITHUB_APP_*` and `GITHUB_WEBHOOK_SECRET` variables in `.env`. Set the Setup URL, Callback URL, and Webhook URL from the table above, and set `FRONTEND_URL=http://localhost:5173`. For the private key, keep its PEM lines; literal `\\n` sequences are also expanded by the backend. Do not commit `.env`.

`GITHUB_APP_PRIVATE_KEY` must be the complete downloaded `.pem` file contents, not its path, client secret, or App ID. In a Windows `.env`, use one quoted line with literal `\n` between the original PEM lines, for example: `GITHUB_APP_PRIVATE_KEY="-----BEGIN RSA PRIVATE KEY-----\n<all key body lines>\n-----END RSA PRIVATE KEY-----"`.

The local frontend proxies the callback and webhook URLs to FastAPI. **Refresh repos** re-reads the complete installation repository list, including each repository's actual default branch. Signed webhook events immediately disable repos removed from an installation and mark an uninstalled app disconnected; ticket history remains available. Runs mint a short-lived installation token scoped to the selected repository. FastAPI uses it to clone the repo and open a PR; only source files are copied into the fresh network-disabled runner. The token is used in memory and is not logged, stored, sent to the browser, or sent to the runner container.

## Agent and sandbox rules

Only `search`, `read_file`, `edit_file`, `create_file`, `run_build`, `run_tests`, `ask_question`, and `finish` are exposed. The backend checks read-before-edit for edits. `create_file` is accepted only when the ticket explicitly asks for a new file, never overwrites an existing path, and blocks tests, package files, lockfiles, and `.github/`. Build and test commands use a package-manager allowlist. Each local run uses a new network-disabled Docker container with no application secrets. The runner is behind a Python interface; `SANDBOX_PROVIDER=railway` or `SANDBOX_PROVIDER=vercel` selects a remote sandbox adapter.

`LLM_PROVIDER`, provider credentials, and model settings configure the primary OpenAI-compatible provider. For Groq, set `LLM_PROVIDER=groq`, `GROQ_API_KEY`, and `GROQ_MODEL`; Fixwell uses Groq's OpenAI-compatible endpoint. Choose a currently active model ID from [Groq's model list](https://console.groq.com/docs/models). For OpenRouter as the primary, configure `LLM_API_KEY`, `LLM_BASE_URL`, and `LLM_MODEL`. To use it as the final fallback after Gemini, set `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`, and `OPENROUTER_BASE_URL`. `LLM_FALLBACK=gemini,openrouter` enables the official `google-genai` provider followed by OpenRouter; order matters. The primary is retried twice with backoff only for timeouts, 429, and 5xx responses. If it fails, providers are tried in the configured fallback order, continuing from the same run history. Provider error responses do not retry the same fallback. The same configured per-million token rates are used for all providers. Each model step logs the provider and model, token usage, and estimated cost; provider switches include the reason. API keys are never included in run logs. `GITHUB_APP_*` values are only read by the API process.

## Deploy to Railway

Railway uses four services in one project environment:

1. **Postgres**: create Railway's PostgreSQL service.
2. **API**: deploy the repository root with `railway.json`; it uses `backend/Dockerfile`, runs `python -m app.migrate` before each deployment, and serves FastAPI on Railway's `PORT`.
3. **Worker**: deploy the same repository root, set its Railway config file to `/railway.worker.json`, and use the same `backend/Dockerfile`. It runs `python -m app.worker` and processes the PostgreSQL queue. Set `RUN_WORKER=false` on the API so only the worker claims jobs.
4. **Frontend**: deploy the repository root with config file `/railway.frontend.json`; it uses `frontend.Dockerfile`. Generate a Railway public domain for the frontend. Its Node server serves the Vite build and proxies same-origin `/api/*` requests to `API_ORIGIN`.

After generating service domains, set these variables:

| Service | Variables |
| --- | --- |
| API | `DATABASE_URL=${{Postgres.DATABASE_URL}}`, `RUN_WORKER=false`, `FRONTEND_URL=https://<frontend-domain>`, `COOKIE_SECURE=true`, `COOKIE_SAMESITE=lax`, `SESSION_DAYS=14`, `JWT_SECRET=<generated persistent secret>`, `JWT_ISSUER=fixwell`, `AUTH_RATE_LIMIT_PER_MINUTE=12`, `SANDBOX_PROVIDER=railway`, `LLM_PROVIDER`, `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_FALLBACK=gemini,openrouter`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`, `OPENROUTER_BASE_URL`, `LLM_INPUT_PER_MILLION`, `LLM_OUTPUT_PER_MILLION`, `UPSTASH_REDIS_REST_URL`, `UPSTASH_REDIS_REST_TOKEN`, `GITHUB_APP_ID`, `GITHUB_APP_SLUG`, `GITHUB_APP_CLIENT_ID`, `GITHUB_APP_CLIENT_SECRET`, `GITHUB_APP_PRIVATE_KEY`, `GITHUB_SETUP_URL=https://<frontend-domain>/api/github/setup-callback`, `GITHUB_CALLBACK_URL=https://<frontend-domain>/api/github/callback`, `GITHUB_WEBHOOK_SECRET` |
| Worker | Same `DATABASE_URL`, `LLM_*`, `UPSTASH_REDIS_*`, `GITHUB_APP_*`, and `SANDBOX_PROVIDER=railway` values as API; set a project `RAILWAY_TOKEN` scoped to this Railway environment. |
| Frontend | `API_ORIGIN=https://${{API.RAILWAY_PUBLIC_DOMAIN}}` |

Do not put secrets on the frontend. Railway's `RAILWAY_TOKEN` is needed only by the worker that creates Sandboxes. Keep `SANDBOX_PROVIDER=docker` for local Compose. Railway Sandboxes are isolated per-run VMs, and the runner destroys each sandbox after a run. Railway charges for service resources and sandbox CPU, memory, and egress usage; see [Railway pricing](https://docs.railway.com/pricing) and [Sandbox pricing](https://docs.railway.com/sandboxes#pricing). Review your workspace plan and usage limit before creating services.

Once the frontend domain exists, use it as the GitHub App **Homepage URL**, and set the App's **Setup URL** and **User authorization callback URL** to the two `GITHUB_*_URL` values above. The app must be able to access the repositories you want the agent to work on. The runner never receives GitHub or model tokens.

### Use Vercel Sandbox with a Render backend

The API or worker can stay on Render and create disposable Vercel Sandboxes through the Python SDK. In the Render service that runs ticket jobs (the API when `RUN_WORKER=true`, or the worker service otherwise), add:

| Variable | Value |
| --- | --- |
| `SANDBOX_PROVIDER` | `vercel` |
| `VERCEL_TOKEN` | A Vercel access token; keep it only on the server-side Render service |
| `VERCEL_TEAM_ID` | The Vercel team ID that owns the project |
| `VERCEL_PROJECT_ID` | The Vercel project ID that will own the sandboxes |

Create the access token in Vercel **Account Settings → Tokens**. Find the project and team IDs in Vercel project/team settings; if the Vercel frontend repo is linked locally, `.vercel/project.json` contains `projectId` and `orgId`. Then redeploy the Render API/worker so it installs `vercel-sandbox` and reads the variables. The frontend needs no Vercel Sandbox token or environment variables. Each ticket gets a non-persistent sandbox, receives only repository files, and is destroyed after the run. `SANDBOX_PROVIDER=docker` remains the local Compose setting.

Vercel Sandbox has included Hobby usage limits and can charge after you move to a paid plan or exceed the free allowance; check the current [Sandbox pricing and quotas](https://vercel.com/docs/sandbox/pricing-and-quotas) before running tickets. For Vercel-hosted frontend deployment, `vercel.json` and `api/[...path].js` proxy `/api` to the external backend; set `API_ORIGIN` to the Render API URL. Set `VITE_API_PROXY` only for local Vite/Compose use. No production credentials belong in the frontend build.

## Checks

```powershell
npm run build
cd backend
..\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The API tests use a temporary SQLite database to exercise signup, login, logout, password changes, profile updates, and cross-user ticket/repository isolation. For real local agent execution and PR creation, Docker Desktop, a Gemini API key, a GitHub App installation, and at least one allowed GitHub repository are required.
