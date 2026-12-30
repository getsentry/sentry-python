import os
from datetime import datetime

import pytest
from django.contrib.auth.models import User
from django.db import connections, transaction

try:
    from django.urls import reverse
except ImportError:
    from django.core.urlresolvers import reverse

from sentry_conventions.attributes import ATTRIBUTE
from werkzeug.test import Client

import sentry_sdk
from sentry_sdk.consts import SPANNAME
from sentry_sdk.integrations.django import DjangoIntegration
from tests.integrations.django.myapp.wsgi import application
from tests.integrations.django.utils import pytest_mark_django_db_decorator


@pytest.fixture
def client():
    return Client(application)


@pytest.mark.forked
@pytest_mark_django_db_decorator(transaction=True)
def test_db_transaction_spans_disabled_no_autocommit(
    sentry_init,
    client,
    capture_items,
):
    sentry_init(
        integrations=[DjangoIntegration()],
        traces_sample_rate=1.0,
    )

    if "postgres" not in connections:
        pytest.skip("postgres tests disabled")

    # trigger Django to open a new connection by marking the existing one as None.
    connections["postgres"].connection = None

    items = capture_items("span")

    client.get(reverse("postgres_insert_orm_no_autocommit_rollback"))
    client.get(reverse("postgres_insert_orm_no_autocommit"))

    with sentry_sdk.start_span(name="custom parent"):
        from django.db import connection, transaction

        cursor = connection.cursor()

        query = """INSERT INTO auth_user (
    password,
    is_superuser,
    username,
    first_name,
    last_name,
    email,
    is_staff,
    is_active,
    date_joined
)
VALUES ('password', false, %s, %s, %s, %s, false, true, %s);"""

        query_list = (
            (
                "user1",
                "John",
                "Doe",
                "user1@example.com",
                datetime(1970, 1, 1),
            ),
            (
                "user2",
                "Max",
                "Mustermann",
                "user2@example.com",
                datetime(1970, 1, 1),
            ),
        )

        transaction.set_autocommit(False)
        cursor.executemany(query, query_list)
        transaction.rollback()
        transaction.set_autocommit(True)

    with sentry_sdk.start_span(name="custom parent"):
        from django.db import connection, transaction

        cursor = connection.cursor()

        query = """INSERT INTO auth_user (
    password,
    is_superuser,
    username,
    first_name,
    last_name,
    email,
    is_staff,
    is_active,
    date_joined
)
VALUES ('password', false, %s, %s, %s, %s, false, true, %s);"""

        query_list = (
            (
                "user1",
                "John",
                "Doe",
                "user1@example.com",
                datetime(1970, 1, 1),
            ),
            (
                "user2",
                "Max",
                "Mustermann",
                "user2@example.com",
                datetime(1970, 1, 1),
            ),
        )

        transaction.set_autocommit(False)
        cursor.executemany(query, query_list)
        transaction.commit()
        transaction.set_autocommit(True)

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    postgres_rollback = spans[4]
    assert postgres_rollback["is_segment"] is True
    postgres_commit = spans[9]
    assert postgres_commit["is_segment"] is True
    sqlite_rollback = spans[11]
    assert sqlite_rollback["is_segment"] is True
    sqlite_commit = spans[13]
    assert sqlite_commit["is_segment"] is True

    # Ensure operation is persisted
    assert User.objects.using("postgres").exists()

    assert (
        postgres_rollback["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.http.django"
    )
    assert postgres_commit["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.http.django"
    assert sqlite_rollback["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "manual"
    assert sqlite_commit["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "manual"

    commit_spans = [
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.DB_OPERATION_NAME) == SPANNAME.DB_COMMIT
        or span["attributes"].get(ATTRIBUTE.DB_OPERATION_NAME) == SPANNAME.DB_ROLLBACK
    ]
    assert len(commit_spans) == 0


@pytest.mark.forked
@pytest_mark_django_db_decorator(transaction=True)
def test_db_transaction_spans_disabled_atomic(
    sentry_init,
    client,
    capture_items,
):
    sentry_init(
        integrations=[DjangoIntegration()],
        traces_sample_rate=1.0,
    )

    if "postgres" not in connections:
        pytest.skip("postgres tests disabled")

    # trigger Django to open a new connection by marking the existing one as None.
    connections["postgres"].connection = None

    items = capture_items("span")

    client.get(reverse("postgres_insert_orm_atomic_rollback"))
    client.get(reverse("postgres_insert_orm_atomic"))

    with sentry_sdk.start_span(name="custom parent"):
        from django.db import connection, transaction

        with transaction.atomic():
            cursor = connection.cursor()

            query = """INSERT INTO auth_user (
    password,
    is_superuser,
    username,
    first_name,
    last_name,
    email,
    is_staff,
    is_active,
    date_joined
)
VALUES ('password', false, %s, %s, %s, %s, false, true, %s);"""

            query_list = (
                (
                    "user1",
                    "John",
                    "Doe",
                    "user1@example.com",
                    datetime(1970, 1, 1),
                ),
                (
                    "user2",
                    "Max",
                    "Mustermann",
                    "user2@example.com",
                    datetime(1970, 1, 1),
                ),
            )
            cursor.executemany(query, query_list)
            transaction.set_rollback(True)

    with sentry_sdk.start_span(name="custom parent"):
        from django.db import connection, transaction

        with transaction.atomic():
            cursor = connection.cursor()

            query = """INSERT INTO auth_user (
    password,
    is_superuser,
    username,
    first_name,
    last_name,
    email,
    is_staff,
    is_active,
    date_joined
)
VALUES ('password', false, %s, %s, %s, %s, false, true, %s);"""

            query_list = (
                (
                    "user1",
                    "John",
                    "Doe",
                    "user1@example.com",
                    datetime(1970, 1, 1),
                ),
                (
                    "user2",
                    "Max",
                    "Mustermann",
                    "user2@example.com",
                    datetime(1970, 1, 1),
                ),
            )
            cursor.executemany(query, query_list)

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    postgres_rollback = spans[4]
    assert postgres_rollback["is_segment"] is True
    postgres_commit = spans[9]
    assert postgres_commit["is_segment"] is True
    sqlite_rollback = spans[12]
    assert sqlite_rollback["is_segment"] is True
    sqlite_commit = spans[15]
    assert sqlite_commit["is_segment"] is True

    commit_spans = [
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.DB_OPERATION_NAME) == SPANNAME.DB_COMMIT
        or span["attributes"].get(ATTRIBUTE.DB_OPERATION_NAME) == SPANNAME.DB_ROLLBACK
    ]
    assert len(commit_spans) == 0


@pytest.mark.forked
@pytest_mark_django_db_decorator(transaction=True)
def test_db_no_autocommit_execute(
    sentry_init,
    client,
    capture_items,
):
    sentry_init(
        integrations=[DjangoIntegration(db_transaction_spans=True)],
        traces_sample_rate=1.0,
    )

    if "postgres" not in connections:
        pytest.skip("postgres tests disabled")

    # trigger Django to open a new connection by marking the existing one as None.
    connections["postgres"].connection = None

    items = capture_items("span")

    client.get(reverse("postgres_insert_orm_no_autocommit"))

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Ensure operation is persisted
    assert User.objects.using("postgres").exists()

    assert spans[5]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.http.django"

    commit_spans = [
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.DB_OPERATION_NAME) == SPANNAME.DB_COMMIT
    ]

    assert len(commit_spans) == 1
    commit_span = commit_spans[0]

    assert commit_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.django"

    # Verify other database attributes
    assert commit_span["attributes"].get(ATTRIBUTE.DB_SYSTEM_NAME) == "postgresql"
    conn_params = connections["postgres"].get_connection_params()
    assert commit_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) is not None
    assert commit_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) == conn_params.get(
        "database"
    ) or conn_params.get("dbname")
    assert commit_span["attributes"].get(ATTRIBUTE.SERVER_ADDRESS) == os.environ.get(
        "SENTRY_PYTHON_TEST_POSTGRES_HOST", "localhost"
    )
    assert commit_span["attributes"].get(ATTRIBUTE.SERVER_PORT) == os.environ.get(
        "SENTRY_PYTHON_TEST_POSTGRES_PORT", "5432"
    )

    insert_spans = [span for span in spans if span["name"].startswith("INSERT INTO")]
    assert len(insert_spans) == 1
    insert_span = insert_spans[0]

    # Verify query and commit statements are siblings
    assert commit_span["parent_span_id"] == insert_span["parent_span_id"]


