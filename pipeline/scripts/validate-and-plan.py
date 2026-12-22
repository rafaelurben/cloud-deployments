#!/usr/bin/env python3
"""Validate release config against JSON Schema and plan GitHub Actions jobs."""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import sys
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

DEFAULT_REGISTRY = "registry.cloud.rafaelurben.ch"
DEFAULT_DEPLOYMENT_REPOSITORY = "rafaelurben/cloud-deployments"
DEFAULT_SOURCE_ROOT = "deploy"
DEFAULT_TARGET_ROOT = "projects"
DEFAULT_COMPOSE_FILE = "docker-compose.yml"
DEFAULT_TEXT_EXTENSIONS = [
    ".yml",
    ".yaml",
    ".json",
    ".toml",
    ".conf",
    ".ini",
    ".env",
    ".properties",
    ".sh",
]
DEFAULT_RELEASE_TRIGGER: dict[str, list[str]] = {"branches": [], "tags": ["v*"]}
DEFAULT_DEV_TRIGGER: dict[str, list[str]] = {"branches": ["main"], "tags": []}

PROJECT_NAME_RE = re.compile(r"^[a-zA-Z0-9._-]+$")
DOCKER_TAG_RE = re.compile(r"^[0-9A-Za-z_][0-9A-Za-z._-]{0,127}$")
NOOP_DEV_MATRIX = [{"name": "noop", "url": "", "source_dir": "noop"}]


class ConfigError(Exception):
    """Raised when configuration loading, validation, or planning fails."""


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Convert a GitHub Actions-style glob pattern (*, **, ?) into a compiled regex."""
    regex_parts: list[str] = ["^"]
    i = 0
    length = len(pattern)
    while i < length:
        ch = pattern[i]
        if ch == "*":
            if i + 1 < length and pattern[i + 1] == "*":
                regex_parts.append(".*")
                i += 2
            else:
                regex_parts.append("[^/]*")
                i += 1
        elif ch == "?":
            regex_parts.append("[^/]")
            i += 1
        else:
            regex_parts.append(re.escape(ch))
            i += 1
    regex_parts.append("$")
    return re.compile("".join(regex_parts))


def matches_patterns(value: str, patterns: list[str]) -> bool:
    """Evaluate ordered glob patterns with optional leading '!' negations."""
    matched = False
    for raw_pattern in patterns:
        if raw_pattern.startswith("!"):
            pattern = raw_pattern[1:]
            if pattern and glob_to_regex(pattern).match(value):
                matched = False
        else:
            if glob_to_regex(raw_pattern).match(value):
                matched = True
    return matched


def matches_trigger(trigger: dict[str, Any], ref_type: str, ref_name: str) -> bool:
    """Return True if the ref matches the trigger's branch or tag patterns."""
    if ref_type == "branch":
        patterns = trigger.get("branches") or []
    elif ref_type == "tag":
        patterns = trigger.get("tags") or []
    else:
        return False
    return matches_patterns(ref_name, patterns)


def format_json_path(path: Any) -> str:
    parts = ["$"]
    for item in path:
        if isinstance(item, int):
            parts.append(f"[{item}]")
        else:
            parts.append(f".{item}")
    return "".join(parts)


def validate_config(config: Any, schema: dict[str, Any]) -> None:
    """Validate config against the JSON Schema, raising ConfigError with details."""
    validator = Draft202012Validator(schema)
    errors = sorted(
        validator.iter_errors(config),
        key=lambda err: [str(p) for p in err.absolute_path],
    )
    if errors:
        lines = ["Config failed JSON Schema validation:"]
        for err in errors:
            lines.append(f"  - {format_json_path(err.absolute_path)}: {err.message}")
        raise ConfigError("\n".join(lines))


def normalize_repo_segment(segment: str) -> str:
    return re.sub(r"[^a-z0-9._-]+", "-", segment.lower())


def stringify_build_arg(value: str | int | float | bool) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def substitute_placeholders(
    value: str,
    *,
    image_version: str,
    commit_sha: str,
    ref_name: str,
) -> str:
    return (
        value.replace("@@IMAGE_VERSION@@", image_version)
        .replace("@@COMMIT_SHA@@", commit_sha)
        .replace("@@REF_NAME@@", ref_name)
    )


