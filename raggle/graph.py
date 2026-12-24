"""Traverse authorized knowledge relations and locate error sources."""

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cache
from typing import Literal, TypedDict, get_args

from psycopg import Connection
from psycopg.rows import dict_row, tuple_row

from raggle.access import ReaderIdentity, ReadScope, authorized_read
from raggle.deployment import DeploymentResolution
from raggle.read import _read_evidence, _select_entities
from raggle.store import SnapshotRef, select_snapshot

Direction = Literal["incoming", "outgoing", "both"]
CallStop = Literal["dynamic_url", "unmapped_service", "non_http", "call_depth", "ambiguous_method"]
SymbolStop = Literal["symbols_pruned", "symbols_unavailable"]
StopReason = Literal["leaf", "cycle", "depth_limit", "path_limit"] | CallStop | SymbolStop
GraphStatus = Literal["complete", "no_version", "no_dependency", "partial_coverage"]
MAX_DEPTH = 16
# Shared helpers multiply the paths through a call graph.
MAX_PATHS = 5000


@dataclass(frozen=True, slots=True)
class NodeRef:
    snapshot: SnapshotRef
    kind: str
    id: str


@dataclass(frozen=True, slots=True)
class GraphNode:
    ref: NodeRef
    entity: dict | None
    evidence: tuple[dict, ...]


@dataclass(frozen=True, slots=True)
class GraphRelation:
    snapshot: SnapshotRef
    ordinal: int
    kind: str
    source: NodeRef
    target: NodeRef
    field_path: str | None
    evidence_ids: tuple[str, ...]
    evidence: tuple[dict, ...] = ()
    origin: str | None = None


@dataclass(frozen=True, slots=True)
class GraphPath:
    start: NodeRef
    relations: tuple[GraphRelation, ...]
    stop_reason: StopReason


@dataclass(frozen=True, slots=True)
class CoverageGap:
    snapshot: SnapshotRef
    kind: str
    reason: str
    scope: NodeRef | None
    evidence: tuple[dict, ...]


@dataclass(frozen=True, slots=True)
class GraphResult:
    status: GraphStatus
    roots: tuple[NodeRef, ...] = ()
    nodes: tuple[GraphNode, ...] = ()
    paths: tuple[GraphPath, ...] = ()
    coverage_gaps: tuple[CoverageGap, ...] = ()


Rules = Callable[[str], tuple[Direction, tuple[str, ...] | None]]


class SnapshotVersion(TypedDict):
    service: str
    commit: str


VersionSelection = (
    Mapping[str, str | Sequence[str]]
    | Sequence[SnapshotVersion | SnapshotRef | None]
    | DeploymentResolution
)


def graph(
    connection: Connection,
    reader: ReaderIdentity,
    *,
    service: str,
    kind: str,
    entity_id: str,
    commit: str | None = None,
    relation_kinds: tuple[str, ...] | None = None,
    direction: Direction = "outgoing",
    max_depth: int = 1,
    field_path: str | None = None,
    versions: VersionSelection | None = None,
) -> GraphResult:
    """Read paths from an entity or from an operation's matching schema fields.

    An explicit version selection includes the root service and every service to traverse.
    """
    if direction not in ("incoming", "outgoing", "both"):
        raise ValueError("direction must be incoming, outgoing, or both")
    if type(max_depth) is not int or not 0 <= max_depth <= MAX_DEPTH:
        raise ValueError(f"max_depth must be an integer between 0 and {MAX_DEPTH}")
    if field_path is not None and (kind != "operation" or not field_path):
        raise ValueError("field_path requires an operation and a nonempty path")
    if versions is not None and commit is not None:
        raise ValueError("commit and versions are mutually exclusive")

    with authorized_read(connection, reader, "graph") as scope:
        if scope is None:
            return GraphResult("no_version")
        selected = None
        root_commits = (commit,)
        if versions is not None:
            selected = _select_versions(scope, versions)
            root_commits = tuple(snapshot.commit for snapshot in selected if snapshot.service == service)
            if not root_commits:
                return GraphResult("no_version")
            scope.connection.execute(
                "SELECT set_config('dogstack.graph_snapshots', %s::bigint[]::text, true)",
                ([snapshot.snapshot_id for snapshot in selected],),
            )
        roots = []
        for root_commit in root_commits:
            root = _select_entities(scope, service, root_commit, kind=kind, entity_id=entity_id)
            if root.snapshot is None:
                continue
            if field_path is not None:
                root = _select_entities(
                    scope, service, root.snapshot.commit, kind="schema_field",
                    attributes={"operation_id": entity_id, "path": field_path},
                )
                if root.snapshot is None:
                    continue
            roots.extend(NodeRef(root.snapshot, row["kind"], row["id"]) for row in root.entities)
        if not roots:
            return _pruned_symbol(scope, service, root_commits, entity_id) if kind == "symbol" else GraphResult("no_version")
        result = _walk(scope, tuple(roots), max_depth, lambda _: (direction, relation_kinds), selected)
        if relation_kinds is None or "call" in relation_kinds:
            return _call_stops(result)
        return result


