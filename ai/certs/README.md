# Certificate bundle for the agent image

The agent connects to RDS PostgreSQL with `sslmode=verify-full`. Unlike the containers on the SOC
host (which mount `/etc/soc/rds`), the AgentCore Runtime container has no host to mount from, so the
Amazon RDS certificate bundle is copied into the image at build time.

Before building `ai/Dockerfile`, place the same bundle that is installed on the host
(`/etc/soc/rds/global-bundle.pem`, see `docs/milestone-4/Backend_Configuration.md`) here as
`ai/certs/global-bundle.pem`. The build fails if the file is missing. The file is public
(certificate authorities only, no secret) but is not committed, so that the image always carries
the bundle that was current when it was built.
