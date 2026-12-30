# Installed source event and recovery wiring

This ARCH007 increment connects the already accepted ARCH002 ingress and recovery
mechanisms to InternalScheduler. It creates no timer, strategy or new trading
permission. Capture, canonical owner and position protection source are unchanged.

Each existing background tick first captures bounded owner MARKET/ACCOUNT/SYSTEM
records and queues them before any potentially slow model/recovery call. Scope
is the installed account and instrument; SQL account identity is the UUID value,
while workflow/profile identity remains canonical simulation_account_UUID. The
system outage alias is derived as KQ.m@SHFE.ag for canonical SHFE.AG2612. A source
must belong to an active continuous phase in the pinned dated calendar. No active
base means no new event research. No freshness limit is relaxed.

Source ingress reuses SourceEventReader, ShadowStore.enqueue_source_event and
its transaction/cooldown. There is at most one source per origin/account/scope/
instrument/calendar and ten-minute bucket; new quotes do not create per-heartbeat
model calls. Exact replay/restart retains run IDs and cooldown receipts. Existing
scheduled occurrences remain enabled, with the same source/profile/owner gates.

Pending finalizations and recoverable ACTIVE/INTERRUPTED workflow leases are
scanned independently of the calendar's three-hour due-event horizon. Existing
ShadowStore APIs now accept optional exact account/scope filters applied before
LIMIT; callers that omit them retain the ARCH002 behavior. Stale research is
explicitly DEFER and its missing summary can be finalized. Other scopes are not
claimed or finalized by this installed scheduler.

Before its first model call, an installed run freezes its producer claim using
the existing fenced expert journal with key arch007:producer-claim and
implementation_kind DETERMINISTIC_PRODUCER_FENCE. This record is not a model or
provider trace. Recovery never refreshes a prior model proposal into a new
producer generation: different frozen claim, or an unpinned run created before
the current generation, produces RESEARCH_PRODUCER_FENCED without model/order
work. Canonical final producer/workflow/health/risk guards remain unchanged.

Seven disposable PostgreSQL regressions cover actual owner MARKET records,
OperatorPort/OperatorProcessor ACCOUNT control change, actual persisted SYSTEM
outage/recovery, replay/restart and cooldown, future/wrong-symbol and out-of-phase
exclusion, recovery/finalization beyond three hours and exact scope exclusion,
crash after durable model trace followed by generation change, a fresh frozen
snapshot recovered after its continuous phase ends (DEFER before Main), and a blocked
Main call while a real held simulated lot exits through independent hard stop.
Synthetic provider outputs prove mechanisms only; ARCH008 real-day coverage and
natural trade opportunity evidence are separate.
