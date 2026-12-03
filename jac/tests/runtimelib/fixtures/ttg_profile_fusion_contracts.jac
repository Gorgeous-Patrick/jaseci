"""Small compiler certificates; native cache/graph tests are a separate layer."""


def profile_linear_contract -> dict {
    return {
        'kind': 'linear',
        'rules': [
            {'event': 0, 'origin': 'here', 'hops': (('ProfileNext', 'ProfileItem', 2), )}
        ],
        'source_type': 'ProfileItem',
        'source_module': 'tests.profile_fixture',
        'max_origins': 6
    };
}


def profile_pair_contract -> dict {
    return {
        'kind': 'batch',
        'rules': [
            {'event': 0, 'origin': 'here', 'hops': (('ProfileLeft', 'ProfileItem', 2), )},
            {'event': 1, 'origin': 'root', 'hops': (('ProfileRight', 'ProfileOther', 1), )}
        ]
    };
}
