# Amazon RDS trust bundle

`global-bundle.pem` is the AWS-published global Amazon RDS CA bundle used by the legacy application's
PostgreSQL client with `sslmode=verify-full`.

Source: <https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem>

The checked-in bundle has SHA-256
`90a6f1a7978a1b1b096dca6c57511ca48d3b8cf052f8e704baf358f34ea2f21b`. Re-download it from the
source above, inspect the certificate set, update this digest, rebuild the image, and run the live
database checks whenever AWS rotates the published bundle.
