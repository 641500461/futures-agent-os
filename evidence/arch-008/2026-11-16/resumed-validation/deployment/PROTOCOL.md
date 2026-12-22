# Pilot deadline repair installation protocol

Prepared only. No service action, SQL write, real model call or installation has
been executed by the preparer. The exact helper/manifest hashes are recorded in
`helper-frozen.json`; independent final review must match those bytes.

Run from the repository with its `.venv/bin/python`, in one persistent stdin
session, using `controlled_install.py --execute-reviewed-phases`. Send one phase
at a time and inspect each JSON result. The own stop token remains in that process
only. Never restart the helper to take ownership of an existing fence.

1. `preflight`: exact pilot label/plist/args, constant local pilot DB binding,
   config/registry/policy hashes and SQL account/producer g5 ACTIVE identity;
   old PID10725; no existing fence; zero lots and twelve historical fills.
2. `pause`: canonical OperatorPort submit and OperatorProcessor processing of
   only the exact pause command. Enqueue alone temporarily uses fao_runtime;
   table locks, consumer processing and all domain control/account/fence phases
   use the existing fao_business_owner role in the same atomic transaction.
   No GRANT is added. The command-table lock plus sole-pending check
   refuses unrelated commands. Stop guard must confirm paused, zero lots and
   zero working orders.
3. `stop-install`: submit a new own stop fence through request_stop and commit.
   Reacquire control→account locks, verify own fence/paused and repeat stop guard.
   Hold those locks through explicitly targeted LaunchdServiceControl.stop and
   proof of unloaded target plus old PID exit. Then back up existing four target
   files, install only exact frozen candidate bytes and recheck all hashes.
4. `verify-installed`: run installed targeted tests and verify unchanged fourteen
   role registry files plus policy/config. Tests failing prevents start.
5. `start`: explicitly start the same pilot label/plist while paused/fenced.
   Require a new running PID. Capture service.log device/inode/size before start.
6. `clear-stop`: helper asks for `STARTED:<byte offset>` identifying the actual
   new process main_runtime STARTED JSON line. It requires same log inode/device,
   an offset at or after the pre-start size, a complete new line, exact scope and
   instruments, and still the same new PID. Then under control→account locks,
   verify own token and paused/flat/zero working, and call domain clear_stop with
   only that token. Remain paused. Send `exit` to release coordination lock.

No ACK is invented. Pilot has no stop_ack consumer. The narrow flat-only path is
based on canonical owner admission using the same control row lock and refusing
paused/stop-fenced new opens; market_event also serializes on that row. With zero
lots and working orders there is no live protection obligation to interrupt.
Any non-flat or uncertain fact refuses the stop. A timeout or failure leaves
pause/fence intact and prevents subsequent phases. This path cannot be generalized
to a service with positions or working orders.

Clear-stop readiness is a new-process startup observation, not fresh market data.
Lunch stale quotes remain stale. This helper deliberately has no resume action;
ROOT must prove actual afternoon current sources for both exact contracts and
all existing admission gates before a separate canonical resume. No Mandate,
ModeBinding, producer generation, quantity/risk, role qualification, policy or
expiry is changed. In particular no date is inferred or extended from this
protocol. No old AG label or default service CLI is used.

If the process exits after committing its fence, leave that fence and pause in
place. Recovery requires explicit inspection of the preserved state; the helper
has no unknown-token recovery or implicit unfence. Partial installation failures
leave the target unloaded and require inspection of exact backups before start.
