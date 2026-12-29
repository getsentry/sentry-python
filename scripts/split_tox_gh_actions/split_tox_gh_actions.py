"""Split Tox to GitHub Actions

This is a small script to split a tox.ini config file into multiple GitHub actions configuration files.
This way each group of frameworks defined in tox.ini will get its own GitHub actions configuration file
which allows them to be run in parallel in GitHub actions.

This will generate/update several configuration files, that need to be committed to Git afterwards.
Whenever tox.ini is changed, this script needs to be run.

Usage:
    python split_tox_gh_actions.py [--fail-on-changes]

If the parameter `--fail-on-changes` is set, the script will raise a RuntimeError in case the generated
files have been changed by the scripts execution. This is used in CI to check if the generated files
represent the current tox.ini file. (And if not the CI run fails.)
"""

import configparser
import hashlib
import json
import re
import sys
from collections import defaultdict
from collections.abc import Iterable
from functools import reduce
from pathlib import Path
from typing import TypedDict

from jinja2 import Environment, FileSystemLoader

TOXENV_REGEX = re.compile(
    r"""
    {?(?P<py_versions>(py\d+\.\d+t?,?)+)}?
    -(?P<framework>[a-z](?:[a-z_]|-(?!v{?\d))*[a-z0-9])
    (?:-(
        (v{?(?P<framework_versions>[0-9.]+[0-9a-z,.]*}?))
    ))?
""",
    re.VERBOSE,
)

OUT_DIR = Path(__file__).resolve().parent.parent.parent / ".github" / "workflows"
TOX_FILE = Path(__file__).resolve().parent.parent.parent / "tox.ini"
TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"

FRAMEWORKS_NEEDING_POSTGRES = {
    "django",
    "asyncpg",
}

FRAMEWORKS_NEEDING_MYSQL = {
    "aiomysql",
}

FRAMEWORKS_NEEDING_REDIS = {
    "celery",
}

FRAMEWORKS_NEEDING_CLICKHOUSE = {
    "clickhouse_driver",
}

FRAMEWORKS_NEEDING_ES = {
    "elasticsearch",
}

FRAMEWORKS_NEEDING_DOCKER = {
    "aws_lambda",
}

FRAMEWORKS_NEEDING_JAVA = {
    "spark",
}

# Frameworks grouped here will be tested together to not hog all GitHub runners.
# If you add or remove a group, make sure to git rm the generated YAML file as
# well.
GROUPS = {
    "Common": [
        "common",
    ],
    "MCP": [
        "mcp",
        "fastmcp",
    ],
    "Agents": [
        "openai_agents",
        "pydantic_ai",
    ],
    "AI Workflow": [
        "langchain-base",
        "langchain-notiktoken",
        "langgraph",
    ],
    "AI": [
        "anthropic",
        "cohere",
        "google_genai",
        "huggingface_hub",
        "litellm",
        "mistral",
        "openai-base",
        "openai-notiktoken",
        "typesafe",
    ],
    "Cloud": [
        "aws_lambda",
        "boto3",
        "chalice",
        "cloud_resource_context",
        "gcp",
    ],
    "DBs": [
        "aiomysql",
        "asyncpg",
        "clickhouse_driver",
        "elasticsearch",
        "pymongo",
        "redis",
        "redis_py_cluster_legacy",
        "sqlalchemy",
    ],
    "Flags": [
        "launchdarkly",
        "openfeature",
        "statsig",
        "unleash",
    ],
    "Gevent": [
        "gevent",
    ],
    "GraphQL": [
        "ariadne",
        "gql",
        "graphene",
        "strawberry",
    ],
    "Network": [
        "grpc",
        "httpx0",
        "httpx2",
        "pyreqwest",
        "requests",
    ],
    "Tasks": [
        "apscheduler",
        "arq",
        "beam",
        "celery",
        "dramatiq",
        "huey",
        "ray",
        "rq",
        "spark",
    ],
    "Web 1": [
        "django",
    ],
    "Web 2": [
        "flask",
        "starlette",
        "fastapi",
    ],
    "Web 3": [
        "aiohttp",
        "asgi",
        "bottle",
        "falcon",
        "litestar",
        "pyramid",
        "quart",
        "sanic",
        "starlite",
        "tornado",
    ],
    "Misc": [
        "loguru",
        "otlp",
        "pure_eval",
        "pytorch",
        "trytond_wsgi",
        "typer",
        "shadowed_module",
    ],
}


