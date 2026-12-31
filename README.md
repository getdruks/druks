<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo/web/DruksLockup_Dark.svg">
    <img src="docs/assets/logo/web/DruksLockup_Light.svg" alt="Druks" width="240">
  </picture>
</p>

<h3 align="center">Event-driven AI agents on your own server.</h3>

<p align="center">
  Build and run AI factories for your company.<br>
  Agents work across your tools. You decide which steps need a person’s approval.
</p>

<p align="center">
  <a href="#quick-start"><b>Quick start</b></a> ·
  <a href="https://docs.druks.ai/?utm_source=github&utm_medium=readme">Docs</a>
</p>

<p align="center">
  <img alt="Self-hosted with Docker Compose" src="https://img.shields.io/badge/self--hosted-Docker%20Compose-00677b">
  <img alt="Harness: Claude Code, Codex, OpenCode or Pi" src="https://img.shields.io/badge/harness-Claude%20Code%20%C2%B7%20Codex%20%C2%B7%20OpenCode%20%C2%B7%20Pi-00677b">
  <img alt="Database: Postgres" src="https://img.shields.io/badge/database-Postgres-00677b">
  <a href="LICENSE"><img alt="License: FSL-1.1, Apache 2.0 after two years" src="https://img.shields.io/badge/license-FSL--1.1%20%E2%86%92%20Apache%202.0-blue"></a>
</p>

https://github.com/user-attachments/assets/a85d6919-b2a2-4e11-b1ac-d0e65468607f

## Quick start

Use [Druks Cloud](https://docs.druks.ai/start/cloud) to open your company’s
cloud or create one.

To run Druks on your computer, use Docker with Compose. The local dashboard
has no sign-in. Keep port 8001 private. On macOS, [prepare Docker first](https://docs.druks.ai/start/local).

```bash
curl -fsSL https://druks.ai/install.sh | bash
```

Open [the local dashboard](http://127.0.0.1:8001).
For shared access on your own infrastructure, [deploy a server](https://docs.druks.ai/operate/deploy).

Once your dashboard opens, [create your first agent](https://docs.druks.ai/start/first-run).
Give it a job your team does often. Each person can use it in a separate chat.

## What you can run

A factory is a Druks app for one kind of work. It has its own records, pages
and workflows. Factories share your team’s connected tools and keep a history
of each run.

| When this happens | What the app can do |
| --- | --- |
| A ticket moves to **Ready for Agent** | The included [Software Factory](https://docs.druks.ai/use/software-factory) writes the change, runs checks and opens a pull request. Failed checks can send the work back to the agent. |
| A customer asks for a refund | Build a [support factory](https://docs.druks.ai/start/how-it-works) that checks the policy in Confluence, gets approval in Slack and replies in Zendesk. |
| A campaign post gets approval | [Schedule the post](https://docs.druks.ai/recipes/postiz-schedule-a-post) through Postiz. [Collect the results](https://docs.druks.ai/recipes/postiz-measure-a-post) for your team. |

## How it works

Write an app in YAML or Python. A message, webhook or schedule can start
work without an open chat. Druks runs Claude Code, Codex, OpenCode or Pi
in a sandbox. On your own server, use a supported subscription or API key.

DBOS and Postgres keep the run state while a workflow waits for a decision.
After a restart, Druks reuses completed checkpoints. An interrupted operation
can run again.

Your model provider receives the prompts and content sent to it.
[Report a security issue privately](SECURITY.md).

## Documentation

[Start](https://docs.druks.ai/) · [Use](https://docs.druks.ai/use/work) ·
[Connect](https://docs.druks.ai/services) · [Build](https://docs.druks.ai/build/choose) ·
[Operate](https://docs.druks.ai/configuration) · [Fix](https://docs.druks.ai/fix/find)

For coding agents, use the [page index](https://docs.druks.ai/llms.txt) or
the documentation search server at `https://docs.druks.ai/mcp`.
To act on your installation, [connect your assistant](https://docs.druks.ai/connect-your-agent).

Druks is pre-1.0. Breaking changes are possible.
[Choose a release](https://docs.druks.ai/operate/upgrade) before you upgrade.

## Community

- **Bugs, questions and ideas:** [open an issue](https://github.com/getdruks/druks/issues)
- **Contributing:** [contribution guide](CONTRIBUTING.md)

## License

Druks uses the [Functional Source License](LICENSE) (FSL-1.1-ALv2).
You can run and change it for your company. The license restricts competing
hosted services. Each release becomes Apache 2.0 after two years.
Versions through v0.12.0 remain under MIT.

[Licensing and client installations](https://docs.druks.ai/licensing)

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