@pytest.mark.forked
@pytest_mark_django_db_decorator(transaction=True)
def test_db_no_autocommit_executemany(
    sentry_init,
    capture_items,
):
    sentry_init(
        integrations=[DjangoIntegration(db_transaction_spans=True)],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        from django.db import connection, transaction

        cursor = connection.cursor()

        query = """INSERT INTO auth_user (
    password,
    is_superuser,
    username,
    first_name,
    last_name,
    email,
    is_staff,
    is_active,
    date_joined
)
VALUES ('password', false, %s, %s, %s, %s, false, true, %s);"""

        query_list = (
            (
                "user1",
                "John",
                "Doe",
                "user1@example.com",
                datetime(1970, 1, 1),
            ),
            (
                "user2",
                "Max",
                "Mustermann",
                "user2@example.com",
                datetime(1970, 1, 1),
            ),
        )

        transaction.set_autocommit(False)
        cursor.executemany(query, query_list)
        transaction.commit()
        transaction.set_autocommit(True)

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Ensure operation is persisted
    assert User.objects.exists()

    assert spans[2]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "manual"
    assert spans[0]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.django"

    commit_spans = [
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.DB_OPERATION_NAME) == SPANNAME.DB_COMMIT
    ]

    assert len(commit_spans) == 1
    commit_span = commit_spans[0]

    assert commit_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.django"

    # Verify other database attributes
    assert commit_span["attributes"].get(ATTRIBUTE.DB_SYSTEM_NAME) == "sqlite"
    assert commit_span["attributes"].get(ATTRIBUTE.DB_DRIVER_NAME) == "sqlite3"
    conn_params = connection.get_connection_params()
    assert commit_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) is not None
    assert commit_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) == conn_params.get(
        "database"
    ) or conn_params.get("dbname")

    insert_spans = [span for span in spans if span["name"].startswith("INSERT INTO")]

    # Verify queries and commit statements are siblings
    for insert_span in insert_spans:
        assert commit_span["parent_span_id"] == insert_span["parent_span_id"]


