# Decisions and data quality

## What the sample revealed

- Claims belong to a hospital: the same claim number (`7837256`) occurs at more than one hospital. Joining on the number alone attaches the wrong money and history. The H02 payment with that number has no matching H02 claim; it must be reported rather than attached to H01 or H04.
- Claim numbers can have surrounding spaces and leading zeros. H02's `1895285` appears twice with different padding and different `created_at` timestamps, expected amounts and statuses. The latest version is the trusted source; the earlier version must not overwrite it when an older file is reimported.
- Payment reference `PMT-243161` appears three times for H04/7837256, including a case and whitespace variant. It represents one payment. Conversely, two H06/1930029 payments have the same amount but distinct references and dates; equal amounts do not make them duplicates.
- Dates mix ISO and US formats; one payment amount contains a dollar sign and thousands separator; payer names vary by case and whitespace. Two claims have blank payers and one is missing its denial-received date. A missing received date cannot safely be replaced with the denial date: it makes the appeal deadline unknown.
- Imported status is not proof of payment. H08/3550469 says Paid with no matching payment, while H01/7657979 is Appealed with payments equal to the expected amount. Activity notes may state that a rep promised or reported payment; only payment records count as money received.
- Some notes include patient identifiers and dates of birth even though this sample is fictional. Real claim data and notes should be handled as sensitive health information.

## Assumptions and boundaries


- A claim is identified by hospital account and claim number; numeric claim numbers are normalized by removing padding zeros, while alphanumeric identifiers are kept as text. This assumption reflects the supplied feeds; a hospital with meaningful leading zeros would need a source-specific identifier contract.
- Imports are ordered accounts, claims, payments, then activities. Each valid row is processed independently; errors identify the CSV row without echoing sensitive data, and unresolved references can be corrected and retried. Claim versions use `created_at`; an equal timestamp with conflicting values is rejected rather than guessed. A later import cannot reopen a final denial without an analyst-provided reason.
- A payment is identified by its normalized reference within a claim. Reusing a reference with different details is a conflict, not another payment. The source activity feed has no event ID, so a hash of its contents prevents repeat imports; two genuinely separate but identical source events cannot be distinguished.
- Amounts are stored in integer cents. The dashboard adds recorded payments dated today or earlier, including partial payments, and groups by payment date, hospital and payer; future-dated records are retained but excluded from recovery and paid status until their payment date; missing payers are reported as unknown. A positive expected amount must be fully covered before a user can mark a claim paid. The interface flags imported Paid claims lacking payment evidence and displays them as open. A covered claim is displayed as paid even if its source status is stale.
- The appeal deadline is the denial receipt date plus 180 calendar days. Unknown receipt dates, receipt dates earlier than the denial date, or denial dates earlier than the service date yield an unknown deadline and are shown after claims with known deadlines. Among otherwise open claims, earliest deadline comes first and outstanding balance breaks ties. Final denials and paid claims are closed for the queue; reopening a final denial requires a reason recorded in the status history.
- User-entered corrections preserve the prior activity and who made the correction. Imported source authors are labels from the feed, not authenticated identities.

## With more time

- Replace the local single-user login with individual managed accounts, strong password storage, rate limiting, role-based access, session revocation, and audited identity lifecycle. Deploy only behind HTTPS with secure cookies, a rotated secret and access controls. The local example credentials and SQLite setup are for demonstration, not a production PHI deployment.
- Add encryption, backup and retention policies, centralized audit monitoring, and a reviewed health-data agreement and data-flow assessment for any external model server. Only use a trusted, approved model endpoint. Claim summaries send claim history and notes to the configured server, which can include sensitive data; model output is assistive and requires human review. Do not send data to an unapproved external provider.
- Add source-specific schema/version contracts, quarantine and reconciliation workflows, stronger idempotency keys from the hospitals, and a way for analysts to correct missing receipt dates and payers. Provide explicit conflict resolution for later claim versions and payment reversals.
- Move to a transactional server database, add concurrent-user and scale tests, make queue sorting and dashboard aggregation database-backed, and add import progress and observability without logging claim contents.
