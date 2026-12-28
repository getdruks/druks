---
title: "Amazon S3"
---

Install the `druks[amazon_s3]` extra on the server.

## Connect an access key

1. In the [IAM console](https://console.aws.amazon.com/iam/), choose a user for
   Druks, and give it a policy that reaches only the buckets and prefixes of
   your apps. See the [example policy](#access).
2. Choose the user, open **Security credentials**, and in **Access keys**
   choose **Create access key**. Choose **Other**, then **Create access key**.
   See
   [Manage access keys for IAM users](https://docs.aws.amazon.com/IAM/latest/UserGuide/access-keys-admin-managed.html).
3. Copy the access key ID and the secret access key. AWS shows the secret
   access key once.
4. On the Amazon S3 card in **Settings → Connections**, paste the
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

## Access

The key inherits the user’s IAM policies. Each call needs
the IAM action of its operation, such as `s3:GetObject` for GetObject. See
[Actions, resources, and condition keys for Amazon S3](https://docs.aws.amazon.com/service-authorization/latest/reference/list_amazons3.html).

The condition key `s3:prefix` limits `s3:ListBucket` to the keys under a
prefix. See
[Bucket policy examples using condition keys](https://docs.aws.amazon.com/AmazonS3/latest/userguide/amazon-s3-policy-keys.html).
This policy lets apps list, read, write and delete objects under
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

Use the Python client for S3. YAML steps cannot use this key. S3 requires a signature for each request. The sandbox proxy can only add a fixed header value.

[Amazon S3 client](/clients/amazon-s3)
