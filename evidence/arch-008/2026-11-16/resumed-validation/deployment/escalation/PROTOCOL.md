# 2026-11-16 11:47:40 interrupted pilot deployment

This incident continuation applies to the unloaded LH2701/I2701 local simulation pilot, account and g5 ACTIVE producer pinned by the Nov 16 manifest. The product source bytes must still match the original pre-install hashes. The existing fence must have the exact stop time and the committed pause command's exact ID and completion time. The five economic table fingerprints must match the original baseline, with zero lots and zero working orders. The pilot does not acknowledge this stop. Its ACK fields must still be null.

## Independent reproduction

From the repository root, use the repository interpreter and current default PostgreSQL connection to the local server. `sh evidence/arch-008/2026-11-16/resumed-validation/deployment/escalation/check.sh -v` creates and migrates a new `fao_arch004_shadow_*` database and drops it on exit. Database facts and service responses are synthetic. The full rehearsal runs the frozen predecessor until it fails immediately after a successful bootout when the first readback is still terminating. The next readback shows unloaded. It then enters the actual continuation with a fake launchd runner, a temporary candidate installation, and real owner locks, SQL, install, targeted tests and clear_stop. Only the test harness substitutes the incident timestamps, economic baseline and paths in memory. Production has no fixture switch.

## ROOT execution following acceptance of exact file hashes

From the repository root, keep one writable stdin session open for the command below. Send each phase after the preceding JSON result; do not pipe all phases at once. The PostgreSQL advisory lock remains held throughout. No phase enqueues a new pause or resume.

```sh
.venv/bin/python -u evidence/arch-008/2026-11-16/resumed-validation/deployment/escalation/recover.py --continue-114740
```

1. Send `recover`. Inspect the offline target, old PID absence, SQL incident identity and original product identity gates. A token is adopted only after those checks, under control→account locks, and remains in controller memory.
2. Send `install`. Require a successful four-file install and exact manifest hashes. The helper preserves the original three files under this directory's `product-before/`. The fourth file was absent.
3. Send `verify-installed`. Inspect `installed-targeted.log` for both installed module paths, all five test files and 120 passing tests.
4. Send `start`. Inspect the new running PID and pre-bootstrap log offset. The helper starts only the reviewed pilot, waits up to 30 seconds for running, and checks the fresh job's first-run counter. A new process may take longer to complete startup. Leave this session alive.
5. Send `clear-stop`. If `awaiting-started` is returned, the fence remains held and this same session can receive `clear-stop` again when the startup record arrives. The helper requires the same PID, first bootstrap run, same log inode, and exact complete STARTED record after bootstrap. Under owner locks it verifies the same fence, pause command, producer and flat economic fingerprints again, then calls domain clear_stop. The final state is paused, no fence. Send `exit`.

On any failed gate, leave the service and account in the state returned. Read back launchd, byte hashes and Boolean control facts before choosing a subsequent recovery. No token or raw SQL exception belongs in evidence. In particular, a failure after partial installation or a start with a different PID is outside this incident's entry conditions. Startup proof contains no market freshness claim. Afternoon canonical resume remains a separate ROOT decision requiring both actual fresh, exact-contract sources. No overnight observation change.
