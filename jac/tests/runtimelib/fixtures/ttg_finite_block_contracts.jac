"""Predicate-free finite block certificates for compiler and actual SQL checks."""


def finite_block_contract(count: int = 3) -> dict {
    kinds = [('BlockLeft', 'BlockItem', 2), ('BlockRight', 'BlockOther', 1),
             ('BlockThird', 'BlockItem', 2)];
    return {
        'kind': 'batch',
        'rules': [
            {'event': index + 10, 'origin': 'here',
             'hops': (kinds[index % len(kinds)], )}
            for index in range(count)
        ]
    };
}
