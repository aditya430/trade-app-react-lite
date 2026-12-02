from __future__ import annotations

FO_SCANNER_EXCLUDE = frozenset(
    {
        "NIFTY",
        "BANKNIFTY",
        "SENSEX",
        "FINNIFTY",
        "MIDCPNIFTY",
        "BANKEX",
        "CRUDE",
        "NATURALGAS",
        "COPPER",
    }
)


RSI_LENGTH = 14


def filter_fo_stock_results(chain_results: list[dict]) -> list[dict]:
    deduped: list[dict] = []
    seen: set[str] = set()
    for row in reversed(chain_results or []):
        sym = str((row.get("symbol") or "")).strip().upper()
        if not sym or sym in FO_SCANNER_EXCLUDE or sym in seen:
            continue
        seen.add(sym)
        deduped.append(row)
    deduped.reverse()
    return deduped
