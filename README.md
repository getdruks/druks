<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo/web/DruksLockup_Dark.svg">
    <img src="docs/assets/logo/web/DruksLockup_Light.svg" alt="Druks" width="240">
  </picture>
</p>

<h3 align="center">Event-driven AI agents on your own server.</h3>

<p align="center">
  A self-hosted alternative to ElevenLabs Agents and Claude Code routines.<br>
  A webhook, a schedule or a chat message starts your harness in a sandbox,<br>
  on your subscription or API key. A person approves before it acts.
</p>

<p align="center">
  <a href="#quick-start"><b>Quick start</b></a> ·
  <a href="#factories-that-start-on-their-own"><b>Factories</b></a> ·
  <a href="https://docs.druks.ai/?utm_source=github&utm_medium=readme">Docs</a>
</p>

<p align="center">
  <img alt="Self-hosted with Docker Compose" src="https://img.shields.io/badge/self--hosted-Docker%20Compose-00677b">
  <img alt="Harness: Claude Code, Codex, OpenCode or Pi" src="https://img.shields.io/badge/harness-Claude%20Code%20%C2%B7%20Codex%20%C2%B7%20OpenCode%20%C2%B7%20Pi-00677b">
  <img alt="Database: Postgres" src="https://img.shields.io/badge/database-Postgres-00677b">
  <a href="LICENSE"><img alt="License: FSL-1.1, Apache 2.0 after two years" src="https://img.shields.io/badge/license-FSL--1.1%20%E2%86%92%20Apache%202.0-blue"></a>
</p>

<p align="center">
  <img src="docs/assets/readme/support-line-story.gif" alt="Three Druks screens, four seconds each. Support Line shows today's calls, and Maya's live call with the bug it filed in Software Factory. Claude Code's live transcript in its sandbox: it finds the line, writes a failing test and reproduces the bug. The plan for the fix waits for a person: Approve or Request changes.">
</p>

<p align="center"><sub>Support Line takes a customer's call and files the bug. Claude Code reproduces it in a sandbox. The plan for the fix waits for an approval.</sub></p>

## Quick start

You need Docker with Compose.

```bash
curl -fsSL https://druks.ai/install.sh | bash
```

Open http://127.0.0.1:8001. Druks walks you through the rest: connect your harness, on your subscription or API key, then pick a first factory. It connects only what that factory needs.

Or paste this into Claude Code, Codex or any coding agent on the machine, and it sets up Druks for you:

```text
Install Druks on this machine with https://druks.ai/install.sh. Read the script, then run it. If it fails, stop. Show me the failed step and its output. Do not improvise a fix. When it finishes, open http://127.0.0.1:8001 in my browser.
```

<details>
<summary>Remote installs (exe.dev and other providers)</summary>

Name the provider. The installer lists the values only you know, then exits. Set them in `~/druks/druks.toml` and `~/druks/.env`, and run the same command again.

```bash
curl -fsSL https://druks.ai/install.sh | DRUKS_PROVIDER=exe bash
```

