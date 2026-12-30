"""
This script populates tox.ini automatically using release data from PyPI.

See scripts/populate_tox/README.md for more info.
"""

import argparse
import functools
import hashlib
import json
import re
import subprocess
import sys
import time
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone  # noqa: F401
from importlib.metadata import PackageMetadata, distributions
from pathlib import Path
from typing import Any, Optional, Sequence, TypedDict, Union

import requests
from jinja2 import Environment, FileSystemLoader
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from scripts.populate_tox.config import TEST_SUITE_CONFIG
from scripts.split_tox_gh_actions.split_tox_gh_actions import GROUPS
from sentry_sdk.integrations import _MIN_VERSIONS

# Set CUTOFF this to a datetime to ignore packages older than CUTOFF
CUTOFF = None
# CUTOFF = datetime.now(tz=timezone.utc) - timedelta(days=365 * 5)

TOX_FILE = Path(__file__).resolve().parent.parent.parent / "tox.ini"
RELEASES_CACHE_FILE = Path(__file__).resolve().parent / "releases.jsonl"
DEPENDENCIES_CACHE_FILE = Path(__file__).resolve().parent / "package_dependencies.jsonl"
ENV = Environment(
    loader=FileSystemLoader(Path(__file__).resolve().parent),
    trim_blocks=True,
    lstrip_blocks=True,
)

PYPI_COOLDOWN = 0.05  # seconds to wait between requests to PyPI

PYPI_PROJECT_URL = "https://pypi.python.org/pypi/{project}/json"
PYPI_VERSION_URL = "https://pypi.python.org/pypi/{project}/{version}/json"
CLASSIFIER_PREFIX = "Programming Language :: Python :: "

MIN_PYTHON_VERSION: Version
MAX_PYTHON_VERSION: Version


class DependenciesCacheEntry(TypedDict):
    dependencies: list[dict[str, Any]]
    _accessed: bool


CACHE: defaultdict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
DEPENDENCIES_CACHE: defaultdict[str, dict[str, DependenciesCacheEntry]] = defaultdict(
    dict
)

IGNORE = {
    # Do not try auto-generating the tox entries for these. They will be
    # hardcoded in tox.ini since they don't fit the toxgen usecase (there is no
    # one package that should be tested in different versions).
    "asgi",
    "aws_lambda",
    "cloud_resource_context",
    "common",
    "shadowed_module",
    "gcp",
    "gevent",
    "otlp",
}

# Free-threading is experimentally supported in 3.13, and officially supported in 3.14.
MIN_FREE_THREADING_SUPPORT = Version("3.14")


class DryRunFailed(Exception):
    def __init__(self, result: subprocess.CompletedProcess[str]) -> None:
        self.result = result
        message = f"Command failed with exit code {result.returncode}.\n"
        stderr = result.stderr.strip()
        if stderr:
            message += f"\nStderr:\n{stderr}"
        stdout = result.stdout.strip()
        if stdout:
            message += f"\nStdout:\n{stdout}"
        super().__init__(message)


class PackageVersion(Version):
    # Convenience wrapper around Version. It's convenient to be able to set
    # attributes on a Version in toxgen, but we can't because the class now
    # defines __slots__. By rewrapping Version in this custom class, we get
    # around that.
    python_versions: "list[ThreadedVersion]"
    rendered_python_versions: str
    transitive_dependencies: list[list[str]]


class ResolvedTestSuite(TypedDict):
    name: str
    package: str
    extra: Optional[str]
    releases: list[PackageVersion]
    integration_name: str


@dataclass(order=True)
class ThreadedVersion:
    version: Version
    no_gil: bool

    def __init__(self, version: str | Version, no_gil: bool = False) -> None:
        self.version = Version(version) if isinstance(version, str) else version
        self.no_gil = no_gil

    def __hash__(self) -> int:
        return hash((self.version, self.no_gil))

    def __str__(self) -> str:
        version = f"{self.version.major}.{self.version.minor}"
        if self.no_gil:
            version += "t"

        return version


def _fetch_sdk_metadata() -> PackageMetadata:
    (dist,) = distributions(
        name="sentry-sdk", path=[str(Path(__file__).parent.parent.parent)]
    )
    return dist.metadata


def fetch_url(url: str) -> Any:
    for attempt in range(3):
        pypi_data = requests.get(url)

        if pypi_data.status_code == 200:
            return pypi_data.json()

        backoff = PYPI_COOLDOWN * 2**attempt
        print(
            f"{url} returned an error: {pypi_data.status_code}. Attempt {attempt + 1}/3. Waiting {backoff}s"
        )
        time.sleep(backoff)

    return None


@functools.cache
def fetch_package(package: str) -> Optional[dict[str, Any]]:
    """Fetch package metadata from PyPI."""
    url = PYPI_PROJECT_URL.format(project=package)
    return fetch_url(url)


@functools.cache
def fetch_release(package: str, version: Version) -> Optional[dict[str, Any]]:
    """Fetch release metadata from cache or, failing that, PyPI."""
    release = _fetch_from_cache(package, version)
    if release is not None:
        return release

    url = PYPI_VERSION_URL.format(project=package, version=version)
    release = fetch_url(url)
    if release is not None:
        _save_to_cache(package, version, release)
    return release


