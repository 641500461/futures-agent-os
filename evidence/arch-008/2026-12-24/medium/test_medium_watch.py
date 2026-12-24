from medium_watch import FUEL, PP, CORN, exposed, gate_row


def test_filter_is_candidate_only_and_either_leg_protects_the_pair():
    old = dict(
        day="2021-07-13", events={key.split("/")[0]: {key.split("/")[1]: {"risk": 100}} for key in (PP, CORN, FUEL)}
    )
    states = {"DCE.pp": "turbulent", "DCE.c": "normal", "SHFE.fu": "normal"}
    adjusted = gate_row(old, states, "avoid")
    assert not adjusted["events"]["SHFE.fu"]["fu_pp"]
    assert not adjusted["events"]["DCE.pp"]["band"]
    assert adjusted["events"]["DCE.c"]["retake"]
    assert gate_row(old, states, "aligned") == old
    assert not exposed(CORN, states) and exposed(FUEL, states)


def test_matching_start_prevents_early_control_advantage():
    early = dict(day="2021-07-12", events={"DCE.pp": {"band": {"risk": 100}}})
    for mode in ("aligned", "avoid"):
        assert not gate_row(early, {}, mode)["events"]["DCE.pp"]["band"]
    assert gate_row(early, {}, "original") == early
