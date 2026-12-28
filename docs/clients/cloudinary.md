---
title: "Cloudinary client"
---

```python
from druks.services.cloudinary import Cloudinary

client = await Cloudinary.get_client()
```

- [`upload_file(content, resource_type="image", params=None)`](https://cloudinary.com/documentation/image_upload_api_reference_upload)
- `upload_url(url, resource_type="image", params=None)`
- [`get_asset(asset_id)`](https://cloudinary.com/documentation/admin_api_resources_get_details_of_a_single_resource_by_asset_id)
- [`delete_asset(asset_id)`](https://cloudinary.com/documentation/admin_api_resources_delete_resources_by_asset_id)

Save `asset_id` from the upload for reads and deletes. Check the asset before you repeat a write.

Errors include `ValueError`, `CloudinaryError`.

[Cloudinary setup](/services/cloudinary)
