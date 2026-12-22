"""Configured periodic capture/publication; offline fixtures never call the SDK."""

from datetime import timedelta
import hashlib
import json
from pathlib import Path

import pytest

from test_arch_008_research_bars import NOW, grant, inputs
from futures_agent_os.adapters.tqsdk_research_bar_worker import (
    BarWorker,
    preflight,
    singleton,
    validate_config,
)
from futures_agent_os.shared_kernel import EntityId


def config(tmp_path):
    targets = []
    for instrument in ("DCE.LH2701", "DCE.I2701"):
        path = tmp_path / (instrument + ".grant.json")
        path.write_text(json.dumps({**grant(), "instrument": instrument}))
        reference = tmp_path / (instrument + ".ref.json")
        reference.write_text(
            json.dumps(
                {
                    "instrument": instrument,
                    "tick_size": inputs()[2].to_dict(),
                    "reference_ref": "fixture:reviewed-tick",
                    "acquired_at": "2026-08-01T00:00:00Z",
                }
            )
        )
        calendar = tmp_path / (instrument + ".calendar.json")
        calendar.write_text("{}")
        targets.append(
            {
                "instrument": instrument,
                "grant_file": str(path),
                "reference_file": str(reference),
                "calendar_file": str(calendar),
                "calendar_sha256": hashlib.sha256(calendar.read_bytes()).hexdigest(),
                "durations_seconds": [60, 300],
                "data_length": 201,
                "timeout_seconds": 30,
            }
        )
    return {
        "schema_version": "tqsdk-research-bar-worker/1",
        "credentials_file": str(tmp_path / "not-read"),
        "root": str(tmp_path / "store"),
        "state_file": str(tmp_path / "state.json"),
        "effective_until": "2027-01-01T00:00:00Z",
        "poll_seconds": 30,
        "targets": targets,
    }


def tick(worker, now):
    worker.clock = lambda: now
    return worker.tick(now)


@pytest.mark.parametrize("period", [1, 30, 61, 3660, 86401, 604800, 86400.0, True])
def test_only_whole_intraday_minutes_or_native_session_day(tmp_path, period):
    cfg = config(tmp_path)
    cfg["targets"][0]["durations_seconds"] = [period]
    with pytest.raises(ValueError, match="PERIODS"):
        validate_config(cfg, NOW)


def test_daily_capture_requests_only_twelve_finished_sessions_and_successor(tmp_path, monkeypatch):
    import futures_agent_os.adapters.tqsdk_research_bar_worker as module

    cfg = config(tmp_path)
    target = cfg["targets"][0]
    target["durations_seconds"] = [60, 86400]
    validate_config(cfg, NOW)
    requests = []

    def call(command, **kwargs):
        requests.append((command[command.index("--duration-seconds") + 1], command[command.index("--data-length") + 1]))
        data = {
            "status": "RESEARCH_BARS_CAPTURED_NOT_PUBLISHED",
            "dataset_id": str(EntityId.deterministic("dataset", "a")),
        }
        return module.subprocess.CompletedProcess(command, 0, json.dumps(data))

    monkeypatch.setattr(module.subprocess, "run", call)
    for period in target["durations_seconds"]:
        module.capture(cfg, target, period)
    assert requests == [("60", "201"), ("86400", "13")]


