"""Check historical reports, optionally against the Git objects and rebuilt artifacts."""

import argparse
from collections import Counter, defaultdict
import gzip
import json
import os
from pathlib import Path
import re

from analyze_changes import INFORMATIONAL, method_id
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
    'CALL_TARGET_INCOMPLETE': 'unresolved call',
    'DEPTH_LIMIT': 'depth cutoff',
    'HEAP_SCOPE_LIMIT': 'heap scope',
    'CLASS_NOT_IN_ARTIFACT': 'missing class',
    'NO_CORRESPONDENCE': 'missing stage',
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def guard_lines(sample):
    return (375, 353) if sample == 'introduce' else (357, 357)


def read_report(folder):
    with gzip.open(folder / REPORT, 'rt', encoding='utf-8') as stream:
        return json.load(stream)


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
    print(f'{sample} coverage')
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
    by_line = defaultdict(list)
    for node in nodes:
        if 'unit_index' in node and node.get('line'):
            by_line[node['method'], node['line']].append(node['id'])
    diagnostics = {
        (d.get('change_id'), d.get('mapping_index'))
        for d in report['diagnostics']
        if d.get('side') == side.upper()
        and d['code'] in ('METHOD_NOT_ANALYZED', 'SOURCE_LINE_UNMAPPED', 'SOURCE_LOCATION_INCOMPLETE')
    }
    counts = {}
    skipped = Counter()
    for group in ('changes', 'statement_mappings'):
        mapped = 0
        for index, row in enumerate(report[group]):
            loc = row[side + '_location']
            refs = row[side + '_jimple']
            if group == 'changes' and (row['kind'], side) in (('ADD', 'old'), ('DELETE', 'new')):
                require(loc is None and not refs, f'{side} unexpected location on {row["id"]}')
                skipped['wrong side'] += 1
                continue
            if group == 'changes' and row['scope'] == 'COMMENT':
                require(not refs, f'comment seeded on {side}: {row["id"]}')
                skipped['comment'] += 1
                continue
            label = (row['id'], None) if group == 'changes' else (None, index)
            expected = by_line.get((method_id(loc), loc.get('line') if loc else None), [])
            require(refs == expected, f'{side} Jimple candidates for {group} {label}')
            require(refs or label in diagnostics, f'{side} missing mapping diagnostic for {group} {label}')
            mapped += bool(refs)
            if group == 'changes' and not refs:
                skipped['unmapped with diagnostic'] += 1
        counts[group] = mapped
    return counts, skipped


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
    located, skipped = verify_locations(report, side, nodes)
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
        require(hit['guards'] == sorted(u for u in sliced if nodes[u]['kind'] == 'GUARD'), 'invalid guard set')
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
                current in changes[cid][side + '_jimple'] and changes[cid]['scope'] == 'CODE', 'invalid seed'
            )
            stack = []
            outer = 0
            for index in path['edges']:
                require(0 <= index < len(pdg), 'invalid witness edge index')
                edge = pdg[index]
                require(edge[0] == current, 'disconnected forward witness')
                current = edge[1]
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
    total = len(report['changes'])
    attempted = total - skipped['wrong side'] - skipped['comment']
    print(f"  changes: total={total} attempted={attempted} located={located['changes']}"
          f" skipped_wrong_side={skipped['wrong side']} skipped_comment={skipped['comment']}"
          f" unmapped_with_diagnostic={skipped['unmapped with diagnostic']}")
    print(f"  statement mapping sides located={located['statement_mappings']} / {len(report['statement_mappings'])}")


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
    parser.add_argument('--okio', type=Path, default=Path(os.environ.get('RECOVERY_ASSETS', ROOT / '.assets'))
                        / 'work/jars/okio-1.6.0.jar', help='Okio dependency to verify with --artifacts')
    args = parser.parse_args()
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
            require(
                any(s['status'] == 'NO_CORRESPONDENCE' for s in report['stage_comparison']),
                'missing cross-version diagnostic',
            )
        if args.compare_archive:
            verify_archive_match(report, sample)
    print(f'Verified {args.pair} historical pair.' if args.pair else 'Verified both historical pairs.')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(f'verify_b_evidence: {error}') from None
