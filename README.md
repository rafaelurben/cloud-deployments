# Cloud Deployments

Reusable GitHub Actions release pipeline for building/promoting Docker images and publishing rendered Coolify deployment directories to `projects/<project>/<environment>/`.

## Quick Start

### Option 1: Inline `config`

```yaml
name: Release

on:
  push:
    branches: [main]
    tags: [v*]

jobs:
  release:
    uses: rafaelurben/cloud-deployments/.github/workflows/release.yml@main
    with:
      config: |
        {
          "images": [
            { "context": "./backend", "suffix": "-backend" },
            { "context": "./frontend", "suffix": "-frontend" }
          ],
          "environments": {
            "dev": { "url": "https://dev.example.com" },
            "staging": { "url": "https://staging.example.com" },
            "prod": { "url": "https://app.example.com" }
          }
        }
    secrets: inherit
```

### Option 2: `config-file` (with IDE autocompletion)

Create a config file in your repository (for example `deploy/release.json`):

```json
{
  "$schema": "https://raw.githubusercontent.com/rafaelurben/cloud-deployments/main/schemas/release-config.schema.json",
  "images": [
    { "context": "." }
  ],
  "environments": {
    "dev": { "url": "https://dev.example.com" },
    "prod": { "url": "https://app.example.com" }
  }
}
```

Then reference it from `.github/workflows/release.yml`:

```yaml
jobs:
  release:
    uses: rafaelurben/cloud-deployments/.github/workflows/release.yml@main
    with:
      config-file: deploy/release.json
    secrets: inherit
```

## Workflow Inputs & Secrets

Provide **either** `config` or `config-file` (mutually exclusive):

| Input | Type | Description |
| --- | --- | --- |
| `config` | string | Inline JSON release configuration. |
| `config-file` | string | Relative path to a JSON config file in the caller repository. |

Required secrets (pass explicitly or via `secrets: inherit`):

- `REGISTRY_USERNAME`
- `REGISTRY_PASSWORD`
- `DEPLOYMENT_APP_CLIENT_ID` (GitHub App Client ID; can be passed from a secret or `vars.*` variable)
- `DEPLOYMENT_APP_PRIVATE_KEY` (GitHub App private key with `Contents: Read and write` installed on the deployment repository)

## Configuration Reference

Configurations are validated against [`schemas/release-config.schema.json`](schemas/release-config.schema.json). Unknown properties fail validation.

### Full Example

```json
{
  "$schema": "https://raw.githubusercontent.com/rafaelurben/cloud-deployments/main/schemas/release-config.schema.json",
  "project": "my-app",
  "registry": "registry.cloud.rafaelurben.ch",
  "deployment": {
    "repository": "rafaelurben/cloud-deployments",
    "source_root": "deploy",
    "target_root": "projects",
    "compose_file": "docker-compose.yml",
    "text_extensions": [".yml", ".yaml", ".json", ".toml", ".conf", ".ini", ".env", ".properties", ".sh"]
  },
  "release": {
    "strategy": "promote",
    "trigger": {
      "branches": [],
      "tags": ["v*"]
    }
  },
  "build_args": {
    "APP_VERSION": "@@IMAGE_VERSION@@"
  },
  "images": [
    {
      "context": "./services/api",
      "dockerfile": "./services/api/Dockerfile",
      "suffix": "-api",
      "target": "runtime",
      "build_args": {
        "NODE_ENV": "production"
      },
      "artifact": {
        "name": "api-build",
        "path": "build"
      }
    }
  ],
  "environments": {
    "dev": {
      "enabled": true,
      "url": "https://dev.example.com",
      "source_dir": "dev",
      "trigger": {
        "branches": ["main"]
      }
    },
    "devs": {
      "next": {
        "enabled": true,
        "url": "https://next.example.com",
        "source_dir": "next",
        "trigger": {
          "branches": ["next", "feature/*"],
          "tags": ["next-*"]
        }
      }
    },
    "staging": {
      "enabled": true,
      "url": "https://staging.example.com"
    },
    "prod": {
      "enabled": true,
      "url": "https://app.example.com"
    }
  }
}
```

### Defaults & Behavior

- **`project`**: Defaults to the caller repository name.
- **`registry`**: Defaults to `registry.cloud.rafaelurben.ch` (no protocol).
- **`deployment`**:
  - `repository`: `rafaelurben/cloud-deployments`
  - `source_root`: `deploy` (environment templates live in `<source_root>/<source_dir>/`)
  - `target_root`: `projects` (published to `<target_root>/<project>/<environment>/`)
  - `compose_file`: `docker-compose.yml`
- **Image naming**: `<registry>/<owner>/<repo><suffix>:<image_version>`
  - `context` defaults to `"."`; `dockerfile` defaults to `<context>/Dockerfile`.
  - `<image_version>` is the commit SHA for branch pushes and the tag name for tag pushes.
  - `artifact` downloads a GitHub Actions artifact uploaded by a prior job into `<context>/<path>`.
- **`build_args`**: Top-level `build_args` merge with per-image `images[].build_args` (per-image wins). Values support placeholder substitution:
  - `@@IMAGE_VERSION@@`
  - `@@COMMIT_SHA@@`
  - `@@REF_NAME@@`
- **Environments (opt-in)**: Only environments declared under `environments` (with `enabled` defaulting to `true`) are deployed.
  - **`dev`**: Defaults to `trigger: { "branches": ["main"] }`, `source_dir: "dev"`. Always rebuilds images.
  - **`devs`**: Map of additional dev environments keyed by name (cannot be `dev`, `staging`, or `prod`). Each requires a `trigger` with at least one branch or tag pattern. `source_dir` defaults to the environment name. Always rebuilds images.
  - **`staging` & `prod`**: Share `release.trigger` (default `tags: ["v*"]`). If `staging` is enabled, `prod` runs only after `staging` succeeds; if `staging` is omitted or disabled, `prod` runs directly.
- **`release.strategy`** (applies to `staging`/`prod` tag releases):
  - `"promote"` (default): Retags existing `<commit_sha>` images to `<tag_name>`.
  - `"rebuild"`: Rebuilds images directly with `<tag_name>` (useful when baking `@@IMAGE_VERSION@@` into the container).
- **Trigger patterns**: `branches` and `tags` support glob patterns (`*`, `**`, `?`) and leading `!` negations (for example `["v*", "!v*-*"]` to exclude prereleases). Remember to include matching branches/tags in your caller workflow's `on.push` filter as well.

## Deployment Templates

Place environment templates under `deploy/<environment>/` (or a custom `source_dir`) in your application repository. Use `@@IMAGE_VERSION@@` where the image tag should be injected:

```yaml
services:
  app:
    image: registry.cloud.rafaelurben.ch/owner/repo:@@IMAGE_VERSION@@
    environment:
      LOG_LEVEL: ${LOG_LEVEL:-info}
```

- `@@IMAGE_VERSION@@` is replaced in all configured `text_extensions`.
- Runtime `${VAR}` / `${VAR:-default}` interpolations for Coolify remain untouched.
- Rendered directories are validated with YAML parsing, `docker compose config`, placeholder checks, and expected image reference checks before publishing.
- Each environment's publish job uses the matching GitHub Actions `environment` name (so you can configure deployment approvals/protections per environment in GitHub).
