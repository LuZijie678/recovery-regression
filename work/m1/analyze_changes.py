"""Run A + B, or consume an existing schema-v1 change_set. Python 3.11+."""

import argparse
from collections import defaultdict
import gzip
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from change_set import digest
from seed_evidence import SeedEvidence
from dependence import ExpansionLimit, Graph, witness
from recovery_stages import infer_stages

M1 = Path(__file__).resolve().parent
ROOT = M1.parents[1]
SIDES = ('old', 'new')
INFORMATIONAL = {'ARTIFACT_PROVENANCE_DECLARED', 'METHOD_SIGNATURE_CHANGED'}
BOUNDARIES = {'CONNECT': ['during_connect'], 'READ_RESP': ['after_request_body_read', 'during_response_body']}


def method_id(loc):
    if not loc or not all(loc.get(k) for k in ('binary_class_name', 'method_name', 'method_descriptor')):
        return None
    return loc['binary_class_name'] + '#' + loc['method_name'] + loc['method_descriptor']


def hooks(path):
    rows = []
    if path:
        for i, text in enumerate(path.read_text(encoding='utf-8-sig').splitlines(), 1):
            if not text.strip() or text.lstrip().startswith('#'):
                continue
            stage, mode, owner, name, descriptor = text.strip().split('|')
            if mode not in ('enter', 'exit', 'arg0'):
                raise ValueError(f'{path}:{i}: invalid hook mode {mode}')
            rows.append(
                dict(
                    stage=stage,
                    mode=mode,
                    method=owner.replace('/', '.') + '#' + name + descriptor,
                    hook_file=path.name,
                    hook_line=i,
                )
            )
    return rows


def extract(req, directory):
    assets = Path(os.environ.get('RECOVERY_ASSETS', ROOT / '.assets')).resolve()
    soot = assets / 'work/m1/tools/lib/soot-4.5.0-all.jar'
    classes = M1 / 'out/classes'
    if not (classes / 'cn/wu/m1/soot/JimpleGraph.class').is_file() or not soot.is_file():
        raise ValueError('Missing compiled JimpleGraph or locked Soot JAR. Run tools/m1.ps1 -Action Build.')
    java = (
        Path(os.environ.get('JAVA_HOME', assets / 'tools/jdk17'))
        / 'bin'
        / ('java.exe' if os.name == 'nt' else 'java')
    )
    request, result = directory / 'request.json', directory / 'raw.json'
    request.write_text(json.dumps(req), encoding='utf-8')
    subprocess.run(
        [java, '-cp', os.pathsep.join(map(str, [classes, soot])), 'cn.wu.m1.soot.JimpleGraph', request, result],
        check=True,
    )
    return json.loads(result.read_text(encoding='utf-8'))


