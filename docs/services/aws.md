---
title: "AWS"
description: "Connect an access key of an IAM user, and see what it permits in Amazon S3."
---

Druks has one AWS service: `amazon_s3`. It acts in Amazon S3 with one access
key of an IAM user, on the buckets of one AWS Region. It is in an installation
when an enabled app uses it or `[services.amazon_s3]` in `druks.toml` turns it
on, and it needs the extra `druks[amazon_s3]`. See
[Services of Druks](/configuration#services-of-druks).

## Connect an access key

1. In the [IAM console](https://console.aws.amazon.com/iam/), choose a user for
   Druks, and give it a policy that reaches only the buckets and prefixes of
   your apps. See [What the access key permits](#what-the-access-key-permits).
2. Choose the user, open **Security credentials**, and in **Access keys**
   choose **Create access key**. Choose **Other**, then **Create access key**.
   See
   [Manage access keys for IAM users](https://docs.aws.amazon.com/IAM/latest/UserGuide/access-keys-admin-managed.html).
3. Copy the access key ID and the secret access key. AWS shows the secret
   access key once.
4. On the Amazon S3 card in **Settings → Connections → Services**, paste the
   access key ID, the code of the AWS Region of the buckets, such as
   `eu-central-1`, and the secret access key as the API key.

For [temporary credentials](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_credentials_temp_use-resources.html),
such as those of `aws sts get-session-token`, also paste their session token.
When they expire, AWS refuses each call with `ExpiredToken` until you paste
new ones. To replace temporary credentials with the access key of an IAM user,
select **Disconnect** on the card first, then paste the key. On a connected
card, an empty session token keeps the stored one. Druks does not use the credentials of its host, such as an IAM role
of the server.

Druks checks the key with
[GetCallerIdentity](https://docs.aws.amazon.com/STS/latest/APIReference/API_GetCallerIdentity.html)
of AWS STS, which needs no permission. When you rotate the key, paste the new
key on the card.

## What the access key permits

The key acts with each permission of the policies of its user. Each call needs
the IAM action of its operation, such as `s3:GetObject` for GetObject. See
[Actions, resources, and condition keys for Amazon S3](https://docs.aws.amazon.com/service-authorization/latest/reference/list_amazons3.html).

The condition key `s3:prefix` limits `s3:ListBucket` to the keys under a
prefix. See
[Bucket policy examples using condition keys](https://docs.aws.amazon.com/AmazonS3/latest/userguide/amazon-s3-policy-keys.html).
This policy permits a list, a read, a write, and a delete of the keys under
`druks/` in the bucket `amzn-s3-demo-bucket`:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::amzn-s3-demo-bucket",
      "Condition": {"StringLike": {"s3:prefix": "druks/*"}}
    },
    {
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
      "Resource": "arn:aws:s3:::amzn-s3-demo-bucket/druks/*"
    }
  ]
}
```

A box cannot call Amazon S3. Amazon S3 checks a signature of each request, and
the secrets proxy of a box can only put a fixed value in a header. Druks gives
no secret of `amazon_s3` to a step of an App file, so the secret access key
never enters a box.

## Amazon S3 in a Python app

`AmazonS3.get_client()`, from `druks.services.amazon_s3`, gives the Amazon S3
client of [aiobotocore](https://aiobotocore.aio-libs.org/), with the access key
and the region of the card. Open it with `async with`:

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

The client has the calls of the
[S3 client of boto3](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3.html),
and you await each call. A call outside the policy of the key, such as a call
on a key under another prefix, raises `ClientError`, from
`botocore.exceptions`, with the code `AccessDenied`. See
[Error handling](https://boto3.amazonaws.com/v1/documentation/api/latest/guide/error-handling.html).
The client sends a request again when AWS throttles it, or when it fails with a
server error or a lost connection. See
[Retries](https://boto3.amazonaws.com/v1/documentation/api/latest/guide/retries.html).

A presigned URL needs no other credential, so anyone who holds it can make its
request until it expires. Keep it out of logs and messages.

Amazon S3 takes no idempotency key. A step that runs again after an
interruption sends its request again: a put writes the object again, and a
delete sends the delete again.