ENV = Environment(
    loader=FileSystemLoader(TEMPLATE_DIR),
)


class ToxEnv(TypedDict):
    env: str
    python: str
    services: list[str]


def main(fail_on_changes: bool) -> None:
    """Create one CI workflow for each framework defined in tox.ini."""
    old_hash = None
    if fail_on_changes:
        old_hash = get_files_hash()

    print("Parsing tox.ini...")
    tox_envs = parse_tox()

    if fail_on_changes:
        print("Checking if all frameworks belong in a group...")
        missing_frameworks = find_frameworks_missing_from_groups(tox_envs)
        if missing_frameworks:
            raise RuntimeError(
                "Please add the following frameworks to the corresponding group "
                "in `GROUPS` in `scripts/split_tox_gh_actions/split_tox_gh_actions.py: "
                + ", ".join(missing_frameworks)
            )

    print("Rendering templates...")
    for group, frameworks in GROUPS.items():
        contents = render_template(group, frameworks)
        filename = write_file(contents, group)
        print(f"Created {filename}")

    group_envs = {
        group.lower().replace(" ", "_"): sorted(
            [env for framework in frameworks for env in tox_envs[framework]],
            key=_python_version_key,
        )
        for group, frameworks in GROUPS.items()
    }
    tox_envs_file = Path(__file__).resolve().parent / "tox_envs.json"
    with open(tox_envs_file, "w") as file:
        file.write(json.dumps(group_envs, indent=2) + "\n")
    print(f"Created {tox_envs_file}")

    orchestrator = render_orchestrator()
    orchestrator_file = write_orchestrator(orchestrator)
    print(f"Created {orchestrator_file}")

    if fail_on_changes:
        new_hash = get_files_hash()

        if old_hash != new_hash:
            raise RuntimeError(
                "The generated configuration files have changed. This means that either `tox.ini` "
                "or one of the constants in `split_tox_gh_actions.py` has changed "
                "but the changes have not been propagated to the GitHub actions config files. "
                "Please run `python scripts/split_tox_gh_actions/split_tox_gh_actions.py` "
                "locally and commit the changes of the generated files to continue. "
            )

    print("All done. Have a nice day!")


def parse_tox() -> dict[str, list[ToxEnv]]:
    config = configparser.ConfigParser()
    config.read(TOX_FILE)
    lines = [
        line
        for line in config["tox"]["envlist"].split("\n")
        if line.strip() and not line.strip().startswith("#")
    ]

    tox_envs: defaultdict[str, list[ToxEnv]] = defaultdict(list)

    parsed_correctly = True

    for line in lines:
        # normalize lines
        line = line.strip().lower()

        try:
            # parse tox environment definition
            parsed = TOXENV_REGEX.match(line)
            if not parsed:
                print(f"ERROR reading line {line}")
                raise ValueError("Failed to parse tox environment definition")

            groups = parsed.groupdict()
            raw_python_versions = groups["py_versions"]
            framework = groups["framework"]

            # The -latest env is an alias for the highest version of the
            # same framework, so it doesn't need its own job.
            if line.endswith("-latest"):
                continue

            services = []
            if framework in FRAMEWORKS_NEEDING_CLICKHOUSE:
                services.append("clickhouse")
            if framework in FRAMEWORKS_NEEDING_DOCKER:
                services.append("docker")
            if framework in FRAMEWORKS_NEEDING_ES:
                services.append("es")
            if framework in FRAMEWORKS_NEEDING_JAVA:
                services.append("java")
            if framework in FRAMEWORKS_NEEDING_MYSQL:
                services.append("mysql")
            if framework in FRAMEWORKS_NEEDING_POSTGRES:
                services.append("postgres")
            if framework in FRAMEWORKS_NEEDING_REDIS:
                services.append("redis")

            _, _, env_suffix = line.partition("-")
            tox_envs[framework] += [
                {
                    "env": f"{py_version}-{env_suffix}",
                    "python": py_version.removeprefix("py"),
                    "services": services,
                }
                for py_version in raw_python_versions.split(",")
            ]

        except Exception:
            print(f"ERROR reading line {line}")
            parsed_correctly = False

    if not parsed_correctly:
        raise RuntimeError("Failed to parse tox.ini")

    return tox_envs


