# Pipeline Internals

Internal documentation for maintaining and testing the `cloud-deployments` reusable workflows and helper scripts. For usage documentation in application repositories, see the root [README.md](../README.md).

## Layout

- `../.github/workflows/release.yml`: Main orchestrator workflow (`validate_plan` -> `build_images` / `promote_release` -> `deploy_dev` / `deploy_staging` / `deploy_prod`).
- `../.github/workflows/build-images.yml`: Reusable Docker build/push workflow consuming the pre-resolved `build-matrix-json` from `validate_plan`.
- `../.github/workflows/promote-release.yml`: Reusable image promotion workflow (retags `<image>:<commit-sha>` to `<image>:<release-version>`).
- `../.github/workflows/deploy-environment.yml`: Reusable render, validate, and git-publish workflow for a single environment directory.
- `../.github/workflows/test.yml`: CI workflow running workflow validation, schema/planner unit tests, and script tests on changes to `.github/workflows/`, `pipeline/`, or `schemas/`.
- `../schemas/release-config.schema.json`: Draft 2020-12 JSON Schema for the `config` input and config files.
- `scripts/validate-and-plan.py`: Validates config JSON via `jsonschema` and outputs the complete execution plan so downstream jobs never read `github.*` directly.
- `scripts/render-deployment.sh`: Copies an environment directory and substitutes `@@IMAGE_VERSION@@` in configured text file extensions.
- `scripts/validate-deployment.sh`: Validates YAML syntax, `docker compose config`, resolved placeholders, and expected image references.
- `tests/`: Automated unit and script tests.

## Execution Planning Model

`validate_plan` resolves all inputs, defaults, triggers, image references, and build-arg placeholders once:

- **Image version:** `github.ref_name` on tag pushes, `github.sha` on branch pushes.
- **Dev environments (`dev` + `devs`):** Always trigger `build_images`. Multiple matching dev environments deploy in parallel via a `deploy_dev` matrix.
- **Release environments (`staging`, `prod`):** Share `release.trigger`.
  - If a dev environment also matched the same push, `staging`/`prod` reuse the freshly built image without running `promote_release`.
  - Otherwise, tag pushes with `release.strategy: "promote"` run `promote_release`; tag pushes with `release.strategy: "rebuild"` or branch pushes run `build_images`.
  - `deploy_prod` runs after `deploy_staging` succeeds (or directly if `staging` is not enabled).
- **Unmatched pushes:** Succeed cleanly with `run_build=false`, `run_promote=false`, and no deployments.

## Manual Reusable Workflow Calls

Individual workflows can still be invoked directly for operational tasks:

- **Manual redeploy:** Call `deploy-environment.yml` with an existing `image-version`.
- **Manual promotion:** Call `promote-release.yml` with `registry-host`, `image-repositories-json`, `release-version`, and `commit-sha`.

## Running Tests Locally

```bash
# Validate workflow YAML and JSON Schema
python3 pipeline/tests/validate_workflows.py

# Run schema validation and planning unit tests (requires jsonschema)
python3 -m unittest discover -s pipeline/tests -p "test_*.py" -v
# Or using uv without global installs:
uv run --with jsonschema --with pyyaml python3 -m unittest discover -s pipeline/tests -p "test_*.py" -v

# Run render/validate shell script tests
bash pipeline/tests/test_scripts.sh
```
