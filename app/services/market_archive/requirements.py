"""Data requirements, using the same stable IDs as workspace navigation."""

GROUPS = [
    (
        ["priceActionOptions"],
        "Completed daily and 15-minute cash/spot structures, frozen monthly ATM options, exact quotes and replay evidence",
    ),
    (["momentum15", "cashv2", "cash", "vcp"], "Daily cash history, completed rankings, live marks"),
    (
        ["futuresMomentum", "weeklyMomentum12m", "leaderPullback21"],
        "Daily / weekly cash signals, exact futures contracts, live executable quotes",
    ),
    (
        ["niftySupertrend", "niftyEmaOtm"],
        "Completed intraday candles, exact opening / OI evidence, selected option BBO and quantities",
    ),
    (
        ["monthlyOptionBuying", "weeklyOptionBuying"],
        "Daily / weekly signals, private weekly leadership parent evidence, bounded option chains, exact-contract quotes and fills",
    ),
    (["relativeStrength"], "Full daily reference universe, benchmark history, live Today quotes, shortlist candles"),
    (["divergenceScanner"], "Completed intraday / daily / weekly candles and saved signal evidence"),
    (["indexAnalysis"], "Index candles, futures OI / volume and bounded option-chain snapshots"),
    (
        ["researchTerminal"],
        "Read-only screener views over saved daily candles, completed rankings and saved pattern evidence",
    ),
]
REQUIREMENTS = {key: value for keys, value in GROUPS for key in keys}


def validate():
    from app.services.display_names import SCANNERS

    if set(REQUIREMENTS) != set(SCANNERS):
        raise ValueError("Storage requirements must cover every registered strategy before cleanup")
    return len(REQUIREMENTS)


def public():
    from app.services.display_names import read_names

    names = read_names()["scanners"]
    return [
        {
            "id": key,
            "name": names.get(key, key),
            "requirements": text,
            "completed_candles": "Daily: permanent; 1-minute: 2 days; 5-minute/other intraday: 35 days (protected evidence excepted)",
            "execution_evidence": "permanent",
        }
        for key, text in REQUIREMENTS.items()
    ]