def resolve_dockerfile(context: str, explicit_dockerfile: str | None) -> str:
    if explicit_dockerfile:
        return explicit_dockerfile
    stripped = context.rstrip("/")
    if stripped in ("", "."):
        return "Dockerfile"
    return f"{stripped}/Dockerfile"


def resolve_artifact_download_path(context: str, artifact_path: str) -> str:
    if not artifact_path:
        return context
    joined = posixpath.join(context, artifact_path)
    return posixpath.normpath(joined)


def load_config(config_json: str, config_file: str) -> Any:
    has_inline = bool(config_json.strip())
    has_file = bool(config_file.strip())

    if has_inline and has_file:
        raise ConfigError("Provide either 'config' or 'config-file', not both.")
    if not has_inline and not has_file:
        raise ConfigError("Either 'config' or 'config-file' must be provided.")

    if has_inline:
        raw_text = config_json
        source_desc = "inline config input"
    else:
        path = Path(config_file)
        if not path.is_file():
            raise ConfigError(f"Config file not found: {config_file}")
        raw_text = path.read_text(encoding="utf-8")
        source_desc = f"config file '{config_file}'"

    try:
        return json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Invalid JSON in {source_desc}: {exc}") from exc


def build_plan(
    config: dict[str, Any],
    *,
    schema: dict[str, Any],
    repository: str,
    ref_type: str,
    ref_name: str,
    commit_sha: str,
) -> dict[str, Any]:
    """Validate config and compute the complete execution plan."""
    validate_config(config, schema)

    if "/" not in repository:
        raise ConfigError(f"Invalid repository format (expected owner/repo): {repository}")
    if ref_type not in ("branch", "tag"):
        raise ConfigError(f"Unsupported ref_type '{ref_type}' (expected 'branch' or 'tag').")
    if not ref_name:
        raise ConfigError("ref_name must not be empty.")
    if not commit_sha:
        raise ConfigError("commit_sha must not be empty.")

    owner, repo = repository.split("/", 1)
    project_name = config.get("project") or repo
    if not PROJECT_NAME_RE.match(project_name):
        raise ConfigError(f"Resolved project name is invalid: {project_name}")

    registry_host = config.get("registry", DEFAULT_REGISTRY)

    deployment = config.get("deployment") or {}
    deployment_repository = deployment.get("repository", DEFAULT_DEPLOYMENT_REPOSITORY)
    deployment_source_root = deployment.get("source_root", DEFAULT_SOURCE_ROOT)
    deployment_target_root = deployment.get("target_root", DEFAULT_TARGET_ROOT)
    compose_file = deployment.get("compose_file", DEFAULT_COMPOSE_FILE)
    text_extensions = deployment.get("text_extensions", DEFAULT_TEXT_EXTENSIONS)

    release_cfg = config.get("release") or {}
    release_strategy = release_cfg.get("strategy", "promote")
    release_trigger = (
        release_cfg["trigger"] if "trigger" in release_cfg else DEFAULT_RELEASE_TRIGGER
    )

    image_version = ref_name if ref_type == "tag" else commit_sha

    environments = config["environments"]
    dev_deployments: list[dict[str, str]] = []

    if "dev" in environments:
        dev_cfg = environments["dev"]
        dev_enabled = dev_cfg.get("enabled", True)
        dev_trigger = dev_cfg["trigger"] if "trigger" in dev_cfg else DEFAULT_DEV_TRIGGER
        if dev_enabled and matches_trigger(dev_trigger, ref_type, ref_name):
            dev_deployments.append(
                {
                    "name": "dev",
                    "url": dev_cfg.get("url", ""),
                    "source_dir": dev_cfg.get("source_dir", "dev"),
                }
            )

    for env_name, env_cfg in (environments.get("devs") or {}).items():
        if env_cfg.get("enabled", True) and matches_trigger(env_cfg["trigger"], ref_type, ref_name):
            dev_deployments.append(
                {
                    "name": env_name,
                    "url": env_cfg.get("url", ""),
                    "source_dir": env_cfg.get("source_dir", env_name),
                }
            )

    staging_cfg = environments.get("staging")
    staging_enabled = staging_cfg is not None and staging_cfg.get("enabled", True)
    staging_url = (staging_cfg or {}).get("url", "")
    staging_source_dir = (staging_cfg or {}).get("source_dir", "staging")

    prod_cfg = environments.get("prod")
    prod_enabled = prod_cfg is not None and prod_cfg.get("enabled", True)
    prod_url = (prod_cfg or {}).get("url", "")
    prod_source_dir = (prod_cfg or {}).get("source_dir", "prod")

    release_matched = (staging_enabled or prod_enabled) and matches_trigger(
        release_trigger, ref_type, ref_name
    )
    run_staging = release_matched and staging_enabled
    run_prod = release_matched and prod_enabled

    has_dev = len(dev_deployments) > 0
    has_release = run_staging or run_prod

    if not has_dev and not has_release:
        run_build = False
        run_promote = False
    elif has_dev:
        # Dev environments always rebuild; if release also matched this ref, it reuses the built image.
        run_build = True
        run_promote = False
    else:
        if ref_type == "tag" and release_strategy == "promote":
            run_build = False
            run_promote = True
        else:
            run_build = True
            run_promote = False

    if (run_build or run_promote) and not DOCKER_TAG_RE.match(image_version):
        raise ConfigError(
            f"Resolved image version '{image_version}' is not a valid Docker tag."
        )

    norm_owner = normalize_repo_segment(owner)
    norm_repo = normalize_repo_segment(repo)
    global_build_args = config.get("build_args") or {}

    build_matrix: list[dict[str, Any]] = []
    image_repositories: list[str] = []
    seen_repositories: set[str] = set()

    for img in config["images"]:
        context = img.get("context", ".")
        dockerfile = resolve_dockerfile(context, img.get("dockerfile"))
        suffix = img.get("suffix", "")
        target = img.get("target", "")

        artifact = img.get("artifact") or {}
        artifact_name = artifact.get("name", "")
        artifact_path = artifact.get("path", "")
        artifact_download_path = (
            resolve_artifact_download_path(context, artifact_path) if artifact_name else ""
        )

        merged_raw_args = {**global_build_args, **(img.get("build_args") or {})}
        resolved_build_args = {
            key: substitute_placeholders(
                stringify_build_arg(val),
                image_version=image_version,
                commit_sha=commit_sha,
                ref_name=ref_name,
            )
            for key, val in merged_raw_args.items()
        }

        image_repository = f"{registry_host}/{norm_owner}/{norm_repo}{suffix}"
        if image_repository in seen_repositories:
            raise ConfigError(
                f"Duplicate image repository '{image_repository}'. Ensure every image has a unique suffix."
            )
        seen_repositories.add(image_repository)

        image_reference = f"{image_repository}:{image_version}"
        image_repositories.append(image_repository)
        build_matrix.append(
            {
                "context": context,
                "dockerfile": dockerfile,
                "target": target,
                "build_args": resolved_build_args,
                "artifact_name": artifact_name,
                "artifact_path": artifact_path,
                "artifact_download_path": artifact_download_path,
                "image_repository": image_repository,
                "image_reference": image_reference,
            }
        )

    return {
        "project_name": project_name,
        "registry_host": registry_host,
        "deployment_repository": deployment_repository,
        "deployment_source_root": deployment_source_root,
        "deployment_target_root": deployment_target_root,
        "compose_file": compose_file,
        "text_extensions": ",".join(text_extensions),
        "source_repository": repository,
        "source_ref": commit_sha,
        "commit_sha": commit_sha,
        "ref_type": ref_type,
        "ref_name": ref_name,
        "release_strategy": release_strategy,
        "image_version": image_version,
        "image_repositories": image_repositories,
        "build_matrix": build_matrix,
        "run_build": run_build,
        "run_promote": run_promote,
        "run_dev_deployments": has_dev,
        "dev_deployments": dev_deployments,
        "run_staging": run_staging,
        "staging_url": staging_url,
        "staging_source_dir": staging_source_dir,
        "run_prod": run_prod,
        "prod_url": prod_url,
        "prod_source_dir": prod_source_dir,
    }


