"""Persisted Telegram alert toggles shared by API and collector."""
from __future__ import annotations

from typing import Any

TELEGRAM_ALERT_SETTINGS_KEY = "telegram_alert_settings"

_DEFAULTS: dict[str, bool] = {
    "pnf_intraday_enabled": False,
    "pnf_breakout_enabled": True,
    "pnf_leader_enabled": True,
    "v2_strategy_enabled": False,
    "heiken_ashi_enabled": False,
    "mtf_4h_enabled": True,
    "mtf_4h_chart_enabled": True,
    "mtf_4h_combo_final_only": True,
    "fo_divergence_enabled": True,
    "rs_intraday_enabled": True,
    "fo_sr_zone_enabled": True,
    "gamma_alerts_enabled": False,
    "ew_alerts_enabled": False,
    "fo_ib_alerts_enabled": True,
    "fo_leadership_alerts_enabled": True,
    "fno_momentum_alerts_enabled": True,
}


def _get_settings() -> dict[str, Any]:
    from app.services.runtime_state import get_runtime_state

    stored = get_runtime_state(TELEGRAM_ALERT_SETTINGS_KEY, default={})
    merged = dict(_DEFAULTS)
    if isinstance(stored, dict):
        for key, default in _DEFAULTS.items():
            if key in stored:
                merged[key] = bool(stored[key])
    return merged


def _update_setting(key: str, value: bool) -> None:
    if key not in _DEFAULTS:
        return
    from app.services.runtime_state import set_runtime_state

    settings = _get_settings()
    settings[key] = bool(value)
    set_runtime_state(TELEGRAM_ALERT_SETTINGS_KEY, settings)


def is_pnf_intraday_alerts_enabled() -> bool:
    return bool(_get_settings().get("pnf_intraday_enabled"))


def is_pnf_breakout_alerts_enabled() -> bool:
    return bool(_get_settings().get("pnf_breakout_enabled"))


def is_pnf_leader_alerts_enabled() -> bool:
    return bool(_get_settings().get("pnf_leader_enabled"))


def is_v2_strategy_alerts_enabled() -> bool:
    return bool(_get_settings().get("v2_strategy_enabled"))


def is_heiken_ashi_alerts_enabled() -> bool:
    return bool(_get_settings().get("heiken_ashi_enabled"))


def is_mtf_4h_alerts_enabled() -> bool:
    return bool(_get_settings().get("mtf_4h_enabled"))


def is_mtf_4h_chart_enabled() -> bool:
    return bool(_get_settings().get("mtf_4h_chart_enabled"))


def is_mtf_4h_combo_final_only() -> bool:
    return bool(_get_settings().get("mtf_4h_combo_final_only"))


def is_fo_divergence_alerts_enabled() -> bool:
    return bool(_get_settings().get("fo_divergence_enabled"))


def is_fo_sr_zone_alerts_enabled() -> bool:
    return bool(_get_settings().get("fo_sr_zone_enabled"))


def is_ew_alerts_enabled() -> bool:
    return bool(_get_settings().get("ew_alerts_enabled"))


def is_gamma_alerts_enabled() -> bool:
    return bool(_get_settings().get("gamma_alerts_enabled"))


def set_pnf_intraday_alerts_enabled(enabled: bool) -> None:
    _update_setting("pnf_intraday_enabled", enabled)


def set_pnf_breakout_alerts_enabled(enabled: bool) -> None:
    _update_setting("pnf_breakout_enabled", enabled)


def set_pnf_leader_alerts_enabled(enabled: bool) -> None:
    _update_setting("pnf_leader_enabled", enabled)


def set_v2_strategy_alerts_enabled(enabled: bool) -> None:
    _update_setting("v2_strategy_enabled", enabled)


def set_heiken_ashi_alerts_enabled(enabled: bool) -> None:
    _update_setting("heiken_ashi_enabled", enabled)


def set_mtf_4h_alerts_enabled(enabled: bool) -> None:
    _update_setting("mtf_4h_enabled", enabled)


