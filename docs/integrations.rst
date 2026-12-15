============
Integrations
============

Integrations instrument third-party libraries and frameworks so that the SDK
can automatically capture errors and performance data. Each integration is a
subclass of :py:class:`sentry_sdk.integrations.Integration`.

.. autoclass:: sentry_sdk.integrations.Integration
    :members:

.. autoclass:: sentry_sdk.integrations.DidNotEnable
    :members:


Core and Standard Library
=========================

.. autoclass:: sentry_sdk.integrations.argv.ArgvIntegration
.. autoclass:: sentry_sdk.integrations.atexit.AtexitIntegration
.. autoclass:: sentry_sdk.integrations.dedupe.DedupeIntegration
.. autoclass:: sentry_sdk.integrations.excepthook.ExcepthookIntegration
.. autoclass:: sentry_sdk.integrations.executing.ExecutingIntegration
.. autoclass:: sentry_sdk.integrations.gnu_backtrace.GnuBacktraceIntegration
.. autoclass:: sentry_sdk.integrations.modules.ModulesIntegration
.. autoclass:: sentry_sdk.integrations.pure_eval.PureEvalIntegration
.. autoclass:: sentry_sdk.integrations.socket.SocketIntegration
.. autoclass:: sentry_sdk.integrations.stdlib.StdlibIntegration
.. autoclass:: sentry_sdk.integrations.sys_exit.SysExitIntegration
.. autoclass:: sentry_sdk.integrations.threading.ThreadingIntegration
.. autoclass:: sentry_sdk.integrations.unraisablehook.UnraisablehookIntegration


Web Frameworks and Middleware
=============================

.. autoclass:: sentry_sdk.integrations.asgi.SentryAsgiMiddleware
.. autoclass:: sentry_sdk.integrations.bottle.BottleIntegration
.. autoclass:: sentry_sdk.integrations.chalice.ChaliceIntegration
.. autoclass:: sentry_sdk.integrations.django.DjangoIntegration
.. autoclass:: sentry_sdk.integrations.falcon.FalconIntegration
.. autoclass:: sentry_sdk.integrations.fastapi.FastApiIntegration
.. autoclass:: sentry_sdk.integrations.flask.FlaskIntegration
.. autoclass:: sentry_sdk.integrations.litestar.LitestarIntegration
.. autoclass:: sentry_sdk.integrations.pyramid.PyramidIntegration
.. autoclass:: sentry_sdk.integrations.quart.QuartIntegration
.. autoclass:: sentry_sdk.integrations.sanic.SanicIntegration
.. autoclass:: sentry_sdk.integrations.starlette.StarletteIntegration
.. autoclass:: sentry_sdk.integrations.starlite.StarliteIntegration
.. autoclass:: sentry_sdk.integrations.tornado.TornadoIntegration
.. autoclass:: sentry_sdk.integrations.trytond.TrytondWSGIIntegration
.. autoclass:: sentry_sdk.integrations.typer.TyperIntegration
.. autoclass:: sentry_sdk.integrations.wsgi.SentryWsgiMiddleware


Networking and Async
====================

.. autoclass:: sentry_sdk.integrations.aiohttp.AioHttpIntegration
.. autoclass:: sentry_sdk.integrations.asyncio.AsyncioIntegration
.. autoclass:: sentry_sdk.integrations.httpx.HttpxIntegration
.. autoclass:: sentry_sdk.integrations.httpx2.Httpx2Integration
.. autoclass:: sentry_sdk.integrations.pyreqwest.PyreqwestIntegration


Databases and Data Stores
=========================

.. autoclass:: sentry_sdk.integrations.aiomysql.AioMySQLIntegration
.. autoclass:: sentry_sdk.integrations.asyncpg.AsyncPGIntegration
.. autoclass:: sentry_sdk.integrations.clickhouse_driver.ClickhouseDriverIntegration
.. autoclass:: sentry_sdk.integrations.elasticsearch.ElasticsearchIntegration
.. autoclass:: sentry_sdk.integrations.pymongo.PyMongoIntegration
.. autoclass:: sentry_sdk.integrations.redis.RedisIntegration
.. autoclass:: sentry_sdk.integrations.sqlalchemy.SqlalchemyIntegration


