"""
collection.py - recognises the custodian's transfer into the collection account among Bank Statement credits.

That money pays redemptions; it is never a subscription payment, so matching leaves it out and the Bank Statement
Credits sheet shows it in grey. The text that identifies it is site-specific and comes from config.ini
([bank_statement] collection_keyword), loaded by Settings.
"""

from .text_utils import normalize

_keyword = ""


def configure(keyword: str) -> None:
    global _keyword
    _keyword = normalize(keyword or "")


def is_collection(text) -> bool:
    if not _keyword:
        raise RuntimeError("config.ini needs [bank_statement] collection_keyword "
                           "(the Bank Statement text that marks the collection-account transfer).")
    return _keyword in normalize(text)
