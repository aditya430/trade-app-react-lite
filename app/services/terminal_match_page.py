"""Page prepared memberships before loading stock details. No candles or providers."""


def select_page(definitions, memberships, momentum_rows, saved, ratings, offset, limit, excluded=(), momentum_at=None):
    stamps = {}
    for source in definitions:
        if source["id"] in excluded:
            continue
        snapshots = [saved[key] for key in source["members"] if key in saved]
        at = max((str(row.source_at or row.updated_at) for row in snapshots), default="")
        symbols = (
            [row["symbol"] for row in momentum_rows]
            if source["id"] == "momentumLeaders"
            else memberships.get(source["id"], ())
        )
        if source['id']=='momentumLeaders' and momentum_at is not None:at=max(at,str(momentum_at))
        for symbol in symbols:
            stamps[symbol] = max(stamps.get(symbol, ""), at)
    # This is explicitly "latest saved", not an inferred breakout/crossing time.
    ordered = sorted(stamps)
    ordered.sort(key=lambda symbol: ratings.get(symbol, -1), reverse=True)
    ordered.sort(key=stamps.get, reverse=True)
    selected = ordered[offset : offset + limit]
    return {
        "total": len(ordered),
        "offset": offset,
        "limit": limit,
        "symbols": selected,
        "has_more": offset + limit < len(ordered),
        "order": "latest_saved",
        "saved_at": {symbol: stamps[symbol] for symbol in selected},
    }