def read_input(args, directory):
    if args.change_set:
        path = args.change_set
        if args.repo or args.old or args.new or args.old_manifest or args.new_manifest:
            raise ValueError('--change-set already identifies the input; use manifests in source mode.')
    else:
        if not args.old or not args.new:
            raise ValueError('Supply --change-set, or both --old and --new (optionally --repo).')
        path = directory / 'change_set.json'
        cmd = [sys.executable, M1 / 'change_set.py', '--old', args.old, '--new', args.new, '--output', path]
        if args.repo:
            cmd.extend(['--repo', args.repo])
        for side in SIDES:
            for name in ('jar', 'manifest'):
                if value := getattr(args, side + '_' + name):
                    cmd.extend([f'--{side}-{name}', value])
            for value in getattr(args, side + '_classpath'):
                cmd.extend([f'--{side}-classpath', value])
        subprocess.run(cmd, check=True)
    report = json.loads(path.read_text(encoding='utf-8-sig'))
    if type(report.get('schema_version')) is not int or report['schema_version'] != 1:
        raise ValueError('Expected schema_version = 1.')
    for key in ('changes', 'statement_mappings', 'diagnostics'):
        if not isinstance(report.get(key), list):
            raise ValueError(f'Expected {key} array.')
    ids = set()
    for change in report['changes']:
        if (
            not change.get('id')
            or change['id'] in ids
            or change.get('kind') not in ('ADD', 'DELETE', 'UPDATE', 'MOVE')
        ):
            raise ValueError('Invalid change ID or kind.')
        ids.add(change['id'])
        targets = change.get('declaration_targets', {})
        if not isinstance(targets, dict):
            raise ValueError(f"Invalid declaration targets for {change['id']}.")
        for side, target in targets.items():
            loc = change.get(side + '_location') or {}
            if side not in SIDES or not loc or not isinstance(target, dict):
                raise ValueError(f"Invalid declaration target for {change['id']}.")
            if target.get('basis') == 'FIELD_ACCESS':
                fields = target.get('fields')
                owner = loc.get('binary_class_name')
                if not owner or not isinstance(fields, list) or not fields or not all(
                    isinstance(field, str) and field.startswith('<' + owner + ': ') and field.endswith('>')
                    for field in fields
                ):
                    raise ValueError(f"Invalid field target for {change['id']}.")
            elif target.get('basis') == 'LOCAL_DEFINITION':
                definitions = target.get('definitions')
                if not isinstance(definitions, list) or not definitions or not all(
                    isinstance(item, dict) and type(item.get('line')) is int and item['line'] > 0
                    and len(item) == 2
                    and (any(isinstance(item.get(key), str) and item[key] for key in ('invoke', 'field'))
                         or isinstance(item.get('constructor'), str) and '#<init>(' in item['constructor']
                         or isinstance(item.get('string'), str) or item.get('null') is True)
                    for item in definitions
                ):
                    raise ValueError(f"Invalid local definition target for {change['id']}.")
            elif target.get('basis') != 'METHOD_ENTRY':
                raise ValueError(f"Unknown declaration target for {change['id']}.")
        if 'parameter_indices' in change:
            indices = change['parameter_indices']
            if not isinstance(indices, dict) or any(
                index is not None and (type(index) is not int or index < 0) for index in indices.values()
            ):
                raise ValueError(f"Invalid JVM parameter index for {change['id']}.")
    for side in SIDES:
        if not isinstance(report.get(side + '_version'), dict):
            raise ValueError(f'Missing {side}_version.')
    return report


def invocation_candidate(hint, line, nodes, calls):
    if not isinstance(hint, dict) or type(hint.get('end_line')) is not int or hint['end_line'] <= line:
        return []
    return [
        node['id'] for node in nodes
        if node.get('bytecode_call_line') == line and line < node.get('line', 0) <= hint['end_line']
        and calls.get(node['id']) == hint.get('target')
    ]


def local_definition_candidates(target, nodes, calls):
    def matches(source, node):
        if 'constructor' in source:
            return (node.get('allocation_line') == source['line']
                    and node.get('constructor') == source['constructor'])
        if node.get('line') != source['line']:
            return False
        if 'invoke' in source:
            return calls.get(node['id']) == source['invoke']
        if 'field' in source:
            return source['field'] in node.get('reads', [])
        if 'string' in source:
            return node.get('string_constant') == source['string']
        return source.get('null') is True and node.get('null_constant') is True

    definitions = target['definitions']
    if not any('invoke' in d or 'field' in d or 'constructor' in d for d in definitions):
        return []
    # A literal may define both a temporary and its copy. Only the shared
    # destination corroborated by the other source assignments is eligible.
    groups = []
    for source in definitions:
        by_local = defaultdict(list)
        for node in nodes:
            if node.get('local_definition') and matches(source, node):
                by_local[node['local_definition']].append(node['id'])
        if not by_local or (len(by_local) > 1 and not ('string' in source or 'null' in source)):
            return []
        groups.append(by_local)
    common = set.intersection(*(set(group) for group in groups))
    if len(common) != 1:
        return []
    local = common.pop()
    if any(len(group[local]) != 1 for group in groups):
        return []
    ids = sorted({group[local][0] for group in groups})
    return ids if len(ids) == len(definitions) else []


def index_lambda_lines(by_line):
    indexed = defaultdict(dict)
    for (method, line), nodes in by_line.items():
        if not nodes or '#lambda$' not in method:
            continue
        owner = method.split('#', 1)[0]
        indexed[owner, line][method] = nodes
    return indexed


