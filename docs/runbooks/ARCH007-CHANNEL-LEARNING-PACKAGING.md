# ARCH007 independent delivery and learning packaging

This increment adds scripts/templates only. The deployed market, protection,
canonical owner and existing ARCH006 protocol source remain frozen. It does not
install jobs or create Bot routines. Root owns reviewed installation.

## Continuous workers

Copy the two `examples/launchd/sg.fao.arch007.{learning,delivery}.plist`
templates to a reviewed private location, replace placeholder database/account/
config values with the installed runtime binding, then use the normal launchd
bootstrap procedure. Do not bootstrap templates with placeholders. Both jobs
run independently with 30-second restart throttling and separate stdout/stderr.
They do not start or wait on capture/protection and do not invoke Bot research.
Two old Bot research routines remain paused. Stop/restart learning or delivery
without changing capture or position protection.

Delivery uses existing `run_arch_grok_channel.py --forever` with exact installed
config_version, correct futures-agent-os Bot ID and conversation. It scans
committed sources and processes bounded inbox messages; RECORDED is not SENT.
The Bot must still pull and explicitly acknowledge exact IDs. The installed
skill is `skills/futures-agent-os-installed-channel/SKILL.md`; its restricted
wrapper reads current reviewed installed config and rejects another account,
scope, strategy or any owner-step/proposal/service/SQL command. Configure future
polling only under explicit root/user authorization.

Learning uses `run_arch007_learning_daemon.py --installed-runtime FILE
--binding-registry FILE`. Start with `examples/arch007-learning-bindings.json`
(empty entries). This is deliberately **not** an executable template for every
future Main hypothesis. Real closed canonical episodes are discovered, reviewed
and queued continuously; missing original Main artifact/binding or no exact
registered hypothesis leaves FREEZE retry with explicit NEED_MORE_DATA. It does
not produce a fake experiment/result or promote an old r003 verdict to a new
strategy. Existing research/governance must register an executable experiment
matching the complete original hypothesis/strategy/version/scope/horizon.
A configured r003 backend is usable only if its prepared binding exactly equals
that original Main binding. Frozen experiment rehydration keeps its prior
existing governed checks. Registry updates and profile/governance renewal are
separate reviewed actions, not daily trading permission renewal.

For one bounded pre-install rehearsal:

```
.venv/bin/python scripts/run_arch007_learning_daemon.py \
 --database-url "$FAO_DATABASE_URL" --installed-runtime /absolute/installed.json \
 --binding-registry /absolute/arch007-learning-bindings.json --steps 1
```

## Historical shadow comparison

`probe_arch007_shadow_comparison.py` uses REPEATABLE READ READ ONLY on the source
DB; all Agent checkpoints go to a separate newly migrated
`fao_arch007_compare_*` database. It reads the actual old Bot decision and exact
snapshot hash/market mark/event/original proposal. The new qualified Main sees
only that original PIT source, not the old answer or later fills/PnL. Missing
historical OHLCV/volume/OI/complete account facts remain unknown, never replaced
by current balances. It is a historical replay with today's qualified contract,
not simultaneous live producers, not a current opportunity or a performance
comparison. No trade owner is instantiated or called; comparison DB orders must
remain zero. Original decision, actual quantity/stop, legacy 2-tick policy
reference, new complete-intent gate and exact evidence refs are retained.

```
.venv/bin/python scripts/probe_arch007_shadow_comparison.py \
 --source-database-url "$READONLY_SOURCE_URL" \
 --checkpoint-database-url "$DISPOSABLE_COMPARE_URL" \
 --expert-config /absolute/activated-expert-profiles.json \
 --execution-policy /absolute/registered-execution-policy.json \
 --decision-scope prod-ag2612-simulation \
 --output /absolute/historical-shadow-comparison.json
```

The frozen output can be replayed with `--source-export` pointing to a JSON
object equal to its `frozen_source`; omit source-database-url. Its exact source
hash and Agent checkpoint run make retries auditable. Use the same activation
and policy for exact checkpoint replay; changed qualified profiles require a
new comparison checkpoint. No production test fixtures or migrations run.
