"""Shared API/worker presentation; execution and saved trade books stay unchanged."""


def overlay(payload, scanner):
    from .futures_revaluation import overlay as accounting
    from .position_daily_change import overlay as daily_change
    return daily_change(accounting(payload, scanner), scanner)