def index_lambda_nodes(method_nodes):
    indexed = defaultdict(dict)
    for method, nodes in method_nodes.items():
        if not nodes or '#lambda$' not in method:
            continue
        owner = method.split('#', 1)[0]
        indexed[owner][method] = nodes
    return indexed


def _pick_lambda_method(candidates, enclosing_method, calls=None, hint=None):
    if not candidates:
        return []
    token = 'new' if enclosing_method == '<init>' else 'static' if enclosing_method == '<clinit>' else (enclosing_method or '')
    narrowed = {
        method: nodes
        for method, nodes in candidates.items()
        if token and f'${token}$' in method.split('#', 1)[1]
    } if token else {}
    chosen = narrowed or candidates
    if len(chosen) > 1 and calls and isinstance(hint, dict) and hint.get('target'):
        chosen = {method: ids for method, ids in chosen.items()
                  if any(calls.get(u) == hint['target'] for u in ids)}
    if len(chosen) == 1:
        return list(next(iter(chosen.values())))
    return []


def lambda_candidates(loc, lambda_lines, lambda_method_nodes=None, calls=None, hint=None):
    owner = (loc or {}).get('binary_class_name')
    line = (loc or {}).get('line')
    if not owner or not line:
        return []
    enclosing = (loc or {}).get('method_name') or ''
    direct = _pick_lambda_method(lambda_lines.get((owner, line), {}), enclosing, calls, hint)
    if direct:
        return direct
    if hint and lambda_method_nodes and calls is not None:
        bcl_hits = {}
        for method, nodes in lambda_method_nodes.get(owner, {}).items():
            matches = invocation_candidate(hint, line, nodes, calls)
            if len(matches) == 1:
                bcl_hits[method] = matches
        return _pick_lambda_method(bcl_hits, enclosing)
    return []


# These edits cannot use a whole statement as a substitute for specific evidence.
NO_STATEMENT_FALLBACK = {
    'MarkerAnnotation', 'SingleMemberAnnotation', 'NormalAnnotation', 'Modifier',
    'SimpleType', 'ParameterizedType', 'PrimitiveType', 'ArrayType', 'WildcardType',
    'Block', 'TryStatement', 'SwitchCase', 'CatchClause', 'EmptyStatement',
    'BreakStatement', 'ContinueStatement', 'AnonymousClassDeclaration',
}


def statement_candidates(row, side, method_nodes, lambda_lines, lambda_nodes, calls):
    span = row.get(side + '_enclosing_statement')
    loc = row.get(side + '_location')
    if (not isinstance(span, dict) or not method_id(loc)
            or row.get('ast_node_type') in NO_STATEMENT_FALLBACK
            or row.get(side + '_source_role') == 'STRUCTURAL_ONLY'
            or side in row.get('declaration_targets', {})):
        return []
    start, end = span.get('start_line'), span.get('end_line')
    line = loc.get('line')
    if (type(start) is not int or type(end) is not int or type(line) is not int
            or not 0 < start <= line <= end or start == end):
        return []

    def inside(nodes):
        return [node['id'] for node in nodes if start <= node.get('line', 0) <= end]

    if not row.get(side + '_in_lambda'):
        return inside(method_nodes.get(method_id(loc), []))
    owner = loc['binary_class_name']
    # An ambiguous exact line must not be widened to another lambda.
    if lambda_lines.get((owner, line)):
        return []
    candidates = {method: ids for method, nodes in lambda_nodes.get(owner, {}).items()
                  if (ids := inside(nodes))}
    return _pick_lambda_method(candidates, loc['method_name'], calls, row.get(side + '_source_invocation'))


