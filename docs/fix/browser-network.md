---
title: "A browser request fails"
---

## “nft could not load the ruleset”

Drukbox removes the browser container if it cannot apply the network rules. Check the last line of the error. For “nft: not found”, use the Druks browser template or include `nftables` in your custom image.

## A private site does not open

Browser sessions normally reach public IPv4 addresses only. Check the [network rules and proxy settings](/operate/browser) with your administrator.

## A form does nothing

Check **Read only** on the [profile](/use/browser) and other logins that share its cookie domain. A read-only login can block POST requests on both sites. Turn it off only if the agent may change data. A workflow can still restrict every site with `readOnly: true` in YAML or `read_only=True` in Python.

## “already has a persisting writer”

Another Python session is using the same profile with `persist=True`. Wait for that run to finish, then try again. Shared profiles can have competing runs from different accounts.
