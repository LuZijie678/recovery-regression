"""Check historical reports, optionally against the Git objects and rebuilt artifacts."""

import argparse
from collections import Counter, defaultdict
import gzip
import json
import os
from pathlib import Path
import re

from seed_evidence import SeedEvidence
from dependence import Graph
from analyze_changes import (
    INFORMATIONAL, index_lambda_lines, index_lambda_nodes,
    invocation_candidate, lambda_candidates, local_definition_candidates, method_id, statement_candidates,
)
from build_okhttp_snapshot import MAIN_MODULES
from change_set import ROOT, digest, git, git_changed_lines, resolve_commit

SAMPLES = {
    'introduce': ('00c9db7859ed4edac380b25c3be61afd9ece0e5d', '3b44fa37675c1d68298283ae4b8b45cd5771888d'),
    'fix': ('c9ad163e92fe252f23b743d694f68967a29eae7c', '51e4e39842596ece3d0d2c327911a7702607cb3e'),
}
HTTP_ENGINE = 'okhttp3.internal.http.HttpEngine'
ENGINE_PATH = 'okhttp/src/main/java/okhttp3/internal/http/HttpEngine.java'
ALLOCATION = 'okhttp3.internal.http.StreamAllocation'
IO_EXCEPTION = 'Ljava/io/IOException;'
ARCHIVE = ROOT / 'docs/evidence/m1/b-history'
REPORT = 'program_analysis.json.gz'
DIAGNOSTIC_CATEGORIES = {
    'SOURCE_LOCATION_INCOMPLETE': 'source location',
    'METHOD_NOT_ANALYZED': 'source location',
    'SOURCE_LINE_UNMAPPED': 'source location',
    'FORMAL_PARAMETER_UNMAPPED': 'source location',
    'CALL_TARGET_INCOMPLETE': 'unresolved call',
    'DEPTH_LIMIT': 'depth cutoff',
    'HEAP_SCOPE_LIMIT': 'heap scope',
    'CLASS_NOT_IN_ARTIFACT': 'missing class',
    'NO_CORRESPONDENCE': 'missing stage',
}
ANALYSIS_LIMITS = {'CALL_TARGET_INCOMPLETE', 'DEPTH_LIMIT', 'HEAP_SCOPE_LIMIT'}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def guard_lines(sample):
    return (375, 353) if sample == 'introduce' else (357, 357)


def read_report(folder):
    with gzip.open(folder / REPORT, 'rt', encoding='utf-8') as stream:
        return json.load(stream)


def source_scope(*locations):
    scopes = set()
    for location in locations:
        path = (location or {}).get('path')
        if not path:
            continue
        parts = path.split('/')
        if parts[0] in MAIN_MODULES and parts[1:4] == ['src', 'main', 'java']:
            scopes.add('main')
        elif parts[1:4] == ['src', 'test', 'java']:
            scopes.add('test')
        else:
            scopes.add('other')
    if len(scopes) > 1:
        return 'mixed'
    return next(iter(scopes), 'unresolved')


