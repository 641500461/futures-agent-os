"""Bindings to the frozen project data and strategy inputs."""

from market_scope import HERE, SWING, PRODUCTS, src, prior

FIXED = (
    "use.json",
    "strategy.json",
    "market_scope.py",
    "specialized_rules.py",
    "panel.py",
    "contracts.py",
    "project_day.py",
)


def signature():
    return {
        **{v: src.digest(HERE / v) for v in FIXED},
        **{
            k: src.digest(SWING / k)
            for k in ("swing_features.py", "swing_rules.py", "swing_paths.py", "swing_base.py", "swing_tape.py")
        },
        **{p: src.digest(SWING / "tapes" / (p + ".json.gz")) for p in PRODUCTS},
        "prior": src.digest(prior.INTRADAY / "known.events.json.gz"),
        "rules": src.digest(src.RULES),
        "data": src.digest(prior.ORIGINAL / "sources.py"),
    }