The [deployment guide](https://docs.druks.ai/deployment) covers access control, upgrades and rollback.
</details>

## How it works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/how-it-works-dark.svg">
    <img src="docs/assets/readme/how-it-works-light.svg" alt="How Druks works. A message, a webhook, a schedule or your own event starts a workflow on your server. A harness runs in a sandbox: Claude Code, Codex, OpenCode or Pi. The workflow asks a person in a chat, in the dashboard or on your own channel, and waits up to 14 days. After the yes, it acts: a pull request, a reply or a record." width="600">
  </picture>
</p>

<p align="center"><sub>An event starts the work. A person says yes before it acts.</sub></p>

One server that you run with Docker Compose: a web app and API, Postgres, Redis and a sandbox service. On it you build factories and make agents.

- **A factory** is a Druks app: a small Python package for one kind of work, such as code review, support or prospecting. An event starts one of its workflows. A factory can also add its own events and chat channels.
- **An agent** has its own instructions, skills, model and harness, and the factories that it uses. One agent can use many factories. Talk to it in Slack, WhatsApp or the dashboard, or give it a schedule.
- **A harness** is what runs under the hood: Claude Code, Codex, OpenCode or Pi. Druks runs it in a sandbox, for an agent or for a step of a workflow.

**Rent the intelligence. Own the factory.** Claude Code, Codex, OpenCode or Pi does the work. The factory, the record of every run and the server stay yours.

Each step that runs a harness gets a throwaway sandbox, with only the tools and keys of that step. A workflow can wait up to 14 days for an answer, and a restart does not repeat finished steps.

## Factories that start on their own

| When this happens | The factory does this |
| --- | --- |
| You label an issue in GitHub or Linear | An agent posts a plan and waits for your yes. Then it writes the change, runs the checks and opens the pull request. |
| A new email arrives | An agent reads the thread and drafts a reply. Nothing goes out until a person approves it. |
| A new lead arrives in your CRM | An agent researches the lead and drafts the first message for your approval. |
| Someone texts your WhatsApp number | An agent builds what they ask for in a sandbox, deploys it and replies with the link. |
| Every Monday | A security sweep upgrades vulnerable packages in a sandbox, runs your tests and asks before it opens a pull request. |

## Is Druks for you?

Yes, if work should start without you: on a webhook, a schedule or a message, with a person who approves. No, if you run one agent by hand in your terminal. Claude Code alone does that well.

## A person approves

- A workflow asks the right person before an important step, in Slack, WhatsApp, GitHub or the dashboard.
- An agent step gets only the tools and keys of that step.
- Your server keeps the database, the record of every run and the sandboxes. Each agent step sends its prompt, and the files it reads, to the model provider that you chose.
- No telemetry. Druks does not send usage data to us.

Found a security problem? Follow the [security policy](SECURITY.md). Do not open a public issue.

## Compared with

| If you know | Druks is different |
| --- | --- |
| ElevenLabs Agents | It runs on your server, and Claude Code, Codex, OpenCode or Pi does the coding in your own sandbox. Phone calls are inbound only today. |
| Claude Code routines | It runs on your server and works with Codex, OpenCode and Pi too. A workflow has many steps, survives a restart and can wait days for a person's yes. |
| n8n | Each agent step runs Claude Code, Codex, OpenCode or Pi in its own sandbox. It can change code, run the tests and open a pull request. A factory is Python code, not a graph on a canvas. |

**Build your own, or use ours.** We build and run AI factories for companies. [druks.ai](https://druks.ai/?utm_source=github&utm_medium=readme)

## Documentation

| I want to… | Start here |
| --- | --- |
| Install Druks on my machine | [Quickstart](https://docs.druks.ai/quickstart) |
| Run Druks for my team | [Deployment](https://docs.druks.ai/deployment) and [configuration](https://docs.druks.ai/configuration) |
| Automate my own process | [Writing an app](https://docs.druks.ai/writing-an-app), then `uvx --from druks druks create app my-app` |
| Understand restarts and approvals | [Concepts](https://docs.druks.ai/concepts) |
| Fix a problem | [Troubleshooting](https://docs.druks.ai/troubleshooting) |

Your coding agent can read these docs too. [`llms.txt`](https://docs.druks.ai/llms.txt) lists the pages. [`llms-full.txt`](https://docs.druks.ai/llms-full.txt) holds all of them in one file. The docs also have an MCP server that searches them. It needs no sign-in. Add it to Claude Code:

```bash
claude mcp add --transport http druks-docs https://docs.druks.ai/mcp
```

For Codex, add this to `~/.codex/config.toml`:

```toml
[mcp_servers.druks-docs]
url = "https://docs.druks.ai/mcp"
```

This server is not the `/mcp` endpoint of your own Druks. To let an agent work in your Druks, see [Connect your agent](https://docs.druks.ai/connect-your-agent).

## Status

Druks is **pre-1.0**. Breaking changes can happen. `main` and `latest` are edge builds, not stable releases. Run the installer again to upgrade. For a fixed version, see [installing an immutable version](https://docs.druks.ai/releasing#install-an-immutable-version).

## Community

- **Bugs, questions and ideas:** [open an issue](https://github.com/getdruks/druks/issues)
- **Contributing:** [contribution guide](CONTRIBUTING.md)

## License

Druks is available under the [Functional Source License](LICENSE) (FSL-1.1-ALv2):

- You can read, run and change all of the code.
- You can self-host Druks for your company's work and build factories on it.
- You cannot sell it as a competing hosted service.
- Each release becomes Apache 2.0 two years after it ships.

The [licensing page](https://docs.druks.ai/licensing) explains the details.

### Why FSL?

**Why not an MIT or Apache license?** FSL lets everyone read, run and change all of the code, and it stops other companies from selling Druks as a hosted service. Each release still becomes Apache 2.0 after two years.

**Can my company self-host Druks?** Yes. Run it for your own company's work, on your own infrastructure, and change the code.

**Can an agency install Druks for a client?** Yes, in the client's own infrastructure. To host Druks for many clients as a paid service, [contact us](https://druks.ai) about a partner agreement.

**What about older releases?** v0.12.0 and earlier releases stay under the MIT License.

## Contributors

Thanks goes to these wonderful people:

<!-- ALL-CONTRIBUTORS-LIST:START - Do not remove or modify this section -->
<!-- prettier-ignore-start -->
<!-- markdownlint-disable -->
<table>
  <tbody>
    <tr>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/czpython"><img src="https://avatars.githubusercontent.com/u/994951?v=4&size=100" width="100px" height="100px" alt="Paulo Alvarado"/><br /><sub><b>Paulo Alvarado</b></sub></a><br /><a href="https://github.com/getdruks/druks/commits?author=czpython" title="Code">💻</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/chaosk"><img src="https://avatars.githubusercontent.com/u/99521?v=4&size=100" width="100px" height="100px" alt="Krzysztof Socha"/><br /><sub><b>Krzysztof Socha</b></sub></a><br /><a href="https://github.com/getdruks/druks/commits?author=chaosk" title="Code">💻</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/p-r-a-v-i-n"><img src="https://avatars.githubusercontent.com/u/91125540?v=4&size=100" width="100px" height="100px" alt="Pravin"/><br /><sub><b>Pravin</b></sub></a><br /><a href="https://github.com/getdruks/druks/commits?author=p-r-a-v-i-n" title="Code">💻</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/dserbano"><img src="https://avatars.githubusercontent.com/u/32792904?v=4&size=100" width="100px" height="100px" alt="Dan Serbanoiu"/><br /><sub><b>Dan Serbanoiu</b></sub></a><br /><a href="https://github.com/getdruks/druks/commits?author=dserbano" title="Code">💻</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/RCheesley"><img src="https://avatars.githubusercontent.com/u/2930593?v=4&size=100" width="100px" height="100px" alt="Sīlavāpi Cheesley"/><br /><sub><b>Sīlavāpi Cheesley</b></sub></a><br /><a href="https://github.com/getdruks/druks/commits?author=RCheesley" title="Code">💻</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/stefanfoulis"><img src="https://avatars.githubusercontent.com/u/14330?v=4&size=100" width="100px" height="100px" alt="Stefan Foulis"/><br /><sub><b>Stefan Foulis</b></sub></a><br /><a href="https://github.com/getdruks/druks/commits?author=stefanfoulis" title="Code">💻</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/yuripulga"><img src="https://avatars.githubusercontent.com/u/33295524?v=4&size=100" width="100px" height="100px" alt="yuripulga"/><br /><sub><b>yuripulga</b></sub></a><br /><a href="https://github.com/getdruks/druks/commits?author=yuripulga" title="Code">💻</a></td>
    </tr>
    <tr>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/kakshilshah"><img src="https://avatars.githubusercontent.com/u/6019787?v=4&size=100" width="100px" height="100px" alt="Kakshil Shah"/><br /><sub><b>Kakshil Shah</b></sub></a><br /><a href="https://github.com/getdruks/druks/commits?author=kakshilshah" title="Code">💻</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://github.com/jasoneka"><img src="https://avatars.githubusercontent.com/u/10392346?v=4&size=100" width="100px" height="100px" alt="Andrzej Jasonek"/><br /><sub><b>Andrzej Jasonek</b></sub></a><br /><a href="https://github.com/getdruks/druks/commits?author=jasoneka" title="Code">💻</a></td>
    </tr>
  </tbody>
</table>

<!-- markdownlint-restore -->
<!-- prettier-ignore-end -->

<!-- ALL-CONTRIBUTORS-LIST:END -->

This project follows the [all-contributors](https://github.com/all-contributors/all-contributors) specification. Contributions of any kind welcome!