def historical_statistics(report):
    sides = ('old', 'new')
    changes = report['changes']
    mappings = report['statement_mappings']
    files = Counter(main=0, test=0)
    change_counts = Counter(main=0, test=0)
    pairs = defaultdict(lambda: dict(total=0, both_located=0, both_single=0, multiple=0, unlocated=0,
                                     bytecode_recovered=0, structural=0,
                                     executable_total=0, executable_both_located=0, executable_unlocated=0))
    locations = {side: defaultdict(lambda: dict(eligible=0, located=0, single=0, multiple=0, unlocated=0,
                                              method_entry=0, field_access=0, local_definition=0,
                                              without_evidence=0)) for side in sides}
    for row in report['file_mappings']:
        files[source_scope(*({'path': row[side + '_path']} for side in sides))] += 1
    for row in changes:
        old, new = (row[side + '_location'] for side in sides)
        change_counts[source_scope(old, new)] += 1
        if row['scope'] != 'CODE':
            continue
        for side, loc, other in (('old', old, new), ('new', new, old)):
            if (row['kind'], side) in (('ADD', 'old'), ('DELETE', 'new')):
                continue
            # A missing source coordinate is still a failed attempt when the other side establishes scope.
            scope = source_scope(loc if (loc or {}).get('path') else other)
            counts = locations[side][scope]
            counts['eligible'] += 1
            refs = row[side + '_jimple']
            counts['located' if refs else 'unlocated'] += 1
            evidence = row.get(side + '_declaration_evidence', {})
            if refs:
                counts['single' if len(refs) == 1 else 'multiple'] += 1
            elif evidence.get('nodes'):
                counts[evidence['basis'].lower()] += 1
            else:
                counts['without_evidence'] += 1
    for row in mappings:
        counts = pairs[source_scope(row['old_location'], row['new_location'])]
        counts['total'] += 1
        sizes = [len(row[side + '_jimple']) for side in sides]
        structural = all(row.get(side + '_source_role') == 'STRUCTURAL_ONLY' for side in sides)
        if structural:
            counts['structural'] += 1
        else:
            counts['executable_total'] += 1
        if all(sizes):
            counts['both_located'] += 1
            counts['both_single' if max(sizes) == 1 else 'multiple'] += 1
            counts['bytecode_recovered'] += any(row.get(side + '_jimple_basis') == 'BYTECODE_INVOCATION' for side in sides)
            if not structural:
                counts['executable_both_located'] += 1
        else:
            counts['unlocated'] += 1
            if not structural:
                counts['executable_unlocated'] += 1

    owner_scopes = {side: defaultdict(set) for side in sides}
    for row in [*changes, *mappings]:
        for side in sides:
            loc = row[side + '_location'] or {}
            if loc.get('binary_class_name'):
                owner_scopes[side][loc['binary_class_name']].add(source_scope(loc))
    diagnostics = Counter(test_related=0, analysis_limits=0, informational=0, other=0)
    for row in report['diagnostics']:
        code = row['code']
        owners = owner_scopes.get((row.get('side') or '').lower(), {})
        if source_scope(row.get('location')) == 'test' or (
            code == 'CLASS_NOT_IN_ARTIFACT' and owners.get(row.get('subject')) == {'test'}
        ):
            diagnostics['test_related'] += 1
        elif code in ANALYSIS_LIMITS:
            diagnostics['analysis_limits'] += 1
        elif code in INFORMATIONAL:
            diagnostics['informational'] += 1
        else:
            diagnostics['other'] += 1

    return dict(
        commits={side: report[side + '_version']['commit_sha'] for side in sides},
        java_files=dict(files), change_records=dict(change_counts),
        statement_pairs={scope: pairs[scope] for scope in sorted(pairs.keys() | {'main', 'test'})},
        change_location_sides={side: {scope: counts[scope] for scope in sorted(counts.keys() | {'main', 'test'})}
                               for side, counts in locations.items()},
        graphs={side: dict(methods=len(graph['methods']), pdg_nodes=len(graph['nodes']),
                           exception_edges=sum(edge[2] == 'EXCEPTION' for edge in graph['cfg_edges']),
                           affected_anchors=sum(hit['side'] == side.upper() for hit in report['affected_calls']))
                for side, graph in report['graphs'].items()},
        diagnostics=dict(total=len(report['diagnostics']), **diagnostics),
    )


def merge_statement_evidence(stats, sample, report_path, evidence_doc, mode='archive'):
    entry = evidence_doc.get('samples', {}).get(sample)
    require(isinstance(entry, dict) and 'coverage_tiers' in entry,
            f'{sample}: missing coverage_tiers in statement evidence')
    require(entry.get('archive_sha256') == digest(report_path),
            f'{sample}: statement evidence archive_sha256 does not match report')
    tiers = entry['coverage_tiers']
    main = stats['statement_pairs']['main']
    require(tiers['ast_total'] == main['total'] and tiers['ast_both_located'] == main['both_located'],
            f'{sample}: statement evidence AST totals disagree with report')
    require(tiers['structural_only'] == main['structural'],
            f'{sample}: statement evidence structural_only disagrees with STRUCTURAL_ONLY count')
    require(tiers['executable_total'] == main['executable_total']
            and tiers['executable_both_located'] == main['executable_both_located'],
            f'{sample}: statement evidence executable totals disagree with report')
    non_direct = tiers['compiler_or_ir_non_direct']
    non_direct_total = sum(non_direct.values())
    require(main['executable_unlocated'] == non_direct_total + tiers['unexplained_unlocated'],
            f'{sample}: statement evidence unlocated breakdown does not sum to executable_unlocated')
    require(tiers['jimple_locatable_total'] == main['executable_total'] - non_direct_total
            and tiers['jimple_locatable_both_located'] == main['executable_both_located'],
            f'{sample}: inconsistent jimple_locatable totals')
    if mode == 'archive':
        require(tiers['unexplained_unlocated'] == 0,
                f'{sample}: archive has {tiers["unexplained_unlocated"]} unexplained unlocated statement pairs')
    main['compiler_or_ir_non_direct'] = dict(non_direct)
    main['jimple_locatable_total'] = tiers['jimple_locatable_total']
    main['jimple_locatable_both_located'] = tiers['jimple_locatable_both_located']
    main['unexplained_unlocated'] = tiers['unexplained_unlocated']


