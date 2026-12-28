---
title: "Turn a ticket into a pull request"
sidebarTitle: "First build"
---

Software Factory comes with Druks. If it is missing, [check app access](/fix/apps).

## Before you connect a repository

- The GitHub App needs [write access](/services/github-permissions) to code, pull requests, workflows and Actions. For a trial, install it on one test repository.
- By default, [your repository controls merging](/use/repository). Druks opens a pull request.
- An admin sets the [model and billing](/operate/models). On the Druks board, builds run as the [ticket assignee](/use/assignment). Subscription billing uses that account’s plan.

If you create your own GitHub App, [set the public webhook address](/operate/network) first. On Cloud, select **Connect** for GitHub.

## Start a build

1. If your repository is missing from **Software Factory → Projects**, [install the GitHub App](/services/github).
2. In **Projects**, create or open a project. Add the repository if necessary. Run the repository profile.
3. In **Software Factory → Settings**, choose **druks** for the built-in board. For another tracker, [configure its trigger](/use/trackers).
4. Create a ticket for that repository. Describe the change and how to check it. Assign the ticket and move it to **Ready for Agent**.
5. Open the run. Review any questions. Follow the ticket to the pull request.

If the build stops at **Waiting for the review**, [check GitHub events](/fix/waiting#software-factory-is-waiting-for-review).