def locate(report, side, graph, note):
    seeds = defaultdict(list)
    calls = {call['site']: call['declared'] for call in graph.calls}
    method_nodes = defaultdict(list)
    for node in graph.nodes:
        if 'unit_index' in node:
            method_nodes[node['method']].append(node)
    indirect = None
    lambda_lines = index_lambda_lines(graph.lines)
    lambda_method_nodes = index_lambda_nodes(method_nodes)
    handlers = {handler for _, _, _, handler, _ in graph.traps
                if graph.nodes[handler]['text'].endswith(' := @caughtexception')}
    for group in ('changes', 'statement_mappings'):
        for index, row in enumerate(report[group]):
            loc = row.get(side + '_location')
            refs = []
            row[side + '_jimple'] = refs
            details = dict(change_id=row['id']) if group == 'changes' else dict(mapping_index=index)
            if group == 'changes':
                if row['scope'] == 'COMMENT':
                    continue
                if row['scope'] != 'CODE':
                    note('UNKNOWN_SCOPE', **details)
                    continue
                if (row['kind'], side) in (('ADD', 'old'), ('DELETE', 'new')):
                    continue
            key = method_id(loc)
            declaration = row.get('declaration_targets', {}).get(side) if group == 'changes' else None
            field = declaration and declaration['basis'] == 'FIELD_ACCESS'
            if not field and (not key or not loc.get('line')):
                note('SOURCE_LOCATION_INCOMPLETE', location=loc, **details)
                continue
            parameter = row.get('parameter_indices', {}).get(side + '_index') if group == 'changes' else None
            in_lambda = bool(row.get(side + '_in_lambda'))
            if parameter is None and in_lambda and loc and loc.get('line'):
                raw = lambda_candidates(
                    loc, lambda_lines, lambda_method_nodes, calls, row.get(side + '_source_invocation')
                )
                if raw:
                    if (row.get(side + '_source_role') == 'IF_HEADER' and handlers.intersection(raw)
                            and any(graph.nodes[u]['kind'] == 'GUARD' for u in raw)):
                        row[side + '_raw_jimple'] = list(raw)
                        refs.extend(u for u in raw if u not in handlers)
                    else:
                        refs.extend(raw)
                    row[side + '_jimple_basis'] = 'LAMBDA_SYNTHETIC'
            elif parameter is None and key and loc.get('line'):
                raw = graph.lines.get((key, loc['line']), [])
                refs.extend(raw)
                if (row.get(side + '_source_role') == 'IF_HEADER' and handlers.intersection(raw)
                        and any(graph.nodes[u]['kind'] == 'GUARD' for u in raw)):
                    row[side + '_raw_jimple'] = list(raw)
                    row[side + '_jimple_basis'] = 'IF_HEADER_EXCLUDES_HANDLER'
                    refs[:] = [u for u in raw if u not in handlers]
            elif parameter is not None:
                formal = graph.entries.get(key, {}).get('formals', {}).get(str(parameter))
                if formal is not None:
                    refs.append(formal)
            if not refs and parameter is None and not in_lambda and key and loc.get('line'):
                hint = row.get(side + '_source_invocation')
                matches = invocation_candidate(hint, loc['line'], method_nodes[key], calls)
                if len(matches) == 1:
                    refs.extend(matches)
                    row[side + '_jimple_basis'] = 'BYTECODE_INVOCATION'
            if not refs and parameter is None and group == 'changes':
                if key and loc.get('line') and row.get(side + '_seed_hint'):
                    if indirect is None:
                        indirect = SeedEvidence(graph.nodes, graph.branches, graph.cfg)
                    refs.extend(indirect.resolve(row, side, method_nodes[key], calls))
                    if refs:
                        row[side + '_jimple_basis'] = row[side + '_seed_hint']['basis']
            if not refs and parameter is None and group == 'changes':
                refs.extend(statement_candidates(row, side, method_nodes, lambda_lines, lambda_method_nodes, calls))
                if refs:
                    row[side + '_jimple_basis'] = 'ENCLOSING_STATEMENT'
            if not refs and declaration:
                if field:
                    access = set()
                    for signature in declaration['fields']:
                        writes, reads = graph.heap.get(signature, ([], []))
                        access.update(writes)
                        access.update(reads)
                    candidates = sorted(access)
                elif declaration['basis'] == 'LOCAL_DEFINITION':
                    candidates = local_definition_candidates(declaration, method_nodes[key], calls)
                else:
                    candidates = [graph.methods[key]['entry']] if key in graph.methods else []
                row[side + '_declaration_evidence'] = dict(basis=declaration['basis'], nodes=candidates)
                if candidates:
                    seeds[row['id']] = candidates
                else:
                    code = {'FIELD_ACCESS': 'FIELD_ACCESS_UNMAPPED', 'LOCAL_DEFINITION': 'LOCAL_DEFINITION_UNMAPPED',
                            'METHOD_ENTRY': 'METHOD_NOT_ANALYZED'}[declaration['basis']]
                    note(code, location=loc, **details)
                continue
            if not refs:
                if key not in graph.methods:
                    code = 'METHOD_NOT_ANALYZED'
                else:
                    code = 'SOURCE_LINE_UNMAPPED' if parameter is None else 'FORMAL_PARAMETER_UNMAPPED'
                note(code, location=loc, **details)
            elif group == 'changes':
                seeds[row['id']] = refs
    return seeds