def print_location_statistics(stats):
    pairs = stats['statement_pairs']
    main = pairs['main']
    locatable = ''
    if 'jimple_locatable_total' in main:
        locatable = (f", jimple_locatable={main['jimple_locatable_both_located']}/{main['jimple_locatable_total']}"
                     f", unexplained={main['unexplained_unlocated']}")
    print(f"  main statement pairs located on both sides={main['both_located']}/{main['total']}"
          f" (executable={main['executable_both_located']}/{main['executable_total']}, structural={main['structural']}{locatable})"
          f"; both single={main['both_single']}; multiple={main['multiple']}"
          f"; bytecode recovered={main['bytecode_recovered']}; test pairs={pairs['test']['total']}")
    for side, scopes in stats['change_location_sides'].items():
        main, test = scopes['main'], scopes['test']
        print(f"  {side} main changes located={main['located']}/{main['eligible']}"
              f"; single={main['single']}; multiple={main['multiple']}; method entry={main['method_entry']}"
              f"; field access={main['field_access']}; local definitions={main['local_definition']}"
              f"; no evidence={main['without_evidence']}; test change sides={test['eligible']}")


def coverage(report):
    counts = {side: Counter() for side in ('OLD', 'NEW', 'SHARED')}
    for diagnostic in report['diagnostics']:
        code = diagnostic['code']
        side = diagnostic.get('side')
        category = DIAGNOSTIC_CATEGORIES.get(code, code)
        counts[side if side in ('OLD', 'NEW') else 'SHARED'][category] += 1
    return counts, Counter(row['side'] for row in report['affected_calls'])


def check_coverage(report, sample, baseline=None):
    counts, anchors = coverage(report)
    categories = set().union(*(side.keys() for side in counts.values()))
    print(f'{sample} all-source diagnostics')
    print('  category                         OLD    NEW SHARED')
    for category in sorted(categories):
        print(f'  {category:30} ' + ' '.join(f'{side[category]:6}' for side in counts.values()))
    if baseline is None:
        return
    previous, previous_anchors = coverage(baseline)
    losses = []
    for side, diagnostics in previous.items():
        for category, count in sorted(diagnostics.items()):
            current = counts[side][category]
            if current * 10 < count * 9:
                losses.append(f'{side} {category}: {count} -> {current}')
    for side in ('OLD', 'NEW'):
        if anchors[side] < previous_anchors[side]:
            losses.append(f'{side} anchors: {previous_anchors[side]} -> {anchors[side]}')
    require(not losses, f'{sample} baseline coverage decreased:\n  ' + '\n  '.join(losses))


def verify_status(report, mode, side=None):
    block = report if side is None else report['graphs'][side]
    status = block['status']
    if mode == 'archive':
        require(status == 'PARTIAL', f'{side or "report"} archive status must be PARTIAL')
        if side:
            require(block['max_call_depth'] == block['actual_call_depth'] == 1, f'{side} archive depth must be 1')
        return
    require(status in ('OK', 'PARTIAL'), f'{side or "report"} result status is {status}')
    if side:
        require(0 <= block['actual_call_depth'] <= block['max_call_depth'], f'{side} inconsistent depths')
    else:
        expected = 'PARTIAL' if any(g['status'] == 'PARTIAL' for g in report['graphs'].values()) else 'OK'
        require(status == expected, 'result status disagrees with side statuses')
    if status == 'PARTIAL':
        require(any(
            d['code'] not in INFORMATIONAL and str(d.get('message') or '').strip()
            and (side is None or d.get('side') in (side.upper(), 'BOTH', None))
            for d in report['diagnostics']
        ), f'{side or "report"} PARTIAL without a diagnostic explaining incomplete coverage')


def verify_archive_match(report, sample):
    baseline = read_report(ARCHIVE / sample)
    # Compiler and packaging versions may change JAR bytes while producing the same analysis.
    for side in ('old', 'new'):
        version_key = side + '_version'
        for field in ('jdk', 'jar_sha256'):
            baseline[version_key][field] = report[version_key][field]
        baseline['graphs'][side]['actual_jar_sha256'] = report['graphs'][side]['actual_jar_sha256']
    require(report == baseline, f'{sample} analysis differs from the versioned archive')
    print(f'{sample:10} analysis matches the versioned archive apart from compiler and JAR hashes')


