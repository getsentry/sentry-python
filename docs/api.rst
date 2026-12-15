=============
Top Level API
=============

This is the user facing API of the SDK. It's exposed as ``sentry_sdk``.
With this API you can implement a custom performance monitoring or error reporting solution.

Top-Level Objects
=================

The top-level ``sentry_sdk`` namespace also exposes ``sentry_sdk.Scope``,
``sentry_sdk.Client``, ``sentry_sdk.Transport``, ``sentry_sdk.HttpTransport``,
``sentry_sdk.VERSION`` and ``sentry_sdk.integrations``. See :doc:`apidocs`
for the documentation of these objects.

Initializing the SDK
====================

.. autofunction:: sentry_sdk.api.init

See :py:class:`sentry_sdk.consts.ClientConstructor` for the full list of
supported initialization options.

.. autofunction:: sentry_sdk.api.is_initialized
.. autofunction:: sentry_sdk.api.get_client
.. autofunction:: sentry_sdk.api.flush
.. autofunction:: sentry_sdk.api.flush_async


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
   :members:


Logging
=======

.. module:: sentry_sdk.logger

.. py:function:: sentry_sdk.logger.trace(message, **kwargs)

   Capture a log entry with ``trace`` severity.

   :param message: The log message, optionally containing ``{}`` format
       placeholders.
   :param kwargs: Additional keyword arguments are included as message
       parameters. Use ``attributes`` to attach structured attributes.

.. py:function:: sentry_sdk.logger.debug(message, **kwargs)

   Capture a log entry with ``debug`` severity.

.. py:function:: sentry_sdk.logger.info(message, **kwargs)

   Capture a log entry with ``info`` severity.

.. py:function:: sentry_sdk.logger.warning(message, **kwargs)

   Capture a log entry with ``warning`` severity.

.. py:function:: sentry_sdk.logger.error(message, **kwargs)

   Capture a log entry with ``error`` severity.

.. py:function:: sentry_sdk.logger.fatal(message, **kwargs)

   Capture a log entry with ``fatal`` severity.


Metrics
=======

.. module:: sentry_sdk.metrics

.. py:function:: sentry_sdk.metrics.count(name, value, unit=None, attributes=None)

   Increment a counter metric.

   :param name: The metric name.
   :param value: The amount to increment the counter by.
   :param unit: Optional unit for the metric.
   :param attributes: Optional dictionary of attributes to attach to the
       metric.
   :returns: None.

.. py:function:: sentry_sdk.metrics.gauge(name, value, unit=None, attributes=None)

   Record a gauge metric.

   :param name: The metric name.
   :param value: The current value of the gauge.
   :param unit: Optional unit for the metric.
   :param attributes: Optional dictionary of attributes to attach to the
       metric.
   :returns: None.

.. py:function:: sentry_sdk.metrics.distribution(name, value, unit=None, attributes=None)

   Record a distribution metric.

   :param name: The metric name.
   :param value: The observed value.
   :param unit: Optional unit for the metric.
   :param attributes: Optional dictionary of attributes to attach to the
       metric.
   :returns: None.


Profiling
=========

.. module:: sentry_sdk.profiler

.. py:function:: sentry_sdk.profiler.start_profiler()

   Start the continuous profiler if it is configured.

   :returns: None.

.. py:function:: sentry_sdk.profiler.stop_profiler()

   Stop the continuous profiler if it is running.

   :returns: None.
