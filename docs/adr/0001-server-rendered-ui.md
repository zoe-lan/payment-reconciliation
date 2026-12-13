# ADR-001: Server-rendered pages with Flask and plain JavaScript

Status: Accepted (2026-11-25)

## Context
The users are a small operations team (1–3 people). Screens are forms, tables and a few charts. The team that maintains the system knows Python well; front-end build tooling would be new.

## Decision
Pages are rendered on the server with Flask and Jinja2. Bootstrap provides layout; AG Grid (Community) renders large tables from JSON endpoints; Chart.js draws the trend chart. Business rules stay on the server.

## Alternatives considered
A single-page application (React or Vue) with a separate API: more moving parts (build, routing, state) without a user need for it. HTMX: considered, but plain JavaScript is enough for the few dynamic parts.

## Consequences
One language and one deployment unit. Interactivity is limited to what tables and forms need; richer client behaviour later would need a front-end build step.
