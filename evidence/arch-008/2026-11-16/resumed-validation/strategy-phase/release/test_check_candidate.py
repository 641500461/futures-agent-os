"""Offline negative gates only; no synthetic qualification can become production evidence."""

import importlib.util
import json
from pathlib import Path
import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("release_check", HERE / "check_candidate.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.fixture
def files(tmp_path):
    result = []
    for source in ["baseline-experts.json", "baseline-full.json", "baseline-policy.json"]:
        target = tmp_path / source
        target.write_bytes((HERE / source).read_bytes())
        result.append(target)
    return result


def change(path, mutation):
    value = json.loads(path.read_text())
    mutation(value)
    path.write_text(json.dumps(value))


def test_no_new_qualification(files):
    change(files[0], lambda d: d["profiles"]["strategy"]["config"].update(revision=7))
    with pytest.raises(ValueError, match="NEW_STRATEGY_REAL_QUALIFICATION_REQUIRED"):
        module.check(*files)


def test_old_revision_rejected(files):
    with pytest.raises(ValueError, match="STRATEGY_CONFIG_NOT_EXACT_R7"):
        module.check(*files)


def test_other_receipt_change_rejected(files):
    change(files[0], lambda d: d["profiles"]["research"]["qualification"].update(status="FAILED"))
    with pytest.raises(ValueError, match="OTHER_EIGHT"):
        module.check(*files)


def test_full_change_rejected(files):
    change(files[1], lambda d: d["profiles"]["main_plan"]["config"].update(revision=99))
    with pytest.raises(ValueError, match="FIVE_FULL"):
        module.check(*files)


def test_policy_change_rejected(files):
    change(files[2], lambda d: d.update(unreviewed=True))
    with pytest.raises(ValueError, match="EXECUTION_POLICY_CHANGED"):
        module.check(*files)


def test_incomplete_production_manifest_refuses_before_any_database_or_service_action():
    controller_spec = importlib.util.spec_from_file_location("release_controller", HERE / "controller.py")
    ctl = importlib.util.module_from_spec(controller_spec)
    controller_spec.loader.exec_module(ctl)
    manifest = json.loads((HERE / "manifest.candidate.json").read_text())
    with pytest.raises(ctl.Gate, match="REVIEWED_PRODUCTION_MANIFEST_REQUIRED"):
        ctl.Controller(manifest)
    with pytest.raises(ctl.Gate, match="ISOLATED_DATABASE_REQUIRED"):
        ctl.Controller(manifest, isolated=True)
