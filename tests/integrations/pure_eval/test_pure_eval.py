from types import SimpleNamespace

import pytest

from sentry_sdk import capture_exception, serializer
from sentry_sdk.integrations.pure_eval import PureEvalIntegration


@pytest.mark.parametrize("integrations", [[], [PureEvalIntegration()]])
def test_stack_frame_variables_enabled(sentry_init, capture_events, integrations):
    sentry_init(
        data_collection={"stack_frame_variables": True}, integrations=integrations
    )
    events = capture_events()

    def foo():
        namespace = SimpleNamespace()
        q = 1
        w = 2
        e = 3
        r = 4
        t = 5
        y = 6
        u = 7
        i = 8
        o = 9
        p = 10
        a = 11
        s = 12
        str((q, w, e, r, t, y, u, i, o, p, a, s))  # use variables for linter
        namespace.d = {1: 2}
        print(namespace.d[1] / 0)

        # Appearances of variables after the main statement don't affect order
        print(q)
        print(s)
        print(events)

    try:
        foo()
    except Exception:
        capture_exception()

    (event,) = events

    assert all(
        frame["vars"]
        for frame in event["exception"]["values"][0]["stacktrace"]["frames"]
    )

    frame_vars = event["exception"]["values"][0]["stacktrace"]["frames"][-1]["vars"]

    if integrations:
        # Values closest to the exception line appear first
        # Test this order if possible given the Python version and dict order
        expected_keys = [
            "namespace",
            "namespace.d",
            "namespace.d[1]",
            "s",
            "a",
            "p",
            "o",
            "i",
            "u",
            "y",
        ]
        assert list(frame_vars.keys()) == expected_keys
        assert frame_vars["namespace.d"] == {"1": "2"}
        assert frame_vars["namespace.d[1]"] == "2"
    else:
        # Without pure_eval, the variables are unpredictable.
        # In later versions, those at the top appear first and are thus included
        assert frame_vars.keys() <= {
            "namespace",
            "q",
            "w",
            "e",
            "r",
            "t",
            "y",
            "u",
            "i",
            "o",
            "p",
            "a",
            "s",
            "events",
        }
        assert len(frame_vars) == serializer.MAX_DATABAG_BREADTH


@pytest.mark.parametrize(
    "data_collection, expected_vars",
    [
        pytest.param(
            {"stack_frame_variables": {"mode": "denylist"}},
            {
                "password": "'[Filtered]'",
                "user": "namespace(nickname='Beans')",
                "user.nickname": "'Beans'",
            },
            id="data_collection_denylist_default",
        ),
        pytest.param(
            {"stack_frame_variables": {"mode": "allowlist", "terms": ["nickname"]}},
            {
                "password": "'[Filtered]'",
                "user": "'[Filtered]'",
                "user.nickname": "'Beans'",
            },
            id="data_collection_allowlist",
        ),
        pytest.param(
            {"stack_frame_variables": {"mode": "off"}},
            None,
            id="data_collection_off",
        ),
        pytest.param(
            {"stack_frame_variables": False},
            None,
            id="data_collection_false",
        ),
    ],
)
def test_stack_frame_variables_data_collection(
    sentry_init, capture_events, data_collection, expected_vars
):
    sentry_init(data_collection=data_collection, integrations=[PureEvalIntegration()])
    events = capture_events()

    def foo():
        password = "ada123"
        user = SimpleNamespace(nickname="Beans")
        1 / 0
        print(password, user.nickname)

    try:
        foo()
    except Exception:
        capture_exception()

    (event,) = events

    frame = event["exception"]["values"][0]["stacktrace"]["frames"][-1]

    if expected_vars is None:
        # Core omits ``vars`` when stack frame variables are disabled
        assert "vars" not in frame
    else:
        assert frame["vars"] == expected_vars


def test_stack_frame_variables_omits_vars_when_frame_has_no_locals(
    sentry_init, capture_events
):
    sentry_init(
        data_collection={"stack_frame_variables": {"mode": "denylist"}},
        integrations=[PureEvalIntegration()],
    )
    events = capture_events()

    def foo():
        raise ValueError

    try:
        foo()
    except Exception:
        capture_exception()

    (event,) = events

    frame = event["exception"]["values"][0]["stacktrace"]["frames"][-1]
    # In a filtering mode, core omits ``vars`` when a frame has no locals
    assert "vars" not in frame
