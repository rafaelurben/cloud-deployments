#!/usr/bin/env python3
import json
from pathlib import Path
import sys
import yaml

root = Path(__file__).resolve().parents[2]
workflow_dir = root / ".github" / "workflows"
schema_path = root / "schemas" / "release-config.schema.json"

for workflow in sorted(workflow_dir.glob("*.yml")):
    try:
        with workflow.open("r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
    except Exception as exc:
        print(f"Invalid workflow YAML: {workflow}: {exc}", file=sys.stderr)
        sys.exit(1)

    if workflow.name == "release.yml":
        jobs = data.get("jobs", {})
        if "validate_plan" not in jobs:
            print("release.yml must define a 'validate_plan' job", file=sys.stderr)
            sys.exit(1)
        for job_name, job_body in jobs.items():
            if job_name == "validate_plan":
                continue
            serialized = yaml.safe_dump(job_body)
            if "github." in serialized:
                print(
                    f"Downstream job '{job_name}' in release.yml must not reference 'github.*' directly",
                    file=sys.stderr,
                )
                sys.exit(1)

try:
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
except Exception as exc:
    print(f"Invalid JSON Schema file {schema_path}: {exc}", file=sys.stderr)
    sys.exit(1)

try:
    from jsonschema import Draft202012Validator

    Draft202012Validator.check_schema(schema)
except ModuleNotFoundError:
    pass
except Exception as exc:
    print(f"JSON Schema meta-validation failed: {exc}", file=sys.stderr)
    sys.exit(1)

print("Workflow YAML and schema validation passed")
