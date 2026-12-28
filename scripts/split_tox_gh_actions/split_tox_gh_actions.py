"""Split Tox to GitHub Actions

This is a small script to split a tox.ini config file into multiple GitHub actions configuration files.
This way each group of frameworks defined in tox.ini will get its own GitHub actions configuration file
which allows them to be run in parallel in GitHub actions.

This will generate/update several configuration files, that need to be committed to Git afterwards.
Whenever tox.ini is changed, this script needs to be run.

Usage:
    python split_tox_gh_actions.py [--fail-on-changes]

If the parameter `--fail-on-changes` is set, the script will raise a RuntimeError in case the yaml
files have been changed by the scripts execution. This is used in CI to check if the yaml files
represent the current tox.ini file. (And if not the CI run fails.)
"""

import configparser
import hashlib
import re
import sys
from collections import defaultdict
from collections.abc import Iterable
from functools import reduce
from glob import glob
from pathlib import Path
from typing import overload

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


def main(fail_on_changes: bool) -> None:
    """Create one CI workflow for each framework defined in tox.ini."""
    old_hash = None
    if fail_on_changes:
        old_hash = get_files_hash()

    print("Parsing tox.ini...")
    py_versions = parse_tox()

    if fail_on_changes:
        print("Checking if all frameworks belong in a group...")
        missing_frameworks = find_frameworks_missing_from_groups(py_versions)
        if missing_frameworks:
            raise RuntimeError(
                "Please add the following frameworks to the corresponding group "
                "in `GROUPS` in `scripts/split_tox_gh_actions/split_tox_gh_actions.py: "
                + ", ".join(missing_frameworks)
            )

    print("Rendering templates...")
    for group, frameworks in GROUPS.items():
        contents = render_template(group, frameworks, py_versions)
        filename = write_file(contents, group)
        print(f"Created {filename}")

    orchestrator = render_orchestrator()
    orchestrator_file = write_orchestrator(orchestrator)
    print(f"Created {orchestrator_file}")

    if fail_on_changes:
        new_hash = get_files_hash()

        if old_hash != new_hash:
            raise RuntimeError(
                "The yaml configuration files have changed. This means that either `tox.ini` "
                "or one of the constants in `split_tox_gh_actions.py` has changed "
                "but the changes have not been propagated to the GitHub actions config files. "
                "Please run `python scripts/split_tox_gh_actions/split_tox_gh_actions.py` "
                "locally and commit the changes of the yaml configuration files to continue. "
            )

    print("All done. Have a nice day!")


def parse_tox() -> dict[str, list[str]]:
    config = configparser.ConfigParser()
    config.read(TOX_FILE)
    lines = [
        line
        for line in config["tox"]["envlist"].split("\n")
        if line.strip() and not line.strip().startswith("#")
    ]

    py_versions: defaultdict[str, set[str]] = defaultdict(set)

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
            # same framework, so merge it with the base framework.
            if framework.endswith("-latest"):
                framework = framework[: -len("-latest")]

            # collect python versions to test the framework in
            raw_python_versions = set(raw_python_versions.split(","))
            py_versions[framework] |= raw_python_versions

        except Exception:
            print(f"ERROR reading line {line}")
            parsed_correctly = False

    if not parsed_correctly:
        raise RuntimeError("Failed to parse tox.ini")

    return _normalize_py_versions(py_versions)


def find_frameworks_missing_from_groups(py_versions: dict[str, list[str]]) -> set[str]:
    frameworks_in_a_group = _union(GROUPS.values())
    all_frameworks = set(py_versions)
    return all_frameworks - frameworks_in_a_group


def _version_key(v: str) -> tuple[int, int, int]:
    major_version, minor_version_and_suffix = v.split(".")
    if minor_version_and_suffix.endswith("t"):
        return int(major_version), int(minor_version_and_suffix.rstrip("t")), 1

    return int(major_version), int(minor_version_and_suffix), 0


@overload
def _normalize_py_versions(
    py_versions: dict[str, set[str]],
) -> dict[str, list[str]]: ...
@overload
def _normalize_py_versions(py_versions: set[str]) -> list[str]: ...
def _normalize_py_versions(
    py_versions: dict[str, set[str]] | set[str],
) -> dict[str, list[str]] | list[str]:
    def replace_and_sort(versions: set[str]) -> list[str]:
        return sorted(
            [py.replace("py", "") for py in versions],
            key=_version_key,
        )

    normalized: dict[str, list[str]] | list[str]
    if isinstance(py_versions, dict):
        normalized = defaultdict(list)
        normalized |= {
            framework: replace_and_sort(versions)
            for framework, versions in py_versions.items()
        }

    elif isinstance(py_versions, set):
        normalized = replace_and_sort(py_versions)

    return normalized


def get_files_hash() -> str:
    """Calculate a hash of all the yaml configuration files"""
    hasher = hashlib.md5()
    files = sorted(glob((OUT_DIR / "test-integrations-*.yml").as_posix()))
    files.append((OUT_DIR / "test.yml").as_posix())
    for file in files:
        with open(file, "rb") as f:
            buf = f.read()
            hasher.update(buf)

    return hasher.hexdigest()


def _union(seq: Iterable[list[str]]) -> set[str]:
    return reduce(lambda x, y: set(x) | set(y), seq, set())


def render_template(
    group: str, frameworks: list[str], py_versions: dict[str, list[str]]
) -> str:
    template = ENV.get_template("base.jinja")

    py_versions_final: set[str] = set()
    for framework in frameworks:
        py_versions_final |= set(py_versions[framework])

    context = {
        "group": group,
        "frameworks": frameworks,
        "needs_clickhouse": bool(set(frameworks) & FRAMEWORKS_NEEDING_CLICKHOUSE),
        "needs_es": bool(set(frameworks) & FRAMEWORKS_NEEDING_ES),
        "needs_docker": bool(set(frameworks) & FRAMEWORKS_NEEDING_DOCKER),
        "needs_mysql": bool(set(frameworks) & FRAMEWORKS_NEEDING_MYSQL),
        "needs_postgres": bool(set(frameworks) & FRAMEWORKS_NEEDING_POSTGRES),
        "needs_redis": bool(set(frameworks) & FRAMEWORKS_NEEDING_REDIS),
        "needs_java": bool(set(frameworks) & FRAMEWORKS_NEEDING_JAVA),
        "py_versions": [
            f'"{version}"' for version in _normalize_py_versions(py_versions_final)
        ],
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