def verify_git(report, sample, history, commits):
    require(resolve_commit(history, commits[1] + '^') == commits[0], 'wrong Git parent')
    pairs = [(r['old_path'], r['new_path']) for r in report['file_mappings']]
    paths = {p for pair in pairs for p in pair if p}
    diff_paths = git(history, 'diff', '--name-only', '--no-renames', '-z', *commits, '--').decode('utf-8')
    require(paths == {p for p in diff_paths.split('\0') if p.endswith('.java')}, 'Git diff file coverage')
    sources = [{}, {}]
    hunks = [{}, {}]
    for pair in pairs:
        for i, (path, edited) in enumerate(zip(pair, git_changed_lines(history, commits, *pair))):
            if path:
                sources[i][path] = git(history, 'show', f'{commits[i]}:{path}').decode('utf-8').splitlines()
                hunks[i][path] = set(edited)
    for group in ('changes', 'statement_mappings'):
        for row in report[group]:
            touches_hunk = False
            for i, side in enumerate(('old', 'new')):
                loc = row[side + '_location']
                if loc is None:
                    continue
                path, line, column = (loc[k] for k in ('path', 'line', 'column'))
                source = sources[i].get(path, [])
                require(1 <= line <= len(source) and 1 <= column <= len(source[line - 1]) + 1,
                        f'{side} source coordinate outside Git blob: {loc}')
                touches_hunk |= line in hunks[i][path]
            if group == 'changes':
                require(touches_hunk, f'{row["id"]} outside the Git diff on both sides')
    guards = []
    for i, line in enumerate(guard_lines(sample)):
        source = sources[i][ENGINE_PATH]
        guards.append(source[line - 1].strip())
        require(line not in hunks[i][ENGINE_PATH], 'retry switch changed in Git diff')
        require(source[line + 3].strip().startswith('StreamAllocation streamAllocation = close();'),
                'close() anchor differs from Git source')
    getter = 'getRetryOnConnectionFailure' if sample == 'introduce' else 'retryOnConnectionFailure'
    require(guards[0] == guards[1] and f'client.{getter}()' in guards[0], 'retry switch source differs')
    print(f'{sample:10} Git parent, {len(paths)} Java files, source coordinates and unchanged retry switch')


def verify_artifact(report, side, folder, okio):
    manifest = json.loads((folder / f'{side}.manifest.json').read_text(encoding='utf-8'))
    version = report[side + '_version']
    require(all(manifest.get(key) == value for key, value in version.items()),
            f'{side} build manifest differs from A/B provenance')
    require(digest(folder / f'{side}.jar') == version['jar_sha256'], f'{side} rebuilt JAR hash')
    require(manifest['dependency_sha256'] == {okio.name: digest(okio)}
            and report['graphs'][side]['classpath'] == [okio.name], f'{side} Okio classpath provenance')
    print(f'{folder.name:10} {side:3}  {version["jdk"]}  SHA-256 {version["jar_sha256"]}')


