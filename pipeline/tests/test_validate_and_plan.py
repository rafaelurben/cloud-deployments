#!/usr/bin/env python3
"""Unit tests for schemas/release-config.schema.json and pipeline/scripts/validate-and-plan.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = ROOT / "schemas" / "release-config.schema.json"
SCRIPT_PATH = ROOT / "pipeline" / "scripts" / "validate-and-plan.py"

spec = importlib.util.spec_from_file_location("validate_and_plan", SCRIPT_PATH)
assert spec and spec.loader
vp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vp)

SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
SHA = "368b8729e899b781f280afbb98e7241620601976"


def minimal_config(**overrides):
    cfg = {
        "images": [{"context": "./backend", "suffix": "-backend"}],
        "environments": {
            "dev": {"url": "https://dev.example.com"},
            "staging": {"url": "https://staging.example.com"},
            "prod": {"url": "https://app.example.com"},
        },
    }
    cfg.update(overrides)
    return cfg


class TestGlobMatching(unittest.TestCase):
    def test_single_and_double_star(self):
        self.assertTrue(vp.matches_patterns("feature/foo", ["feature/*"]))
        self.assertFalse(vp.matches_patterns("feature/foo/bar", ["feature/*"]))
        self.assertTrue(vp.matches_patterns("feature/foo/bar", ["feature/**"]))
        self.assertTrue(vp.matches_patterns("v1.2.3", ["v*"]))

    def test_negation_patterns(self):
        patterns = ["v*", "!v*-*"]
        self.assertTrue(vp.matches_patterns("v1.2.3", patterns))
        self.assertFalse(vp.matches_patterns("v1.2.3-rc1", patterns))

        # Re-include after negation
        patterns_with_reinclude = ["v*", "!v*-*", "v*-rc*"]
        self.assertTrue(vp.matches_patterns("v1.2.3-rc1", patterns_with_reinclude))
        self.assertFalse(vp.matches_patterns("v1.2.3-alpha1", patterns_with_reinclude))


class TestSchemaValidation(unittest.TestCase):
    def test_minimal_valid_config_defaults(self):
        plan = vp.build_plan(
            minimal_config(),
            schema=SCHEMA,
            repository="RafaelUrben/My_App",
            ref_type="branch",
            ref_name="main",
            commit_sha=SHA,
        )
        self.assertEqual(plan["project_name"], "My_App")
        self.assertEqual(plan["registry_host"], "registry.cloud.rafaelurben.ch")
        self.assertEqual(plan["deployment_repository"], "rafaelurben/cloud-deployments")
        self.assertEqual(plan["deployment_source_root"], "deploy")
        self.assertEqual(plan["deployment_target_root"], "projects")
        self.assertEqual(plan["compose_file"], "docker-compose.yml")
        self.assertEqual(plan["image_version"], SHA)
        self.assertEqual(
            plan["build_matrix"][0]["dockerfile"],
            "./backend/Dockerfile",
        )
        self.assertEqual(
            plan["image_repositories"],
            ["registry.cloud.rafaelurben.ch/rafaelurben/my_app-backend"],
        )

    def test_rejects_protocol_in_registry(self):
        with self.assertRaises(vp.ConfigError):
            vp.build_plan(
                minimal_config(registry="https://registry.example.com"),
                schema=SCHEMA,
                repository="org/app",
                ref_type="branch",
                ref_name="main",
                commit_sha=SHA,
            )

    def test_rejects_unknown_property(self):
        with self.assertRaises(vp.ConfigError):
            vp.build_plan(
                minimal_config(unknown_key="oops"),
                schema=SCHEMA,
                repository="org/app",
                ref_type="branch",
                ref_name="main",
                commit_sha=SHA,
            )

    def test_rejects_reserved_devs_name(self):
        cfg = minimal_config(
            environments={
                "devs": {
                    "staging": {"trigger": {"branches": ["staging"]}},
                }
            }
        )
        with self.assertRaises(vp.ConfigError):
            vp.build_plan(
                cfg,
                schema=SCHEMA,
                repository="org/app",
                ref_type="branch",
                ref_name="staging",
                commit_sha=SHA,
            )

    def test_rejects_devs_without_trigger_patterns(self):
        cfg = minimal_config(
            environments={
                "devs": {
                    "preview": {"trigger": {"branches": [], "tags": []}},
                }
            }
        )
        with self.assertRaises(vp.ConfigError):
            vp.build_plan(
                cfg,
                schema=SCHEMA,
                repository="org/app",
                ref_type="branch",
                ref_name="main",
                commit_sha=SHA,
            )

    def test_rejects_duplicate_image_repositories(self):
        cfg = minimal_config(
            images=[
                {"context": "./a", "suffix": "-api"},
                {"context": "./b", "suffix": "-api"},
            ]
        )
        with self.assertRaises(vp.ConfigError) as ctx:
            vp.build_plan(
                cfg,
                schema=SCHEMA,
                repository="org/app",
                ref_type="branch",
                ref_name="main",
                commit_sha=SHA,
            )
        self.assertIn("Duplicate image repository", str(ctx.exception))

    def test_rejects_path_traversal(self):
        cfg = minimal_config(images=[{"context": "../outside"}])
        with self.assertRaises(vp.ConfigError):
            vp.build_plan(
                cfg,
                schema=SCHEMA,
                repository="org/app",
                ref_type="branch",
                ref_name="main",
                commit_sha=SHA,
            )


class TestPlanningLogic(unittest.TestCase):
    def test_main_branch_builds_and_deploys_dev_only(self):
        plan = vp.build_plan(
            minimal_config(),
            schema=SCHEMA,
            repository="org/app",
            ref_type="branch",
            ref_name="main",
            commit_sha=SHA,
        )
        self.assertTrue(plan["run_build"])
        self.assertFalse(plan["run_promote"])
        self.assertTrue(plan["run_dev_deployments"])
        self.assertEqual(
            plan["dev_deployments"],
            [{"name": "dev", "url": "https://dev.example.com", "source_dir": "dev"}],
        )
        self.assertFalse(plan["run_staging"])
        self.assertFalse(plan["run_prod"])

    def test_tag_promote_strategy(self):
        plan = vp.build_plan(
            minimal_config(),
            schema=SCHEMA,
            repository="org/app",
            ref_type="tag",
            ref_name="v1.2.0",
            commit_sha=SHA,
        )
        self.assertFalse(plan["run_build"])
        self.assertTrue(plan["run_promote"])
        self.assertEqual(plan["image_version"], "v1.2.0")
        self.assertFalse(plan["run_dev_deployments"])
        self.assertTrue(plan["run_staging"])
        self.assertTrue(plan["run_prod"])

    def test_tag_rebuild_strategy_and_build_args_placeholders(self):
        cfg = minimal_config(
            release={"strategy": "rebuild"},
            build_args={
                "APP_VERSION": "@@IMAGE_VERSION@@",
                "COMMIT": "@@COMMIT_SHA@@",
                "REF": "@@REF_NAME@@",
                "FEATURE_FLAG": True,
            },
            images=[
                {
                    "context": ".",
                    "build_args": {"FEATURE_FLAG": False, "CUSTOM": "ver-@@IMAGE_VERSION@@"},
                    "artifact": {"name": "web-dist", "path": "dist"},
                }
            ],
        )
        plan = vp.build_plan(
            cfg,
            schema=SCHEMA,
            repository="org/app",
            ref_type="tag",
            ref_name="v2.0.0",
            commit_sha=SHA,
        )
        self.assertTrue(plan["run_build"])
        self.assertFalse(plan["run_promote"])
        self.assertTrue(plan["run_staging"])
        self.assertTrue(plan["run_prod"])
        img = plan["build_matrix"][0]
        self.assertEqual(img["dockerfile"], "Dockerfile")
        self.assertEqual(img["artifact_download_path"], "dist")
        self.assertEqual(
            img["build_args"],
            {
                "APP_VERSION": "v2.0.0",
                "COMMIT": SHA,
                "REF": "v2.0.0",
                "FEATURE_FLAG": "false",
                "CUSTOM": "ver-v2.0.0",
            },
        )

    def test_opt_in_environments_without_staging(self):
        cfg = minimal_config(
            environments={
                "dev": {"url": "https://dev.example.com"},
                "prod": {"url": "https://app.example.com"},
            }
        )
        plan = vp.build_plan(
            cfg,
            schema=SCHEMA,
            repository="org/app",
            ref_type="tag",
            ref_name="v1.0.0",
            commit_sha=SHA,
        )
        self.assertTrue(plan["run_promote"])
        self.assertFalse(plan["run_staging"])
        self.assertTrue(plan["run_prod"])

    def test_custom_devs_branch_and_tag_triggers(self):
        cfg = minimal_config(
            release={"strategy": "promote"},
            environments={
                "dev": {"url": "https://dev.example.com"},
                "devs": {
                    "next": {
                        "url": "https://next.example.com",
                        "source_dir": "dev-shared",
                        "trigger": {"branches": ["next", "feat/*"], "tags": ["beta-*"]},
                    },
                    "qa": {
                        "trigger": {"branches": ["feat/*"]},
                    },
                },
                "staging": {"url": "https://staging.example.com"},
            },
        )
        # Branch matching two custom dev environments
        branch_plan = vp.build_plan(
            cfg,
            schema=SCHEMA,
            repository="org/app",
            ref_type="branch",
            ref_name="feat/login",
            commit_sha=SHA,
        )
        self.assertTrue(branch_plan["run_build"])
        self.assertFalse(branch_plan["run_promote"])
        self.assertEqual(branch_plan["image_version"], SHA)
        self.assertEqual(
            branch_plan["dev_deployments"],
            [
                {"name": "next", "url": "https://next.example.com", "source_dir": "dev-shared"},
                {"name": "qa", "url": "", "source_dir": "qa"},
            ],
        )

        # Tag matching custom dev env always rebuilds and uses tag name as image_version
        tag_plan = vp.build_plan(
            cfg,
            schema=SCHEMA,
            repository="org/app",
            ref_type="tag",
            ref_name="beta-1",
            commit_sha=SHA,
        )
        self.assertTrue(tag_plan["run_build"])
        self.assertFalse(tag_plan["run_promote"])
        self.assertEqual(tag_plan["image_version"], "beta-1")
        self.assertEqual(
            tag_plan["dev_deployments"],
            [{"name": "next", "url": "https://next.example.com", "source_dir": "dev-shared"}],
        )
        self.assertFalse(tag_plan["run_staging"])

    def test_overlap_between_devs_and_release_rebuilds_once(self):
        cfg = minimal_config(
            release={"strategy": "promote", "trigger": {"tags": ["v*"]}},
            environments={
                "devs": {
                    "canary": {"trigger": {"tags": ["v*"]}},
                },
                "staging": {"url": "https://staging.example.com"},
                "prod": {"url": "https://app.example.com"},
            },
        )
        plan = vp.build_plan(
            cfg,
            schema=SCHEMA,
            repository="org/app",
            ref_type="tag",
            ref_name="v3.0.0",
            commit_sha=SHA,
        )
        self.assertTrue(plan["run_build"])
        self.assertFalse(plan["run_promote"])
        self.assertEqual(plan["image_version"], "v3.0.0")
        self.assertTrue(plan["run_dev_deployments"])
        self.assertTrue(plan["run_staging"])
        self.assertTrue(plan["run_prod"])

    def test_release_branch_trigger_builds_with_sha(self):
        cfg = minimal_config(
            release={"strategy": "promote", "trigger": {"branches": ["release"]}},
            environments={"prod": {"url": "https://app.example.com"}},
        )
        plan = vp.build_plan(
            cfg,
            schema=SCHEMA,
            repository="org/app",
            ref_type="branch",
            ref_name="release",
            commit_sha=SHA,
        )
        self.assertTrue(plan["run_build"])
        self.assertFalse(plan["run_promote"])
        self.assertEqual(plan["image_version"], SHA)
        self.assertTrue(plan["run_prod"])

    def test_unmatched_ref_is_clean_noop(self):
        plan = vp.build_plan(
            minimal_config(),
            schema=SCHEMA,
            repository="org/app",
            ref_type="branch",
            ref_name="unconfigured-branch",
            commit_sha=SHA,
        )
        self.assertFalse(plan["run_build"])
        self.assertFalse(plan["run_promote"])
        self.assertFalse(plan["run_dev_deployments"])
        self.assertFalse(plan["run_staging"])
        self.assertFalse(plan["run_prod"])
        outputs = vp.plan_to_github_outputs(plan)
        self.assertEqual(outputs["dev_deployments_json"], "[]")
        self.assertEqual(len(json.loads(outputs["dev_deployments_matrix_json"])), 1)

    def test_invalid_docker_tag_rejected_when_matched(self):
        cfg = minimal_config(
            release={"trigger": {"tags": ["release/**"]}},
            environments={"prod": {}},
        )
        with self.assertRaises(vp.ConfigError):
            vp.build_plan(
                cfg,
                schema=SCHEMA,
                repository="org/app",
                ref_type="tag",
                ref_name="release/v1",
                commit_sha=SHA,
            )


class TestConfigLoadingAndCli(unittest.TestCase):
    def test_config_exclusivity_errors(self):
        with self.assertRaises(vp.ConfigError):
            vp.load_config("", "")
        with self.assertRaises(vp.ConfigError):
            vp.load_config("{}", "deploy/release.json")

    def test_cli_with_config_file_and_outputs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            cfg_file = tmp / "release.json"
            out_file = tmp / "github_output"
            summary_file = tmp / "summary.md"
            cfg_file.write_text(json.dumps(minimal_config()), encoding="utf-8")

            exit_code = vp.main(
                [
                    "--schema",
                    str(SCHEMA_PATH),
                    "--config-file",
                    str(cfg_file),
                    "--repository",
                    "rafaelurben/demo",
                    "--ref-type",
                    "branch",
                    "--ref-name",
                    "main",
                    "--commit-sha",
                    SHA,
                    "--github-output",
                    str(out_file),
                    "--step-summary",
                    str(summary_file),
                ]
            )
            self.assertEqual(exit_code, 0)
            out_text = out_file.read_text(encoding="utf-8")
            self.assertIn("project_name=demo\n", out_text)
            self.assertIn("run_build=true\n", out_text)
            self.assertIn("run_dev_deployments=true\n", out_text)
            self.assertIn("### Release Plan", summary_file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