def test_daily_is_keyed_by_exchange_trading_date_even_across_midnight_and_restart(tmp_path, monkeypatch):
    import futures_agent_os.adapters.tqsdk_research_bar_worker as module
    from test_arch_008_daily_bars import daily_inputs
    from futures_agent_os.adapters.tqsdk_research_bars import store_research_bars

    cfg = config(tmp_path)
    cfg["targets"] = cfg["targets"][:1]
    target = cfg["targets"][0]
    target.update(instrument="SHFE.AG2612", durations_seconds=[86400])
    Path(target["grant_file"]).write_text(json.dumps(grant()))
    reference = Path(target["reference_file"])
    reference.write_text(json.dumps({**json.loads(reference.read_text()), "instrument": "SHFE.AG2612"}))
    rows, instrument, price, calendar = daily_inputs((-4, -1, 0, 1, 2))
    reads = []
    monkeypatch.setattr(module, "load_calendar", lambda *args: reads.append(1) or calendar)
    calls = []

    acquired = iter((NOW, None, NOW + timedelta(hours=12, minutes=1), NOW + timedelta(days=1, hours=12)))

    def fetch(*args):
        calls.append(args[2:])
        at = next(acquired)
        if at is None:
            return None  # Provider still reports yesterday as the newest day.
        visible = 3 if at == NOW else len(calls) + 1
        manifest = store_research_bars(
            rows[:visible],
            instrument=instrument,
            tick=price,
            calendar=calendar,
            grant=grant(),
            root=Path(cfg["root"]),
            reference_ref="fixture:tick",
            acquired_at=at,
            ingested_at=at,
            duration_seconds=86400,
        )
        return str(manifest.dataset_id)

    def create():
        return BarWorker(cfg, None, capture_fn=fetch, publish_fn=lambda *args: None)

    worker = create()
    assert tick(worker, NOW - timedelta(hours=1))[0]["status"] == "OUTSIDE_VERIFIED_CONTINUOUS_PHASE"
    assert tick(worker, NOW)[0]["status"] == "PUBLISHED"
    # Same civil date, but the night belongs to tomorrow's trading session.
    assert tick(worker, NOW + timedelta(hours=12))[0]["status"] == "FAILED_CLOSED"
    assert tick(worker, NOW + timedelta(hours=12, seconds=10))[0]["status"] == "RETRY_BACKOFF"
    assert tick(worker, NOW + timedelta(hours=12, minutes=1))[0]["status"] == "PUBLISHED"
    count = len(reads)
    assert tick(worker, NOW + timedelta(hours=12, minutes=2))[0]["status"] == "ALREADY_CAPTURED"
    assert len(reads) == count
    assert tick(create(), NOW + timedelta(days=1))[0]["status"] == "ALREADY_CAPTURED"
    assert tick(create(), NOW + timedelta(days=1, hours=12))[0]["status"] == "PUBLISHED"
    assert len(calls) == 4
    assert calls[0] == (86400, None) and calls[1][1] and calls[1][1] == calls[2][1] != calls[3][1]
    saved = json.loads(Path(cfg["state_file"]).read_text())["jobs"]["SHFE.AG2612:86400"]
    assert saved["completed_slot"] == (NOW.date() + timedelta(days=2)).toordinal()


def test_two_configured_contracts_and_periods_have_independent_durable_cadence(tmp_path):
    cfg = config(tmp_path)
    captures, publications = [], []

    def fetch(c, t, duration, previous=None):
        captures.append((t["instrument"], duration))
        return str(EntityId.deterministic("dataset", str(captures)))

    worker = BarWorker(
        cfg,
        None,
        capture_fn=fetch,
        preflight_fn=lambda *args: True,
        publish_fn=lambda dataset, target, duration: publications.append(dataset),
    )
    assert [r["status"] for r in tick(worker, NOW)] == ["PUBLISHED"] * 4
    assert len(captures) == len(publications) == 4
    assert [r["status"] for r in tick(worker, NOW + timedelta(seconds=15))] == ["ALREADY_CAPTURED"] * 4
    # Restart reads committed slot and acquires only the minute series next minute.
    restarted = BarWorker(
        cfg,
        None,
        capture_fn=fetch,
        preflight_fn=lambda *args: True,
        publish_fn=lambda dataset, target, duration: publications.append(dataset),
    )
    results = tick(restarted, NOW + timedelta(seconds=60))
    # NOW=09:04, next minute is also a 5-minute boundary.
    assert all(r["status"] == "PUBLISHED" for r in results)
    results = tick(restarted, NOW + timedelta(seconds=120))
    assert [r["status"] for r in results] == ["PUBLISHED", "ALREADY_CAPTURED", "PUBLISHED", "ALREADY_CAPTURED"]
    assert set(captures) == {("DCE.LH2701", 60), ("DCE.LH2701", 300), ("DCE.I2701", 60), ("DCE.I2701", 300)}


