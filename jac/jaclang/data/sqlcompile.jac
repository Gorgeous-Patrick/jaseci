import from jaclang.access_policy { OWNER_ONLY }
import logging;
import from uuid { UUID }

import from jaclang.runtime.graph_query { GraphQuery, QHop, QPred }

glob logger = logging.getLogger(__name__),
     __all__ = ['CompiledQuery', 'compile_query'];


obj CompiledQuery {
    has sql: str = '',
        params: dict = {},
        residual: dict[int, list[QPred]] = {},
        partition_sql: str = '';
}


def compile_query(
    q: GraphQuery,
    upto: int,
    promotions: (dict | None) = None,
    count_only: bool = False,
    acl_root: (str | None) = None,
    include_type: bool = False,
    partition_origins: bool = False,
    project: (str | None) = None,
    set_result: bool = False
) -> CompiledQuery;