def slice_anchors(graph, seeds, depth, note):
    by_anchor = defaultdict(dict)
    maximum = 0
    for cid, refs in seeds.items():
        first, prev, cuts, used = graph.walk(refs, depth)
        maximum = max(maximum, used)
        if cuts:
            note('DEPTH_LIMIT', direction='FORWARD', change_id=cid, sites=cuts)
        for anchor in graph.anchors:
            # If a dependency reaches only the returned value, keep that port as evidence.
            hit = first.get(anchor) or first.get(graph.outcomes.get(anchor))
            if hit:
                by_anchor[anchor][cid] = witness(hit, prev)
    result = []
    for anchor, evidence in sorted(by_anchor.items()):
        ports = {'site': anchor}
        if anchor in graph.outcomes:
            ports['outcome'] = graph.outcomes[anchor]
        sliced, cut_sites = set(), set()
        guards_by_port = {}
        for port, node in ports.items():
            first, _, cuts, used = graph.walk([node], depth, backward=True)
            sliced.update(first)
            cut_sites.update(cuts)
            maximum = max(maximum, used)
            guards_by_port[port] = sorted(u for u in first if graph.nodes[u]['kind'] == 'GUARD')
        if cut_sites:
            note('DEPTH_LIMIT', direction='BACKWARD', anchor=anchor, sites=sorted(cut_sites))
        hit = dict(anchor=anchor, change_ids=list(evidence), forward_evidence=evidence,
                   backward_slice=sorted(sliced), guards=sorted(u for u in sliced if graph.nodes[u]['kind'] == 'GUARD'))
        if anchor in graph.outcomes:
            hit['guards_by_port'] = guards_by_port
            incoming = (graph.pdg[index] for index in graph.incoming[anchor])
            hit['direct_control_guards'] = sorted({u for u, _, kind, *_ in incoming
                                                  if kind == 'CONTROL' and graph.nodes[u]['kind'] == 'GUARD'})
        # Only direct control evidence identifies a branch leading to this anchor.
        guard_ports = defaultdict(list)
        for port, guards in guards_by_port.items():
            for guard in guards:
                guard_ports[guard].append(port)
        hit['guard_details'] = [
            dict(node=u, ports=guard_ports[u],
                 branches=graph.guard_branches[u], direct_labels=graph.control_branches.get((u, anchor), []))
            for u in hit['guards']
        ]
        result.append(hit)
    return result, maximum


def stages(rows, graph, affected, note):
    rows = [dict(r) for r in rows]
    calls = {c['site']: c for c in graph.calls}
    for row in rows:
        method, mode = row['method'], row['mode']
        info = graph.methods.get(method)
        sites = []
        if info:
            if mode == 'enter':
                sites = [info['entry']]
            elif mode == 'exit':
                sites = graph.entries[method]['returns']
            elif '0' in graph.entries[method]['formals']:
                sites = [graph.entries[method]['formals']['0']]
        row['match_basis'] = 'EXACT_JVM_METHOD_AND_HOOK_MODE' if sites else None
        row['hook_nodes'] = sites
        row['boundary_candidates'] = BOUNDARIES.get(row['stage'], []) if sites else []
        row['status'] = 'STATIC_MATCH' if sites else 'NO_CORRESPONDENCE'
        if not sites:
            note('NO_CORRESPONDENCE', method=method, stage=row['stage'], mode=mode)
        members = set(sites)
        row['affected_anchors'] = [
            a['anchor']
            for a in affected
            if sites
            and (
                members.intersection(a['backward_slice'])
                or method in calls.get(a['anchor'], {}).get('analyzed_targets', [])
            )
        ]
    return rows


