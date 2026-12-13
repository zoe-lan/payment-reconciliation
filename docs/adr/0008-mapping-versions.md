# ADR-008: Version reference workbooks as whole files in version 1

Status: Accepted (2026-11-25)

## Context
The Dealer Mapping, Fund Matrix and Fund Holiday workbooks are maintained in Excel. During parallel running the existing tool still reads the Excel files.

## Decision
Users upload a new version; the system validates it with the engine's own readers, shows the differences, and records who activated it. Each execution records the versions it used.

## Alternatives considered
Editing mapping rows in the web application now (planned for stage 5.5; would create a second master copy during parallel running).

## Consequences
No in-browser editing in version 1. A review checklist line flags a mapping change between consecutive runs.
