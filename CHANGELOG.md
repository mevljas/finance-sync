# Changelog

All notable changes to `finance-sync` are documented in this file.

## [1.0.0] - 2026-12-24

First major production release of `finance-sync`, syncing **Interactive Brokers (IBKR)** and **Trade Republic (TR)** transactions, native stock holdings, and portfolio valuations to **BudgetBakers Wallet**.

### Breaking Changes
- **Per-Service Unix Cron Scheduling (ADR-0015, supersedes ADR-0009)**:
  - Removed `SYNC_START_TIME`, `IBKR_POLL_INTERVAL_SECONDS`, `TR_POLL_INTERVAL_SECONDS`, and the `--start-time` CLI flag.
  - Added per-service 5-field Unix cron expressions (and `@hourly`/`@daily`/`@weekly`/`@monthly`/`@yearly` macros):
    - `IBKR_CRON_SCHEDULE` (default: `0 */6 * * *`)
    - `TR_CRON_SCHEDULE` (default: `*/15 * * * *`)
    - `--cron "<expr>"` CLI override on both workers.
  - Retained `SYNC_TIMEZONE` and `TZ` (defaulting to `Europe/Ljubljana` in Docker).
  - Pure Unix cron semantics: workers wait until the next matching cron tick on startup, skip missed slots on overrun without catch-up bursts, and handle DST transitions cleanly.

### Features
- **Interactive Brokers (`ibkr_worker`)**:
  - Two-step IBKR Flex Web Service polling (`SendRequest` -> `GetStatement`) via `ibflex2`, plus historical multi-year XML import (`--xml-file`).
  - Filters internal `assetCategory="CASH"` FX conversions, resolves missing trade/cash `fxRateToBase` via same-date FX conversions and `OpenPositions`, and uses trade-date `endingCash` (ADR-0006, ADR-0014).
  - Supports zero-cost baseline stock grant reconciliation via `IBKR_ZERO_COST_BASELINE_ASSETS` (ADR-0012).
- **Trade Republic (`tr_worker`)**:
  - Syncs card expenses, monthly interest, SEPA transfers, dividends, savings plans, stock buys, and 1% Saveback via `pytr` and `timeline_detail_v2`.
  - Multi-tier card expense categorization using normalized merchant keywords, ISO 18245 MCC codes, and Trade Republic semantic hints (ADR-0014).
  - Ready-first Discord Gateway v10 WebSocket 2FA listener (`MESSAGE_CREATE`) with zero REST polling and indefinite wait before initiating login (ADR-0011).
  - Records 1% Saveback as zero-cost (`cashAmount: 0`, `price: 0`) CouchDB `-AssetTransaction` holdings and links cash-to-wealth savings plan transfers with `pairingMode: "new"` (ADR-0007, ADR-0013).
- **BudgetBakers Wallet & CouchDB Integration**:
  - Batched REST API client (`<=20` records/POST, `<=10` IDs/DELETE) with `429 Retry-After` backoff and `initialBalance` patching (`BalanceFormula`, ADR-0002).
  - Native CouchDB `-StocksFundsAsset` and `-AssetTransaction` sync, `--purge-account-records`, and `--delete-file` targeted deletion (ADR-0006, ADR-0007).
- **Operations, Safety & Testing**:
  - Shared SQLite WAL SHA-256 deduplication store (`seen_records`) with initial backfill seeding (ADR-0001).
  - Read-only `DRY_RUN` mode with JSON preview export (`--dry-run-output`) and synthetic `USE_MOCK_DATA=true` fixtures (ADR-0005).
  - Secret-masked Discord `ERROR`-level log notifications via `DiscordErrorHandler` (ADR-0010).
  - Minimal Alpine Docker image (`python:3.12-alpine` + `uv`) with Portainer-ready `docker-compose.yml` and GitHub Actions CI (`ruff`, `mypy --strict`, `pytest`, `gitleaks`, GHCR publish).