def _pruned_symbol(
    scope: ReadScope, service: str, commits: tuple[str | None, ...], entity_id: str,
) -> GraphResult:
    """Say that symbols were cleared, whether or not this one ever existed."""
    if not scope.allows_service(service):
        return GraphResult("no_version")
    roots, gaps = [], []
    for commit in commits:
        snapshot = select_snapshot(scope.connection, service, commit)
        if snapshot is None:
            continue
        _, found = _read_graph_details(scope, snapshot, set())
        cleared = [gap for gap in found if gap["kind"] == "symbols_pruned"]
        if cleared:
            roots.append(NodeRef(snapshot, "symbol", entity_id))
            gaps.extend(CoverageGap(snapshot, gap["kind"], gap["reason"], None, ()) for gap in cleared)
    if not roots:
        return GraphResult("no_version")
    scope.match(*(root.snapshot for root in roots))
    paths = tuple(GraphPath(root, (), "symbols_pruned") for root in roots)
    return GraphResult("partial_coverage", tuple(roots), (), paths, tuple(gaps))


def _needs_symbols(rules: Rules, kind: str) -> bool:
    """Whether these rules look for relations that only the symbol layer holds."""
    direction, kinds = rules(kind)
    if kind == "symbol":
        wanted = {"invokes", "imports", "implements", "raises"}
    elif kind in ("operation", "error_code") and direction != "outgoing":
        wanted = {"implements" if kind == "operation" else "raises"}
    else:
        return False
    return kinds is None or not wanted.isdisjoint(kinds)


def _call_stops(result: GraphResult) -> GraphResult:
    """Keep known paths and report unresolved calls at their authorized source nodes."""
    stops = defaultdict(list)
    for gap in result.coverage_gaps:
        if gap.scope and gap.scope.kind == "operation" and gap.kind in get_args(CallStop):
            stops[gap.scope].append(gap.kind)
    if not stops:
        return result

    extra = {}
    for path in result.paths:
        node = path.start
        for index in range(len(path.relations) + 1):
            for reason in stops.get(node, ()):
                prefix = path.relations[:index]
                key = (path.start, tuple((e.snapshot, e.ordinal, e.source, e.target) for e in prefix), reason)
                extra[key] = GraphPath(path.start, prefix, reason)
            if index < len(path.relations):
                edge = path.relations[index]
                node = edge.target if edge.source == node else edge.source
    return replace(result, paths=(*result.paths, *extra.values()))


def _version_pairs(versions: VersionSelection) -> set[tuple[str, str]]:
    if isinstance(versions, DeploymentResolution):
        versions = [candidate.snapshot for candidate in versions.candidates]
    if isinstance(versions, Mapping):
        if any(
            not isinstance(commits, str) and (
                not isinstance(commits, Sequence) or isinstance(commits, bytes) or not commits
            )
            for commits in versions.values()
        ):
            raise ValueError("each service requires a commit or a nonempty list of commits")
        pairs = [
            (service, commit)
            for service, commits in versions.items()
            for commit in ((commits,) if isinstance(commits, str) else commits)
        ]
    elif isinstance(versions, Sequence) and not isinstance(versions, (str, bytes)):
        if any(snapshot is None for snapshot in versions):
            return set()
        pairs = []
        for snapshot in versions:
            if isinstance(snapshot, SnapshotRef):
                pairs.append((snapshot.service, snapshot.commit))
            elif isinstance(snapshot, Mapping):
                pairs.append((snapshot.get("service"), snapshot.get("commit")))
            else:
                raise ValueError("each snapshot requires a service and commit")
    else:
        raise ValueError("versions must be a service-to-commit map or a snapshot collection")
    if any(not isinstance(value, str) or not value for pair in pairs for value in pair):
        raise ValueError("selected services and commits must be nonempty strings")
    return set(pairs)