def verify_locations(report, side, nodes):
    handlers = {t[3] for t in report['graphs'][side]['traps']
                if nodes[t[3]]['text'].endswith(' := @caughtexception')}
    by_line = defaultdict(list)
    by_formal = defaultdict(list)
    entries = {}
    accesses = defaultdict(set)
    method_nodes = defaultdict(list)
    calls = {call['site']: call['declared'] for call in report['graphs'][side]['calls']}
    for node in nodes:
        if 'unit_index' in node:
            method_nodes[node['method']].append(node)
        if node['kind'] == 'ENTRY':
            entries[node['method']] = node['id']
        for field in (*node.get('reads', []), *node.get('writes', [])):
            accesses[field].add(node['id'])
        if 'unit_index' in node and node.get('line'):
            by_line[node['method'], node['line']].append(node['id'])
        if 'formal' in node:
            by_formal[node['method'], node['formal']].append(node['id'])
    indirect = None
    lambda_lines = index_lambda_lines(by_line)
    lambda_method_nodes = index_lambda_nodes(method_nodes)
    diagnostics = {
        (d.get('change_id'), d.get('mapping_index'))
        for d in report['diagnostics']
        if d.get('side') == side.upper()
        and d['code'] in ('METHOD_NOT_ANALYZED', 'SOURCE_LINE_UNMAPPED', 'SOURCE_LOCATION_INCOMPLETE',
                          'FORMAL_PARAMETER_UNMAPPED', 'FIELD_ACCESS_UNMAPPED', 'LOCAL_DEFINITION_UNMAPPED')
    }
    for group in ('changes', 'statement_mappings'):
        for index, row in enumerate(report[group]):
            loc = row[side + '_location']
            refs = row[side + '_jimple']
            if group == 'changes' and (row['kind'], side) in (('ADD', 'old'), ('DELETE', 'new')):
                require(loc is None and not refs, f'{side} unexpected location on {row["id"]}')
                continue
            if group == 'changes' and row['scope'] == 'COMMENT':
                require(not refs, f'comment seeded on {side}: {row["id"]}')
                continue
            label = (row['id'], None) if group == 'changes' else (None, index)
            parameter = row.get('parameter_indices', {}).get(side + '_index') if group == 'changes' else None
            in_lambda = bool(row.get(side + '_in_lambda'))
            expected_basis = None
            raw = None
            if parameter is None and in_lambda and loc and loc.get('line'):
                expected = lambda_candidates(
                    loc, lambda_lines, lambda_method_nodes, calls, row.get(side + '_source_invocation')
                )
                if expected:
                    if (row.get(side + '_source_role') == 'IF_HEADER'
                            and any(nodes[u]['kind'] == 'GUARD' for u in expected) and handlers.intersection(expected)):
                        raw = expected
                        expected = [u for u in raw if u not in handlers]
                    expected_basis = 'LAMBDA_SYNTHETIC'
            elif parameter is None:
                expected = by_line.get((method_id(loc), loc.get('line') if loc else None), [])
                if (row.get(side + '_source_role') == 'IF_HEADER'
                        and any(nodes[u]['kind'] == 'GUARD' for u in expected) and handlers.intersection(expected)):
                    raw = expected
                    expected = [u for u in raw if u not in handlers]
                    expected_basis = 'IF_HEADER_EXCLUDES_HANDLER'
            else:
                expected = by_formal.get((method_id(loc), parameter), [])
            require(row.get(side + '_raw_jimple') == raw, 'invalid raw Jimple candidates')
            if not expected and parameter is None and not in_lambda and loc and loc.get('line'):
                matches = invocation_candidate(row.get(side + '_source_invocation'), loc['line'],
                                               method_nodes[method_id(loc)], calls)
                if len(matches) == 1:
                    expected = matches
                    expected_basis = 'BYTECODE_INVOCATION'
            if not expected and parameter is None and group == 'changes':
                if method_id(loc) and loc.get('line') and row.get(side + '_seed_hint'):
                    if indirect is None:
                        graph = report['graphs'][side]
                        indirect = SeedEvidence(nodes, graph['branches'], graph['cfg_edges'])
                    expected = indirect.resolve(row, side, method_nodes[method_id(loc)], calls)
                    if expected:
                        expected_basis = row[side + '_seed_hint']['basis']
            if not expected and parameter is None and group == 'changes':
                expected = statement_candidates(row, side, method_nodes, lambda_lines, lambda_method_nodes, calls)
                if expected:
                    expected_basis = 'ENCLOSING_STATEMENT'
            require(row.get(side + '_jimple_basis') == expected_basis, 'invalid Jimple match basis')
            require(refs == expected, f'{side} Jimple candidates for {group} {label}')
            target = row.get('declaration_targets', {}).get(side)
            evidence = row.get(side + '_declaration_evidence')
            declaration_nodes = []
            if not refs and target and (method_id(loc) or target['basis'] == 'FIELD_ACCESS'):
                if target['basis'] == 'FIELD_ACCESS':
                    declaration_nodes = sorted(set().union(*(accesses[field] for field in target['fields'])))
                elif target['basis'] == 'LOCAL_DEFINITION':
                    declaration_nodes = local_definition_candidates(target, method_nodes[method_id(loc)], calls)
                elif method_id(loc) in entries:
                    declaration_nodes = [entries[method_id(loc)]]
                require(evidence == dict(basis=target['basis'], nodes=declaration_nodes), 'invalid declaration evidence')
            else:
                require(evidence is None, 'unexpected declaration evidence')
            require(refs or declaration_nodes or label in diagnostics, f'{side} missing mapping diagnostic for {group} {label}')


