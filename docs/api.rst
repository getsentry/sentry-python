=============
Top Level API
=============

This is the user facing API of the SDK. It's exposed as ``sentry_sdk``.
With this API you can implement a custom performance monitoring or error reporting solution.

Initializing the SDK
====================

.. autoclass:: sentry_sdk.client.ClientConstructor
   :members:
   :undoc-members:
   :special-members: __init__
   :noindex:

Capturing Data
==============

.. autofunction:: sentry_sdk.api.capture_event
.. autofunction:: sentry_sdk.api.capture_exception
.. autofunction:: sentry_sdk.api.capture_message
.. autofunction:: sentry_sdk.api.last_event_id


Enriching Events
================

.. autofunction:: sentry_sdk.api.add_attachment
.. autofunction:: sentry_sdk.api.add_breadcrumb
.. autofunction:: sentry_sdk.api.set_attribute
.. autofunction:: sentry_sdk.api.set_attributes
.. autofunction:: sentry_sdk.api.remove_attribute
.. autofunction:: sentry_sdk.api.set_context
.. autofunction:: sentry_sdk.api.set_extra
.. autofunction:: sentry_sdk.api.set_level
.. autofunction:: sentry_sdk.api.set_tag
.. autofunction:: sentry_sdk.api.set_tags
.. autofunction:: sentry_sdk.api.set_user


Performance Monitoring
======================

.. autofunction:: sentry_sdk.api.trace
.. autofunction:: sentry_sdk.api.continue_trace
.. autofunction:: sentry_sdk.api.new_trace
.. autofunction:: sentry_sdk.api.get_current_span
.. autofunction:: sentry_sdk.api.start_span
.. autofunction:: sentry_sdk.api.set_transaction_name


Distributed Tracing
===================

.. autofunction:: sentry_sdk.api.get_baggage
.. autofunction:: sentry_sdk.api.get_traceparent


Client Management
=================

.. autofunction:: sentry_sdk.api.is_initialized
.. autofunction:: sentry_sdk.api.get_client
.. autofunction:: sentry_sdk.api.flush
.. autofunction:: sentry_sdk.api.flush_async


Sessions
========

.. autofunction:: sentry_sdk.api.start_session
.. autofunction:: sentry_sdk.api.end_session


Managing Scope (advanced)
=========================

.. autofunction:: sentry_sdk.api.new_scope
.. autofunction:: sentry_sdk.api.isolation_scope
.. autofunction:: sentry_sdk.api.get_global_scope
.. autofunction:: sentry_sdk.api.get_isolation_scope
.. autofunction:: sentry_sdk.api.get_current_scope


Cron Monitoring
===============

.. autoclass:: sentry_sdk.api.monitor


Logging
=======

.. autofunction:: sentry_sdk.logger.trace
.. autofunction:: sentry_sdk.logger.debug
.. autofunction:: sentry_sdk.logger.info
.. autofunction:: sentry_sdk.logger.warning
.. autofunction:: sentry_sdk.logger.error
.. autofunction:: sentry_sdk.logger.fatal


Metrics
=======

.. autofunction:: sentry_sdk.metrics.count
.. autofunction:: sentry_sdk.metrics.gauge
.. autofunction:: sentry_sdk.metrics.distribution


Profiling
=========

.. autofunction:: sentry_sdk.profiler.start_profiler
.. autofunction:: sentry_sdk.profiler.stop_profiler
