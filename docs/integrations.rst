============
Integrations
============

Integrations instrument third-party libraries and frameworks so that the SDK
can automatically capture errors and performance data. Each integration is a
subclass of :py:class:`sentry_sdk.integrations.Integration`. See the
`integrations documentation <https://docs.sentry.io/platforms/python/integrations/>`_
for the list of available integrations and their options.

.. autoclass:: sentry_sdk.integrations.Integration
    :members:

.. autoclass:: sentry_sdk.integrations.DidNotEnable

Logging
=======

.. module:: sentry_sdk.integrations.logging

.. autofunction:: ignore_logger
.. autofunction:: ignore_logger_for_events
.. autofunction:: unignore_logger
.. autofunction:: unignore_logger_for_events

.. autoclass:: EventHandler

.. autoclass:: BreadcrumbHandler
