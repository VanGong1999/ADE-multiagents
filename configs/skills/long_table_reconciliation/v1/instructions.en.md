# Long-table row reconciliation (long_table_reconciliation v1)

Applies to invoice-like documents whose item table continues across pages.

1. A header repeated on a continuation page is not an item row.
2. A row's identity is its physical table and row plus its ordinal in the logical table; two rows with
   the same values are still two rows.
3. When the first row of a continuation page has an empty first column but text in other columns, it is
   a row broken at the page break: report it separately and do not glue it yourself.
4. Count missing, duplicated, broken and wrongly merged rows separately; totals must not hide a gap.
5. Tables whose header units or column layout differ are not continuations.
