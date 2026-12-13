---
title: "Vercel"
description: "Connect a Vercel access token scoped to one team, and see what it reaches."
---

Druks has one Vercel service: `vercel`. It acts with one access token of a
Vercel user, on the projects of one team, on `api.vercel.com`. It is in an
installation when an enabled app uses it or `[services.vercel]` in `druks.toml`
turns it on. See [Services of Druks](/configuration#services-of-druks).

## Connect an access token

1. Find the ID of the team of your projects. In Vercel, open the team, then
   **Settings** → **General**, and copy the **Team ID**, such as
   `team_1a2b3c4d5e6f7g8h9i0j1k2l`. See
   [Find your team ID](https://vercel.com/docs/accounts#find-your-team-id).
2. Open [Account Tokens](https://vercel.com/account/tokens) in the settings of
   your account, and name the token, such as `Druks`.
3. Open **Scope**, select the team, then **All Projects**. See
   [Access tokens](https://vercel.com/docs/accounts/access-tokens).
4. Choose an expiration, click **Create**, and copy the token. Vercel shows it
   only once.
5. On the Vercel card in **Settings → Connections → Services**, paste the team
   ID, and the token as the API key.

Druks checks the token with
[`GET /v2/teams/{teamId}`](https://vercel.com/docs/rest-api/teams/get-a-team),
and the card shows the slug of the team. Vercel refuses a token whose scope does
not reach the team with HTTP 403, and the card refuses it too.

When the token expires, or when you delete it, Vercel refuses it with HTTP 403,
and each call raises `VercelError`. Then paste a new token on the card.

## What the token permits

The token acts on behalf of the user who made it. A token scoped to a team reads
and writes each resource of that team, in each of its projects. A Full Account
token also reaches your personal account and each team that you belong to. The
card does not refuse it, so choose the scope of the team. Druks cannot narrow
the token for an app, a step, or a request, so `vercel` gives no names for
`access`. See
[Token scoping levels](https://vercel.com/docs/accounts/access-tokens#token-scoping-levels).

A step of an App file that lists `vercel.api_key` in `secrets` holds the whole
reach of the token. The secrets proxy puts in the token only on requests to
`api.vercel.com`, so the token never enters the box. A token scoped to a team
needs no `teamId` in the request of a step.

## Vercel in a Python app

`Vercel.get_client()`, from `druks.services.vercel`, gives the client of the
token. It makes these calls of the
[Vercel REST API](https://vercel.com/docs/rest-api), on the team of the card.
Each call sends the team ID as `teamId`.

- `list_projects(params=None)`:
  [Retrieve a list of projects](https://vercel.com/docs/rest-api/projects/retrieve-a-list-of-projects)
- `list_deployments(project_id, params=None)`:
  [List deployments](https://vercel.com/docs/rest-api/deployments/list-deployments)
- `get_deployment(deployment_id)`:
  [Get a deployment by ID or URL](https://vercel.com/docs/rest-api/deployments/get-a-deployment-by-id-or-url)
- `list_deployment_events(deployment_id, params=None)`:
  [Get deployment events](https://vercel.com/docs/rest-api/deployments/get-deployment-events),
  the build log of the deployment
- `create_preview_deployment(project_id, git_source, *, meta=None)`:
  [Create a new deployment](https://vercel.com/docs/rest-api/deployments/create-a-new-deployment),
  a preview only
- `cancel_deployment(deployment_id)`:
  [Cancel a deployment](https://vercel.com/docs/rest-api/deployments/cancel-a-deployment)

`params` are Vercel's query parameters, such as `{"state": "ERROR"}` or
`{"branch": "feature/login"}`. The list calls read each page of the list and
return the items in order. `list_projects` returns the project ID, name and
Git repository details when available. It omits environment variables, deploy
hook URLs and deployment protection secrets.

`create_preview_deployment` deploys a commit of the Git repository of the
project. `git_source` names the commit as Vercel does, such as
`{"type": "github", "repoId": "123456789", "ref": "feature/login"}`. The client
sends no `target`, and Vercel then makes a preview deployment. No call of the
client makes a production deployment.

The state of a deployment is in `readyState`. A new deployment goes through
`QUEUED`, `INITIALIZING` and `BUILDING` to `READY` or `ERROR`. A deployment in
`ERROR` holds `errorCode` and `errorMessage`, and `list_deployment_events` gives
its build log. Without a `limit` in `params`, `list_deployment_events` asks for
each event. `cancel_deployment` stops a build and returns the deployment in
`CANCELED`. Vercel refuses to cancel a deployment that is `READY`, `ERROR` or
`CANCELED` with HTTP 400, so a cancel that runs again raises `VercelError`.

Vercel takes no idempotency key. A create that runs again can make a second
deployment. So create the deployment in a step of its own with no `retries`,
and keep its `id` for the steps that follow. On replay, the step that completed
gives the same `id`. A step that stopped after Vercel made the deployment runs
again. To find that deployment, give it `meta`, such as
`{"druksRun": workflow_id}`, and look for it first with
`list_deployments(project_id, {"meta-druksRun": workflow_id})`.

When Vercel refuses a request, the client raises `VercelError`, from
`druks.services.vercel`. Its message names the request, and Vercel's status,
error code, and message. See [Errors](https://vercel.com/docs/rest-api/errors).
Vercel refuses a request with HTTP 403 when the token may not reach what the
request names. The client sends each request once, so a 429 of the
[rate limits](https://vercel.com/docs/limits#rate-limits) raises `VercelError`
too.
