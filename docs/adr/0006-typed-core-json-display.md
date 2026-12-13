# ADR-006: Typed tables for trades and checks, JSON rows for display sheets

Status: Accepted (2026-11-25)

## Context
Trades, match groups and checks are filtered, joined and decided on. Source and closing sheets have many sheet-specific columns and are only displayed and downloaded.

## Decision
Typed columns for trade_result, match_group and check_result; result_row stores one JSON object per displayed row.

## Alternatives considered
One table per sheet (dozens of tables, a migration for every column change).

## Consequences
Display sheets cannot be queried efficiently by column; they do not need to be.
