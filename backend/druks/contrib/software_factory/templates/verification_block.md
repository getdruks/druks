## Verification profile

{% if sandbox_env_keys -%}
**VM env:** this box already has these variables. Do not export them again or log their values.
{% for name in sandbox_env_keys -%}
- `{{ name }}`
{% endfor %}
{% endif -%}
{% if not has_commands -%}
This repo has no lint, typecheck, test, or smoke commands. Take the verification conventions from the repo's AGENTS.md if it has one. Otherwise, the acceptance criteria drive verification. Never invent commands, such as pytest or npm test, that the project does not use.
{% else -%}
{% for section in sections if section.command_entries -%}
**{{ section.label }}:**
{% for entry in section.command_entries -%}
- `{{ entry.command }}`{{ " (CI job `" ~ entry.ci_check ~ "` runs this too)" if entry.ci_check else "" }}
{% endfor %}
{% endfor -%}
{% endif -%}
{% if rig -%}
**Rig:** this repository has a rig, a second and bigger machine for its test commands. If you have the `provision_rig` tool, call it. Then run the test commands above there with `~/rig run '<command>'`. It copies your latest work to the rig first.
{% if rig.start -%}
After each call of `provision_rig`, run `~/rig run 'sh {{ rig.start }}'`, which gets the rig ready for the tests.
{% endif -%}
{% endif -%}
