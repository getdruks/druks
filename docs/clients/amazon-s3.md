---
title: "Amazon S3 client"
---

Use the [aiobotocore](https://aiobotocore.aio-libs.org/) client with the configured region and key. Replace the example bucket name and supply the report bytes as `report`.

**Keep presigned URLs out of logs.** Anyone with this URL can download the report for five minutes.

```python
from druks.services.amazon_s3 import AmazonS3

async with await AmazonS3.get_client() as s3:
    await s3.put_object(Bucket="amzn-s3-demo-bucket", Key="druks/report.csv", Body=report)
    url = await s3.generate_presigned_url(
        "get_object",
        Params={"Bucket": "amzn-s3-demo-bucket", "Key": "druks/report.csv"},
        ExpiresIn=300,
    )
```

Await the [S3 API calls](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3.html).
For [`ClientError`](https://boto3.amazonaws.com/v1/documentation/api/latest/guide/error-handling.html) with `AccessDenied`, check the key’s policy for the bucket and prefix.
The client can [retry](https://boto3.amazonaws.com/v1/documentation/api/latest/guide/retries.html) failed requests. An interrupted workflow step can also repeat the write or delete.

[Amazon S3 setup](/services/aws)