def analyze_side(report, side, args, directory):
    def note(code, **kwargs):
        report['diagnostics'].append(
            dict(code=code, side=side.upper(), message=MESSAGES.get(code, code), **kwargs)
        )

    info = report[side + '_version']
    block = dict(status='FAILED', max_call_depth=args.depth, actual_call_depth=0)
    report['graphs'][side] = block
    rows = []
    try:
        jar = getattr(args, side + '_jar').resolve(strict=True)
        block['actual_jar_sha256'] = digest(jar)
        declared = info.get('jar_sha256')
        if declared and block['actual_jar_sha256'] != declared:
            note('ARTIFACT_HASH_MISMATCH', expected=declared, actual=block['actual_jar_sha256'])
            return
        if not (
            declared
            and re.fullmatch(r'[0-9a-fA-F]{40}|[0-9a-fA-F]{64}', info.get('commit_sha') or '')
            and info.get('jdk')
            and info.get('build_source')
            and isinstance(info.get('adaptation'), list)
        ):
            note('VERSION_PROVENANCE_UNAVAILABLE')
        rows = hooks(getattr(args, side + '_hooks'))
        if not rows:
            note('HOOK_TABLE_UNAVAILABLE')
        owners = {
            loc['binary_class_name']
            for key in ('changes', 'statement_mappings')
            for row in report[key]
            if (loc := row.get(side + '_location'))
            and loc.get('binary_class_name')
            and row.get('scope') != 'COMMENT'
        }
        owners.update(r['method'].split('#')[0] for r in rows)
        owners.update(getattr(args, side + '_owner'))
        cp = [str(p.resolve(strict=True)) for p in getattr(args, side + '_classpath')]
        block.update(
            owners=sorted(owners),
            hook_table=getattr(args, side + '_hooks').name if rows else None,
            classpath=[Path(p).name for p in cp],
        )
        local_methods = sorted({
            method_id(row.get(side + '_location')) for row in report['changes']
            if row.get('declaration_targets', {}).get(side, {}).get('basis') == 'LOCAL_DEFINITION'
            and method_id(row.get(side + '_location'))
        })
        request = dict(jar=str(jar), classpath=cp, owners=block['owners'], local_methods=local_methods,
                       owner_limit=args.owner_limit)
        raw = extract(request, directory)
        # Diagnostics from a rejected trial must not leak node IDs into the final report.
        pending = []

        def capture(code, **details):
            pending.append((code, details))

        try:
            graph = Graph(raw, capture, args.owner_node_limit, args.owner_edge_limit)
        except ExpansionLimit as limit:
            note('OWNER_GRAPH_LIMIT', resource=str(limit), discarded=raw['expanded_owners'])
            raw = extract(dict(request, owner_limit=0), directory)
            pending.clear()
            graph = Graph(raw, capture)
        for code, details in pending:
            note(code, **details)
        block['requested_owners'] = request['owners']
        block['expanded_owners'] = sorted(raw.get('expanded_owners', []))
        block['owners'] = sorted(owners.union(block['expanded_owners']))
        block['expansion_limits'] = dict(owners=args.owner_limit, nodes=args.owner_node_limit,
                                         edges=args.owner_edge_limit)
    except (ValueError, OSError, subprocess.CalledProcessError) as e:
        note('SIDE_INPUT_OR_GRAPH_FAILED', detail=str(e))
        return
    for d in raw['diagnostics']:
        report['diagnostics'].append(dict(side=side.upper(), **d))
    block.update(graph.export())
    seeds = locate(report, side, graph, note)
    affected, block['actual_call_depth'] = slice_anchors(graph, seeds, args.depth, note)
    candidates = stages(rows, graph, affected, note) if rows else infer_stages(graph, affected, BOUNDARIES)
    if not candidates:
        candidates.append(
            dict(status='NO_CORRESPONDENCE', reason='HOOK_TABLE_UNAVAILABLE', affected_anchors=[])
        )
    by_anchor = defaultdict(list)
    for index, candidate in enumerate(candidates):
        for anchor in candidate['affected_anchors']:
            by_anchor[anchor].append(len(report['stage_candidates']) + index)
    for row in affected:
        row['stage_candidate_indices'] = by_anchor[row['anchor']]
        if not row['stage_candidate_indices']:
            note(
                'NO_CORRESPONDENCE',
                anchor=row['anchor'],
                reason='No matching stage in the bounded slice.',
            )
    report['affected_calls'].extend(dict(side=side.upper(), **r) for r in affected)
    report['stage_candidates'].extend(dict(side=side.upper(), **r) for r in candidates)
    partial = any(
        d['code'] not in INFORMATIONAL and d.get('side', 'BOTH') in (side.upper(), 'BOTH', None)
        for d in report['diagnostics']
    )
    if owners and not graph.methods:
        note('GRAPH_UNAVAILABLE', reason='No method bodies obtained for requested owners.')
        block['status'] = 'FAILED'
    else:
        block['status'] = 'PARTIAL' if partial else 'OK'


