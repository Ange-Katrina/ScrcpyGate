# Continuous integration and releases

[Deployment guide](guide.md) · [简体中文](ci-cd.zh.md) · [Workflow](../../.github/workflows/Builds.yml)

## Triggers and checks

| Event | Result |
| --- | --- |
| PR targeting `main`, `dev` or `dev-WebRTC` | Source and image validation |
| Push to those branches | Publish `edge`, `dev` or `dev-WebRTC` respectively |
| Version tag matching `VERSION` | Publish the version tag and update `latest` for stable releases |
| Manual run | Publish only on a release branch above or a valid version tag |

Every publication also creates `sha-<full-commit>`. The workflow publishes to `ghcr.io/<owner>/scrcpygate` and has no deployment server login.

1. Check source files, workflows, dependencies and secrets. Validate both Compose configurations.
2. Build the gateway on native amd64 and arm64 runners. Check RTC tools, container startup, first login, password rotation and persistence. Scan the image and generate an SBOM.
3. Assemble verified images, attest provenance and SBOMs, and promote the tags. Grant the publishing job write access to Packages, OIDC and attestations. Check package visibility before distributing it.

Image verification covers the gateway. Test privileged ReDroid, ALAS and real device streaming separately on a compatible Linux host.

## Publish a release

Follow the [versioning guide](../contributing/versioning.md) and merge the change to `VERSION`. Create the corresponding `vMAJOR.MINOR.PATCH` or prerelease tag on that commit. Prereleases leave `latest` unchanged. Verify platforms and the digest in the run summary. If publication is interrupted, check the candidate, attestations and tags before rerunning the failed jobs on the same ref.

## Deploy manually

Choose a matching Go image from a trusted successful build. Save the full reference as `SCRCPYGATE_IMAGE` in `.env`. Keep the previous reference and back up the data before updating. For a standalone gateway run the following commands.

```sh
docker compose pull scrcpygate
docker compose up -d --no-build --wait scrcpygate
docker compose ps
```

For the full project add `-f compose.full.yaml` after `docker compose` in each command. Omit the trailing service name in the second command when starting the full project for the first time. Keep the matching checkout for the read-only ALAS companion module. To roll back, stop the project, restore the previous image reference and its data snapshot, and recreate the service. See [backups and recovery](guide.md#backups-and-recovery).
