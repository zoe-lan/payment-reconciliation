# ADR-005: Store uploaded files by SHA-256

Status: Accepted (2026-11-25)

## Context
Inputs are uploaded daily and reused by later runs (look-back windows). The same file is often uploaded twice.

## Decision
Each file is stored once at storage/inputs/<first two hex>/<sha256>.<ext>; the database records name, type, date and size. A repeated upload is recognised by its hash.

## Alternatives considered
Store by original file name (duplicates, overwrites, unsafe names).

## Consequences
De-duplication and tamper evidence (a file's hash proves which content a run used).
