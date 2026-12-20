# Accounting compatibility inventory

The three original attachments are reference inputs. Loading this directory never runs
`reconcile.py`. The compiler tests exercise the graph's ready path and reject a decision
wake from clarification and a return to load after admission. The AP12 preview uses an
isolated synthetic journal and the shared reservation and log model.

The following registrations are outstanding for the later independent accounting build.

| Area | Required exports or evidence |
| --- | --- |
| Catalog | Organization, invoice, vendor, PO, receipt and period references, canonical invoice key and alias/version history |
| Records | Request, Query, PacketView, LedgerView, Disposition, Receipt, ReceiptStatus, APState, DocumentView, MismatchView and their closed projections |
| Pure predicates | Scope, source and index validity, match and mismatch, vacancy, candidate equality, disposition conflict, acceptance interval and completion |
| Graph | Each node's result record, tag enum derived from its edge keys, allowed patch fields, wait origin, generation, index cursor, agent and harness registrations |
| Agent inputs | Versioned ExtractInvoice and Investigate prompts, citation ranges, projections, token limits, output schemas and deterministic alternatives |
| Authorities and issuers | ReadAP, VerifyAP, CreateAPDraft, FileException, Catalog, LedgerIndex, Ledger and scoped approval roles |
| Host attestations | Signed package closure, conditional append at the journal, business key uniqueness, lookup, receipt finality, intent coverage, proof of isolation and restart/upgrade tests |

AP12 demonstrates recovery ordering only. This inventory does not authorize any accounting operation.
