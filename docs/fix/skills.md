---
title: "Druks refused a skill collection"
---

The Skills page shows the reason under its title. See
[Skills](/operate/skills) for how a collection is read.

| Message | What to do |
| --- | --- |
| This folder has no SKILL.md. | Pick the folder that holds the skill folders, or a skill folder itself. |
| No SKILL.md found. Each skill is a folder with a SKILL.md. | Give each skill a folder with a `SKILL.md` in it. |
| That folder is larger than 25 MB. Upload only the skill folders. | Pick a smaller folder, or move large files out of the skill folders. |
| Too many files. Maximum number of files is 1000. | Pick a folder with fewer files under its skill folders. |
| Upload one folder. | Pick one top-level folder for the upload. |
| Unsafe path: … | Rename the file or folder named in the message. A path cannot hold `..`, `.`, an empty part, or a backslash. |
| The same skill name is used twice: … | Give each skill its own `name` in its `SKILL.md`. |
| Skill names already installed: … | Another collection has a skill with that name. Rename the skill, or remove that collection. |
| A folder named … is already uploaded. | Press **Upload again** on its card, or remove it first. |
| This collection comes from a folder. Press Upload again. | An uploaded collection has no repository to sync. |
| This collection comes from a repository. Press Sync now. | Select **Sync now** to fetch from the repository. |
| Not a repository on github.com, gitlab.com or …: … | Give the URL of a repository on GitHub, GitLab.com, or the host on the Forgejo card. |
| gitlab.com needs the service gitlab. Turn it on with [services.gitlab] in druks.toml. | Turn on GitLab, then connect its card. See [GitLab](/services/gitlab). |
| Not a repository on github.com or gitlab.com: …. A Forgejo host needs the service forgejo. Turn it on with [services.forgejo] in druks.toml. | Check the host of the URL. For a Forgejo instance, enable the service and connect the card. See [Forgejo](/services/forgejo). |

If a repository push did not update a collection, check [push events and sync failures](/operate/skills#add-a-repository).
