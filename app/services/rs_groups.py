"""Shared, many-to-many analysis groups; independent of strategy market gates."""
DIMENSIONS = ('sector', 'industry', 'theme')


def group_names(info, dimension):
    names = info.get('themes', []) if dimension == 'theme' else [info.get(dimension)]
    return sorted({name for name in names if name and name != 'Unclassified'})


def group_members(symbols, classify):
    groups = {dimension: {} for dimension in DIMENSIONS}
    for symbol in sorted(symbols):
        info = classify(symbol)
        for dimension in DIMENSIONS:
            for name in group_names(info, dimension):
                group = groups[dimension].setdefault(name, {
                    'name': name, 'sector': info.get('sector') if dimension != 'theme' else None,
                    'symbols': [],
                })
                group['symbols'].append(symbol)
    return groups