Task Queues and Background Jobs
===============================

.. autoclass:: sentry_sdk.integrations.apscheduler.APSchedulerIntegration
.. autoclass:: sentry_sdk.integrations.arq.ArqIntegration
.. autoclass:: sentry_sdk.integrations.beam.BeamIntegration
.. autoclass:: sentry_sdk.integrations.celery.CeleryIntegration
.. autoclass:: sentry_sdk.integrations.dramatiq.DramatiqIntegration
.. autoclass:: sentry_sdk.integrations.huey.HueyIntegration
.. autoclass:: sentry_sdk.integrations.rq.RqIntegration


GraphQL and RPC
===============

.. autoclass:: sentry_sdk.integrations.ariadne.AriadneIntegration
.. autoclass:: sentry_sdk.integrations.gql.GQLIntegration
.. autoclass:: sentry_sdk.integrations.graphene.GrapheneIntegration
.. autoclass:: sentry_sdk.integrations.grpc.GRPCIntegration
.. autoclass:: sentry_sdk.integrations.strawberry.StrawberryIntegration


AI and LLM
==========

.. autoclass:: sentry_sdk.integrations.anthropic.AnthropicIntegration
.. autoclass:: sentry_sdk.integrations.cohere.CohereIntegration
.. autoclass:: sentry_sdk.integrations.google_genai.GoogleGenAIIntegration
.. autoclass:: sentry_sdk.integrations.huggingface_hub.HuggingfaceHubIntegration
.. autoclass:: sentry_sdk.integrations.langchain.LangchainIntegration
.. autoclass:: sentry_sdk.integrations.langgraph.LanggraphIntegration
.. autoclass:: sentry_sdk.integrations.litellm.LiteLLMIntegration
.. autoclass:: sentry_sdk.integrations.mcp.MCPIntegration
.. autoclass:: sentry_sdk.integrations.mistral.MistralIntegration
.. autoclass:: sentry_sdk.integrations.openai.OpenAIIntegration
.. autoclass:: sentry_sdk.integrations.openai_agents.OpenAIAgentsIntegration
.. autoclass:: sentry_sdk.integrations.pydantic_ai.PydanticAIIntegration


Cloud and Serverless
====================

.. autoclass:: sentry_sdk.integrations.aws_lambda.AwsLambdaIntegration
.. autoclass:: sentry_sdk.integrations.boto3.Boto3Integration
.. autoclass:: sentry_sdk.integrations.cloud_resource_context.CloudResourceContextIntegration
.. autoclass:: sentry_sdk.integrations.gcp.GcpIntegration
.. autoclass:: sentry_sdk.integrations.ray.RayIntegration
.. autoclass:: sentry_sdk.integrations.spark.SparkIntegration
.. autoclass:: sentry_sdk.integrations.spark.SparkWorkerIntegration


Logging
=======

.. module:: sentry_sdk.integrations.logging

.. autofunction:: ignore_logger
.. autofunction:: ignore_logger_for_events
.. autofunction:: unignore_logger
.. autofunction:: unignore_logger_for_events

.. autoclass:: LoggingIntegration

.. autoclass:: EventHandler

.. autoclass:: BreadcrumbHandler

.. autoclass:: LogsHandler

.. autoclass:: sentry_sdk.integrations.loguru.LoguruIntegration


Other Integrations
==================

.. autoclass:: sentry_sdk.integrations.launchdarkly.LaunchDarklyIntegration
.. autoclass:: sentry_sdk.integrations.openfeature.OpenFeatureIntegration
.. autoclass:: sentry_sdk.integrations.otlp.OTLPIntegration
.. autoclass:: sentry_sdk.integrations.rust_tracing.RustTracingIntegration
.. autoclass:: sentry_sdk.integrations.statsig.StatsigIntegration
.. autoclass:: sentry_sdk.integrations.typesafe.TypeSafeIntegration
.. autoclass:: sentry_sdk.integrations.unleash.UnleashIntegration
