---
title: "Select accounts from a connected service"
sidebarTitle: "Service accounts"
---

Use a service slug as the field type to select an account the admin connected for everyone. For example, `facebook_pages` selects a Page and `instagram` selects a professional account. Unlike a [personal sign-in](/build/yaml/sign-ins), the choice gives the row no owner.

Fields, inputs and outputs hold an account ID or, with `many: true`, a list of IDs. Omit `choices`. If the list is empty, ask an admin to connect the service.

A save or workflow start accepts an ID or a unique name, ignoring case for names. Templates read IDs. Pages show names where available. A question keeps the names it showed when it opened.

## Preview each account

For services with previews, put `preview` on the account field. Map each preview input to fields on the same record. Druks uses the first nonempty value in each list.

```yaml
- name: profiles
  type: instagram
  many: true
  preview: {text: [caption, text], file: [image]}
```

The add form shows one preview for each service, under the names of the selected accounts. Include the account field in `ask` to show the same previews during review. If the reviewer can change the caption, select **Edit the text**.

**Use the same values in the publishing step.** The preview reads the fields you name here. It cannot show changes made inside that step. See [Publish a post after approval](/recipes/meta-publish).