@pytest.mark.forked
@pytest_mark_django_db_decorator(transaction=True)
def test_db_no_autocommit_rollback_execute(
    sentry_init,
    client,
    capture_items,
):
    sentry_init(
        integrations=[DjangoIntegration(db_transaction_spans=True)],
        traces_sample_rate=1.0,
    )

    if "postgres" not in connections:
        pytest.skip("postgres tests disabled")

    # trigger Django to open a new connection by marking the existing one as None.
    connections["postgres"].connection = None

    items = capture_items("span")

    client.get(reverse("postgres_insert_orm_no_autocommit_rollback"))

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Ensure operation is rolled back
    assert not User.objects.using("postgres").exists()

    assert spans[5]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.http.django"

    rollback_spans = [
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.DB_OPERATION_NAME) == SPANNAME.DB_ROLLBACK
    ]

    assert len(rollback_spans) == 1
    rollback_span = rollback_spans[0]

    assert rollback_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.django"

    # Verify other database attributes
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_SYSTEM_NAME) == "postgresql"
    conn_params = connections["postgres"].get_connection_params()
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) is not None
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) == conn_params.get(
        "database"
    ) or conn_params.get("dbname")
    assert rollback_span["attributes"].get(ATTRIBUTE.SERVER_ADDRESS) == os.environ.get(
        "SENTRY_PYTHON_TEST_POSTGRES_HOST", "localhost"
    )
    assert rollback_span["attributes"].get(ATTRIBUTE.SERVER_PORT) == os.environ.get(
        "SENTRY_PYTHON_TEST_POSTGRES_PORT", "5432"
    )

    insert_spans = [span for span in spans if span["name"].startswith("INSERT INTO")]
    assert len(insert_spans) == 1
    insert_span = insert_spans[0]

    # Verify query and rollback statements are siblings
    assert rollback_span["parent_span_id"] == insert_span["parent_span_id"]


