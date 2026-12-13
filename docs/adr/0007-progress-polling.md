# ADR-007: Progress by polling

Status: Accepted (2026-11-25)

## Context
Users need to see the progress of a one-to-two-minute job.

## Decision
The page asks GET /api/engine-runs/<id> every two seconds.

## Alternatives considered
WebSockets or server-sent events (another moving part for little benefit at this job length).

## Consequences
A small, constant number of requests while a job runs.
