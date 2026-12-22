# Nov 16 post-install identity correction

Apply only after independent review of the hashes in `review-inputs.sha256`. The four deadline-repair product files were already installed and verified. Their original installer and first recovery helper are outside their entry conditions.

The 12:02 read of the TqSdk instrument catalog and 12:03 check of the quote's static expiry agree for both contracts. For I2701 they report 15:00 Shanghai time on January 15, 2027; the original Nov 11 rule and retained metadata used January 14. The provider calendar marks January 15 as the tenth trading day in the delivery month, consistent with the DCE contract. The cached quote's source time remains the morning close. Source records and the official published contract clause are in `sources.json`. There is no assertion about why or when the provider's expiry changed.

Complete original release bytes live in `before/rules-v1.json`. Release 2 retains LH rule version 1 byte-for-byte at the JSON object level. The iron rule advances to version 2, effective Nov 16 and visible only after acquisition of the reviewed facts on Nov 16. Its source publication time is unknown and remains null. The December 11 exclusive interval end, December 1 no-new-open and January 1 close-only restrictions, all economic inputs, credential paths and run qualification remain unchanged. The pilot loader still accepts its original release and explicitly pins the reviewed new release hash. Static expiry comparison and every other current catalog gate continue to apply. The frozen v1 archive reproduces old rule decisions.

## Verification

- `sh evidence/arch-008/2026-11-16/resumed-validation/deployment/startup-current-identity/check.sh -v` creates an isolated migrated PostgreSQL DB and drops it on exit. It replays delayed bootout, the four-file install and earlier 120 tests, current-row versus old-rule failure and preserved stop fence, guarded unloading of the failed job, three-file installation, installed validation, second distinct startup and exact clear. The launchd responses and economic rows in this rehearsal are synthetic.
- `full_check.sh` checks the candidate against the contract, unit and property suites from an isolated copy.
- `verify_identity.py` exercises both complete release objects with the project's actual registry and rule resolver. It proves v1 replay, old-rule versus current catalog rejection, v2 resolution and earlier-as-of rejection. Source capture does not synthesize an execution quote.

## ROOT deployment

From the repository root, verify expected file hashes and keep one process with writable stdin open:

```sh
.venv/bin/python -u evidence/arch-008/2026-11-16/resumed-validation/deployment/startup-current-identity/install_identity.py --continue-after-53414
```

1. Send `recover` to prove the four installed deadline hashes and the three old identity/metadata/test hashes, the failed bootstrap journal and unloaded retry job, absence of old PIDs 10725/53414, original command/time/fence, no ACK, 5 economic fingerprints and flat account. The original stop token stays in memory only.
2. Send `install` to back up and install the three exact reviewed files. Inspect the candidate hashes.
3. Send `verify-installed`. Inspect `installed-targeted.log` for actual startup import path, v1/v2 assertions and the eight test files.
4. Send `start`. Inspect the new running PID and pre-start log offset. A PID alone does not establish an initialized service. Keep the controller session open.
5. Send `clear-stop`. On `awaiting-started`, retain this same session and repeat the phase after the exact STARTED record arrives. The controller checks first launch, same PID/log inode, correct scope/instruments, flat account and the original fence under locks. Successful clear leaves the account paused and unfenced. Send `exit`.

The deployment controller has no resume phase. ROOT must establish actual current afternoon sources for both contracts and use the canonical owner path for any later resume. Source publication, approval times, fresh data, an ACK or a completed trading-day observation cannot be inferred from this restart.