def test_publication_failure_recovers_same_dataset_without_new_capture(tmp_path):
    cfg = config(tmp_path)
    cfg["targets"] = cfg["targets"][:1]
    cfg["targets"][0]["durations_seconds"] = [60]
    captured, published = [], []

    def fetch(*args):
        captured.append("capture")
        return str(EntityId.deterministic("dataset", "pending"))

    def fail(dataset, target, duration):
        published.append(dataset)
        raise RuntimeError("offline injected commit failure")

    first = BarWorker(cfg, None, capture_fn=fetch, preflight_fn=lambda *args: True, publish_fn=fail)
    assert tick(first, NOW)[0]["status"] == "FAILED_CLOSED"
    state = json.loads(Path(cfg["state_file"]).read_text())
    pending = state["jobs"]["DCE.LH2701:60"]["pending_dataset_id"]
    second = BarWorker(
        cfg,
        None,
        capture_fn=lambda *args: pytest.fail("must replay pending"),
        preflight_fn=lambda *args: pytest.fail("recovery needs no provider/session"),
        publish_fn=lambda dataset, target, duration: published.append(dataset),
    )
    assert tick(second, NOW + timedelta(seconds=1))[0]["status"] == "RECOVERED_PUBLICATION"
    assert captured == ["capture"] and published == [pending, pending]
    assert "pending_dataset_id" not in json.loads(Path(cfg["state_file"]).read_text())["jobs"]["DCE.LH2701:60"]


def test_one_failed_contract_does_not_block_healthy_contract_and_backoff_survives_restart(tmp_path):
    cfg = config(tmp_path)
    attempts = []

    def fetch(c, target, duration, previous=None):
        attempts.append(target["instrument"])
        if target["instrument"] == "DCE.LH2701":
            raise ValueError("synthetic missing bar")
        return str(EntityId.deterministic("dataset", str(attempts)))

    worker = BarWorker(cfg, None, capture_fn=fetch, preflight_fn=lambda *args: True, publish_fn=lambda *args: None)
    assert [r["status"] for r in tick(worker, NOW)] == ["FAILED_CLOSED", "FAILED_CLOSED", "PUBLISHED", "PUBLISHED"]
    assert [r["status"] for r in tick(worker, NOW + timedelta(seconds=1))] == [
        "RETRY_BACKOFF",
        "RETRY_BACKOFF",
        "ALREADY_CAPTURED",
        "ALREADY_CAPTURED",
    ]


def test_closed_unknown_calendar_and_mismatched_grant_never_fetch(tmp_path):
    cfg = config(tmp_path)
    worker = BarWorker(
        cfg,
        None,
        capture_fn=lambda *args: pytest.fail("no closed provider access"),
        preflight_fn=lambda *args: False,
        publish_fn=lambda *args: pytest.fail("no publication"),
    )
    assert all(r["status"] == "OUTSIDE_VERIFIED_CONTINUOUS_PHASE" for r in tick(worker, NOW))
    Path(cfg["targets"][0]["grant_file"]).write_text(json.dumps(grant()))
    results = tick(worker, NOW)
    assert [r["status"] for r in results[:2]] == ["FAILED_CLOSED"] * 2
    assert not Path(cfg["state_file"]).exists()


def test_singleton_excludes_second_worker_and_releases_on_exit(tmp_path):
    path = tmp_path / "state.json"
    with singleton(path):
        with pytest.raises(ValueError, match="ALREADY_RUNNING"):
            with singleton(path):
                pytest.fail("second lock")
    with singleton(path):
        pass


@pytest.mark.parametrize(
    "change",
    [
        {"effective_until": "2026-08-01T00:00:00Z"},
        {"poll_seconds": 0},
        {"credentials_file": "relative"},
    ],
)
def test_invalid_worker_config_fails_before_state_or_capture(tmp_path, change):
    cfg = {**config(tmp_path), **change}
    with pytest.raises(ValueError):
        validate_config(cfg, NOW)
    assert not Path(cfg["state_file"]).exists()


