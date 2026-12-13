# ADR-010: Decimal for money

Status: Accepted (2026-11-25)

## Context
Amounts must match to the cent with zero tolerance.

## Decision
NUMERIC(18,2) in the database and Decimal in Python. Engine output is rounded to two decimals when stored; parity tests compare at two decimals.

## Alternatives considered
Floating point (0.1 + 0.2 != 0.3).

## Consequences
Values are converted at the boundary between the engine (pandas) and the database.
