"""
close — the closing run: after the P&R is final, build the Platform A Settlement sheet, the Commission sheets,
Bank Credits (Final), the module sheets with final statuses and the draft Outstanding Report.

Modules:
    osfile       read / write the Outstanding Report workbook (sections, rows, styles)
    late         recognise late payments received for earlier SDs (also used by the first run)
    final        read the final statuses from the saved P&R and check that every trade is final
    outstanding  roll the previous Outstanding Report forward to today
    commission   commission rows to paste into the Broker Fee Accumulation file, month-to-date amounts, checks
    settlement   counts and lists for settling trades on Platform A Desktop
    report       the Closing workbook
"""
