"""Operator input is intent only; no SQL/service/provider is used here."""

import pytest
from futures_agent_os.cli import build_parser
from futures_agent_os.adapters.grok_operator import OperatorPort, OperatorError


def valid():
    return {
        "expected_generation": 4,
        "expected_config_version": "b" * 64,
        "old_outage_id": 7,
        "old_symbol": "KQ.m@SHFE.ag",
        "expected_old_started_at": "2026-01-01T00:00:00+00:00",
        "new_symbol": "SHFE.ag2612",
        "evidence_ref": "fixture:reviewedreplacement",
    }


def test_cli_enqueues_explicit_source_replacement_intent_only():
    args = build_parser().parse_args(
        [
            "operator",
            "market",
            "resolve-source-replacement",
            "--request-id",
            "fixture-source-replacement",
            "--input",
            "fixture.json",
        ]
    )
    assert args.market_action == "resolve-source-replacement" and args.request_id == "fixture-source-replacement"


@pytest.mark.parametrize(
    "change",
    [
        "extra",
        "missing",
        "generationbool",
        "generationnegative",
        "config",
        "outagebool",
        "outagezero",
        "naive",
        "emptyref",
        "snapshot",
        "health",
    ],
)
def test_strict_input_rejects_before_any_sql(change):
    payload = valid()
    if change == "extra":
        payload["unknown"] = True
    if change == "missing":
        payload.pop("old_symbol")
    if change == "generationbool":
        payload["expected_generation"] = True
    if change == "generationnegative":
        payload["expected_generation"] = -1
    if change == "config":
        payload["expected_config_version"] = "short"
    if change == "outagebool":
        payload["old_outage_id"] = True
    if change == "outagezero":
        payload["old_outage_id"] = 0
    if change == "naive":
        payload["expected_old_started_at"] = "2026-01-01T00:00:00"
    if change == "emptyref":
        payload["evidence_ref"] = ""
    if change == "snapshot":
        payload["snapshot_id"] = "caller-input"
    if change == "health":
        payload["health_permit"] = True

    class NoSQL:
        def execute(self, *args, **kwargs):
            pytest.fail("invalidinput mustnotreachSQL")

    with pytest.raises(OperatorError) as error:
        OperatorPort().submit(NoSQL(), "market.resolve-source-replacement", "fixture", payload)
    assert error.value.code == "INVALID_INPUT"


def test_runtime_callback_binds_accepted_config_once_not_later_disk_or_return_mutation(tmp_path):
    import importlib.util
    from pathlib import Path
    import json

    path = Path(__file__).parents[2] / "scripts/run_grok_simulation_service.py"
    spec = importlib.util.spec_from_file_location("source_replacement_script", path)
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    class Runtime:
        def source_replacement_context(self, symbol):
            return {"configured_symbols": (symbol,), "snapshot": None, "started_at": "fixture-current-instance"}

    config = {"config_version": "old", "scope": {"instruments": ["SHFE.AG2612"]}}
    disk = tmp_path / "installed.json"
    disk.write_text(json.dumps(config))
    callback = module.source_replacement_provider(Runtime(), config, ())
    config["config_version"] = "new"
    config["scope"]["instruments"].append("SHFE.AG2702")
    disk.write_text(json.dumps(config))
    actual = callback("SHFE.ag2612")
    assert actual["installed_runtime"]["config_version"] == "old"
    assert actual["installed_runtime"]["scope"]["instruments"] == ["SHFE.AG2612"]
    actual["installed_runtime"]["config_version"] = "mutated-return"
    assert callback("SHFE.ag2612")["installed_runtime"]["config_version"] == "old"