def _select_versions(scope: ReadScope, versions: VersionSelection) -> tuple[SnapshotRef, ...]:
    pairs = _version_pairs(versions)
    if not pairs:
        return ()
    services, commits = zip(*sorted(pairs), strict=True)
    with scope.connection.cursor(row_factory=tuple_row) as cursor:
        cursor.execute(
            """SELECT s.id, s.service_id, s.commit_sha, s.content_digest
               FROM unnest(%s::text[], %s::text[]) AS requested(service_id, commit_sha)
               JOIN snapshot AS s USING (service_id, commit_sha)
               JOIN service AS svc ON svc.id = s.service_id
               WHERE svc.dataset_id = ANY(%s)
               ORDER BY s.service_id, s.commit_sha""",
            (list(services), list(commits), list(scope.dataset_ids)),
        )
        selected = tuple(SnapshotRef(*row) for row in cursor)
    return selected if len(selected) == len(pairs) else ()


def _error_rules(kind: str) -> tuple[Direction, tuple[str, ...]]:
    if kind == "error_code":
        return "incoming", ("raises",)
    if kind == "symbol":
        return "outgoing", ("implements", "defined_in")
    return "outgoing", ()


def locate_error(
    connection: Connection,
    reader: ReaderIdentity,
    *,
    service: str,
    code: str,
    commit: str | None = None,
) -> GraphResult:
    """Find the symbols, source locations and operations associated with an exact error code."""
    with authorized_read(connection, reader, "locate_error") as scope:
        if scope is None:
            return GraphResult("no_version")
        errors = _select_entities(scope, service, commit, kind="error_code", attributes={"code": code})
        if errors.snapshot is None:
            return GraphResult("no_version")
        roots = tuple(NodeRef(errors.snapshot, row["kind"], row["id"]) for row in errors.entities)
        return _walk(scope, roots, 2, _error_rules)


def _released_versions(scope: ReadScope) -> dict[str, SnapshotRef]:
    with scope.connection.cursor(row_factory=tuple_row) as cursor:
        cursor.execute(
            """SELECT DISTINCT ON (s.service_id) s.id, s.service_id, s.commit_sha, s.content_digest
               FROM snapshot AS s JOIN snapshot_release AS r ON r.snapshot_id = s.id
               JOIN service AS svc ON svc.id = s.service_id
               WHERE svc.dataset_id = ANY(%s)
               ORDER BY s.service_id, r.released_at DESC, s.id DESC""",
            (list(scope.dataset_ids),),
        )
        return {row[1]: SnapshotRef(*row) for row in cursor}


