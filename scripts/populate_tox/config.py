# The TEST_SUITE_CONFIG dictionary defines, for each integration test suite,
# at least the main package (framework, library) to test with. Additional
# test dependencies, Python versions to test on, etc. can also be defined here.
#
# See scripts/populate_tox/README.md for more info on the format and examples.

from typing import NotRequired, TypedDict


class TestSuiteConfig(TypedDict):
    package: str
    deps: NotRequired[dict[str, list[str]]]
    python: NotRequired[str | dict[str, str]]
    include: NotRequired[str]
    integration_name: NotRequired[str]
    num_versions: NotRequired[int]


TEST_SUITE_CONFIG: dict[str, TestSuiteConfig] = {
    "aiohttp": {
        "package": "aiohttp",
        "deps": {
            "*": ["pytest-aiohttp"],
            ">=3.8": ["pytest-asyncio"],
        },
    },
    "aiomysql": {
        "package": "aiomysql",
        "deps": {
            "*": ["pytest-asyncio", "cryptography"],
        },
    },
    "anthropic": {
        "package": "anthropic",
        "deps": {
            "*": ["pytest-asyncio", "httpx"],
            "<0.50": ["httpx<0.28.0"],
            ">=1.0": ["httpx2"],
            # tokenizers dropped Python 3.8 support, but didn't update package metadata.
            # https://github.com/huggingface/tokenizers/commit/f4c9fd7f402fc794df8f1b547a95ee5305f9fe62
            "py3.8": ["tokenizers<0.20.4"],
        },
        "python": ">=3.8",
    },
    "ariadne": {
        "package": "ariadne",
        "deps": {
            "*": ["fastapi", "flask", "httpx<0.28.0"],
        },
        "python": ">=3.8",
        "num_versions": 2,
    },
    "apscheduler": {
        "package": "apscheduler",
        # 4.x is a rewrite with a different API and isn't supported.
        "include": "<4",
        "num_versions": 2,
    },
    "arq": {
        "package": "arq",
        "deps": {
            "*": ["async-timeout", "pytest-asyncio", "fakeredis"],
            "<=0.23": ["pydantic<2"],
            # https://github.com/cunla/fakeredis-py/issues/490
            "py3.7,py3.8": ["fakeredis<2.36.0"],
        },
        "num_versions": 2,
    },
    "asyncpg": {
        "package": "asyncpg",
        "deps": {
            "*": ["pytest-asyncio"],
        },
    },
    "beam": {
        "package": "apache-beam",
        "include": "!=2.78.0rc4",  # incomplete upload: no Linux wheels for py3.13+
        "num_versions": 2,
        "deps": {
            "*": ["dill"],
            ">=2.73": ["betterproto==2.0.0b6"],
        },
    },
    "boto3": {
        "package": "boto3",
        "deps": {
            "py3.7,py3.8": ["urllib3<2.0.0"],
        },
    },
    "bottle": {
        "package": "bottle",
        "deps": {
            "*": ["werkzeug<2.1.0"],
        },
    },
    "celery": {
        "package": "celery",
        "deps": {
            "*": ["newrelic<10.17.0", "redis", "pytest-forked", "pytest<9.2.0"],
            "py3.7": ["importlib-metadata<5.0"],
        },
    },
    "chalice": {
        "package": "chalice",
        "deps": {
            "*": ["pytest-chalice", "setuptools<82"],
        },
        "num_versions": 2,
    },
    "clickhouse_driver": {
        "package": "clickhouse-driver",
        "num_versions": 2,
    },
    "cohere": {
        "package": "cohere",
        "python": ">=3.9,<3.15",
    },
    "django": {
        "package": "django",
        "deps": {
            "*": [
                "psycopg2-binary",
                "djangorestframework",
                "pytest-django",
                "pytest-forked",
                "pytest<9.2.0",
                "Werkzeug",
                "channels[daphne]",
                "executing",
            ],
            ">=3.0": ["pytest-asyncio"],
            "<3.3": [
                "djangorestframework>=3.0,<4.0",
                "Werkzeug<2.1.0",
            ],
            # Import six when pytest-django<4.0 as six was moved out of install_requires in
            # https://github.com/pytest-dev/pytest-django/commit/f2ea236a70873fe763a5b6d50678743e2238b297
            "<3.1": ["pytest-django<4.0", "six"],
            "py3.14,py3.14t": ["coverage==7.11.0"],
        },
    },
    "dramatiq": {
        "package": "dramatiq",
        "num_versions": 2,
    },
    "elasticsearch": {
        "package": "elasticsearch",
        "deps": {
            "*": ["pytest-asyncio", "aiohttp"],
        },
        "include": ">=8.13",
        "python": ">=3.8",
    },
    "falcon": {
        "package": "falcon",
        "python": "<3.13",
    },
    "fastapi": {
        "package": "fastapi",
        "deps": {
            "*": [
                "httpx",
                "pytest-asyncio",
                "python-multipart",
                "requests",
                "anyio>=3,<5",
                "jinja2",
            ],
            # There's an incompatibility between FastAPI's TestClient, which is
            # actually Starlette's TestClient, which is actually httpx's Client.
            # httpx dropped a deprecated Client argument in 0.28.0, Starlette
            # dropped it from its TestClient in 0.37.2, and FastAPI only pinned
            # Starlette>=0.37.2 from version 0.110.1 onwards -- so for older
            # FastAPI versions we use older httpx which still supports the
            # deprecated argument.
            "<0.110.1": ["httpx<0.28.0"],
            # Old Starlette (< 0.21, used by FastAPI < 0.95) uses
            # anyio.start_blocking_portal (removed in anyio 4) and its
            # TestClient _MockOriginalResponse lacks close() (called by
            # urllib3 >= 2).
            "<0.95.0": ["anyio<4", "urllib3<2"],
        },
    },
    "flask": {
        "package": "flask",
        "deps": {
            "*": ["flask-login", "werkzeug", "blinker"],
            "<2.3": ["werkzeug<2.3"],
            "py3.7": ["setuptools<82"],  # Handled by importlib.metadata on Python 3.8+
        },
        "python": {
            "<2.3": "<3.11",
        },
    },
    "gql": {
        "package": "gql[all]",
        "deps": {
            "*": ["responses"],
        },
        "num_versions": 2,
    },
    "google_genai": {
        "package": "google-genai",
        "deps": {
            "*": ["pytest-asyncio"],
        },
        "python": ">=3.9",
    },
    "graphene": {
        "package": "graphene",
        "deps": {
            "*": ["blinker", "fastapi[test]", "flask", "httpx"],
            "py3.7": ["setuptools<82"],  # Handled by importlib.metadata on Python 3.8+
        },
    },
    "grpc": {
        "package": "grpcio",
        "deps": {
            "*": [
                "protobuf",
                "mypy-protobuf",
                "types-protobuf",
                "pytest-asyncio",
                "pytest-forked",
                "pytest<9.2.0",
            ],
        },
    },
    "httpx0": {
        "package": "httpx",
        "integration_name": "httpx",
        "deps": {
            # Old pytest-asyncio versions are not compatible with pytest>=9.2.0
            "*": ["anyio>=3,<5", "pytest-asyncio", "pytest<9.2.0", "pytest-httpx"],
            "<0.24": ["anyio<4"],
            # pytest-cov>=7 requires pytest>=7, so installing the latest pytest-cov
            # would override the pytest<7 pin these versions resolve to
            "<0.21": ["pytest-cov<7"],
            ">=0.16,<0.17": ["pytest-httpx==0.10.0"],
            ">=0.17,<0.19": ["pytest-httpx==0.12.0"],
            ">=0.19,<0.21": ["pytest-httpx==0.14.0"],
            ">=0.21,<0.23": ["pytest-httpx==0.19.0"],
            ">=0.23,<0.24": ["pytest-httpx==0.21.0"],
            ">=0.24,<0.25": ["pytest-httpx==0.22.0"],
            ">=0.25,<0.26": ["pytest-httpx==0.25.0"],
            ">=0.26,<0.27": ["pytest-httpx==0.28.0"],
            ">=0.27,<0.28": ["pytest-httpx==0.30.0"],
            ">=0.28,<0.29": ["pytest-httpx==0.35.0"],
            ">=0.29": ["pytest-httpx==1.0.0"],
        },
        "python": {
            ">=0.28,<0.29": ">=3.9",
            ">=0.29": ">=3.11",
        },
    },
    "httpx2": {
        "package": "httpx2",
        "deps": {
            "*": ["anyio>=3,<5", "httpx2-pytest==1.0.1", "pytest-asyncio"],
        },
        "python": ">=3.10",
    },
    "huey": {
        "package": "huey",
        "num_versions": 2,
        "python": {
            ">=3.3.0": ">3.7",
        },
    },
    "huggingface_hub": {
        "package": "huggingface_hub",
        "deps": {
            "*": ["httpx2-pytest"],
        },
    },
    "langchain-base": {
        "package": "langchain",
        "integration_name": "langchain",
        "deps": {
            "*": ["pytest-asyncio", "openai", "tiktoken", "langchain-openai", "httpx"],
            "<=0.1": ["httpx<0.28.0"],
            ">=0.3": ["langchain-community"],
            ">=1.0": ["langchain-classic"],
            ">=1.1.2": ["google-genai", "langchain-google-genai>=4"],
        },
        "python": {
            "<1.0": "<3.14",  # https://github.com/langchain-ai/langchain/issues/33449#issuecomment-3408876631
        },
    },
    "langchain-notiktoken": {
        "package": "langchain",
        "integration_name": "langchain",
        "deps": {
            "*": ["pytest-asyncio", "openai", "langchain-openai", "httpx"],
            "<=0.1": ["httpx<0.28.0"],
            ">=0.3": ["langchain-community"],
            ">=1.0": ["langchain-classic"],
            ">=1.1.2": ["google-genai", "langchain-google-genai>=4"],
        },
        "python": {
            "<1.0": "<3.14",  # https://github.com/langchain-ai/langchain/issues/33449#issuecomment-3408876631
        },
    },
    "langgraph": {
        "package": "langgraph",
        "python": "<3.15",
    },
    "launchdarkly": {
        "package": "launchdarkly-server-sdk",
        "num_versions": 2,
    },
    "litellm": {
        "package": "litellm",
        "deps": {
            "*": ["anthropic", "google-genai", "pytest-asyncio", "httpx"],
            # filelock 3.30.0-4.0.2 registers a Python audit hook on import. On
            # CPython < 3.12, sys.settrace() is guarded by a process-wide flag
            # that stays set while audit hooks run, so with coverage enabled a
            # new thread can die in Thread._bootstrap with "Cannot install a
            # trace function while another trace function is being installed"
            # (python/cpython#98257). LiteLLM finishes spans in thread pool
            # callbacks, so the span is lost. filelock 4.0.3 skips the hook on
            # affected interpreters.
            "py3.10,py3.11": ["filelock>=4.0.3"],
        },
        "python": {
            ">=1.96,<1.112": ">3.10",  # https://github.com/BerriAI/litellm/issues/36384
        },
    },
    "litestar": {
        "package": "litestar",
        "deps": {
            "*": [
                "pytest-asyncio",
                "python-multipart",
                "requests",
                "cryptography",
                "sniffio",
            ],
            "<2.7": ["httpx<0.28"],
        },
    },
    "loguru": {
        "package": "loguru",
        "num_versions": 2,
    },
    "mcp": {
        "package": "mcp",
        "deps": {
            "*": ["pytest-asyncio", "httpx"],
        },
    },
    "mistral": {
        "package": "mistralai",
        "deps": {
            "*": ["pytest-asyncio", "httpx"],
        },
        "python": ">=3.12",
    },
    "fastmcp": {
        "package": "fastmcp",
        "deps": {
            "*": ["pytest-asyncio", "httpx"],
        },
        "include": ">=4",
    },
    "openai-base": {
        "package": "openai",
        "integration_name": "openai",
        "deps": {
            "*": ["pytest-asyncio", "tiktoken", "httpx"],
            "<1.55": ["httpx<0.28"],
        },
        "python": {
            ">0.0,<2.3": ">=3.8",
            ">=2.3": ">=3.9",
        },
    },
    "openai-notiktoken": {
        "package": "openai",
        "integration_name": "openai",
        "deps": {
            "*": ["pytest-asyncio", "httpx"],
            "<1.55": ["httpx<0.28"],
        },
        "python": {
            ">0.0,<2.3": ">=3.8",
            ">=2.3": ">=3.9",
        },
    },
    "openai_agents": {
        "package": "openai-agents",
        "deps": {
            "*": ["pytest-asyncio", "httpx"],
            # https://github.com/openai/openai-python/commit/f16fbbd2bd25dc1ff150b5f78dbd15ff6bab6d91 makes `cache_write_tokens` required.
            "<=0.18.0": ["openai<2.45"],
        },
        "python": ">=3.10",
    },
    "openfeature": {
        "package": "openfeature-sdk",
        "num_versions": 2,
    },
    "pure_eval": {
        "package": "pure_eval",
        "deps": {
            "*": ["asttokens", "executing"],
        },
        "num_versions": 2,
    },
    "pydantic_ai": {
        "package": "pydantic-ai",
        "deps": {
            "*": ["pytest-asyncio"],
            "==2.0.0b3": ["pydantic<2.14"],
        },
        "python": ">=3.10",
    },
    "pyreqwest": {
        "package": "pyreqwest",
        "deps": {
            "*": ["pytest-asyncio"],
        },
        "python": ">=3.11",
    },
    "pymongo": {
        "package": "pymongo",
        "deps": {
            "*": ["mockupdb"],
        },
    },
    "pyramid": {
        "package": "pyramid",
        "deps": {
            "*": ["werkzeug<2.1.0"],
            # Pinned by library in https://github.com/Pylons/pyramid/commit/e239cb693b06e8d01c02dacd2a7b93e5d0a4d5ae
            "<2.1": ["setuptools<82"],
        },
    },
    "pytorch": {
        "package": "torch",
        "python": {
            # torch 2.5 claims Python 3.8 support, but has no wheels for it.
            # https://github.com/pytorch/pytorch/issues/141781
            ">=2.5": ">=3.9",
        },
    },
    "quart": {
        "package": "quart",
        "deps": {
            "*": [
                "quart-auth",
                "pytest-asyncio",
                "pytest-forked",
                "pytest<9.2.0",
                "Werkzeug",
            ],
            ">=0.19,<0.23": ["quart-flask-patch"],
            "<0.19": [
                "blinker<1.6",
                "jinja2<3.1.0",
                "Werkzeug<2.3.0",
                "hypercorn<0.15.0",
            ],
            "py3.8": ["taskgroup==0.0.0a4"],
            "py3.7": ["importlib_metadata"],
        },
        "num_versions": 2,
    },
    "ray": {
        "package": "ray",
        "deps": {
            # Required for pkg_resources import prior to https://github.com/ray-project/ray/commit/7e9043c38d76412c310fcf6e3fff79cb55d481da
            "<2.10": ["setuptools<82"],
        },
        "python": {
            ">0.0,<2.52.0": ">=3.9",
            ">=2.52.0,<2.61.0": ">=3.10",
            ">=2.61.0": ">=3.11",  # Ray dropped 3.10 wheels in https://github.com/ray-project/ray/commit/9121337fd5118a316c35520d849af13e23db21ca
        },
        "num_versions": 2,
    },
    "redis": {
        "package": "redis",
        "include": "!=8.2.0b1",
        "deps": {
            "*": ["fakeredis!=1.7.4", "pytest-asyncio"],
            ">=4.0,<5.0": ["fakeredis<2.31.0"],
            "py3.7,py3.8": ["fakeredis<2.26.0"],
        },
    },
    "redis_py_cluster_legacy": {
        "package": "redis-py-cluster",
        "include": ">=2.1",
        "num_versions": 2,
    },
    "requests": {
        "package": "requests",
        "num_versions": 2,
    },
    "rq": {
        "package": "rq",
        "deps": {
            # https://github.com/jamesls/fakeredis/issues/245
            # https://github.com/cunla/fakeredis-py/issues/341
            "*": ["fakeredis"],
            # RQ commit https://github.com/rq/rq/commit/64cb1a27b9d1f2fd52bbbb5c1e4518c024f74685
            # introduced unguarded access to "addr" from the CLIENT LIST command.
            # The default "addr" value was removed in https://github.com/cunla/fakeredis-py/commit/0441288fb22c8c191fc716b561e0001cf512abe5.
            # from fakeredis.
            ">=1.1.14": ["fakeredis!=2.36.0,!=2.36.1"],
            ">=2.0": ["rq-scheduler"],
            "<0.9": ["fakeredis<1.0", "redis<3.2.2"],
            ">=0.9,<0.14": ["fakeredis>=1.0,<1.7.4"],
            "py3.7": ["fakeredis!=2.26.0"],
        },
        "python": {
            "<0.13": "<3.7",
        },
    },
    "sanic": {
        "package": "sanic",
        "deps": {
            "*": ["websockets<11.0", "aiohttp", "sanic-testing"],
            "<22.9": ["sanic-testing<22.9", "httpx<0.24"],
            # tracerite imports pkg_resources before https://github.com/sanic-org/tracerite/commit/2f68543fab726d12d5c5d71fab584eb42140f410
            "py3.8": ["tracerite<1.1.2", "setuptools<82"],
        },
        "num_versions": 4,
    },
    "spark": {
        "package": "pyspark",
        "python": ">=3.8",
    },
    "sqlalchemy": {
        "package": "sqlalchemy",
        "deps": {
            # Needed to test the asyncio extension. SQLAlchemy 1.4 installs
            # greenlet only on some platforms, 2.x only with an extra.
            "*": ["greenlet"],
        },
    },
    "starlette": {
        "package": "starlette",
        "deps": {
            "*": [
                "pytest-asyncio",
                "python-multipart",
                "requests",
                "jinja2",
                "httpx",
            ],
            # See the comment on FastAPI's httpx bound for more info
            "<0.37.2": ["httpx<0.28.0"],
            # Starlette <0.21 uses anyio.start_blocking_portal which was removed in anyio 4.
            "<0.21": ["anyio<4"],
        },
    },
    "starlite": {
        "package": "starlite",
        "deps": {
            "*": [
                "pytest-asyncio",
                "python-multipart",
                "requests",
                "cryptography",
                "pydantic<2.0.0",
                "httpx<0.28",
            ],
        },
        "python": "<=3.11",
        "include": "!=2.0.0a1,!=2.0.0a2",  # these are not relevant as there will never be a stable 2.0 release (starlite continues as litestar)
        "num_versions": 2,
    },
    "statsig": {
        "package": "statsig",
        "deps": {
            "*": ["typing_extensions"],
        },
        "num_versions": 2,
        "python": "<3.15",
    },
    "strawberry": {
        "package": "strawberry-graphql[fastapi,flask]",
        "deps": {
            "*": ["httpx"],
            "<=0.262.5": ["pydantic<2.11"],
        },
        "num_versions": 2,
    },
    "tornado": {
        "package": "tornado",
        "deps": {
            "*": ["pytest"],
            "<=6.4.1": [
                "pytest<8.2"
            ],  # https://github.com/tornadoweb/tornado/pull/3382
        },
        "num_versions": 2,
    },
    "trytond_wsgi": {
        "package": "trytond",
        "deps": {
            "*": ["werkzeug"],
            "<5.5": ["werkzeug<2.0"],
        },
    },
    "typer": {
        "package": "typer",
        "num_versions": 2,
    },
    "typesafe": {
        "package": "typesafe-sdk",
        "integration_name": "typesafe",
        "deps": {
            "*": ["pytest-asyncio"],
        },
    },
    "unleash": {
        "package": "UnleashClient",
        "num_versions": 2,
    },
}