def verify_statement_examples(report, sample):
    for owner, method, lines, basis in (
        (HTTP_ENGINE, 'recover', guard_lines(sample), 'IDENTICAL_STATEMENT_TEXT'),
        (ALLOCATION, 'isRecoverable', (349, 326) if sample == 'introduce' else (336, 336), 'GUMTREE_STATEMENT'),
    ):
        descriptor = f'({IO_EXCEPTION})Z'
        if owner == HTTP_ENGINE:
            descriptor = f'({IO_EXCEPTION}Lokio/Sink;)Lokhttp3/internal/http/HttpEngine;'
        new_descriptor = descriptor
        if sample == 'fix':
            new_descriptor = descriptor.replace(IO_EXCEPTION, IO_EXCEPTION + 'Z', 1)
        require(any(
            row['match_basis'] == basis
            and all(
                row[side + '_jimple']
                and method_id(row[side + '_location']) == f'{owner}#{method}{desc}'
                and row[side + '_location']['line'] == line
                for side, desc, line in zip(('old', 'new'), (descriptor, new_descriptor), lines)
            )
            for row in report['statement_mappings']
        ), f'{sample} missing {owner}#{method} statement correspondence at {lines}')
    require(any(d['code'] == 'MOVE_MAPPING_UNRESOLVED' for d in report['diagnostics']),
            'missing ambiguity diagnostic for moved statements')