@pytest.mark.forked
@pytest_mark_django_db_decorator(transaction=True)
def test_db_no_autocommit_rollback_executemany(
    sentry_init,
    capture_items,
):
    sentry_init(
        integrations=[DjangoIntegration(db_transaction_spans=True)],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        from django.db import connection, transaction

        cursor = connection.cursor()

        query = """INSERT INTO auth_user (
    password,
    is_superuser,
    username,
    first_name,
    last_name,
    email,
    is_staff,
    is_active,
    date_joined
)
VALUES ('password', false, %s, %s, %s, %s, false, true, %s);"""

        query_list = (
            (
                "user1",
                "John",
                "Doe",
                "user1@example.com",
                datetime(1970, 1, 1),
            ),
            (
                "user2",
                "Max",
                "Mustermann",
                "user2@example.com",
                datetime(1970, 1, 1),
            ),
        )

        transaction.set_autocommit(False)
        cursor.executemany(query, query_list)
        transaction.rollback()
        transaction.set_autocommit(True)

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Ensure operation is rolled back
    assert not User.objects.exists()

    assert spans[2]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "manual"
    assert spans[0]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.django"

    rollback_spans = [
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.DB_OPERATION_NAME) == SPANNAME.DB_ROLLBACK
    ]
    assert len(rollback_spans) == 1
    rollback_span = rollback_spans[0]

    assert rollback_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.django"

    # Verify other database attributes
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_SYSTEM_NAME) == "sqlite"
    conn_params = connection.get_connection_params()
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) is not None
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) == conn_params.get(
        "database"
    ) or conn_params.get("dbname")

    insert_spans = [span for span in spans if span["name"].startswith("INSERT INTO")]

    # Verify queries and rollback statements are siblings
    for insert_span in insert_spans:
        assert rollback_span["parent_span_id"] == insert_span["parent_span_id"]


@pytest.mark.forked
@pytest_mark_django_db_decorator(transaction=True)
def test_db_atomic_execute(
    sentry_init,
    client,
    capture_items,
):
    sentry_init(
        integrations=[DjangoIntegration(db_transaction_spans=True)],
        traces_sample_rate=1.0,
    )

    if "postgres" not in connections:
        pytest.skip("postgres tests disabled")

    # trigger Django to open a new connection by marking the existing one as None.
    connections["postgres"].connection = None

    items = capture_items("span")

    client.get(reverse("postgres_insert_orm_atomic"))

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Ensure operation is persisted
    assert User.objects.using("postgres").exists()

    assert spans[5]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.http.django"

    commit_spans = [
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.DB_OPERATION_NAME) == SPANNAME.DB_COMMIT
    ]

    assert len(commit_spans) == 1
    commit_span = commit_spans[0]

    assert commit_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.django"

    # Verify other database attributes
    assert commit_span["attributes"].get(ATTRIBUTE.DB_SYSTEM_NAME) == "postgresql"
    conn_params = connections["postgres"].get_connection_params()
    assert commit_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) is not None
    assert commit_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) == conn_params.get(
        "database"
    ) or conn_params.get("dbname")
    assert commit_span["attributes"].get(ATTRIBUTE.SERVER_ADDRESS) == os.environ.get(
        "SENTRY_PYTHON_TEST_POSTGRES_HOST", "localhost"
    )
    assert commit_span["attributes"].get(ATTRIBUTE.SERVER_PORT) == os.environ.get(
        "SENTRY_PYTHON_TEST_POSTGRES_PORT", "5432"
    )

    insert_spans = [span for span in spans if span["name"].startswith("INSERT INTO")]
    assert len(insert_spans) == 1
    insert_span = insert_spans[0]

    # Verify query and commit statements are siblings
    assert commit_span["parent_span_id"] == insert_span["parent_span_id"]


@pytest.mark.forked
@pytest_mark_django_db_decorator(transaction=True)
def test_db_atomic_executemany(
    sentry_init,
    capture_items,
):
    sentry_init(
        integrations=[DjangoIntegration(db_transaction_spans=True)],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        from django.db import connection, transaction

        with transaction.atomic():
            cursor = connection.cursor()

            query = """INSERT INTO auth_user (
    password,
    is_superuser,
    username,
    first_name,
    last_name,
    email,
    is_staff,
    is_active,
    date_joined
)
VALUES ('password', false, %s, %s, %s, %s, false, true, %s);"""

            query_list = (
                (
                    "user1",
                    "John",
                    "Doe",
                    "user1@example.com",
                    datetime(1970, 1, 1),
                ),
                (
                    "user2",
                    "Max",
                    "Mustermann",
                    "user2@example.com",
                    datetime(1970, 1, 1),
                ),
            )
            cursor.executemany(query, query_list)

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Ensure operation is persisted
    assert User.objects.exists()

    assert spans[3]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "manual"

    commit_spans = [
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.DB_OPERATION_NAME) == SPANNAME.DB_COMMIT
    ]
    assert len(commit_spans) == 1
    commit_span = commit_spans[0]

    assert commit_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.django"

    # Verify other database attributes
    assert commit_span["attributes"].get(ATTRIBUTE.DB_SYSTEM_NAME) == "sqlite"
    assert commit_span["attributes"].get(ATTRIBUTE.DB_DRIVER_NAME) == "sqlite3"
    conn_params = connection.get_connection_params()
    assert commit_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) is not None
    assert commit_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) == conn_params.get(
        "database"
    ) or conn_params.get("dbname")

    insert_spans = [span for span in spans if span["name"].startswith("INSERT INTO")]

    # Verify queries and commit statements are siblings
    for insert_span in insert_spans:
        assert commit_span["parent_span_id"] == insert_span["parent_span_id"]


