"""Independent post-partial-install incident refusal probes on disposable real SQL."""

import pytest
from sqlalchemy import text
from test_identity_install import partial as partial, setup as setup, old_fixture, i


@pytest.fixture
def fast_partial(request, monkeypatch):
    # Guard-only tests reuse full incident fixture while skipping its redundant
    # nested120 run. The separate complete positive test executes both real suites.
    monkeypatch.setattr(old_fixture.r, "verify", lambda: None)
    return request.getfixturevalue("partial")


def test_independent_changed_incident_timestamp_refuses_metadata_install(fast_partial):
    engine, launch, output, *_ = fast_partial
    with engine.begin() as c:
        c.execute(text("UPDATE fao.grok_operator_control SET stop_requested_at=clock_timestamp()"))
    with engine.connect() as c, pytest.raises(Exception, match="INCIDENT_IDENTITY_CHANGED"):
        i.run(c, ["recover"])
    assert not (output / "product-before").exists()


def test_independent_changed_fence_between_recover_install_refuses(fast_partial):
    engine, launch, output, *_ = fast_partial

    def commands():
        yield "recover"
        with engine.begin() as c:
            c.execute(text("UPDATE fao.grok_operator_control SET stop_token=gen_random_uuid()"))
        yield "install"

    with engine.connect() as c, pytest.raises(Exception, match="INCIDENT_FENCE_CHANGED"):
        i.run(c, commands())
    assert not (output / "product-before").exists()


def test_independent_failed_start_pid_presence_refuses(fast_partial, monkeypatch):
    engine, launch, output, *_ = fast_partial
    monkeypatch.setattr(i.p, "pid_exists", lambda pid: pid == i.M["failed_start_pid"])
    with engine.connect() as c, pytest.raises(Exception, match="FAILED_START_PID_PRESENT"):
        i.run(c, ["recover"])
    assert not (output / "product-before").exists()


def test_independent_changed_prior_failure_record_refuses(fast_partial):
    engine, launch, output, *_ = fast_partial
    (output / "failure-stop.json").write_text("{}")
    with engine.connect() as c, pytest.raises(Exception, match="WRONG_PRIOR_INCIDENT"):
        i.run(c, ["recover"])
    assert not (output / "product-before").exists()
