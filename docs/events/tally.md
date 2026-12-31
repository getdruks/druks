---
title: "Tally events"
---

Tally sends each new submission of a form to
`https://<webhook-host>/_external/tally/events/` when the form has a webhook to
that URL with the signing secret of the card. An app adds such a webhook with
`create_webhook`. To add one by hand, open the form in Tally, then
**Integrations → Webhooks**. Set the endpoint URL, and turn on **Add a signing
secret** with the secret of the card. See
[Webhooks](https://tally.so/help/webhooks).

Druks checks the `Tally-Signature` header of each delivery: the HMAC-SHA256 of
the body with the signing secret, in base64. It refuses a delivery with another
signature with HTTP 401. Druks ignores repeated delivery IDs for 24 hours.

Each submission publishes `tally.form_response`, with these fields:

- `event_id`: the id of the delivery at Tally
- `submission_id`
- `form_id`
- `fields`: the fields of the submission as Tally sends them in its
  [webhook payload](https://tally.so/help/webhooks), each with its `key`,
  `label`, `type`, and `value`. Match a field by its `key`. The `label` is the
  text of the question, which can change. A hidden field is in `fields` too. A
  file upload gives the URL of each file, and Druks downloads no file.

To filter submissions by form, put
`tally.form_response: {when: "{{ event.form_id == '<form-id>' }}"}` in
[`runs.onEvent`](/build/yaml/events). A [Python subscriber](/build/python/events) can also receive this event.

[Tally setup](/services/tally)
