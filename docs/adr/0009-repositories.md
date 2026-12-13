# ADR-009: Internal repository plus a sanitised public repository

Status: Accepted (2026-11-25)

## Context
The code is used with company data and also serves as a public portfolio. Real names of counterparties and company-specific rules must not be published.

## Decision
Two repositories: an internal (private) repository that holds the working system, and a public repository produced from it by a scripted export that replaces company-specific names and configuration with fictitious ones and ships demo data only. The export runs a deny-list scan and fails if any listed name remains. Real data and databases are kept outside Git in both.

## Alternatives considered
One repository with all company-specific values in configuration (single code base, but requires every name to be moved before the first commit).

## Consequences
Changes are made only in the internal repository; the public one is regenerated, never edited by hand, so the two do not drift. The export script and deny-list must be maintained.
