========
API Docs
========

Core
====

.. autoclass:: sentry_sdk.Scope
    :members:

.. autoclass:: sentry_sdk.Client
    :members:
    :special-members: __init__

.. autoclass:: sentry_sdk.consts.ClientConstructor
    :members:
    :special-members: __init__

.. autoclass:: sentry_sdk.client.BaseClient
    :members:

.. autoclass:: sentry_sdk.client.NonRecordingClient
    :members:

.. py:class:: sentry_sdk.NonRecordingClient

   Alias for :py:class:`sentry_sdk.client.NonRecordingClient`.

.. autoclass:: sentry_sdk.client._Client
    :members:

.. autoclass:: sentry_sdk.Transport
    :members:

.. autoclass:: sentry_sdk.HttpTransport
    :members:


Tracing
=======

.. autoclass:: sentry_sdk.traces.Span
    :members:

.. autoclass:: sentry_sdk.traces.NoOpSpan
    :members:

.. autoclass:: sentry_sdk.traces.SpanStatus
    :members:

.. autoclass:: sentry_sdk.tracing_utils.Baggage
    :members:


Other Types
===========

.. autoclass:: sentry_sdk.utils.Dsn
    :members:

.. autoclass:: sentry_sdk.utils.BadDsn
    :members:

.. autoclass:: sentry_sdk.session.Session
    :members:

.. autoclass:: sentry_sdk.attachments.Attachment
    :members:

.. autoclass:: sentry_sdk.monitor.Monitor
    :members:

.. autoclass:: sentry_sdk.envelope.Envelope
    :members:

.. autoclass:: sentry_sdk.envelope.Item
    :members:

.. automodule:: sentry_sdk._types
    :members: AnnotatedValue
