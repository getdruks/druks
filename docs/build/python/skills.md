---
title: "Select skills for a call"
---

An instruction that needs skills lists them by name. An admin adds skills in
**Settings → Skills**, from a repository or a folder
([Skills](/operate/skills)):

```python
class NightWatch(App):
    name = "night_watch"

    audit_site = Instruction(
        prompt="night_watch/audit_site.md",
        contract=AuditOutput,
        skills=("seo-audit",),
    )
```

## Which skills reach the sandbox?

| Call | Available skills |
| --- | --- |
| [Saved agent](/use/agents) | Only enabled skills selected for that agent. An empty selection gives none. |
| Python instruction with `skills=("seo-audit",)` | Only the named skill. A missing or disabled skill fails the call before the sandbox starts. |
| Python instruction with `skills=()` | None |
| Python instruction without `skills` | Enabled skills from [`get_skills(subject)`](/build/python/workspace), or all enabled skills if the workspace names none. |
| [YAML instruction](/build/yaml/instructions) without a saved agent | Only listed skills. An empty list gives none. |

The saved agent’s selection takes precedence over instruction and workspace settings. A chat without an agent receives no skills. Before each agent turn, Druks removes skills that the agent no longer has.

## Diagnose a missing skill

`druks doctor` lists instructions that refer to missing skills. Each agent call records the skills Druks delivered. OpenCode needs a `name` in the frontmatter of `SKILL.md` to load a skill and a `description` to list it to the model.
