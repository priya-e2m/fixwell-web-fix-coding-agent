# Decisions

## Data and queue

PostgreSQL stores repositories, tickets, runs, step events, pull requests, and durable queue jobs. Tickets reference a repository row by ID; each run snapshots that ID. An update trigger prevents changing a ticket's repository after a run exists. The API accepts only repository IDs present in the table. A worker claims one queue row in a transaction with `FOR UPDATE SKIP LOCKED`; queue claims are durable across API restarts.

## Agent boundaries

The model sees exactly seven function tools: `search`, `read_file`, `edit_file`, `run_build`, `run_tests`, `ask_question`, and `finish`. Paths are validated by the API before reads or writes. Edits require a prior read and are denied for test paths, package manifests/lockfiles, and `.github/`. The server caps edits at three per run. Build and tests use fixed npm commands with a 90-second timeout; the model cannot provide a shell command.

## Sandbox and credentials

Local runs use one fresh `node:22-alpine` container and named volume per ticket. The container has no network, no environment variables, dropped Linux capabilities, memory/CPU/PID limits, and is removed with its volume after the run. The API service owns OpenAI and GitHub credentials. GitHub archives are fetched by the API, and PR objects are created by the API after checks pass; credentials are never placed in a runner container.

## Model and accounting

OpenAI Chat Completions function calling is used with `gpt-5.4-mini` by default. Provider/model and estimated input/output price are configurable in `.env`. Each decision records reported token usage and estimated API cost. Sandbox compute cost is not included in token cost.

## PR behavior

The GitHub API creates blobs, a tree, a commit, a branch, then a PR targeting `main` (or `master` if `main` is absent). It never invokes a merge endpoint. Without a GitHub token or a GitHub repository, verification may pass but the ticket reports failure and no PR record is written.

## Local demo repositories

The two `demo_websites` fixtures are dependency-free Node projects so build and tests can run in a network-disabled runner. Their repository rows store `main`, `npm run build`, and `npm test`, and no GitHub URL because the fixtures are local. Demo runs cannot create real GitHub PRs because the fixtures do not have remotes.

## Deployment boundary

Compose is the supported local runtime. Railway Sandboxes, Vercel/Railway deployment, GitHub App installation flow, authentication, and production secret provisioning require provider accounts and credentials and are not enabled by this local POC.