def plan_to_github_outputs(plan: dict[str, Any]) -> dict[str, str]:
    """Serialize a plan dictionary into flat string key/value pairs for GITHUB_OUTPUT."""
    dev_deployments = plan["dev_deployments"]
    dev_matrix = dev_deployments if dev_deployments else NOOP_DEV_MATRIX
    compact = lambda obj: json.dumps(obj, separators=(",", ":"))
    bool_str = lambda val: "true" if val else "false"

    return {
        "project_name": plan["project_name"],
        "registry_host": plan["registry_host"],
        "deployment_repository": plan["deployment_repository"],
        "deployment_source_root": plan["deployment_source_root"],
        "deployment_target_root": plan["deployment_target_root"],
        "compose_file": plan["compose_file"],
        "text_extensions": plan["text_extensions"],
        "source_repository": plan["source_repository"],
        "source_ref": plan["source_ref"],
        "commit_sha": plan["commit_sha"],
        "image_version": plan["image_version"],
        "image_repositories_json": compact(plan["image_repositories"]),
        "build_matrix_json": compact(plan["build_matrix"]),
        "run_build": bool_str(plan["run_build"]),
        "run_promote": bool_str(plan["run_promote"]),
        "run_dev_deployments": bool_str(plan["run_dev_deployments"]),
        "dev_deployments_json": compact(dev_deployments),
        "dev_deployments_matrix_json": compact(dev_matrix),
        "run_staging": bool_str(plan["run_staging"]),
        "staging_url": plan["staging_url"],
        "staging_source_dir": plan["staging_source_dir"],
        "run_prod": bool_str(plan["run_prod"]),
        "prod_url": plan["prod_url"],
        "prod_source_dir": plan["prod_source_dir"],
    }