def _get_additional_test_dependencies(
    integration: str,
    release: Version,
    python_version: ThreadedVersion,
) -> tuple[str, ...]:
    additional_dependencies = []
    for rule, dependencies in TEST_SUITE_CONFIG[integration].get("deps", {}).items():
        # Skip if rule does not apply to current package or Python version
        if rule != "*" and (
            (rule.startswith("py3") and f"py{python_version}" not in rule.split(","))
            or (
                not rule.startswith("py3")
                and release not in SpecifierSet(rule, prereleases=True)
            )
        ):
            continue

        additional_dependencies += dependencies
    return tuple(additional_dependencies)


@functools.cache
def fetch_package_dependencies(
    integration: str,
    package: str,
    version: Version,
    python_version: ThreadedVersion,
    install_additional_targets: bool = False,
) -> list[dict[str, Any]]:
    """
    Fetch package dependencies metadata from cache or, failing that, PyPI.

    With `install_additional_targets`, dependencies in `config.py` are also included (test dependencies).
    """
    target = TEST_SUITE_CONFIG[integration]["package"]
    targets = [f"{target}=={version}"]
    if install_additional_targets:
        targets += _get_additional_test_dependencies(
            integration, version, python_version
        )

    install_targets_hash = hashlib.md5("\n".join(targets).encode("utf-8")).hexdigest()

    package_dependencies = _fetch_package_dependencies_from_cache(
        package, version, python_version, install_targets_hash
    )
    if package_dependencies is not None:
        return package_dependencies

    print(f"  Resolving dependencies: {package}=={version} on Python {python_version}")

    # Removing non-report output with -qqq may be brittle, but avoids file I/O.
    # Currently -qqq suppresses all non-report output that would break json.loads().
    result = subprocess.run(
        [
            "uv",
            "run",
            "--no-project",
            "--python",
            str(python_version),
            "--with",
            "pip",
            "python",
            "-m",
            "pip",
            "install",
            *targets,
            "--only-binary",
            "grpcio-tools",  # Prevent source builds that hang CI. grpcio-tools is a build-time dependency pinned by apache-beam.
            "--dry-run",
            "--ignore-installed",
            "--report",
            "-",
            "-qqq",
        ],
        capture_output=True,
        text=True,
    )

    if result.returncode != 0:
        # Some failures are expected because uv installs packages which pip rejects for having bad metadata.
        raise DryRunFailed(result)

    pip_report = result.stdout.strip()
    dependencies_info = json.loads(pip_report)["install"]
    _save_to_package_dependencies_cache(
        package,
        version,
        python_version,
        dependencies_info,
        install_targets_hash,
    )

    return dependencies_info


def _fetch_from_cache(package: str, version: Version) -> Optional[dict[str, Any]]:
    package = _normalize_name(package)
    if package in CACHE and str(version) in CACHE[package]:
        CACHE[package][str(version)]["_accessed"] = True
        return CACHE[package][str(version)]

    return None


def _fetch_package_dependencies_from_cache(
    package: str,
    version: Version,
    python_version: ThreadedVersion,
    install_targets_hash: str,
) -> Optional[list[dict[str, Any]]]:
    package = _normalize_name(package)
    cache_entry = DEPENDENCIES_CACHE[str(python_version)].get(install_targets_hash)
    if cache_entry is not None:
        cache_entry["_accessed"] = True
        return cache_entry["dependencies"]

    return None


def _save_to_cache(package: str, version: Version, release: dict[str, Any]) -> None:
    with open(RELEASES_CACHE_FILE, "a") as releases_cache:
        releases_cache.write(json.dumps(_normalize_release(release)) + "\n")

    CACHE[_normalize_name(package)][str(version)] = release
    CACHE[_normalize_name(package)][str(version)]["_accessed"] = True


def _save_to_package_dependencies_cache(
    package: str,
    version: Version,
    python_version: ThreadedVersion,
    release: list[dict[str, Any]],
    install_targets_hash: str,
) -> None:
    normalized_dependencies = _normalize_package_dependencies(release)

    with open(DEPENDENCIES_CACHE_FILE, "a") as releases_cache:
        releases_cache.write(
            json.dumps(
                {
                    "python_version": str(python_version),
                    "dependencies": normalized_dependencies,
                    "install_targets_hash": install_targets_hash,
                }
            )
            + "\n"
        )

    DEPENDENCIES_CACHE[str(python_version)][install_targets_hash] = {
        "dependencies": normalized_dependencies,
        "_accessed": True,
    }