def _adjacent(
    scope: ReadScope,
    current: NodeRef,
    direction: Direction,
    kinds: tuple[str, ...] | None,
    endpoints: tuple[SnapshotRef, ...],
    selected: dict[int, SnapshotRef],
) -> tuple[tuple[GraphRelation, NodeRef], ...]:
    if kinds == () or current.kind == "evidence":
        return ()
    with scope.connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """WITH versions AS (
                   SELECT * FROM unnest(%(services)s::text[], %(versions)s::bigint[]) AS v(service, id)
               ), nearby AS (
                   SELECT r.*,
                          CASE WHEN r.source_service = owner.service_id THEN owner.id ELSE src.id END AS source_snapshot,
                          CASE WHEN r.target_service = owner.service_id THEN owner.id ELSE dst.id END AS target_snapshot,
                          %(outgoing)s AND (r.source_service, r.source_kind, r.source_id)
                              = (%(service)s, %(kind)s, %(id)s) AS from_source,
                          %(incoming)s AND (r.target_service, r.target_kind, r.target_id)
                              = (%(service)s, %(kind)s, %(id)s) AS from_target
                   FROM relation AS r JOIN snapshot AS owner ON owner.id = r.snapshot_id
                   LEFT JOIN versions AS src ON src.service = r.source_service AND src.service <> owner.service_id
                   LEFT JOIN versions AS dst ON dst.service = r.target_service AND dst.service <> owner.service_id
                   WHERE r.snapshot_id = ANY(%(selected)s)
                     AND r.origin IS DISTINCT FROM 'ai_proposed'
                     AND (%(kinds)s::text[] IS NULL OR r.kind = ANY(%(kinds)s))
                     AND ((%(outgoing)s AND (r.source_service, r.source_kind, r.source_id)
                               = (%(service)s, %(kind)s, %(id)s))
                          OR (%(incoming)s AND (r.target_service, r.target_kind, r.target_id)
                               = (%(service)s, %(kind)s, %(id)s)))
               )
               SELECT n.*, n.from_source AND n.source_snapshot = %(current)s AS forward
               FROM nearby AS n
               JOIN entity AS src ON (src.snapshot_id, src.kind, src.id)
                   = (n.source_snapshot, n.source_kind, n.source_id) AND src.audiences && %(audiences)s::text[]
               LEFT JOIN entity AS dst ON (dst.snapshot_id, dst.kind, dst.id)
                   = (n.target_snapshot, n.target_kind, n.target_id) AND dst.audiences && %(audiences)s::text[]
               WHERE n.source_snapshot = ANY(%(selected)s) AND n.target_snapshot = ANY(%(selected)s)
                 AND (dst.id IS NOT NULL OR n.target_kind = 'evidence')
                 AND ((n.from_source AND n.source_snapshot = %(current)s)
                      OR (n.from_target AND n.target_snapshot = %(current)s))
               ORDER BY n.snapshot_id, n.ordinal, n.source_snapshot, n.target_snapshot""",
            {
                "services": [item.service for item in endpoints], "versions": [item.snapshot_id for item in endpoints],
                "selected": list(selected), "current": current.snapshot.snapshot_id,
                "service": current.snapshot.service, "kind": current.kind, "id": current.id,
                "outgoing": direction != "incoming", "incoming": direction != "outgoing",
                "kinds": list(kinds) if kinds is not None else None, "audiences": list(scope.audiences),
            },
        )
        adjacent = []
        for row in cursor:
            source = NodeRef(selected[row["source_snapshot"]], row["source_kind"], row["source_id"])
            target = NodeRef(selected[row["target_snapshot"]], row["target_kind"], row["target_id"])
            relation = GraphRelation(
                selected[row["snapshot_id"]], row["ordinal"], row["kind"], source, target,
                row["field_path"], tuple(row["evidence_ids"]), origin=row["origin"],
            )
            adjacent.append((relation, target if row["forward"] else source))
        return tuple(adjacent)


def _walk(
    scope: ReadScope, roots: tuple[NodeRef, ...], max_depth: int, rules: Rules,
    versions: tuple[SnapshotRef, ...] | None = None,
) -> GraphResult:
    endpoints = versions
    if endpoints is None:
        released = _released_versions(scope)
        root_snapshot = roots[0].snapshot
        versions = tuple((released | {root_snapshot.service: root_snapshot}).values())
        endpoints = tuple(released.values())
    selected = {snapshot.snapshot_id: snapshot for snapshot in versions}

    @cache
    def adjacent(node: NodeRef) -> tuple[tuple[GraphRelation, NodeRef], ...]:
        direction, kinds = rules(node.kind)
        return _adjacent(scope, node, direction, kinds, endpoints, selected)

    paths = []
    visited: dict[SnapshotRef, set[NodeRef]] = defaultdict(set)

    def visit(nodes: tuple[NodeRef, ...], relations: tuple[GraphRelation, ...]) -> None:
        if len(paths) >= MAX_PATHS:
            if len(paths) == MAX_PATHS:
                paths.append(GraphPath(nodes[0], relations, "path_limit"))
            return
        current = nodes[-1]
        visited[current.snapshot].add(current)
        # In both directions, do not turn around on the same relation.
        edges = [(edge, node) for edge, node in adjacent(current) if not relations or edge != relations[-1]]
        if not edges or len(relations) == max_depth:
            paths.append(GraphPath(nodes[0], relations, "depth_limit" if edges else "leaf"))
            return
        for edge, node in edges:
            visited[edge.snapshot]  # A third service may own the relation and its evidence.
            steps = (*relations, edge)
            if node in nodes:
                paths.append(GraphPath(nodes[0], steps, "cycle"))
            else:
                visit((*nodes, node), steps)

    for root in roots:
        visit((root,), ())
    return _materialize(scope, roots, paths, visited, rules)


