---
title: "Install and sync skills"
---

As an admin, sign in and open **Settings → Skills**. A personal access token cannot add a collection.

**Only install trusted skills.** Each skill folder needs a `SKILL.md`. The frontmatter `name` or, if absent, the folder name must be unique across all collections.

## Add a repository

Use a repository URL. For a private GitHub repository, install the [GitHub App](/services/github). For GitLab.com, connect [GitLab](/services/gitlab) with a token that can read the project. For a Forgejo host, [connect Forgejo](/services/forgejo).

Select **Sync now** to refresh. To sync on default branch pushes, install the GitHub App or enable push events in [GitLab](/events/gitlab) or [Forgejo](/events/forgejo). Public GitHub repositories without the App need manual sync.

Druks waits five seconds after the last push, up to a minute after the first. If it refuses the update or cannot reach the repository, existing skills stay available. Each admin receives at most one failure notification per collection per day.

## Upload a folder

**Check the contents before uploading.** Select **Upload a folder**. The browser sends all files inside each skill folder, including hidden files. If the selected folder itself contains `SKILL.md`, the entire folder is sent. The limit is 25 MB and 1,000 files.

The selected folder names the collection. Use **Upload again** to replace it.

## Check the changes

Druks adds new skills, updates matching names and removes missing skills. Renaming a skill enables it again. Druks validates names and paths before writing. A disk error can leave a partial update.

[Choose the skills an agent receives](/build/python/skills) · [Fix a failed import](/fix/skills)