def test_preflight_requires_exact_pinned_calendar_before_credential_read(tmp_path):
    cfg = config(tmp_path)
    target = cfg["targets"][0]
    target["calendar_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="PINNED"):
        preflight(target, NOW)


def test_unchanged_closed_source_marks_slot_without_republication(tmp_path):
    cfg = config(tmp_path)
    cfg["targets"] = cfg["targets"][:1]
    cfg["targets"][0]["durations_seconds"] = [60]
    dataset = str(EntityId.deterministic("dataset", "stable"))
    publications = []
    first = BarWorker(
        cfg,
        None,
        capture_fn=lambda *args: dataset,
        preflight_fn=lambda *args: True,
        publish_fn=lambda *args: publications.append(args[0]),
    )
    assert tick(first, NOW)[0]["status"] == "PUBLISHED"

    def unchanged(config, target, period, previous):
        assert previous == dataset
        return None

    second = BarWorker(
        cfg,
        None,
        capture_fn=unchanged,
        preflight_fn=lambda *args: True,
        publish_fn=lambda *args: pytest.fail("unchanged closed bars must not republish"),
    )
    assert tick(second, NOW + timedelta(minutes=1))[0]["status"] == "UNCHANGED_CLOSED_BARS"
    assert publications == [dataset]


def test_preflight_uses_dated_continuous_session_and_unknown_is_not_open(tmp_path, monkeypatch):
    import futures_agent_os.adapters.tqsdk_research_bar_worker as module

    cfg = config(tmp_path)
    target = cfg["targets"][0]
    target["instrument"] = "SHFE.AG2612"
    Path(target["grant_file"]).write_text(json.dumps(grant()))
    ref = json.loads(Path(target["reference_file"]).read_text())
    ref["instrument"] = "SHFE.AG2612"
    Path(target["reference_file"]).write_text(json.dumps(ref))
    monkeypatch.setattr(module, "load_calendar", lambda *args: inputs()[-1])
    assert preflight(target, NOW) is True
    assert preflight(target, NOW - timedelta(hours=1)) is False


def test_fresh_job_clock_stops_later_series_after_slow_capture_crosses_close(tmp_path):
    cfg = config(tmp_path)
    close = NOW + timedelta(seconds=20)
    current = [NOW]
    captures = []

    def capture(config, target, duration, previous):
        captures.append((target["instrument"], duration, current[0]))
        current[0] += timedelta(seconds=35)
        return str(EntityId.deterministic("dataset", str(captures)))

    worker = BarWorker(
        cfg,
        None,
        clock=lambda: current[0],
        capture_fn=capture,
        preflight_fn=lambda target, at: at < close,
        publish_fn=lambda *args: None,
    )
    results = worker.tick(NOW)
    assert len(captures) == 1
    assert [r["status"] for r in results] == ["PUBLISHED"] + ["OUTSIDE_VERIFIED_CONTINUOUS_PHASE"] * 3


def test_fresh_clock_after_recovery_commit_stops_new_capture_after_close(tmp_path):
    cfg = config(tmp_path)
    current = [NOW]
    dataset = str(EntityId.deterministic("dataset", "pending-recovery"))
    Path(cfg["state_file"]).write_text(
        json.dumps(
            {
                "schema_version": cfg["schema_version"],
                "jobs": {"DCE.LH2701:60": {"pending_dataset_id": dataset, "pending_slot": int(NOW.timestamp()) // 60}},
            }
        )
    )

    def publish(*args):
        current[0] += timedelta(seconds=35)

    worker = BarWorker(
        cfg,
        None,
        clock=lambda: current[0],
        capture_fn=lambda *args: pytest.fail("market closed during recovery"),
        preflight_fn=lambda target, at: at < NOW + timedelta(seconds=20),
        publish_fn=publish,
    )
    results = worker.tick(NOW)
    assert [r["status"] for r in results] == ["RECOVERED_PUBLICATION"] + ["OUTSIDE_VERIFIED_CONTINUOUS_PHASE"] * 3


def test_prelaunch_clock_rechecks_phase_after_checkpoint_delay_and_assigns_fresh_slot(tmp_path, monkeypatch):
    import futures_agent_os.adapters.tqsdk_research_bar_worker as module

    cfg = config(tmp_path)
    cfg["targets"] = cfg["targets"][:1]
    cfg["targets"][0]["durations_seconds"] = [60]
    current = [NOW]
    original = module.atomic_state

    def delayed_checkpoint(path, state):
        original(path, state)
        current[0] += timedelta(seconds=35)

    monkeypatch.setattr(module, "atomic_state", delayed_checkpoint)
    worker = BarWorker(
        cfg,
        None,
        clock=lambda: current[0],
        preflight_fn=lambda target, at: at < NOW + timedelta(seconds=20),
        capture_fn=lambda *args: pytest.fail("closed after checkpoint"),
        publish_fn=lambda *args: None,
    )
    result = worker.tick(NOW)[0]
    assert result["status"] == "OUTSIDE_VERIFIED_CONTINUOUS_PHASE"
    assert result["assessed_at"] == (NOW + timedelta(seconds=35)).isoformat()


def test_serve_expired_exits_clean_without_credentials_or_sql(tmp_path, monkeypatch, capsys):
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location("bar_worker_cli_expired", Path("scripts/run_tqsdk_research_bars.py"))
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    cfg = config(tmp_path)
    cfg["effective_until"] = "2026-08-01T00:00:00Z"
    path = tmp_path / "config.json"
    path.write_text(json.dumps(cfg))
    monkeypatch.setattr(cli, "create_engine", lambda *args: pytest.fail("expired serve must not connect"))
    monkeypatch.setattr(sys, "argv", ["worker", "--config", str(path), "--serve"])
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "EXPIRED"


def test_first_acquisition_delay_crossing_midnight_uses_new_series_slot(tmp_path):
    cfg = config(tmp_path)
    cfg["targets"] = cfg["targets"][:1]
    initial = NOW.replace(hour=23, minute=59, second=50)
    current = [initial]
    starts = []

    def capture(config, target, duration, previous):
        starts.append(current[0])
        current[0] += timedelta(seconds=35)
        return str(EntityId.deterministic("dataset", str(starts)))

    worker = BarWorker(
        cfg,
        None,
        clock=lambda: current[0],
        capture_fn=capture,
        preflight_fn=lambda *args: True,
        publish_fn=lambda *args: None,
    )
    assert all(r["status"] == "PUBLISHED" for r in worker.tick(initial))
    state = json.loads(Path(cfg["state_file"]).read_text())
    assert state["jobs"]["DCE.LH2701:60"]["completed_slot"] == int(initial.timestamp()) // 60
    assert state["jobs"]["DCE.LH2701:300"]["completed_slot"] == int(starts[1].timestamp()) // 300
    assert starts[1].date() != initial.date()


@pytest.mark.parametrize("serve", [True, False])
def test_serve_logs_boot_and_expiry_but_run_once_retains_idle_result(tmp_path, monkeypatch, capsys, serve):
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location("bar_worker_cli_quiet", Path("scripts/run_tqsdk_research_bars.py"))
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    cfg = config(tmp_path)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(cfg))

    class Engine:
        def dispose(self):
            pass

    class Worker:
        def __init__(self, config, engine):
            self.config = config

        def tick(self, now):
            return [{"status": "ALREADY_CAPTURED"}]

    def sleep(seconds):
        cfg["effective_until"] = "2026-08-01T00:00:00Z"
        path.write_text(json.dumps(cfg))

    monkeypatch.setattr(cli, "create_engine", lambda *args: Engine())
    monkeypatch.setattr(cli, "database_url_file", lambda *args: "offline")
    monkeypatch.setattr(cli, "BarWorker", Worker)
    monkeypatch.setattr(cli.time, "sleep", sleep)
    monkeypatch.setattr(
        sys,
        "argv",
        ["worker", "--config", str(path), "--database-env-file", "unused", "--serve" if serve else "--run-once"],
    )
    assert cli.main() == 0
    statuses = [json.loads(line)["status"] for line in capsys.readouterr().out.splitlines()]
    assert statuses == (["BAR_WORKER_STARTED", "EXPIRED"] if serve else ["BAR_WORKER_TICK"])