@pytest.mark.forked
@pytest_mark_django_db_decorator(transaction=True)
def test_db_atomic_rollback_execute(
    sentry_init,
    client,
    capture_items,
):
    sentry_init(
        integrations=[DjangoIntegration(db_transaction_spans=True)],
        traces_sample_rate=1.0,
    )

    if "postgres" not in connections:
        pytest.skip("postgres tests disabled")

    # trigger Django to open a new connection by marking the existing one as None.
    connections["postgres"].connection = None

    items = capture_items("span")

    client.get(reverse("postgres_insert_orm_atomic_rollback"))

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Ensure operation is rolled back
    assert not User.objects.using("postgres").exists()

    assert spans[5]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.http.django"

    rollback_spans = [
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.DB_OPERATION_NAME) == SPANNAME.DB_ROLLBACK
    ]

    assert len(rollback_spans) == 1
    rollback_span = rollback_spans[0]

    assert rollback_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.django"

    # Verify other database attributes
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_SYSTEM_NAME) == "postgresql"
    conn_params = connections["postgres"].get_connection_params()
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) is not None
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) == conn_params.get(
        "database"
    ) or conn_params.get("dbname")
    assert rollback_span["attributes"].get(ATTRIBUTE.SERVER_ADDRESS) == os.environ.get(
        "SENTRY_PYTHON_TEST_POSTGRES_HOST", "localhost"
    )
    assert rollback_span["attributes"].get(ATTRIBUTE.SERVER_PORT) == os.environ.get(
        "SENTRY_PYTHON_TEST_POSTGRES_PORT", "5432"
    )

    insert_spans = [span for span in spans if span["name"].startswith("INSERT INTO")]

    assert len(insert_spans) == 1
    insert_span = insert_spans[0]

    # Verify query and rollback statements are siblings
    assert rollback_span["parent_span_id"] == insert_span["parent_span_id"]


@pytest.mark.forked
@pytest_mark_django_db_decorator(transaction=True)
def test_db_atomic_rollback_executemany(
    sentry_init,
    capture_items,
):
    sentry_init(
        integrations=[DjangoIntegration(db_transaction_spans=True)],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        from django.db import connection, transaction

        with transaction.atomic():
            cursor = connection.cursor()

            query = """INSERT INTO auth_user (
    password,
    is_superuser,
    username,
    first_name,
    last_name,
    email,
    is_staff,
    is_active,
    date_joined
)
VALUES ('password', false, %s, %s, %s, %s, false, true, %s);"""

            query_list = (
                (
                    "user1",
                    "John",
                    "Doe",
                    "user1@example.com",
                    datetime(1970, 1, 1),
                ),
                (
                    "user2",
                    "Max",
                    "Mustermann",
                    "user2@example.com",
                    datetime(1970, 1, 1),
                ),
            )
            cursor.executemany(query, query_list)
            transaction.set_rollback(True)

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Ensure operation is rolled back
    assert not User.objects.exists()

    assert spans[3]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "manual"

    rollback_spans = [
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.DB_OPERATION_NAME) == SPANNAME.DB_ROLLBACK
    ]

    assert len(rollback_spans) == 1
    rollback_span = rollback_spans[0]

    assert rollback_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.django"

    # Verify other database attributes
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_SYSTEM_NAME) == "sqlite"
    conn_params = connection.get_connection_params()
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) is not None
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) == conn_params.get(
        "database"
    ) or conn_params.get("dbname")

    insert_spans = [span for span in spans if span["name"].startswith("INSERT INTO")]

    # Verify queries and rollback statements are siblings
    for insert_span in insert_spans:
        assert rollback_span["parent_span_id"] == insert_span["parent_span_id"]