def write_github_outputs(outputs: dict[str, str], output_path: Path) -> None:
    with output_path.open("a", encoding="utf-8") as handle:
        for key, value in outputs.items():
            if "\n" in value or "\r" in value:
                raise ConfigError(f"Output '{key}' unexpectedly contains a newline.")
            handle.write(f"{key}={value}\n")


def format_step_summary(plan: dict[str, Any]) -> str:
    dev_names = ", ".join(env["name"] for env in plan["dev_deployments"]) or "none"
    if plan["run_build"]:
        image_action = f"build (`{plan['image_version']}`)"
    elif plan["run_promote"]:
        image_action = f"promote (`{plan['commit_sha'][:12]}` -> `{plan['image_version']}`)"
    else:
        image_action = "none (no environments matched)"

    lines = [
        "### Release Plan",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| Project | `{plan['project_name']}` |",
        f"| Trigger | `{plan['ref_type']}` `{plan['ref_name']}` (`{plan['commit_sha'][:12]}`) |",
        f"| Image action | {image_action} |",
        f"| Release strategy | `{plan['release_strategy']}` |",
        f"| Dev deployments | {dev_names} |",
        f"| Staging | `{'yes' if plan['run_staging'] else 'no'}` |",
        f"| Prod | `{'yes' if plan['run_prod'] else 'no'}` |",
        "",
    ]
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    default_schema = Path(__file__).resolve().parents[2] / "schemas" / "release-config.schema.json"
    parser = argparse.ArgumentParser(description="Validate release config and compute job plan.")
    parser.add_argument("--schema", default=str(default_schema), help="Path to JSON Schema file.")
    parser.add_argument("--config-json", default=os.environ.get("INPUT_CONFIG", ""))
    parser.add_argument("--config-file", default=os.environ.get("INPUT_CONFIG_FILE", ""))
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--ref-type", default=os.environ.get("GITHUB_REF_TYPE", ""))
    parser.add_argument("--ref-name", default=os.environ.get("GITHUB_REF_NAME", ""))
    parser.add_argument("--commit-sha", default=os.environ.get("GITHUB_SHA", ""))
    parser.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT", ""))
    parser.add_argument("--step-summary", default=os.environ.get("GITHUB_STEP_SUMMARY", ""))
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        schema_path = Path(args.schema)
        if not schema_path.is_file():
            raise ConfigError(f"Schema file not found: {schema_path}")
        schema = json.loads(schema_path.read_text(encoding="utf-8"))

        config = load_config(args.config_json, args.config_file)
        plan = build_plan(
            config,
            schema=schema,
            repository=args.repository,
            ref_type=args.ref_type,
            ref_name=args.ref_name,
            commit_sha=args.commit_sha,
        )
        outputs = plan_to_github_outputs(plan)

        if args.github_output:
            write_github_outputs(outputs, Path(args.github_output))

        summary = format_step_summary(plan)
        if args.step_summary:
            with Path(args.step_summary).open("a", encoding="utf-8") as handle:
                handle.write(summary)

        print(json.dumps(plan, indent=2))
        return 0
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