def verify(report, sample, side, sha, mode='archive'):
    graph = report['graphs'][side]
    version = report[side + '_version']
    require(
        version['commit_sha'] == sha
        and re.fullmatch(r'[0-9a-f]{64}', version['jar_sha256'] or '')
        and graph['actual_jar_sha256'] == version['jar_sha256']
        and re.fullmatch(r'[0-9a-f]{64}', version['source_tree_sha256'] or '')
        and version['jdk'] and version['build_source'] and version['adaptation'],
        f'{side} version provenance',
    )
    verify_status(report, mode, side)
    nodes, pdg = graph['nodes'], graph['pdg_edges']
    require(all(n['id'] == i for i, n in enumerate(nodes)), 'node index mismatch')
    for edge in [*graph['cfg_edges'], *pdg]:
        require(all(0 <= n < len(nodes) for n in edge[:2]), 'dangling graph edge')
    verify_locations(report, side, nodes)
    changes = {r['id']: r for r in report['changes']}
    require(len(changes) == len(report['changes']), 'duplicate change IDs')
    hits = [r for r in report['affected_calls'] if r['side'] == side.upper()]
    require(len(hits) == len({h['anchor'] for h in hits}), f'{side} duplicate affected anchors')
    calls = {row['site']: row for row in graph['calls']}
    exception_edges = {(u, v) for u, v, k in graph['cfg_edges'] if k == 'EXCEPTION'}
    escapes = {u for u, _, k in graph['cfg_edges'] if k == 'ESCAPE'}
    pdg_edges = {tuple(e) for e in pdg}
    guard_line = guard_lines(sample)[side == 'new']
    close_line = guard_line + 4
    guard_check = None
    # Rebuild the adjacency index from serialized edges and check each port separately.
    split = report.get('guard_analysis_version')
    require(split in (None, 1), 'unknown guard analysis version')
    if split:
        replay = Graph({'methods': []}, lambda *args, **kwargs: None)
        for edge in pdg:
            replay.edge(*edge)
    for hit in hits:
        site = hit['anchor']
        sliced = set(hit['backward_slice'])
        require(0 <= site < len(nodes) and site in sliced, f'{side} anchor {site} missing from its slice')
        require(len(sliced) == len(hit['backward_slice']) and all(0 <= u < len(nodes) for u in sliced),
                f'{side} anchor {site} has an invalid slice node')
        anchor = nodes[site]
        call = calls.get(site)
        require(call or anchor['kind'] == 'EXCEPTION_EXIT' or (anchor['kind'] == 'THROW' and site in escapes),
                f'{side} anchor {site} is neither a call nor an exception exit')
        require(not call or call['outcome'] in sliced, f'{side} anchor {site} lost its call outcome')
        require(not any(c['outcome'] in sliced and c['site'] not in sliced for c in calls.values()),
                f'{side} anchor {site} has an orphan CALL_OUTCOME without its call site')
        require(hit['guards'] == sorted(u for u in sliced if nodes[u]['kind'] == 'GUARD'), 'invalid guard set')
        if split and call:
            expected_ports = {}
            union = set()
            for port, start in [('site', site), ('outcome', call['outcome'])]:
                reached = replay.walk([start], graph['max_call_depth'], backward=True)[0]
                expected_ports[port] = sorted(u for u in reached if nodes[u]['kind'] == 'GUARD')
                union.update(reached)
            require(hit.get('guards_by_port') == expected_ports, 'incorrect guards by port')
            require(sliced == union, 'incorrect combined backward slice')
            direct = sorted({pdg[i][0] for i in replay.incoming[site]
                             if pdg[i][2] == 'CONTROL' and nodes[pdg[i][0]]['kind'] == 'GUARD'})
            require(hit.get('direct_control_guards') == direct, 'incorrect direct control guards')
        else:
            require('guards_by_port' not in hit and 'direct_control_guards' not in hit, 'unexpected guard ports')
        if (call and call['declared'].startswith(HTTP_ENGINE + '#close(')
                and anchor['method'].startswith(f'{HTTP_ENGINE}#recover({IO_EXCEPTION}')
                and anchor.get('line') == close_line):
            retry_guards = {u for u in hit['guards'] if nodes[u]['method'] == anchor['method']
                            and nodes[u].get('line') == guard_line and (u, site, 'CONTROL') in pdg_edges}
            getter_name = 'getRetryOnConnectionFailure' if sample == 'introduce' else 'retryOnConnectionFailure'
            getter = next((c for c in calls.values()
                           if c['declared'] == f'okhttp3.OkHttpClient#{getter_name}()Z' and c['site'] in sliced
                           and any((c['outcome'], u, 'DATA_LOCAL') in pdg_edges for u in retry_guards)), None)
            caught = [(u, v) for u, v in exception_edges if {u, v} <= sliced
                      and '@caughtexception' in nodes[v]['text']
                      and (calls.get(u, {}).get('outcome', u), v, 'CONTROL') in pdg_edges]
            require(retry_guards and getter and caught, f'{sample}/{side}: close() lost its retry or catch evidence')
            guard_check = len(sliced), len(caught)
        require(hit['change_ids'] and set(hit['forward_evidence']) == set(hit['change_ids']), 'missing witness')
        for cid, path in hit['forward_evidence'].items():
            current = path['seed']
            require(
                current in (changes[cid][side + '_jimple'] or changes[cid].get(side + '_declaration_evidence', {}).get('nodes', []))
                and changes[cid]['scope'] == 'CODE', 'invalid seed'
            )
            stack = []
            outer = 0
            for index in path['edges']:
                require(0 <= index < len(pdg), 'invalid witness edge index')
                edge = pdg[index]
                require(edge[0] == current, 'disconnected forward witness')
                current = edge[1]
                if edge[2] == 'DEPTH_CUTOFF_SUMMARY':
                    call = calls.get(edge[0])
                    require(outer + len(stack) == graph['max_call_depth'],
                            'cutoff summary before depth limit')
                    require(call and call['resolution'] == 'DIRECT' and call['analyzed_targets']
                            and set(call['analyzed_targets']) == set(call['targets'])
                            and current == call['outcome'], 'invalid cutoff summary for call')
                if len(edge) == 4:
                    require(edge[3] in calls, 'invalid invocation site')
                    if edge[2] in ('CALL_ENTER', 'ACTUAL_FORMAL', 'HEAP_IN'):
                        stack.append(edge[3])
                    elif stack:
                        require(stack.pop() == edge[3], 'returned to wrong invocation')
                    else:
                        outer += 1
                    require(outer + len(stack) <= graph['max_call_depth'], 'witness exceeds depth bound')
            require(
                current == anchor['id'] or nodes[current].get('call_site') == anchor['id'],
                'witness does not reach anchor',
            )
        for i in hit['stage_candidate_indices']:
            s = report['stage_candidates'][i]
            require(s['side'] == side.upper() and hit['anchor'] in s['affected_anchors'], 'invalid hook link')
    require(guard_check, f'{sample}/{side}: missing close() anchor')
    kinds = Counter(e[2] for e in graph['cfg_edges'])
    require(kinds['EXCEPTION'] and kinds['BRANCH'] and kinds['NORMAL'], 'incomplete CFG')
    require(
        any(
            s['status'] == 'STATIC_MATCH' and s.get('stage') == 'RECOVER' and s['side'] == side.upper()
            for s in report['stage_candidates']
        ),
        'missing recovery hook',
    )
    print(
        f"{sample:10} {side:3}  {len(hits):4} anchors  {kinds['EXCEPTION']:4} exception edges"
        f"  close L{close_line} <- retry guard L{guard_line} ({guard_check[0]} nodes, {guard_check[1]} caught edges)"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--root',
        type=Path,
        default=ARCHIVE,
        help='Parent of introduce/ and fix/ report folders',
    )
    parser.add_argument('--history', type=Path, help='Local OkHttp Git repository for source verification')
    parser.add_argument('--mode', choices=('archive', 'result'), default='archive')
    parser.add_argument('--baseline', type=Path, help='Parent of baseline sample folders for coverage comparison')
    parser.add_argument('--pair', choices=tuple(SAMPLES), help='Check only this historical pair')
    parser.add_argument('--artifacts', action='store_true', help='Verify the JARs and manifests alongside the reports')
    parser.add_argument('--compare-archive', action='store_true', help='Compare report content with the versioned archive')
    parser.add_argument('--statistics-output', type=Path, help='Write scoped historical statistics to this JSON file')
    parser.add_argument('--statement-evidence', type=Path,
                        help='Bytecode audit JSON from audit_statement_evidence.py to verify 3-tier locatable coverage')
    parser.add_argument('--okio', type=Path, default=Path(os.environ.get('RECOVERY_ASSETS', ROOT / '.assets'))
                        / 'work/jars/okio-1.6.0.jar', help='Okio dependency to verify with --artifacts')
    args = parser.parse_args()
    evidence_doc = json.loads(args.statement_evidence.read_text(encoding='utf-8')) if args.statement_evidence else None
    statistics = {}
    for sample, commits in SAMPLES.items():
        if args.pair and sample != args.pair:
            continue
        report = read_report(args.root / sample)
        require(report['schema_version'] == 1, 'unexpected schema')
        verify_status(report, args.mode)
        baseline = read_report(args.baseline / sample) if args.baseline else None
        check_coverage(report, sample, baseline)
        for side, sha in zip(('old', 'new'), commits):
            verify(report, sample, side, sha, args.mode)
            if args.artifacts:
                verify_artifact(report, side, args.root / sample, args.okio)
        verify_statement_examples(report, sample)
        if args.history:
            verify_git(report, sample, args.history, commits)
        if args.mode == 'archive' and sample == 'introduce':
            for side in ('OLD', 'NEW'):
                stages = [s for s in report['stage_candidates'] if s['side'] == side]
                require(len(stages) == 11 and {s.get('hook_line') for s in stages} == set(range(2, 13))
                        and all(s['status'] == 'STATIC_MATCH' for s in stages)
                        and any(s['stage'] == 'LIB_CALL'
                                and s['method'] == 'okhttp3.Call#execute()Lokhttp3/Response;' for s in stages),
                        f'{side} introduce hooks must match all 11 early rules')
        elif args.mode == 'archive':
            for side in ('OLD', 'NEW'):
                stages = [s for s in report['stage_candidates'] if s['side'] == side]
                expected_sa = (
                    'okhttp3.internal.http.StreamAllocation#recover(Ljava/io/IOException;Lokio/Sink;)Z'
                    if side == 'OLD' else
                    'okhttp3.internal.http.StreamAllocation#recover(Ljava/io/IOException;ZLokio/Sink;)Z'
                )
                require(len(stages) == 11 and {s.get('hook_line') for s in stages} == set(range(2, 13))
                        and all(s['status'] == 'STATIC_MATCH' for s in stages)
                        and any(s['stage'] == 'SA_RECOVER_DECISION' and s['method'] == expected_sa for s in stages),
                        f'{side} fix hooks must match all 11 rules including SA_RECOVER_DECISION')
            require(
                all(s['status'] == 'STATIC_CANDIDATES' for s in report['stage_comparison']),
                'fix cross-version stage comparison should align all 11 rules',
            )
        if args.compare_archive:
            verify_archive_match(report, sample)
        statistics[sample] = historical_statistics(report)
        if evidence_doc is not None:
            merge_statement_evidence(statistics[sample], sample, args.root / sample / REPORT, evidence_doc, args.mode)
        print_location_statistics(statistics[sample])
    if args.statistics_output:
        output = args.statistics_output.resolve()
        inputs = {(root / sample / REPORT).resolve() for root in (args.root, ARCHIVE, args.baseline)
                  if root is not None for sample in SAMPLES}
        require(output not in inputs, 'statistics output must differ from analysis reports')
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(statistics, indent=2) + '\n', encoding='utf-8')
    print(f'Verified {args.pair} historical pair.' if args.pair else 'Verified both historical pairs.')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(f'verify_b_evidence: {error}') from None
