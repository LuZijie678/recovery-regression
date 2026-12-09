"""Cross-library M1 blind evaluation driver and metrics aggregator."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import gzip
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zipfile


M1 = Path(__file__).resolve().parent
ROOT = M1.parents[1]
ASSETS = Path(os.environ.get('RECOVERY_ASSETS', ROOT / '.assets')).resolve()
JDK = Path(os.environ.get('JAVA_HOME', ASSETS / 'tools/jdk17')).resolve()
MAVEN_NS = '{http://maven.apache.org/POM/4.0.0}'

PILOT_PAIRS = [
    ('httpclient', '4.5.13', '4.5.14'),
    ('httpclient', '4.5.11', '4.5.12'),
    ('httpclient', '4.5.3', '4.5.11'),
    ('okhttp', '3.14.1', '3.14.2'),
]

MAIN_PREFIXES = {
    'httpclient': ('httpclient/src/main/java/', 'httpclient/src/main/java-deprecated/'),
    'httpclient5': ('httpclient5/src/main/java/',),
    'okhttp': ('okhttp/src/main/java/',),
}


def tag_for(library, version):
    if library == 'httpclient':
        if version == '4.5.7':
            return '4.5.7'
        if version in ('4.0.1', '4.3', '4.3.1', '4.3.3', '4.3.4', '4.3.6'):
            return f'rel/v{version}'
        return f'rel/v{version}'
    if library == 'httpclient5':
        return f'rel/v{version}'
    if library == 'okhttp':
        return f'parent-{version}'
    raise ValueError(f'Unsupported library: {library}')


def repo_for(library):
    if library in ('httpclient', 'httpclient5'):
        return ASSETS / 'work/upstream/httpcomponents-client-git'
    if library == 'okhttp':
        return ASSETS / 'work/upstream/okhttp-3x-git'
    raise ValueError(f'Unsupported library: {library}')


def pom_httpcore_version(repo, ref):
    try:
        raw = subprocess.check_output(
            ['git', '--no-replace-objects', '-C', str(repo), 'show', f'{ref}:pom.xml'],
            stderr=subprocess.DEVNULL,
        )
        root = ET.fromstring(raw)
        props = root.find(f'{MAVEN_NS}properties')
        if props is not None:
            for key in ('httpcore.version', 'hc.httpcore.version'):
                val = props.findtext(f'{MAVEN_NS}{key}')
                if val and val.strip():
                    return val.strip()
    except (subprocess.CalledProcessError, ET.ParseError):
        pass
    return None


def classpath_for(library, repo, ref):
    jar_dir = ASSETS / 'work/jars/blind'
    if library == 'httpclient':
        core_ver = pom_httpcore_version(repo, ref)
        core_jar = jar_dir / f'httpcore-{core_ver}.jar' if core_ver else None
        if not core_jar or not core_jar.is_file():
            if core_ver and core_ver.startswith('4.0'):
                core_jar = jar_dir / 'httpcore-4.0.1.jar'
            elif core_ver and core_ver.startswith('4.3'):
                core_jar = jar_dir / 'httpcore-4.3.3.jar'
            else:
                core_jar = jar_dir / 'httpcore-4.4.16.jar'
        return [
            core_jar,
            jar_dir / 'commons-logging-1.2.jar',
            jar_dir / 'commons-codec-1.11.jar',
        ]
    if library == 'okhttp':
        return [
            jar_dir / 'okio-1.17.2.jar',
            jar_dir / 'conscrypt-openjdk-uber-2.0.0.jar',
            jar_dir / 'android-4.1.1.4.jar',
            jar_dir / 'jsr305-3.0.2.jar',
            jar_dir / 'animal-sniffer-annotations-1.17.jar',
        ]
    if library == 'httpclient5':
        core_ver = pom_httpcore_version(repo, ref) or '5.2'
        core_jar = jar_dir / f'httpcore5-{core_ver}.jar'
        h2_jar = jar_dir / f'httpcore5-h2-{core_ver}.jar'
        if not core_jar.is_file():
            core_jar = jar_dir / 'httpcore5-5.2.jar'
        if not h2_jar.is_file():
            h2_jar = jar_dir / 'httpcore5-h2-5.2.jar'
        jars = [
            core_jar,
            h2_jar,
            jar_dir / 'slf4j-api-1.7.36.jar',
            jar_dir / 'commons-codec-1.15.jar',
            jar_dir / 'conscrypt-openjdk-uber-2.5.2.jar',
            jar_dir / 'dec-0.1.2.jar',
        ]
        return [p for p in jars if p.is_file()]
    raise ValueError(f'Unsupported library: {library}')


def ensure_build(library, version, builds_root, force=False):
    repo = repo_for(library)
    ref = tag_for(library, version)
    cp = classpath_for(library, repo, ref)
    out_dir = builds_root / library / version
    jar = out_dir / f'{library}-{version}.jar'
    manifest = out_dir / f'{library}-{version}.manifest.json'
    if not force and jar.is_file() and manifest.is_file():
        return jar, manifest, cp
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        str(M1 / 'build_library_snapshot.py'),
        '--library', library,
        '--repo', str(repo),
        '--ref', ref,
        '--jdk', str(JDK),
        '--output', str(jar),
        '--manifest-output', str(manifest),
    ]
    for dep in cp:
        cmd.extend(['--classpath', str(dep)])
    subprocess.run(cmd, check=True)
    return jar, manifest, cp


def scope_of(library, *locations):
    prefixes = MAIN_PREFIXES[library]
    scopes = set()
    for loc in locations:
        path = (loc or {}).get('path')
        if not path:
            continue
        if any(path.startswith(prefix) for prefix in prefixes):
            scopes.add('main')
        elif '/src/test/java/' in path or path.startswith('src/test/java/'):
            scopes.add('test')
        else:
            scopes.add('other')
    if len(scopes) > 1:
        return 'mixed'
    return next(iter(scopes), 'unresolved')


def summarize_report(library, old_ver, new_ver, report_path):
    with gzip.open(report_path, 'rt', encoding='utf-8') as stream:
        report = json.load(stream)

    sides = ('old', 'new')
    main_files = 0
    test_files = 0
    other_files = 0
    for row in report['file_mappings']:
        sc = scope_of(library, {'path': row.get('old_path')}, {'path': row.get('new_path')})
        if sc == 'main':
            main_files += 1
        elif sc == 'test':
            test_files += 1
        else:
            other_files += 1

    # Production CODE change seed coverage
    annotation_nodes = {'MarkerAnnotation', 'SingleMemberAnnotation', 'NormalAnnotation'}
    structural_nodes = {'Block', 'TryStatement', 'SwitchCase', 'CatchClause', 'EmptyStatement'}
    modifier_or_type_nodes = {
        'Modifier', 'SimpleType', 'ParameterizedType', 'PrimitiveType', 'ArrayType', 'WildcardType',
    }
    seed_stats = {
        side: dict(
            eligible=0, located=0, located_lambda_synthetic=0, located_bytecode_invocation=0,
            unlocated=0, declaration_only=0, without_evidence=0,
            no_method=0, method_not_in_graph=0, in_method_graph_unlocated=0,
            unlocated_annotation=0, unlocated_structural=0,
            unlocated_modifier_or_type=0, unlocated_executable_residual=0,
        )
        for side in sides
    }
    for row in report['changes']:
        if row.get('scope') != 'CODE':
            continue
        old_loc, new_loc = row.get('old_location'), row.get('new_location')
        for side, loc, other in (('old', old_loc, new_loc), ('new', new_loc, old_loc)):
            if (row['kind'], side) in (('ADD', 'old'), ('DELETE', 'new')):
                continue
            sc = scope_of(library, loc if (loc or {}).get('path') else other)
            if sc != 'main':
                continue
            st = seed_stats[side]
            st['eligible'] += 1
            refs = row.get(side + '_jimple', [])
            ev = row.get(side + '_declaration_evidence', {})
            if refs:
                st['located'] += 1
                basis = row.get(side + '_jimple_basis')
                if basis == 'LAMBDA_SYNTHETIC':
                    st['located_lambda_synthetic'] += 1
                elif basis == 'BYTECODE_INVOCATION':
                    st['located_bytecode_invocation'] += 1
            else:
                st['unlocated'] += 1
                if ev.get('nodes'):
                    st['declaration_only'] += 1
                else:
                    st['without_evidence'] += 1
                    loc_d = loc or {}
                    if not loc_d.get('method_name'):
                        st['no_method'] += 1
                    else:
                        mid = f"{loc_d.get('binary_class_name')}#{loc_d.get('method_name')}{loc_d.get('method_descriptor')}"
                        if mid in report['graphs'][side].get('methods', {}):
                            st['in_method_graph_unlocated'] += 1
                            ast_type = row.get('ast_node_type')
                            role = row.get(side + '_source_role')
                            if ast_type in annotation_nodes:
                                st['unlocated_annotation'] += 1
                            elif role == 'STRUCTURAL_ONLY' or ast_type in structural_nodes:
                                st['unlocated_structural'] += 1
                            elif ast_type in modifier_or_type_nodes:
                                st['unlocated_modifier_or_type'] += 1
                            else:
                                st['unlocated_executable_residual'] += 1
                        else:
                            st['method_not_in_graph'] += 1

    # Statement mappings (main scope)
    stmt = dict(total=0, both_located=0, structural=0, executable_total=0, executable_both_located=0,
                executable_unlocated=0, bytecode_recovered=0, lambda_recovered=0)
    unmapped_examples = []
    for row in report['statement_mappings']:
        sc = scope_of(library, row.get('old_location'), row.get('new_location'))
        if sc != 'main':
            continue
        stmt['total'] += 1
        structural = all(row.get(side + '_source_role') == 'STRUCTURAL_ONLY' for side in sides)
        sizes = [len(row.get(side + '_jimple', [])) for side in sides]
        if structural:
            stmt['structural'] += 1
        else:
            stmt['executable_total'] += 1
        if all(sizes):
            stmt['both_located'] += 1
            if not structural:
                stmt['executable_both_located'] += 1
            if any(row.get(side + '_jimple_basis') == 'BYTECODE_INVOCATION' for side in sides):
                stmt['bytecode_recovered'] += 1
            if any(row.get(side + '_jimple_basis') == 'LAMBDA_SYNTHETIC' for side in sides):
                stmt['lambda_recovered'] += 1
        elif not structural:
            stmt['executable_unlocated'] += 1
            if len(unmapped_examples) < 10:
                unmapped_examples.append(dict(
                    old=row.get('old_location'),
                    new=row.get('new_location'),
                    old_role=row.get('old_source_role'),
                    new_role=row.get('new_source_role'),
                    old_n=sizes[0],
                    new_n=sizes[1],
                ))

    # Graph, slicing, exception edges, outer guards
    exc_kinds = {'CAUGHT_VALUE', 'EXCEPTION_RETURN', 'EXCEPTION_VALUE'}
    graph_stats = {}
    for side in sides:
        g = report['graphs'][side]
        methods = g.get('methods', {})
        nodes_list = g.get('nodes', [])
        total_nodes = len(nodes_list)
        node_by_id = {n['id']: n for n in nodes_list}
        pdg_edges = g.get('pdg_edges', [])
        exc_adj = defaultdict(list)
        in_adj = defaultdict(list)
        for e in pdg_edges:
            src, dst, kind = e[0], e[1], e[2]
            in_adj[dst].append(src)
            if kind in exc_kinds:
                exc_adj[dst].append(src)
        side_calls = [c for c in report['affected_calls'] if c['side'] == side.upper()]
        slice_sizes = []
        exc_edge_counts = []
        guard_anchors = 0
        total_guards = 0
        orphan_call_outcome = 0
        for call in side_calls:
            slice_nodes = call.get('backward_slice', [])
            node_set = set(slice_nodes)
            slice_sizes.append(len(slice_nodes))
            has_exc = False
            for nid in slice_nodes:
                if any(src in node_set for src in exc_adj.get(nid, ())):
                    has_exc = True
                    break
            exc_edge_counts.append(1 if has_exc else 0)
            guards = call.get('guards', [])
            gbp = call.get('guards_by_port') or {}
            if guards or any(v for v in gbp.values()):
                guard_anchors += 1
                total_guards += len(guards)
            # Check for orphan CALL_OUTCOME nodes (present in slice without any incoming edge in slice)
            for nid in slice_nodes:
                if node_by_id.get(nid, {}).get('kind') == 'CALL_OUTCOME':
                    if not any(src in node_set for src in in_adj.get(nid, ())):
                        orphan_call_outcome += 1
        avg_slice = round(sum(slice_sizes) / len(slice_sizes), 2) if slice_sizes else 0.0
        max_slice = max(slice_sizes) if slice_sizes else 0
        reduction = round((1.0 - avg_slice / total_nodes) * 100.0, 2) if total_nodes and slice_sizes else None
        graph_stats[side] = dict(
            status=g.get('status'),
            analyzed_methods=len(methods),
            total_pdg_nodes=total_nodes,
            affected_anchors=len(side_calls),
            avg_slice_nodes=avg_slice,
            max_slice_nodes=max_slice,
            slice_reduction_pct=reduction,
            anchors_with_exc_edges=sum(1 for x in exc_edge_counts if x > 0),
            anchors_with_guards=guard_anchors,
            avg_guards_per_guarded_anchor=round(total_guards / guard_anchors, 2) if guard_anchors else 0.0,
            orphan_call_outcome=orphan_call_outcome,
        )

    diag_counts = Counter(d.get('code') for d in report.get('diagnostics', []))
    return dict(
        library=library,
        old_version=old_ver,
        new_version=new_ver,
        status=report.get('status'),
        files=dict(main=main_files, test=test_files, other=other_files),
        code_seeds=seed_stats,
        statement_mappings=stmt,
        unmapped_executable_samples=unmapped_examples,
        graphs=graph_stats,
        diagnostics=dict(sorted(diag_counts.items())),
    )


def run_pair(library, old_ver, new_ver, out_root, depth=1, force_build=False, force_analysis=False):
    t0 = time.monotonic()
    builds_root = out_root / 'builds'
    pair_dir = out_root / 'pairs' / f'{library}_{old_ver}_to_{new_ver}'
    pair_dir.mkdir(parents=True, exist_ok=True)
    repo = repo_for(library)
    old_ref = tag_for(library, old_ver)
    new_ref = tag_for(library, new_ver)

    change_set_path = pair_dir / 'change_set.json'
    report_path = pair_dir / 'program_analysis.json.gz'

    if force_analysis or not report_path.is_file():
        try:
            old_jar, old_manifest, old_cp = ensure_build(library, old_ver, builds_root, force=force_build)
            new_jar, new_manifest, new_cp = ensure_build(library, new_ver, builds_root, force=force_build)
        except Exception as exc:
            return dict(library=library, old_version=old_ver, new_version=new_ver,
                        status='BUILD_FAILED', error=str(exc), elapsed_s=round(time.monotonic() - t0, 2))

        cs_cmd = [
            sys.executable, str(M1 / 'change_set.py'),
            '--repo', str(repo), '--old', old_ref, '--new', new_ref,
            '--old-jar', str(old_jar), '--new-jar', str(new_jar),
            '--old-manifest', str(old_manifest), '--new-manifest', str(new_manifest),
            '--output', str(change_set_path),
        ]
        for dep in old_cp:
            cs_cmd.extend(['--old-classpath', str(dep)])
        for dep in new_cp:
            cs_cmd.extend(['--new-classpath', str(dep)])

        an_cmd = [
            sys.executable, str(M1 / 'analyze_changes.py'),
            '--change-set', str(change_set_path),
            '--old-jar', str(old_jar), '--new-jar', str(new_jar),
            '--depth', str(depth),
            '--output', str(report_path),
        ]
        for dep in old_cp:
            an_cmd.extend(['--old-classpath', str(dep)])
        for dep in new_cp:
            an_cmd.extend(['--new-classpath', str(dep)])

        try:
            subprocess.run(cs_cmd, check=True)
            subprocess.run(an_cmd, check=True)
        except Exception as exc:
            return dict(library=library, old_version=old_ver, new_version=new_ver,
                        status='ANALYSIS_FAILED', error=str(exc), elapsed_s=round(time.monotonic() - t0, 2))

    summary = summarize_report(library, old_ver, new_ver, report_path)
    summary['elapsed_s'] = round(time.monotonic() - t0, 2)
    return summary


def load_dataset_pairs(zip_path):
    java_counts = Counter()
    kotlin_counts = Counter()
    coord_map = {
        'org.apache.httpcomponents:httpclient': 'httpclient',
        'org.apache.httpcomponents.client5:httpclient5': 'httpclient5',
        'com.squareup.okhttp3:okhttp': 'okhttp',
    }
    with zipfile.ZipFile(zip_path) as archive:
        raw = archive.read('http-upgrade-tasks-v0.6/executable-tasks.jsonl').decode('utf-8')
    for line in raw.splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        for dep in obj.get('dependency_updates', []):
            lib = coord_map.get(dep['coordinate'])
            if not lib:
                continue
            old_v, new_v = dep['old_version'], dep['new_version']
            if lib == 'okhttp' and (old_v.startswith('4.') or new_v.startswith('4.')):
                kotlin_counts[(lib, old_v, new_v)] += 1
            else:
                java_counts[(lib, old_v, new_v)] += 1
    return sorted(java_counts.items()), sorted(kotlin_counts.items())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pilot', action='store_true', help='Run the 4 pilot version pairs')
    parser.add_argument('--all-java', action='store_true', help='Run all 42 Java version pairs from dataset zip')
    parser.add_argument('--dataset', type=Path, default=ROOT.parent / 'http-upgrade-tasks-v0.6.zip')
    parser.add_argument('--output-root', type=Path, default=M1 / 'out/blind-eval')
    parser.add_argument('--depth', type=int, default=1)
    parser.add_argument('--workers', type=int, default=1)
    parser.add_argument('--force-build', action='store_true')
    parser.add_argument('--force-analysis', action='store_true')
    options = parser.parse_args()

    out_root = options.output_root.resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    kotlin_excluded = []
    task_counts = {}
    if options.all_java:
        java_items, kotlin_items = load_dataset_pairs(options.dataset.resolve(strict=True))
        pairs = [pair for pair, _ in java_items]
        task_counts = {pair: cnt for pair, cnt in java_items}
        kotlin_excluded = [
            dict(library=lib, old_version=ov, new_version=nv, tasks=cnt, reason='KOTLIN_OUT_OF_SCOPE')
            for (lib, ov, nv), cnt in kotlin_items
        ]
        summary_name = 'all-java-summary.json'
    else:
        pairs = PILOT_PAIRS
        summary_name = 'pilot-summary.json'

    if options.workers > 1:
        builds_root = out_root / 'builds'
        unique_versions = sorted({(lib, ver) for lib, ov, nv in pairs for ver in (ov, nv)})
        print(f'=== Pre-building {len(unique_versions)} unique versions ===', flush=True)
        for lib, ver in unique_versions:
            try:
                ensure_build(lib, ver, builds_root, force=options.force_build)
            except Exception as exc:
                print(f'    PREBUILD FAIL {lib} {ver}: {exc}', flush=True)

    results_by_pair = {}
    if options.workers > 1:
        with ThreadPoolExecutor(max_workers=options.workers) as pool:
            futs = {
                pool.submit(
                    run_pair, library, old_ver, new_ver, out_root,
                    options.depth, False, options.force_analysis
                ): (library, old_ver, new_ver)
                for library, old_ver, new_ver in pairs
            }
            done = 0
            for fut in as_completed(futs):
                pair = futs[fut]
                done += 1
                res = fut.result()
                if pair in task_counts:
                    res['dataset_tasks'] = task_counts[pair]
                results_by_pair[pair] = res
                lib, ov, nv = pair
                print(f"[{done}/{len(pairs)}] {lib} {ov} -> {nv}: status={res['status']} elapsed={res['elapsed_s']}s", flush=True)
        results = [results_by_pair[pair] for pair in pairs]
    else:
        results = []
        for idx, (library, old_ver, new_ver) in enumerate(pairs, 1):
            print(f'=== [{idx}/{len(pairs)}] Running {library} {old_ver} -> {new_ver} ===', flush=True)
            res = run_pair(library, old_ver, new_ver, out_root, depth=options.depth,
                           force_build=options.force_build, force_analysis=options.force_analysis)
            if (library, old_ver, new_ver) in task_counts:
                res['dataset_tasks'] = task_counts[(library, old_ver, new_ver)]
            results.append(res)
            print(f"    status={res['status']} elapsed={res['elapsed_s']}s", flush=True)

    payload = (
        dict(
            java_pairs=results,
            kotlin_excluded_pairs=kotlin_excluded,
            totals=dict(
                java_pairs=len(results),
                java_tasks=sum(task_counts.values()),
                kotlin_pairs=len(kotlin_excluded),
                kotlin_tasks=sum(x['tasks'] for x in kotlin_excluded),
            ),
        )
        if options.all_java
        else results
    )
    summary_path = out_root / summary_name
    summary_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(f'Wrote summary to {summary_path.relative_to(ROOT).as_posix() if summary_path.is_relative_to(ROOT) else summary_path.name}')


if __name__ == '__main__':
    main()