MESSAGES = {
    'VERSION_PROVENANCE_UNAVAILABLE': 'The change_set does not establish this commit and artifact pair.',
    'ARTIFACT_HASH_MISMATCH': 'The supplied JAR differs from the A-side artifact. Side excluded.',
    'DEPTH_LIMIT': 'At least one compatible call transition exceeded the stated bound.',
    'CALL_TARGET_INCOMPLETE': 'An open dispatch or unavailable body has unknown effects.',
    'HEAP_SCOPE_LIMIT': 'Field/array may communicate beyond local order and the modeled direct caller/callee pairs.',
    'SOURCE_LINE_UNMAPPED': 'No tagged unit at this exact method and source line.',
    'FORMAL_PARAMETER_UNMAPPED': 'No formal identity unit at this JVM parameter index.',
    'FIELD_ACCESS_UNMAPPED': 'No read or write of the declared field in the analyzed method graphs.',
    'LOCAL_DEFINITION_UNMAPPED': 'The source assignments could not be tied to one Jimple local.',
    'METHOD_NOT_ANALYZED': 'No graph for this exact binary owner, method and descriptor.',
    'SOURCE_LOCATION_INCOMPLETE': 'A required source coordinate is missing.',
    'OWNER_GRAPH_LIMIT': 'Expansion exceeded its graph budget. Rebuilt with requested owners only.',
    'LAMBDA_TARGET_UNAVAILABLE': 'Bootstrap identifies the callback but its body is outside the graph.',
    'HOOK_TABLE_UNAVAILABLE': 'No static hook rules supplied for this side.',
    'NO_CORRESPONDENCE': 'No bytecode evidence for this exact hook and mode.',
    'NONEXITING_REGION': 'Virtual exit added for postdominance in a non-exiting region.',
    'SIDE_INPUT_OR_GRAPH_FAILED': 'Could not load or analyze this side.',
    'UNKNOWN_SCOPE': 'A did not classify the change as executable code.',
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--change-set', type=Path)
    parser.add_argument('--repo', type=Path)
    parser.add_argument('--depth', type=int, default=1)
    parser.add_argument('--owner-limit', type=int, default=8, help='Extra same-JAR classes per side, 0 disables')
    parser.add_argument('--owner-node-limit', type=int, default=4000)
    parser.add_argument('--owner-edge-limit', type=int, default=20000)
    parser.add_argument('--output', required=True, type=Path, help='UTF-8 JSON or .json.gz')
    for side in SIDES:
        parser.add_argument('--' + side)
        parser.add_argument(f'--{side}-jar', type=Path, required=True)
        parser.add_argument(f'--{side}-manifest', type=Path)
        parser.add_argument(f'--{side}-classpath', type=Path, action='append', default=[])
        parser.add_argument(f'--{side}-owner', action='append', default=[])
        parser.add_argument(f'--{side}-hooks', type=Path)
    args = parser.parse_args()
    if min(args.owner_limit, args.owner_node_limit, args.owner_edge_limit) < 0:
        parser.error('owner limits must be nonnegative')
    if args.depth < 0:
        parser.error('--depth must be nonnegative')
    output = args.output.resolve()
    inputs = [
        args.change_set,
        args.old_jar,
        args.new_jar,
        args.old_hooks,
        args.new_hooks,
        args.old_manifest,
        args.new_manifest,
        *args.old_classpath,
        *args.new_classpath,
    ]
    if any(p and output == p.resolve() for p in inputs):
        parser.error('--output must be distinct from all inputs')
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix='m1-analysis-', dir=output.parent) as d:
            directory = Path(d)
            report = read_input(args, directory)
            report.update(guard_analysis_version=1, graphs={}, affected_calls=[], stage_candidates=[])
            for side in SIDES:
                analyze_side(report, side, args, directory)
                if report['graphs'][side]['status'] == 'FAILED' and not any(
                    row['side'] == side.upper() for row in report['stage_candidates']
                ):
                    report['stage_candidates'].append(
                        dict(
                            side=side.upper(),
                            status='NO_CORRESPONDENCE',
                            reason='SIDE_FAILED',
                            affected_anchors=[],
                        )
                    )
                # Even failed sides preserve original locations and empty candidate lists.
                for group in ('changes', 'statement_mappings'):
                    for row in report[group]:
                        row.setdefault(side + '_jimple', [])
            groups = defaultdict(lambda: {'old': [], 'new': []})
            for i, row in enumerate(report['stage_candidates']):
                if row.get('stage'):
                    group = groups[row['stage'], row['mode']]
                    if row['status'] in ('STATIC_MATCH', 'HEURISTIC_CANDIDATE'):
                        group[row['side'].lower()].append(i)
            report['stage_comparison'] = [
                dict(
                    stage=stage,
                    mode=mode,
                    **pair,
                    status='STATIC_CANDIDATES' if all(pair.values()) else 'NO_CORRESPONDENCE',
                )
                for (stage, mode), pair in sorted(groups.items())
            ]
            for comparison in report['stage_comparison']:
                for side in SIDES:
                    if comparison[side]:
                        continue
                    report['diagnostics'].append(
                        dict(
                            code='NO_CORRESPONDENCE',
                            side=side.upper(),
                            stage=comparison['stage'],
                            mode=comparison['mode'],
                            message='This version has no candidate for the cross-version stage and mode.',
                        )
                    )
                    if report['graphs'][side]['status'] == 'OK':
                        report['graphs'][side]['status'] = 'PARTIAL'
            report['jimple_match_basis'] = (
                'Exact side, binary owner, method name, and JVM descriptor. '
                'Use the JVM formal index when supplied, otherwise use tagged same-line candidates. An isolated if header with a guard excludes trap-handler identities and retains the raw list. '
                'A statement without a same-line candidate can use a unique invocation corroborated by the class file.'
            )
            statuses = {v['status'] for v in report['graphs'].values()}
            report['status'] = next(iter(statuses)) if len(statuses) == 1 else 'PARTIAL'
            temp = directory / 'result'
            write = gzip.open if output.suffix == '.gz' else open
            with write(temp, 'wt', encoding='utf-8') as f:
                json.dump(report, f, ensure_ascii=False, separators=(',', ':'))
                f.write('\n')
            os.replace(temp, output)
            output_label = (output.relative_to(ROOT).as_posix() if output.is_relative_to(ROOT)
                            else f"<output directory>/{output.name}")
            print(f"{report['status']}  {output_label}  anchors={len(report['affected_calls'])}")
            return int(report['status'] == 'FAILED')
    except (KeyError, ValueError, OSError, subprocess.CalledProcessError) as e:
        parser.exit(2, f'analyze_changes: {e}\n')


if __name__ == '__main__':
    sys.exit(main())
