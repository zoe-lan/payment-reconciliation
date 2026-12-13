# ADR-002: Use the validated engine as a library through an adapter

Status: Accepted (2026-11-25)

## Context
The matching and closing rules (v0.5) were back-tested against months of manual work. The web system must give exactly the same results (success criterion 1).

## Decision
The engine is copied unchanged into engine/. For each execution an adapter builds a working folder with the same layout as the engine's input folder, writes a run-specific config.ini, and calls the engine functions. For closing, the system produces a filled P&R from the final decisions in the database; the same file is the P&R copy users download (US-16). Engine changes are limited to a progress hook, logging, and moving hard-coded names to configuration.

## Alternatives considered
Rewrite the rules in the web layer (high risk of drift). Change the engine to read the database (touches every reader, invalidates the back-test).

## Consequences
Parity is easy to prove (same inputs, same outputs) and is checked by a parity test. Each execution copies some files into a working folder (seconds).

## Update (2026-11-25, stage 5.1)
The adapter runs the engine as a separate process (`run_recon.py`, as on the command line) with a
run-specific config, and reads the engine's result workbook into the database
(`app/engine_adapter/result_workbook.py`). The result workbook is the contract between the engine and the
web system: the screens show the figures of the file a person would open in Excel, so parity holds by
construction and is checked cell by cell in the tests. A separate process also keeps an engine failure or
hang away from the web server. The same reader imports results produced on the command line
(`flask import-result`).
