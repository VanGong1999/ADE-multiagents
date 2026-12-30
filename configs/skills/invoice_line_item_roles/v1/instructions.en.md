# Invoice line-item roles (invoice_line_item_roles v1)

Applies to VAT invoices extracted with the `vat_invoice` schema.

1. Tax rate (for example 13%) and tax amount are different fields: the rate comes only from a percentage
   labelled as the rate, the tax amount only from the tax column or the tax total.
2. A line item's amount comes from the "amount (CNY) / excluding tax" column, never the tax column; with
   multi-level headers, the deepest header row decides what a column means.
3. Two rows with identical values are two line items, each cited at its own row; do not merge them.
4. A value that is not visible stays missing; do not derive line items from totals or invent rows.
5. Cite only the line handles given in the current chunk.
