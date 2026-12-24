# ADR-0015: Per-Service Unix Cron Scheduling (`IBKR_CRON_SCHEDULE` & `TR_CRON_SCHEDULE`)

- **Status**: Accepted
- **Date**: 2026-12-24
- **Deciders**: User, Antigravity Agent
- **Supersedes**: [ADR-0009](./0009-scheduled-sync-start-time.md)

## Context

Under ADR-0009, scheduling used a shared `SYNC_START_TIME` wall-clock anchor paired with fixed `IBKR_POLL_INTERVAL_SECONDS` / `TR_POLL_INTERVAL_SECONDS` durations. That model could not express calendar-level rules per service—such as running on specific days of the month (e.g., `0 8 20 * *` for the 20th of every month), weekdays only (`30 8 * * 1-5`), or custom per-worker schedules—and required managing multiple interacting time settings (`SYNC_START_TIME`, `*_POLL_INTERVAL_SECONDS`, `--start-time`).

## Decision

1. **Per-Service Unix Cron Variables (`IBKR_CRON_SCHEDULE` & `TR_CRON_SCHEDULE`)**:
   - Replace `SYNC_START_TIME`, `IBKR_POLL_INTERVAL_SECONDS`, `TR_POLL_INTERVAL_SECONDS`, and `--start-time` with per-service 5-field Unix cron expressions in `config/settings.py`, `docker-compose.yml`, and `.env.example`:
     - `IBKR_CRON_SCHEDULE` (default: `"0 */6 * * *"`, matching the prior 6-hour cadence at `00:00`, `06:00`, `12:00`, `18:00`)
     - `TR_CRON_SCHEDULE` (default: `"*/15 * * * *"`, matching the prior 15-minute cadence)
   - Both workers accept `--cron "<expr>"` on the CLI to override the configured schedule, while one-shot flags (`--once`, `--dry-run-output`, `--purge-account-records`, `--delete-file`, `--xml-file`) continue to execute once immediately.
2. **Retain Timezone Configuration (`SYNC_TIMEZONE` & `TZ`)**:
   - Keep `SYNC_TIMEZONE` and `TZ` (resolved in order: `SYNC_TIMEZONE` → `TZ` → system local timezone, with `Europe/Ljubljana` as the Docker default).
3. **Pure Unix Cron Semantics (`shared/scheduler.py`)**:
   - **Startup**: Always wait until the next matching future cron tick (`next_cron_run` strictly after startup time); never trigger an unscheduled immediate run on container startup.
   - **Overruns**: Recompute the next matching tick strictly after `sync_fn()` finishes, skipping any missed slots rather than emitting catch-up bursts.
   - **DST & Calendar Semantics**: Implement a zero-dependency pure-Python 5-field Unix cron parser (`CronSchedule`, `parse_cron_expression`, `next_cron_run`) supporting ranges, steps, lists, named months/weekdays, Sunday `0`/`7`, `@hourly`/`@daily`/`@midnight`/`@weekly`/`@monthly`/`@yearly`/`@annually` macros, Vixie `OR` rules when both day-of-month and day-of-week are restricted, fast-fail validation of impossible calendar dates (e.g., `0 0 31 2 *`), and DST gap/fold handling via `zoneinfo`.

## Consequences

- **Positive**: Each worker can be scheduled independently across times, weekdays, dates of the month, and months using standard Unix cron syntax with zero added PyPI/Alpine dependencies and strict `mypy --strict` coverage.
- **Negative / Trade-offs**: Breaking removal of `SYNC_START_TIME`, `IBKR_POLL_INTERVAL_SECONDS`, `TR_POLL_INTERVAL_SECONDS`, and `--start-time`; existing deployments using those variables must migrate to `IBKR_CRON_SCHEDULE` / `TR_CRON_SCHEDULE`.
