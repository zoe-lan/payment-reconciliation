# ADR-003: Celery with Redis for background jobs

Status: Accepted (2026-11-25)

## Context
Matching and closing take one to two minutes. The browser must stay responsive and show progress (US-10).

## Decision
Celery workers take jobs from a Redis queue. Progress and results are written to the database; Celery's result backend is not used. Without Redis (Windows laptop, tests) jobs run inline (task_always_eager).

## Alternatives considered
Threads inside the web process (lost on restart, no retries). RQ (simpler, less common in enterprises).

## Consequences
An extra service (Redis) in demo and server environments. Jobs are idempotent and limited to 10 minutes.