def set_mtf_4h_chart_enabled(enabled: bool) -> None:
    _update_setting("mtf_4h_chart_enabled", enabled)


def set_mtf_4h_combo_final_only(enabled: bool) -> None:
    _update_setting("mtf_4h_combo_final_only", enabled)


def set_fo_divergence_alerts_enabled(enabled: bool) -> None:
    _update_setting("fo_divergence_enabled", enabled)


def set_fo_sr_zone_alerts_enabled(enabled: bool) -> None:
    _update_setting("fo_sr_zone_enabled", enabled)


def set_ew_alerts_enabled(enabled: bool) -> None:
    _update_setting("ew_alerts_enabled", enabled)


def set_gamma_alerts_enabled(enabled: bool) -> None:
    _update_setting("gamma_alerts_enabled", enabled)


def is_fo_ib_alerts_enabled() -> bool:
    return bool(_get_settings().get("fo_ib_alerts_enabled"))


def is_fo_leadership_alerts_enabled() -> bool:
    return bool(_get_settings().get("fo_leadership_alerts_enabled"))


def is_fno_momentum_alerts_enabled() -> bool:
    return bool(_get_settings().get("fno_momentum_alerts_enabled"))


def set_fo_ib_alerts_enabled(enabled: bool) -> None:
    _update_setting("fo_ib_alerts_enabled", enabled)


def set_fo_leadership_alerts_enabled(enabled: bool) -> None:
    _update_setting("fo_leadership_alerts_enabled", enabled)


def set_fno_momentum_alerts_enabled(enabled: bool) -> None:
    _update_setting("fno_momentum_alerts_enabled", enabled)


def alert_settings_summary() -> dict[str, bool]:
    return {key: bool(_get_settings().get(key)) for key in _DEFAULTS}


# Display names for the React admin panel, in the order they are shown.
ALERT_LABELS: dict[str, tuple[str, str]] = {
    "pnf_breakout_enabled": ("PnF breakout", "PnF breakout scanner and shortlist breakouts"),
    "pnf_leader_enabled": ("PnF leader", "PnF leader shortlist changes"),
    "pnf_intraday_enabled": ("PnF intraday", "Intraday PnF signals"),
    "fo_ib_alerts_enabled": ("Daily Inside Bar", "Inside Bar entries and exits"),
    "fo_leadership_alerts_enabled": ("Weekly Leadership", "Stocks entering or leaving Leadership/Trend"),
    "fno_momentum_alerts_enabled": ("Monthly Momentum", "F&O monthly momentum entries and exits"),
    "fo_divergence_enabled": ("F&O divergence", "Stock divergence signals · index alerts excluded"),
    "rs_intraday_enabled": ("Live RS shortlist", "New eligible long/short F&O stock setups · Nifty 500 · divergence channel · analytical levels only"),
    "fo_sr_zone_enabled": ("F&O S/R zone", "F&O support/resistance zone alerts"),
    "mtf_4h_enabled": ("MTF 4H", "Multi-timeframe 4H signals"),
    "mtf_4h_chart_enabled": ("MTF 4H chart", "Attach a chart image to MTF 4H alerts"),
    "mtf_4h_combo_final_only": ("MTF 4H final combo only", "Send only the final MTF combo alert"),
    "v2_strategy_enabled": ("V2 strategy", "V2 strategy trade alerts"),
    "heiken_ashi_enabled": ("Heiken Ashi", "Heiken Ashi strategy trade alerts"),
    "gamma_alerts_enabled": ("Gamma", "Gamma exposure alerts"),
    "ew_alerts_enabled": ("Elliott Wave", "Elliott Wave alerts"),
}


def alert_settings_rows() -> list[dict[str, Any]]:
    settings = _get_settings()
    return [{"key": key, "label": label, "description": description,
             "enabled": bool(settings.get(key)), "default": _DEFAULTS[key]}
            for key, (label, description) in ALERT_LABELS.items()]


def set_alert_setting(key: str, enabled: bool) -> bool:
    """Set one toggle by key; returns False for an unknown key."""
    if key not in _DEFAULTS:
        return False
    _update_setting(key, enabled)
    return True