def find_frameworks_missing_from_groups(
    tox_envs: dict[str, list[ToxEnv]],
) -> set[str]:
    frameworks_in_a_group = _union(GROUPS.values())
    all_frameworks = set(tox_envs)
    return all_frameworks - frameworks_in_a_group


def _python_version_key(tox_env: ToxEnv) -> tuple[int, int, bool]:
    major, minor = tox_env["python"].rstrip("t").split(".")
    return int(major), int(minor), tox_env["python"].endswith("t")


def get_files_hash() -> str:
    """Calculate a hash of all the generated configuration files"""
    hasher = hashlib.md5()
    files = sorted(OUT_DIR.glob("test-integrations-*.yml"))
    files.append(OUT_DIR / "test.yml")
    files.append(Path(__file__).resolve().parent / "tox_envs.json")
    for file in files:
        with open(file, "rb") as f:
            buf = f.read()
            hasher.update(buf)

    return hasher.hexdigest()


def _union(seq: Iterable[list[str]]) -> set[str]:
    return reduce(lambda x, y: set(x) | set(y), seq, set())


def render_template(group: str, frameworks: list[str]) -> str:
    template = ENV.get_template("base.jinja")

    context = {
        "group": group,
        "shards": {
            "integrations": {"test-path": "tests/integrations"},
            "tracing": {"test-path": "tests/tracing"},
            "rest": {
                "test-path": "tests",
                "pytest-args": "--ignore=tests/integrations --ignore=tests/tracing",
            },
        }
        if group == "Common"
        else {},
        "needs_clickhouse": bool(set(frameworks) & FRAMEWORKS_NEEDING_CLICKHOUSE),
        "needs_es": bool(set(frameworks) & FRAMEWORKS_NEEDING_ES),
        "needs_docker": bool(set(frameworks) & FRAMEWORKS_NEEDING_DOCKER),
        "needs_mysql": bool(set(frameworks) & FRAMEWORKS_NEEDING_MYSQL),
        "needs_postgres": bool(set(frameworks) & FRAMEWORKS_NEEDING_POSTGRES),
        "needs_redis": bool(set(frameworks) & FRAMEWORKS_NEEDING_REDIS),
        "needs_java": bool(set(frameworks) & FRAMEWORKS_NEEDING_JAVA),
    }

    rendered = template.render(context)
    rendered = postprocess_template(rendered)
    return rendered


def render_orchestrator() -> str:
    template = ENV.get_template("test_orchestrator.jinja")
    context = {
        "orchestrated_groups": [
            {
                "id": group.lower().replace(" ", "_"),
                "name": group,
                "slug": group.lower().replace(" ", "-"),
            }
            for group in GROUPS
        ],
    }
    rendered = template.render(context)
    rendered = postprocess_template(rendered)
    return rendered


def postprocess_template(rendered: str) -> str:
    return "\n".join([line for line in rendered.split("\n") if line.strip()]) + "\n"


def write_file(contents: str, group: str) -> Path:
    group = group.lower().replace(" ", "-")
    outfile = OUT_DIR / f"test-integrations-{group}.yml"

    with open(outfile, "w") as file:
        file.write(contents)

    return outfile


def write_orchestrator(contents: str) -> Path:
    outfile = OUT_DIR / "test.yml"

    with open(outfile, "w") as file:
        file.write(contents)

    return outfile


if __name__ == "__main__":
    fail_on_changes = len(sys.argv) == 2 and sys.argv[1] == "--fail-on-changes"
    main(fail_on_changes)
