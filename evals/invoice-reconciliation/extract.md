Read one vendor invoice and return its fields.

`number`, `vendor` and `po` are written exactly as on the page. `amount` is the invoice
total and `price` is for one unit, both in US dollars without a currency sign or commas.

Reply with Clarify if two parts of the page disagree about the same field, and with
Abstain if the page isn't an invoice or a field is missing. Never propose a payment.