def _prefilter_releases(
    integration: str,
    releases: dict[str, list[dict[str, Any]]],
) -> tuple[list[PackageVersion], Optional[PackageVersion]]:
    """
    Filter `releases`, removing releases that are for sure unsupported.

    This function doesn't guarantee that all releases it returns are supported --
    there are further criteria that will be checked later in the pipeline because
    they require additional API calls to be made. The purpose of this function is
    to slim down the list so that we don't have to make more API calls than
    necessary for releases that are for sure not supported.

    The function returns a tuple with:
    - the list of prefiltered releases
    - an optional prerelease if there is one that should be tested
    """
    integration_name = (
        TEST_SUITE_CONFIG[integration].get("integration_name") or integration
    )

    min_supported = _MIN_VERSIONS.get(integration_name)
    if min_supported is not None:
        min_supported = PackageVersion(".".join(map(str, min_supported)))
    else:
        print(
            f"  {integration} doesn't have a minimum version defined in "
            f"sentry_sdk/integrations/__init__.py. Consider defining one"
        )

    include_versions = None
    if TEST_SUITE_CONFIG[integration].get("include") is not None:
        include_versions = SpecifierSet(
            TEST_SUITE_CONFIG[integration]["include"], prereleases=True
        )

    filtered_releases: list[PackageVersion] = []
    last_prerelease = None

    for release, data in releases.items():
        if not data:
            continue

        meta = data[0]

        if meta["yanked"]:
            continue

        uploaded = datetime.fromisoformat(meta["upload_time_iso_8601"])

        if CUTOFF is not None and uploaded < CUTOFF:
            continue

        version = Version(release)

        if min_supported and version < min_supported:
            continue

        if version.is_postrelease or version.is_devrelease:
            continue

        if include_versions is not None and version not in include_versions:
            continue

        if version.is_prerelease:
            if last_prerelease is None or version > last_prerelease:
                last_prerelease = version
            continue

        for i, saved_version in enumerate(filtered_releases):
            if (
                version.major == saved_version.major
                and version.minor == saved_version.minor
            ):
                # Don't save all patch versions of a release, just the newest one
                if version.micro > saved_version.micro:
                    filtered_releases[i] = PackageVersion(str(version))
                break
        else:
            filtered_releases.append(PackageVersion(str(version)))

    filtered_releases.sort()

    # Check if the latest prerelease is relevant (i.e., it's for a version higher
    # than the last released version); if not, don't consider it
    if last_prerelease is not None:
        if not filtered_releases or last_prerelease > filtered_releases[-1]:
            return filtered_releases, PackageVersion(str(last_prerelease))

    return filtered_releases, None


def get_supported_releases(
    integration: str, pypi_data: dict[str, Any]
) -> tuple[list[PackageVersion], Optional[PackageVersion]]:
    """
    Get a list of releases that are currently supported by the SDK.

    This takes into account a handful of parameters (Python support, the lowest
    supported version we've defined for the framework, optionally the date
    of the release).

    We return the list of supported releases and optionally also the newest
    prerelease, if it should be tested (meaning it's for a version higher than
    the current stable version).
    """
    package = pypi_data["info"]["name"]

    # Get a consolidated list without taking into account Python support yet
    # (because that might require an additional API call for some
    # of the releases)
    releases, latest_prerelease = _prefilter_releases(
        integration,
        pypi_data["releases"],
    )

    def _supports_lowest(release: PackageVersion) -> bool:
        time.sleep(PYPI_COOLDOWN)  # don't DoS PYPI

        pypi_data = fetch_release(package, release)
        if pypi_data is None:
            print("Failed to fetch necessary data from PyPI. Aborting.")
            sys.exit(1)

        # uv >= 0.14 refuses to install releases with unparsable
        # dependency specifiers, e.g. `pytz (>dev)`
        try:
            for requirement in pypi_data["info"]["requires_dist"] or []:
                Requirement(requirement)
        except InvalidRequirement:
            return False

        py_versions = determine_python_versions(pypi_data)
        target_python_versions = _transform_target_python_versions(
            TEST_SUITE_CONFIG[integration].get("python")
        )
        return bool(supported_python_versions(py_versions, target_python_versions))

    if not _supports_lowest(releases[0]):
        i = bisect_left(releases, True, key=_supports_lowest)
        if i != len(releases) and _supports_lowest(releases[i]):
            # we found the lowest version that supports at least some Python
            # version(s) that we do, cut off the rest
            releases = releases[i:]

    return releases, latest_prerelease


def pick_releases_to_test(
    integration: str,
    releases: list[PackageVersion],
    last_prerelease: Optional[PackageVersion],
) -> list[PackageVersion]:
    """Pick a handful of releases to test from a sorted list of supported releases."""
    # If the package has majors (or major-like releases, even if they don't do
    # semver), we want to make sure we're testing them all. If it doesn't have
    # multiple majors, we just pick the oldest, the newest, and a couple of
    # releases in between.
    #
    # If there is a relevant prerelease, also test that in addition to the above.
    num_versions = TEST_SUITE_CONFIG[integration].get("num_versions")
    if num_versions is not None and (
        not isinstance(num_versions, int) or num_versions < 2
    ):
        print("  Integration has invalid `num_versions`: must be an int >= 2")
        num_versions = None

    has_majors = len({v.major for v in releases}) > 1
    filtered_releases = set()

    if has_majors:
        # Always check the very first supported release
        filtered_releases.add(releases[0])

        # Find out the max release by each major
        releases_by_major: dict[int, PackageVersion] = {}
        for release in releases:
            if (
                release.major not in releases_by_major
                or release > releases_by_major[release.major]
            ):
                releases_by_major[release.major] = release

        # Add the highest release in each major
        for max_version in releases_by_major.values():
            filtered_releases.add(max_version)

        # If num_versions was provided, slim down the selection
        if num_versions is not None:
            filtered_releases = _pick_releases(sorted(filtered_releases), num_versions)

    else:
        filtered_releases = _pick_releases(releases, num_versions)

    filtered_releases = sorted(filtered_releases)
    if last_prerelease is not None:
        filtered_releases.append(last_prerelease)

    return filtered_releases


