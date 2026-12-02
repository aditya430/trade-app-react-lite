from __future__ import annotations

import csv


import io


import json


def analytics(rows):
    values = [p['net_pnl'] for p in rows]; wins = [v for v in values if v > 0]; losses = [v for v in values if v < 0]
    return {'closed_trades': len(values), 'wins': len(wins), 'losses': len(losses), 'net_pnl': sum(values),
            'win_rate': len(wins)/len(values)*100 if values else None,
            'profit_factor': sum(wins)/-sum(losses) if losses else None,
            'average_trade': sum(values)/len(values) if values else None,
            'max_profit': max(wins) if wins else None, 'max_loss': min(losses) if losses else None}


def csv_text(rows):
    fields = list(dict.fromkeys(k for r in rows for k in r)) or ['symbol', 'side', 'entry_at', 'entry_price', 'exit_at', 'exit_price', 'net_pnl']
    out = io.StringIO(); writer = csv.DictWriter(out, fieldnames=fields); writer.writeheader()
    for row in rows: writer.writerow({k: json.dumps(v, sort_keys=True) if isinstance(v, (dict, list)) else v for k, v in row.items()})
    return out.getvalue()