@pytest.mark.forked
@pytest_mark_django_db_decorator(transaction=True)
def test_db_atomic_execute_exception(
    sentry_init,
    client,
    capture_items,
):
    sentry_init(
        integrations=[DjangoIntegration(db_transaction_spans=True)],
        traces_sample_rate=1.0,
    )

    if "postgres" not in connections:
        pytest.skip("postgres tests disabled")

    # trigger Django to open a new connection by marking the existing one as None.
    connections["postgres"].connection = None

    items = capture_items("span")

    client.get(reverse("postgres_insert_orm_atomic_exception"))

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Ensure operation is rolled back
    assert not User.objects.using("postgres").exists()

    assert spans[5]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.http.django"

    rollback_spans = [
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.DB_OPERATION_NAME) == SPANNAME.DB_ROLLBACK
    ]

    assert len(rollback_spans) == 1
    rollback_span = rollback_spans[0]

    assert rollback_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.django"

    # Verify other database attributes
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_SYSTEM_NAME) == "postgresql"
    conn_params = connections["postgres"].get_connection_params()
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) is not None
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) == conn_params.get(
        "database"
    ) or conn_params.get("dbname")
    assert rollback_span["attributes"].get(ATTRIBUTE.SERVER_ADDRESS) == os.environ.get(
        "SENTRY_PYTHON_TEST_POSTGRES_HOST", "localhost"
    )
    assert rollback_span["attributes"].get(ATTRIBUTE.SERVER_PORT) == os.environ.get(
        "SENTRY_PYTHON_TEST_POSTGRES_PORT", "5432"
    )

    insert_spans = [span for span in spans if span["name"].startswith("INSERT INTO")]
    assert len(insert_spans) == 1
    insert_span = insert_spans[0]

    # Verify query and rollback statements are siblings
    assert rollback_span["parent_span_id"] == insert_span["parent_span_id"]


@pytest.mark.forked
@pytest_mark_django_db_decorator(transaction=True)
def test_db_atomic_executemany_exception(
    sentry_init,
    capture_items,
):
    sentry_init(
        integrations=[DjangoIntegration(db_transaction_spans=True)],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        from django.db import connection, transaction

        try:
            with transaction.atomic():
                cursor = connection.cursor()

                query = """INSERT INTO auth_user (
    password,
    is_superuser,
    username,
    first_name,
    last_name,
    email,
    is_staff,
    is_active,
    date_joined
)
VALUES ('password', false, %s, %s, %s, %s, false, true, %s);"""

                query_list = (
                    (
                        "user1",
                        "John",
                        "Doe",
                        "user1@example.com",
                        datetime(1970, 1, 1),
                    ),
                    (
                        "user2",
                        "Max",
                        "Mustermann",
                        "user2@example.com",
                        datetime(1970, 1, 1),
                    ),
                )
                cursor.executemany(query, query_list)
                1 / 0
        except ZeroDivisionError:
            pass

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Ensure operation is rolled back
    assert not User.objects.exists()

    assert spans[3]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "manual"

    rollback_spans = [
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.DB_OPERATION_NAME) == SPANNAME.DB_ROLLBACK
    ]
    assert len(rollback_spans) == 1
    rollback_span = rollback_spans[0]

    assert rollback_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.django"

    # Verify other database attributes
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_SYSTEM_NAME) == "sqlite"
    conn_params = connection.get_connection_params()
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) is not None
    assert rollback_span["attributes"].get(ATTRIBUTE.DB_NAMESPACE) == conn_params.get(
        "database"
    ) or conn_params.get("dbname")

    insert_spans = [span for span in spans if span["name"].startswith("INSERT INTO")]

    # Verify queries and rollback statements are siblings
    for insert_span in insert_spans:
        assert rollback_span["parent_span_id"] == insert_span["parent_span_id"]


@pytest.mark.forked
@pytest_mark_django_db_decorator(transaction=True)
def test_ignore_spans_db_attributes(sentry_init, capture_items):
    sentry_init(
        integrations=[DjangoIntegration(db_transaction_spans=True)],
        traces_sample_rate=1.0,
        ignore_spans=[
            {"name": "SELECT 1", "attributes": {ATTRIBUTE.DB_SYSTEM_NAME: "sqlite"}},
            {"attributes": {ATTRIBUTE.DB_OPERATION_NAME: SPANNAME.DB_COMMIT}},
        ],
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        with transaction.atomic():
            with connections["default"].cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.execute("SELECT 2")

    sentry_sdk.flush()

    db_span_names = [
        item.payload["name"]
        for item in items
        if item.payload["attributes"].get("sentry.origin") == "auto.db.django"
    ]
    assert "SELECT 2" in db_span_names
    assert "SELECT 1" not in db_span_names
    assert SPANNAME.DB_COMMIT not in db_span_names