def _pick_releases(
    releases: list[PackageVersion], num_versions: Optional[int]
) -> set[PackageVersion]:
    num_versions = num_versions or 4

    versions: set[PackageVersion] = {
        releases[0],  # oldest version supported
        releases[-1],  # latest
    }

    for i in range(1, num_versions - 1):
        try:
            versions.add(releases[len(releases) // (num_versions - 1) * i])
        except IndexError:
            pass

    return versions


def supported_python_versions(
    package_python_versions: Union[SpecifierSet, list[Version]],
    custom_supported_versions: Optional[
        Union[SpecifierSet, dict[SpecifierSet, SpecifierSet]]
    ] = None,
    release_version: Optional[Version] = None,
) -> list[Version]:
    """
    Get the intersection of Python versions supported by the package and the SDK.

    Optionally, if `custom_supported_versions` is provided, the function will
    return the intersection of Python versions supported by the package, the SDK,
    and `custom_supported_versions`. This is used when a test suite definition
    in `TEST_SUITE_CONFIG` contains a range of Python versions to run the tests
    on.

    Examples:
    - The Python SDK supports Python 3.6-3.13. The package supports 3.5-3.8. This
      function will return [3.6, 3.7, 3.8] as the Python versions supported
      by both.
    - The Python SDK supports Python 3.6-3.13. The package supports 3.5-3.8. We
      have an additional test limitation in place to only test this framework
      on Python 3.7, so we can provide this as `custom_supported_versions`. The
      result of this function will then by the intersection of all three, i.e.,
      [3.7].
    - The Python SDK supports Python 3.6-3.13. The package supports 3.5-3.8.
      Additionally, we have a limitation in place to only test this framework on
      Python 3.5 if the framework version is <2.0. `custom_supported_versions`
      will contain this restriction, and `release_version` will contain the
      version of the package we're currently looking at, to determine whether the
      <2.0 restriction applies in this case.
    """
    supported = []

    # Iterate through Python versions from MIN_PYTHON_VERSION to MAX_PYTHON_VERSION
    curr = MIN_PYTHON_VERSION
    while curr <= MAX_PYTHON_VERSION:
        if curr in package_python_versions:
            if not custom_supported_versions:
                supported.append(curr)

            else:
                if isinstance(custom_supported_versions, SpecifierSet):
                    if curr in custom_supported_versions:
                        supported.append(curr)

                elif release_version is not None and isinstance(
                    custom_supported_versions, dict
                ):
                    for v, py in custom_supported_versions.items():
                        if release_version in v:
                            if curr in py:
                                supported.append(curr)
                            break
                    else:
                        supported.append(curr)

        # Construct the next Python version (i.e., bump the minor)
        next = [int(v) for v in str(curr).split(".")]
        next[1] += 1
        curr = Version(".".join(map(str, next)))

    return supported


def pick_python_versions_to_test(
    python_versions: list[Version],
    python_versions_with_supported_free_threaded_wheel: set[Version],
) -> list[ThreadedVersion]:
    """
    Given a list of Python versions, pick those that make sense to test on.

    Currently, this is the oldest, the newest, and the second newest Python
    version.

    A free-threaded variant is also chosen for the newest Python version for which
    - a free-threaded wheel is distributed; and
    - the SDK supports free-threading.
    """
    if not python_versions:
        return []

    filtered_python_versions = {
        python_versions[0],
    }

    filtered_python_versions.add(python_versions[-1])
    try:
        filtered_python_versions.add(python_versions[-2])
    except IndexError:
        pass

    versions_to_test = sorted(
        ThreadedVersion(version) for version in filtered_python_versions
    )

    for python_version in reversed(python_versions):
        if python_version < MIN_FREE_THREADING_SUPPORT:
            break

        if python_version in python_versions_with_supported_free_threaded_wheel:
            versions_to_test.append(
                ThreadedVersion(versions_to_test[-1].version, no_gil=True)
            )
            break

    return versions_to_test


def _parse_python_versions_from_classifiers(classifiers: list[Any]) -> list[Version]:
    python_versions = []
    for classifier in classifiers:
        if classifier.startswith(CLASSIFIER_PREFIX):
            python_version = classifier[len(CLASSIFIER_PREFIX) :]
            if "." in python_version:
                # We don't care about stuff like
                # Programming Language :: Python :: 3 :: Only,
                # Programming Language :: Python :: 3,
                # etc., we're only interested in specific versions, like 3.13
                python_versions.append(Version(python_version))

    if python_versions:
        python_versions.sort()

    return python_versions


def determine_python_versions(
    pypi_data: dict[str, Any],
) -> Union[SpecifierSet, list[Version]]:
    """
    Determine the Python versions supported by the package from PyPI data.

    We're looking at Python version classifiers, if present, and
    `requires_python` if there are no classifiers.
    """
    try:
        classifiers = pypi_data["info"]["classifiers"]
    except (AttributeError, KeyError):
        # This function assumes `pypi_data` contains classifiers. This is the case
        # for the most recent release in the /{project} endpoint or for any release
        # fetched via the /{project}/{version} endpoint.
        return []

    # Try parsing classifiers
    python_versions = _parse_python_versions_from_classifiers(classifiers)
    if python_versions:
        return python_versions

    # We only use `requires_python` if there are no classifiers. This is because
    # `requires_python` doesn't tell us anything about the upper bound, which
    # implicitly depends on when the release first came out.
    requires_python = None
    try:
        requires_python = pypi_data["info"]["requires_python"]
    except (AttributeError, KeyError):
        pass

    if requires_python:
        return SpecifierSet(requires_python)

    # If we haven't found neither specific 3.x classifiers nor a requires_python,
    # check if there is a generic "Python 3" classifier and if so, assume the
    # package supports all Python versions the SDK does. If this is not the case
    # in reality, add the actual constraints manually to config.py.
    for classifier in classifiers:
        if CLASSIFIER_PREFIX + "3" in classifiers:
            return SpecifierSet(f">={MIN_PYTHON_VERSION}")

    return []


def _get_abi_tag(wheel_filename: str) -> str:
    return wheel_filename.removesuffix(".whl").split("-")[-2]


def _get_abi_tag_version(python_version: Version) -> str:
    return f"{python_version.major}{python_version.minor}"


@functools.cache
def _has_free_threading_dependencies(
    integration: str, package_name: str, release: Version, python_version: Version
) -> bool:
    """
    Checks if all dependencies of a version of a package support free-threading.

    A dependency supports free-threading if
    - the dependency is pure Python, indicated by a "none" abi tag in its wheel name; or
    - the abi tag of one of its wheels has a "t" suffix to indicate a free-threaded build; or
    - no wheel targets the platform on which the script is run, but PyPI distributes a wheel
      satisfying one of the above conditions.
    """
    threaded_version = ThreadedVersion(python_version, no_gil=True)
    dependencies_info = fetch_package_dependencies(
        integration,
        package_name,
        release,
        threaded_version,
    )

    for dependency_info in dependencies_info:
        wheel_filename = dependency_info["download_info"]["url"].split("/")[-1]

        if wheel_filename.endswith(".tar.gz"):
            package_release = wheel_filename.rstrip(".tar.gz")
            dependency_name, dependency_version = package_release.split("-")

            pypi_data = fetch_release(dependency_name, Version(dependency_version))
            supports_free_threading = False

            if pypi_data is None:
                return False

            for download in pypi_data["urls"]:
                abi_tag = _get_abi_tag(download["filename"])
                abi_tag_version = _get_abi_tag_version(python_version)

                if download["packagetype"] == "bdist_wheel" and (
                    (
                        abi_tag.endswith("t")
                        and abi_tag.startswith(f"cp{abi_tag_version}")
                    )
                    or abi_tag == "none"
                ):
                    supports_free_threading = True

            if not supports_free_threading:
                return False

        elif wheel_filename.endswith(".whl"):
            abi_tag = _get_abi_tag(wheel_filename)
            if abi_tag != "none" and not abi_tag.endswith("t"):
                return False

        else:
            raise Exception(
                f"Wheel filename with unhandled extension: {wheel_filename}"
            )

    return True


def _supports_free_threading(
    integration: str,
    package_name: str,
    release: Version,
    python_version: Version,
    pypi_data: dict[str, Any],
) -> bool:
    """
    Check if the package version supports free-threading on the given Python minor
    version.

    There are two cases in which we assume a package has free-threading
    support:
    - The package is pure Python, indicated by a "none" abi tag in its wheel name,
      and has dependencies supporting free-threading; or
    - the abi tag of one of its wheels has a "t" suffix to indicate a free-threaded build.

    See https://peps.python.org/pep-0427/#file-name-convention
    """
    for download in pypi_data["urls"]:
        if download["packagetype"] == "bdist_wheel":
            abi_tag = _get_abi_tag(download["filename"])

            abi_tag_version = _get_abi_tag_version(python_version)
            if (
                abi_tag.endswith("t") and abi_tag.startswith(f"cp{abi_tag_version}")
            ) or (
                abi_tag == "none"
                and _has_free_threading_dependencies(
                    integration, package_name, release, python_version
                )
            ):
                return True

    return False


def _render_python_versions(python_versions: list[ThreadedVersion]) -> str:
    return "{" + ",".join(f"py{str(version)}" for version in python_versions) + "}"


def _render_dependencies(integration: str, releases: Sequence[Version]) -> list[str]:
    rendered: list[str] = []

    if TEST_SUITE_CONFIG[integration].get("deps") is None:
        return rendered

    for constraint, deps in TEST_SUITE_CONFIG[integration]["deps"].items():
        if constraint == "*":
            for dep in deps:
                rendered.append(f"{integration}: {dep}")
        elif constraint.startswith("py3"):
            for dep in deps:
                rendered.append(f"{{{constraint}}}-{integration}: {dep}")
        else:
            restriction = SpecifierSet(constraint, prereleases=True)
            for release in releases:
                if release in restriction:
                    for dep in deps:
                        rendered.append(f"{integration}-v{release}: {dep}")

    return rendered


def _render_prerelease_setenv(
    integration: str, releases: Sequence[Version]
) -> list[str]:
    return [
        f"{integration}-v{r}: UV_PRERELEASE=allow" for r in releases if r.is_prerelease
    ]


def _render_latest_dependencies(integration: str, latest_release: Version) -> list[str]:
    """Render version-specific dependencies for the 'latest' alias.

    Dependencies with "*" or "py3.*" constraints already match the latest
    env via tox factor matching, so only version-specific constraints need
    to be duplicated here.
    """
    rendered: list[str] = []

    if TEST_SUITE_CONFIG[integration].get("deps") is None:
        return rendered

    for constraint, deps in TEST_SUITE_CONFIG[integration]["deps"].items():
        if constraint == "*" or constraint.startswith("py3"):
            continue
        restriction = SpecifierSet(constraint, prereleases=True)
        if latest_release in restriction:
            for dep in deps:
                rendered.append(f"{integration}-latest: {dep}")

    return rendered


def write_tox_file(packages: dict[str, list[ResolvedTestSuite]]) -> None:
    template = ENV.get_template("tox.jinja")

    groups: dict[str, list[dict[str, Any]]] = {}
    testpaths: list[tuple[str, str]] = []

    for group, integrations in packages.items():
        groups[group] = []
        for integration in integrations:
            # Find the highest stable (non-prerelease) release for the
            # -latest alias.  Prereleases are always appended last by
            # pick_releases_to_test, so we walk backwards.
            latest_stable = None
            for rel in reversed(integration["releases"]):
                if not rel.is_prerelease:
                    latest_stable = rel
                    break

            transitive_dependencies = []
            if latest_stable:
                transitive_dependencies.append(
                    _render_latest_dependencies(integration["name"], latest_stable)
                )
                for python_version in latest_stable.python_versions:
                    if python_version < ThreadedVersion("3.8"):
                        continue

                    try:
                        dependencies = _render_transitive_dependencies(
                            integration["name"],
                            integration["package"],
                            latest_stable,
                            python_version,
                            display_version="latest",
                        )
                    except DryRunFailed:
                        continue
                    transitive_dependencies.append(dependencies)

            groups[group].append(
                {
                    "name": integration["name"],
                    "package": integration["package"],
                    "extra": integration["extra"],
                    "releases": integration["releases"],
                    "latest_stable": latest_stable,
                    "dependencies": _render_dependencies(
                        integration["name"], integration["releases"]
                    ),
                    "latest_dependencies": _render_latest_dependencies(
                        integration["name"], latest_stable
                    )
                    if latest_stable
                    else [],
                    "latest_transitive_dependencies": transitive_dependencies,
                    "prerelease_setenv": _render_prerelease_setenv(
                        integration["name"], integration["releases"]
                    ),
                }
            )
            testpaths.append(
                (
                    integration["name"],
                    f"tests/integrations/{integration['integration_name']}",
                )
            )

    testpaths.sort()

    rendered = template.render(groups=groups, testpaths=testpaths)

    with open(TOX_FILE, "w") as file:
        file.write(rendered)
        file.write("\n")


def _get_package_name(integration: str) -> tuple[str, Optional[str]]:
    package = TEST_SUITE_CONFIG[integration]["package"]
    extra = None
    if "[" in package:
        extra = package[package.find("[") + 1 : package.find("]")]
        package = package[: package.find("[")]

    return package, extra


def _compare_min_version_with_defined(
    integration: str, releases: Sequence[Version]
) -> None:
    defined_min_version = _MIN_VERSIONS.get(integration)
    if defined_min_version:
        defined_min_version = Version(".".join([str(v) for v in defined_min_version]))
        if (
            defined_min_version.major != releases[0].major
            or defined_min_version.minor != releases[0].minor
        ):
            print(
                f"  Integration defines {defined_min_version} as minimum "
                f"version, but the effective minimum version based on metadata "
                f"is {releases[0]}."
            )


def _render_transitive_dependencies(
    integration: str,
    package: str,
    release: Version,
    python_version: ThreadedVersion,
    display_version: Optional[str] = None,
) -> list[str]:
    if display_version is None:
        display_version = f"v{release}"

    deps = []
    for dependency in fetch_package_dependencies(
        integration,
        package,
        release,
        python_version,
        install_additional_targets=True,
    ):
        name = dependency["metadata"]["name"]
        version = dependency["metadata"]["version"]
        if _normalize_name(name) == _normalize_name(package):
            continue
        deps.append(
            f"py{python_version}-{integration}-{display_version}: {name}=={version}"
        )
    return deps


def _add_python_versions_to_release(
    integration: str, package: str, release: PackageVersion
) -> None:
    release_pypi_data = fetch_release(package, release)
    if release_pypi_data is None:
        print("Failed to fetch necessary data from PyPI. Aborting.")
        sys.exit(1)

    time.sleep(PYPI_COOLDOWN)  # give PYPI some breathing room

    target_python_versions = _transform_target_python_versions(
        TEST_SUITE_CONFIG[integration].get("python")
    )

    supported_py_versions = supported_python_versions(
        determine_python_versions(release_pypi_data),
        target_python_versions,
        release,
    )

    py_versions_with_supported_free_threaded_wheel = set(
        version
        for version in supported_py_versions
        if version >= MIN_FREE_THREADING_SUPPORT
        and _supports_free_threading(
            integration, package, release, version, release_pypi_data
        )
    )

    release.python_versions = pick_python_versions_to_test(
        supported_py_versions,
        py_versions_with_supported_free_threaded_wheel,
    )

    release.rendered_python_versions = _render_python_versions(release.python_versions)


def _transform_target_python_versions(
    python_versions: Union[str, dict[str, str], None],
) -> Union[SpecifierSet, dict[SpecifierSet, SpecifierSet], None]:
    """Wrap the contents of the `python` key in SpecifierSets."""
    if not python_versions:
        return None

    if isinstance(python_versions, str):
        return SpecifierSet(python_versions)

    if isinstance(python_versions, dict):
        updated = {}
        for key, value in python_versions.items():
            updated[SpecifierSet(key)] = SpecifierSet(value)
        return updated


def _normalize_name(package: str) -> str:
    # From https://peps.python.org/pep-0503/#normalized-names
    # but normalizing to underscores instead of hyphens since tox-formatted packages
    # use underscores.
    return re.sub(r"[-_.]+", "_", package).lower()


def _extract_wheel_info_to_cache(wheel: dict[str, Any]) -> dict[str, Any]:
    return {
        "packagetype": wheel["packagetype"],
        "filename": wheel["filename"],
    }


def _normalize_release(release: dict[str, Any]) -> dict[str, Any]:
    """Filter out unneeded parts of the release JSON."""
    urls = [_extract_wheel_info_to_cache(wheel) for wheel in release["urls"]]
    normalized: dict[str, Any] = {
        "info": {
            "classifiers": release["info"]["classifiers"],
            "name": release["info"]["name"],
            "requires_dist": release["info"]["requires_dist"],
            "requires_python": release["info"]["requires_python"],
            "version": release["info"]["version"],
            "yanked": release["info"]["yanked"],
        },
        "urls": urls,
    }
    return normalized


def _normalize_package_dependencies(
    package_dependencies: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Filter out unneeded parts of the package dependencies JSON."""
    normalized: list[dict[str, Any]] = [
        {
            "metadata": {
                "name": dependency["metadata"]["name"],
                "version": dependency["metadata"]["version"],
            },
            "download_info": {"url": dependency["download_info"]["url"]},
        }
        for dependency in package_dependencies
    ]

    return normalized


def _exit_if_not_free_threaded_interpreter() -> None:
    if "free-threading build" not in sys.version:
        exc = Exception("Running with a free-threaded interpreter is required.")
        exc.add_note(
            "A dry run of pip is used to determine free-threading support of packages."
        )
        raise exc


def _exit_if_pip_unavailable() -> None:
    pip_help_return_code = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "--help",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode

    if pip_help_return_code != 0:
        exc = Exception("pip must be available.")
        exc.add_note(
            "A dry run of pip is used to determine free-threading support of packages."
        )
        raise exc


def parse_rendered_python_versions(rendered: str) -> list[ThreadedVersion]:
    rendered = rendered.strip("{}")
    return [
        ThreadedVersion(
            version.removeprefix("py").removesuffix("t"), no_gil=version.endswith("t")
        )
        for version in rendered.split(",")
    ]


def get_existing_releases_to_test(integration: str) -> list[PackageVersion]:
    version_pattern = re.compile(
        rf"^\s*(?P<python_versions>\{{[^}}]+\}})-{re.escape(integration)}-v(?P<version>\S+)\s*$"
    )
    releases = {}
    with open(TOX_FILE) as tox_file:
        for line in tox_file:
            match = version_pattern.match(line)
            if match is None:
                continue
            release = PackageVersion(match["version"])
            release.python_versions = parse_rendered_python_versions(
                match["python_versions"]
            )
            release.rendered_python_versions = match["python_versions"]
            releases[release] = release

    return sorted(releases.values())


def get_releases_to_test(integration: str, package: str) -> list[PackageVersion] | None:
    # Fetch data for the main package
    pypi_data = fetch_package(package)
    if pypi_data is None:
        print("Failed to fetch necessary data from PyPI. Aborting.")
        sys.exit(1)

    # Get the list of all supported releases
    releases, latest_prerelease = get_supported_releases(integration, pypi_data)

    if not releases:
        print("  Found no supported releases.")
        return None

    _compare_min_version_with_defined(integration, releases)

    # Pick a handful of the supported releases to actually test against
    # and fetch the PyPI data for each to determine which Python versions
    # to test it on
    test_releases = pick_releases_to_test(integration, releases, latest_prerelease)

    for release in test_releases:
        _add_python_versions_to_release(integration, package, release)

    return test_releases


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--skip",
        nargs="*",
        default=[],
        help="Integrations to skip version updates for.",
    )
    parser.add_argument(
        "--only",
        nargs="*",
        default=[],
        help="Only update versions for these integrations (all others will be skipped).",
    )
    return parser.parse_args()


def main() -> dict[str, list[ResolvedTestSuite]]:
    """
    Generate tox.ini from the tox.jinja template.
    """
    global MIN_PYTHON_VERSION, MAX_PYTHON_VERSION

    _exit_if_not_free_threaded_interpreter()
    _exit_if_pip_unavailable()

    meta = _fetch_sdk_metadata()
    classifiers = meta.get_all("Classifier")
    if classifiers is None:
        raise Exception("Failed to determine the Python versions supported by the SDK.")

    sdk_python_versions = _parse_python_versions_from_classifiers(classifiers)

    MIN_PYTHON_VERSION = sdk_python_versions[0]
    MAX_PYTHON_VERSION = sdk_python_versions[-1]
    print(
        f"The SDK supports Python versions {MIN_PYTHON_VERSION} - {MAX_PYTHON_VERSION}."
    )

    if not RELEASES_CACHE_FILE.exists():
        print(
            f"Creating {RELEASES_CACHE_FILE.name}."
            "You should only see this message if you cleared the cache by removing the file."
        )
        RELEASES_CACHE_FILE.write_text("")

    if not DEPENDENCIES_CACHE_FILE.exists():
        print(
            f"Creating {DEPENDENCIES_CACHE_FILE.name}."
            "You should only see this message if you cleared the cache by removing the file."
        )
        DEPENDENCIES_CACHE_FILE.write_text("")

    # Load file cache
    global CACHE

    with open(RELEASES_CACHE_FILE) as releases_cache:
        for line in releases_cache:
            release = json.loads(line)
            name = _normalize_name(release["info"]["name"])
            version = release["info"]["version"]
            CACHE[name][version] = release
            CACHE[name][version]["_accessed"] = (
                False  # for cleaning up unused cache entries
            )

    # Load package dependencies cache
    global DEPENDENCIES_CACHE

    with open(DEPENDENCIES_CACHE_FILE) as dependencies_cache:
        for line in dependencies_cache:
            release = json.loads(line)
            python_version = release["python_version"]
            DEPENDENCIES_CACHE[python_version][release["install_targets_hash"]] = {
                "dependencies": release["dependencies"],
                "_accessed": False,
            }

    args = parse_args()
    if args.skip and args.only:
        print("--skip and --only are mutually exclusive.")
        sys.exit(1)

    only_update = set(args.only)
    if only_update:
        print(f"Only updating {' '.join(only_update)}.")

    skip_update = set(args.skip)
    if skip_update:
        print(f"Skipping updates for {' '.join(skip_update)}.")

    # Process packages
    packages: defaultdict[str, list[ResolvedTestSuite]] = defaultdict(list)

    for group, integrations in (GROUPS | {"PyTorch": ["pytorch"]}).items():
        for integration in integrations:
            if integration in IGNORE:
                continue

            print(f"Processing {integration}...")

            package, extra = _get_package_name(integration)

            test_releases = None
            skip = integration in skip_update or (
                only_update and integration not in only_update
            )
            if skip:
                test_releases = get_existing_releases_to_test(integration)
            else:
                test_releases = get_releases_to_test(integration, package)

            if test_releases is None:
                continue

            # Only reads from cache when `integration in skip_version_updates`
            for release in test_releases:
                if not release.python_versions:
                    print(f"  Release {release} has no Python versions, skipping.")
                    continue

                release.transitive_dependencies = []
                for python_version in release.python_versions:
                    if python_version < ThreadedVersion("3.8"):
                        continue
                    try:
                        dependencies = _render_transitive_dependencies(
                            integration, package, release, python_version
                        )
                    except DryRunFailed as error:
                        print(
                            f"\npip dry run failed for version {release} of {package} on Python {python_version}:\n{error}"
                        )
                        continue

                    release.transitive_dependencies.append(dependencies)

            test_releases = [
                release for release in test_releases if release.python_versions
            ]
            if test_releases:
                packages[group].append(
                    {
                        "name": integration,
                        "package": package,
                        "extra": extra,
                        "releases": test_releases,
                        "integration_name": TEST_SUITE_CONFIG[integration].get(
                            "integration_name"
                        )
                        or integration,
                    }
                )

    write_tox_file(packages)

    # Unused cache entries are only pruned on full runs. With --only/--skip,
    # skipped integrations don't touch (most of) their cache entries, so pruning
    # would wipe them.
    prune_cache = not (only_update or skip_update)

    # Sort the release cache file
    releases = []
    with open(RELEASES_CACHE_FILE) as releases_cache:
        releases = [json.loads(line) for line in releases_cache]
    releases.sort(key=lambda r: (r["info"]["name"], r["info"]["version"]))
    with open(RELEASES_CACHE_FILE, "w") as releases_cache:
        for release in releases:
            if (
                not prune_cache
                or CACHE[_normalize_name(release["info"]["name"])][
                    release["info"]["version"]
                ]["_accessed"]
                is True
            ):
                releases_cache.write(json.dumps(release) + "\n")

    # Sort the dependencies file
    releases = []
    with open(DEPENDENCIES_CACHE_FILE) as releases_cache:
        releases = [json.loads(line) for line in releases_cache]
    releases.sort(key=lambda r: (r["python_version"], r["install_targets_hash"]))
    with open(DEPENDENCIES_CACHE_FILE, "w") as releases_cache:
        for release in releases:
            if (
                not prune_cache
                or DEPENDENCIES_CACHE[release["python_version"]][
                    release["install_targets_hash"]
                ]["_accessed"]
                is True
            ):
                releases_cache.write(json.dumps(release) + "\n")

    print(
        "Done generating tox.ini. Make sure to also update the CI YAML "
        "files by executing split_tox_gh_actions.py."
    )

    return packages


if __name__ == "__main__":
    main()
