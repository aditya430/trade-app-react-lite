"""Notifications are excluded from Trade App Lite."""
TELEGRAM_ALERT_SYMBOLS=None
TELEGRAM_CHANNEL_MARKET=None
TELEGRAM_CHANNEL_TRADE=None
TELEGRAM_CHANNEL_PNF=None
TELEGRAM_CHANNEL_MTF=None
TELEGRAM_CHANNEL_AUTO_TRADE=None
TELEGRAM_CHANNEL_FUTURES=None
TELEGRAM_CHANNEL_CASH=None
TELEGRAM_CHANNEL_INDEX_V1=None
TELEGRAM_CHANNEL_INDEX_V2=None
TELEGRAM_CHANNEL_IB=None
TELEGRAM_CHANNEL_IB_PRO=None
TELEGRAM_CHANNEL_OPTION_BUYING=None
TELEGRAM_CHANNEL_OPTION_SELLING=None
TELEGRAM_CHANNELS=None
def _chat_id_for_channel(*args,**kwargs):return False
def _bot_token(*args,**kwargs):return False
def _telegram_enabled(*args,**kwargs):return False
def send_telegram_test_message(*args,**kwargs):return False
def _send(*args,**kwargs):return False
def _send_photo(*args,**kwargs):return False
def send_market_alert(*args,**kwargs):return False
def send_sr_update(*args,**kwargs):return False
def send_fo_sr_zone_alert(*args,**kwargs):return False
def send_rsi_divergence(*args,**kwargs):return False
def send_ema_crossover(*args,**kwargs):return False
def send_trade_suggestion(*args,**kwargs):return False
def send_timeline_event(*args,**kwargs):return False
def send_signal_new(*args,**kwargs):return False
def send_trade_outcome(*args,**kwargs):return False
def send_ew_trade(*args,**kwargs):return False
def send_commodity_trade(*args,**kwargs):return False
def send_pnf_strong_alert(*args,**kwargs):return False
def send_pnf_leader_entry_alert(*args,**kwargs):return False
def send_pnf_leader_stop_hit_alert(*args,**kwargs):return False
def send_pnf_leader_reversal_entry_alert(*args,**kwargs):return False
def send_pnf_leader_exit_alert(*args,**kwargs):return False
def send_fo_mtf_4h_alert(*args,**kwargs):return False
def send_fo_divergence_alert(*args,**kwargs):return False
def send_commodity_divergence_alert(*args,**kwargs):return False
def send_pnf_leader_setup_change_alert(*args,**kwargs):return False
def send_pnf_breakout_alert(*args,**kwargs):return False
def send_pnf_breakout_capacity_alert(*args,**kwargs):return False
def send_pnf_shortlist_entry_alert(*args,**kwargs):return False
def send_pnf_shortlist_exit_alert(*args,**kwargs):return False
def send_pnf_index_alert(*args,**kwargs):return False
def send_pnf_index_exit_alert(*args,**kwargs):return False
def send_pnf_breakout_exit_alert(*args,**kwargs):return False
def send_pnf_intraday_reversal_alert(*args,**kwargs):return False
def send_gamma_alert(*args,**kwargs):return False
def send_fo_ib_entry_alert(*args,**kwargs):return False
def send_fo_ib_exit_alert(*args,**kwargs):return False
def send_fo_leadership_entry_alert(*args,**kwargs):return False
def send_fo_leadership_exit_alert(*args,**kwargs):return False
def send_fno_momentum_entry_alert(*args,**kwargs):return False
def send_fno_momentum_exit_alert(*args,**kwargs):return False
def send_cash_trade_summary(*args,**kwargs):return False
def send_monthly_option_alert(*args,**kwargs):return False
def send_weekly_option_alert(*args,**kwargs):return False
