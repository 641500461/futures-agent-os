# Grok Bot routine failure — support draft (not sent)

Date/time zone: 8–9 October 2026, Asia/Shanghai.
Desktop version: 0.68.1, stable channel, update page reports current.

A dedicated Bot replies normally to manually sent chat messages, and manually requested local read-only commands succeed. Scheduled runs fail or do not produce output. The original routine last reported FAILED at 23:45:22 on 8 October. A replacement routine was created at 00:29 on 9 October; only the replacement is enabled. It later reported FAILED at 08:27:46.

Attempts: pause/resume, re-save schedule, restart desktop app, create replacement, reduce prompt to read-only query/checkin, reduce prompt to notification-only, and save single cron expression */5 * * * *. The platform returns successful save/update receipts and displays Every 5 minutes. No automatic diagnostic message was observed before its cutoff. Neither desktop UI nor Bot tools expose the raw failure reason. Weekly usage page showed about 40% used, no exhausted warning.

At 09:02:37 the original prompt was restored on the paused original routine, and the enabled replacement was restored to its complete normal workflow. No manually prompted work is counted as successful automatic execution.

Please inspect routine run failures and scheduler/worker logs for this account. Detailed mobile Run History error is pending. Do not infer a specific service outage from these observations.
