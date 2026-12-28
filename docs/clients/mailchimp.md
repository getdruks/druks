---
title: "Mailchimp client"
---

```python
from druks.services.mailchimp import Mailchimp

client = await Mailchimp.get_client()
```

[API reference](https://mailchimp.com/developer/marketing/api-concepts/api-structure)

- [`list_audiences(params=None)`](https://mailchimp.com/developer/marketing/api/lists/list)
- [`get_member(list_id, email_address)`](https://mailchimp.com/developer/marketing/api/lists/members/get-member)
- [`upsert_member(list_id, email_address, body=None, *, status_if_new)`](https://mailchimp.com/developer/marketing/api/lists/members/upsert-member)
- [`set_member_tags(list_id, email_address, body)`](https://mailchimp.com/developer/marketing/api/lists/members/create-member-tag)
- [`create_campaign(body)`](https://mailchimp.com/developer/marketing/api/campaigns/create)
- [`update_campaign(campaign_id, body)`](https://mailchimp.com/developer/marketing/api/campaigns/update)
- [`set_campaign_content(campaign_id, body)`](https://mailchimp.com/developer/marketing/api/campaigns/upsert-content)

Use `upsert_member` to add or change a member. Store the campaign ID before you edit content.

Errors include `MailchimpError`.

[Mailchimp setup](/services/mailchimp)
