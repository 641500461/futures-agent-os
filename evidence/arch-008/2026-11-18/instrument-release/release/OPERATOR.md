# Instrument/minute-bar source release

Root alone performs production mutations. Candidate manifest is `DRAFT_NOT_AUTHORIZED`; it cannot run until final independent source/release review, exact final helper hashes and isolated lifecycle Evidence are attached in `manifest.reviewed.json` with `state=REVIEWED_READY`.

The controller interface is:

```
PYTHONPATH=src .venv/bin/python evidence/arch-008/2026-11-18/instrument-release/release/controller.py --manifest evidence/arch-008/2026-11-18/instrument-release/release/manifest.reviewed.json --execute-reviewed-phases
```

Keep one stdin session: `preflight`, `pause`, `stop`, `install`, `verify-installed`, `migrate`, `authority`, `activate`, `active`, `start`, `clear-stop`, `check-sources`, `resume`, then `exit`. The process owns its stop fence. Do not restart it or adopt an unknown token. Each mutation validates exact source/config/process/economy preconditions. Authority SQL commits before new config persistence; failure between them leaves pause/fence and stop intact for explicit inspection.

Mode5→6 and g9→10 PAUSED_NEW_OPEN→11 ACTIVE retain the exact original Mandate, scope, quantity/risk/cutoff and all14 qualified profiles/real receipts. Only configured research-bar selection and derived config identity change. No new model qualification is inferred from unchanged profiles or from synthetic rehearsals.

This release's optional closed-control mode is explicitly bounded to Nov18 15:00–20:55 CST. It matches the newly acquired actual provider calendar/period metadata against exact prior g9 ordinary SNAPSHOT period commitments, rereads those SQL commitments and service/outage facts, checks the new PID/config and both Main scheduler threads by H-only IPC, and runs pre/post canonical-resume checks in the same transaction. It does not request current quotes, certify Q4, override restart gaps, or permit a trade. Execution still requires fresh data and original JIT owners. At/after20:55 the closed proof refuses; do not broaden or reuse it for the night session. An independently reviewed open-source manifest would then be required.

Both local databases migrate to0038 using the existing migration owner; the explicit target list allows only pilot0037 and AG0036 baselines. Before/after five economic fingerprints and operator control must remain equal. On migration failure preserve stopped/fenced pilot; never resume automatically. The separate original AG refresh-worker lifecycle is in `AG-OPERATOR.md`.
