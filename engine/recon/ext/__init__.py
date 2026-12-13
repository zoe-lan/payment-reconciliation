"""
recon.ext — modules added in the engine on top of the existing engine:

    tee.py         Transaction Extract Extended: daily snapshots; SD taken from the earliest snapshot (option B)
    sources.py     readers for CPF/SRS listing PDFs, rejection advice PDFs, Platform A and Platform B breakdowns
    mapping.py     new-module mapping (agent bank payers, breakdown dealers, breakdown fund names)
    common.py      shared helpers: working days, the four-item check for money that arrives before SD
    agent_bank.py  CPF/SRS agent banks
    breakdown.py   Platform A / Platform B breakdown dealers
    platform_c.py   Platform C early payments and trades split across SDs
    apply.py       runs the modules and writes their results into the Subscription result

The existing Redemption and Subscription rules are unchanged; these modules only take over the trades the
existing engine leaves as Manual (CPF/SRS, Platform A, Platform B) and add transaction-extract checks for Platform C.
"""
