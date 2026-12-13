# ADR-004: SQLite for development, PostgreSQL for demo and server

Status: Accepted (2026-11-25)

## Context
One developer works on a Mac; the demo and a future company server need a multi-user database.

## Decision
SQLAlchemy models and Alembic migrations work against both. Development uses SQLite in WAL mode on the local disk (never a network share). Docker demo and servers use PostgreSQL. CI runs the tests on both.

## Alternatives considered
SQLite only (weak concurrency, no roles). Hand-written SQL (no portability, no migrations).

## Consequences
Small dialect differences must be avoided (for example 'user' is reserved in PostgreSQL, so the table is user_account).