def _read_graph_details(
    scope: ReadScope, snapshot: SnapshotRef, nodes: set[NodeRef],
) -> tuple[dict[NodeRef, dict], list[dict]]:
    entity_nodes = [node for node in nodes if node.kind != "evidence"]
    with scope.connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """SELECT e.kind, e.id, e.title, e.summary, e.keywords, e.audiences,
                      e.required_roles, e.evidence_ids, e.attributes
               FROM entity AS e
               JOIN unnest(%s::text[], %s::text[]) AS node(kind, id) USING (kind, id)
               WHERE e.snapshot_id = %s AND e.audiences && %s::text[]""",
            ([ref.kind for ref in entity_nodes], [ref.id for ref in entity_nodes],
             snapshot.snapshot_id, list(scope.audiences)),
        )
        entities = {NodeRef(snapshot, row["kind"], row["id"]): row for row in cursor}

        cursor.execute(
            """SELECT g.kind, g.reason, g.scope_kind, g.scope_id, g.evidence_ids
               FROM coverage_gap AS g
               WHERE g.snapshot_id = %s AND (
                   g.scope_id IS NULL OR (g.scope_kind, g.scope_id) IN (
                       SELECT * FROM unnest(%s::text[], %s::text[])
                   )
               ) ORDER BY g.ordinal""",
            (snapshot.snapshot_id, [ref.kind for ref in entity_nodes], [ref.id for ref in entity_nodes]),
        )
        return entities, list(cursor)


def _materialize(
    scope: ReadScope,
    roots: tuple[NodeRef, ...],
    paths: list[GraphPath],
    visited: dict[SnapshotRef, set[NodeRef]],
    rules: Rules,
) -> GraphResult:
    graph_nodes = []
    coverage_gaps = []
    evidence_by_snapshot = {}
    relation_ids = defaultdict(set)
    missing_symbols: dict[SnapshotRef, SymbolStop] = {}
    for path in paths:
        for edge in path.relations:
            relation_ids[edge.snapshot].update(edge.evidence_ids)

    for snapshot, nodes in visited.items():
        entities, gaps = _read_graph_details(scope, snapshot, nodes)
        if any(_needs_symbols(rules, node.kind) for node in nodes):
            # A cleared layer explains more than one that was never complete.
            for reason in reversed(get_args(SymbolStop)):
                if any(gap["kind"] == reason for gap in gaps):
                    missing_symbols[snapshot] = reason
        else:
            gaps = [gap for gap in gaps if gap["kind"] not in get_args(SymbolStop)]
        ids = relation_ids[snapshot] | {node.id for node in nodes if node.kind == "evidence"}
        for row in (*entities.values(), *gaps):
            ids.update(row["evidence_ids"])
        evidence = _read_evidence(scope, snapshot.snapshot_id, ids)
        evidence_by_snapshot[snapshot] = evidence

        for node in sorted(nodes, key=lambda node: (node.kind, node.id)):
            entity = entities.get(node)
            keys = (node.id,) if node.kind == "evidence" else entity["evidence_ids"] if entity else ()
            graph_nodes.append(GraphNode(node, entity, tuple(evidence[key] for key in keys if key in evidence)))
        for gap in gaps:
            ref = NodeRef(snapshot, gap["scope_kind"], gap["scope_id"]) if gap["scope_id"] is not None else None
            coverage_gaps.append(CoverageGap(
                snapshot, gap["kind"], gap["reason"], ref,
                tuple(evidence[key] for key in gap["evidence_ids"] if key in evidence),
            ))

    scope.match(*visited)
    resolved_edges = {}
    for path in paths:
        for edge in path.relations:
            if edge not in resolved_edges:
                evidence = evidence_by_snapshot[edge.snapshot]
                resolved_edges[edge] = replace(
                    edge, evidence=tuple(evidence[key] for key in edge.evidence_ids if key in evidence),
                )

    def stop(path: GraphPath) -> StopReason:
        node = path.start
        for edge in path.relations:
            node = edge.target if edge.source == node else edge.source
        if path.stop_reason == "leaf" and _needs_symbols(rules, node.kind):
            return missing_symbols.get(node.snapshot, "leaf")
        return path.stop_reason

    paths = tuple(
        replace(path, relations=tuple(resolved_edges[edge] for edge in path.relations), stop_reason=stop(path))
        for path in paths
    )
    if coverage_gaps or any(path.stop_reason in ("depth_limit", "path_limit") for path in paths):
        status = "partial_coverage"
    elif resolved_edges:
        status = "complete"
    else:
        status = "no_dependency"
    return GraphResult(status, roots, tuple(graph_nodes), paths, tuple(coverage_gaps))
