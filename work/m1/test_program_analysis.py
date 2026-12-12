"""B's integration checks. Build the locked tools once before running this file."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from analyze_changes import M1, ROOT, locate, method_id
from change_set import OUT, digest
from dependence import Graph
from verify_b_evidence import ARCHIVE, REPORT, SAMPLES, historical_statistics, merge_statement_evidence, read_report, verify

FIX = M1 / 'fixtures'
JAVA = Path(
    os.environ.get('JAVA_HOME', Path(os.environ.get('RECOVERY_ASSETS', ROOT / '.assets')) / 'tools/jdk17')
)


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        OUT.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=OUT)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def compile(self, source, name, debug=True):
        out = self.tmp / (name + ' classes')
        out.mkdir()
        subprocess.run(
            [JAVA / 'bin/javac', '--release', '8', '-g' if debug else '-g:none', '-d', out, source], check=True
        )
        jar = self.tmp / (name + '.jar')
        with zipfile.ZipFile(jar, 'w') as archive:
            for f in out.rglob('*.class'):
                archive.write(f, f.relative_to(out))
        return jar

    def analyze(self, old, new, *args, expect=0):
        out = self.tmp / 'report.json'
        cmd = [
            sys.executable,
            M1 / 'analyze_changes.py',
            '--old-jar',
            old,
            '--new-jar',
            new,
            '--output',
            out,
            *args,
        ]
        p = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(expect, p.returncode, p.stderr)
        return json.loads(out.read_text(encoding='utf-8'))

    def test_a_fixture_overload_missing_side_and_evidence(self):
        base = FIX / 'change-set-minimal'
        jars = [self.compile(next((base / s).rglob('*.java')), s) for s in ('old', 'new')]
        r = self.analyze(*jars, '--change-set', base / 'change_set.json')
        self.assertEqual('PARTIAL', r['status'])
        c1, c2, c3, c4 = r['changes']
        self.assertFalse(c1['old_jimple'] or c2['new_jimple'] or c4['new_jimple'])
        for row, side in [(c1, 'new'), (c2, 'old'), (c3, 'old'), (c3, 'new'), (c4, 'old')]:
            loc = row[side + '_location']
            candidates = [r['graphs'][side]['nodes'][u] for u in row[side + '_jimple']]
            self.assertTrue(candidates)
            self.assertTrue(all((n['method'], n['line']) == (method_id(loc), loc['line']) for n in candidates))
        self.assertTrue(r['statement_mappings'][0]['old_jimple'])
        self.assertTrue(any(d.get('change_id') == 'c4' for d in r['diagnostics']))

    def test_history_verifier_rejects_invalid_mapping_and_slice(self):
        report = read_report(ARCHIVE / 'fix')
        sha = SAMPLES['fix'][0]
        mapping = next(row for row in report['statement_mappings'] if row['old_jimple'])
        candidate_ids = mapping['old_jimple']
        mapping['old_jimple'] = [-1]
        with self.assertRaisesRegex(ValueError, 'Jimple candidates'):
            verify(report, 'fix', 'old', sha)
        mapping['old_jimple'] = candidate_ids

        anchor = next(hit for hit in report['affected_calls'] if hit['side'] == 'OLD')
        anchor['backward_slice'].append(len(report['graphs']['old']['nodes']))
        with self.assertRaisesRegex(ValueError, 'invalid slice node'):
            verify(report, 'fix', 'old', sha)

    def test_verifier_rejects_premature_cutoff_summary(self):
        report = read_report(ARCHIVE / 'fix')
        graph = report['graphs']['old']
        summary_edges = {edge[0]: i for i, edge in enumerate(graph['pdg_edges'])
                         if edge[2] == 'DEPTH_CUTOFF_SUMMARY'}
        witness = next(path for hit in report['affected_calls']
                       if hit['side'] == 'OLD' and hit['anchor'] in summary_edges
                       for path in hit['forward_evidence'].values()
                       if path['seed'] == hit['anchor'] and not path['edges'])
        self.assertEqual(1, graph['max_call_depth'])
        witness['edges'] = [summary_edges[witness['seed']]]
        with self.assertRaisesRegex(ValueError, 'cutoff summary before depth limit'):
            verify(report, 'fix', 'old', SAMPLES['fix'][0])

    def test_displaced_call_used_as_change_seed(self):
        report = read_report(ARCHIVE / 'fix')
        exported = report['graphs']['new']
        mapping = next(row for row in report['statement_mappings']
                       if row.get('new_jimple_basis') == 'BYTECODE_INVOCATION'
                       and row['new_location']['method_name'] == 'getHeaders')
        graph = Graph({'methods': []}, self.fail)
        graph.nodes, graph.calls, graph.traps = exported['nodes'], exported['calls'], exported['traps']
        graph.methods = exported['methods']
        for node in graph.nodes:
            if 'unit_index' in node and node.get('line'):
                graph.lines[node['method'], node['line']].append(node['id'])
        change = dict(id='sample', kind='ADD', scope='CODE', new_location=mapping['new_location'],
                      new_source_invocation=mapping['new_source_invocation'])
        rows = dict(changes=[change], statement_mappings=[])
        seeds = locate(rows, 'new', graph, self.fail)
        self.assertEqual('BYTECODE_INVOCATION', change['new_jimple_basis'])
        self.assertEqual(mapping['new_jimple'], seeds['sample'])

        wrong_target = dict(id='other', kind='ADD', scope='CODE', new_location=mapping['new_location'],
                            new_source_invocation=dict(mapping['new_source_invocation'],
                                                       target='example.Other#newBuilder()V'))
        diagnostics = []
        seeds = locate(dict(changes=[wrong_target], statement_mappings=[]), 'new', graph,
                       lambda code, **details: diagnostics.append(code))
        self.assertNotIn('other', seeds)
        self.assertIn('SOURCE_LINE_UNMAPPED', diagnostics)

    def test_if_header_candidates_and_change_seeds(self):
        for sample, canceled_line, retry_line in [('fix', 233, 357), ('introduce', 279, 353)]:
            report = read_report(ARCHIVE / sample)
            graph = report['graphs']['new']
            nodes = graph['nodes']
            row = next(r for r in report['statement_mappings']
                       if r['new_location']['method_name'] == 'getResponse'
                       and r['new_location']['line'] == canceled_line)
            loc = row['new_location']
            raw, refined = row['new_raw_jimple'], row['new_jimple']
            self.assertEqual('IF_HEADER', row['new_source_role'])
            self.assertEqual((5, 3), (len(raw), len(refined)))
            self.assertTrue(all(nodes[u]['text'].endswith(' := @caughtexception')
                                for u in set(raw) - set(refined)))
            self.assertTrue(any(nodes[u]['kind'] == 'GUARD' for u in refined))

            # Feed the same location to B as a code change, with and without an A hint.
            g = Graph({'methods': []}, self.fail)
            g.nodes, g.traps = nodes, graph['traps']
            g.lines[method_id(loc), canceled_line] = raw
            hinted = dict(id='a', kind='ADD', scope='CODE', new_location=loc, new_source_role='IF_HEADER')
            legacy = dict(id='b', kind='ADD', scope='CODE', new_location=loc)
            seeds = locate(dict(changes=[hinted, legacy], statement_mappings=[]), 'new', g, self.fail)
            self.assertEqual({'a': refined, 'b': raw}, dict(seeds))
            self.assertNotIn('new_raw_jimple', legacy)

            retry = next(r for r in report['statement_mappings']
                         if r['new_location']['method_name'] == 'recover'
                         and r['new_location']['line'] == retry_line
                         and 'HttpEngine' in r['new_location']['binary_class_name'])
            kinds = {nodes[u]['kind'] for u in retry['new_jimple']}
            self.assertTrue({'GUARD', 'CALL'} <= kinds)
            self.assertTrue(any(nodes[u].get('reads') for u in retry['new_jimple']))

    def test_close_guard_ports_and_invalid_partition(self):
        report = read_report(ARCHIVE / 'fix')
        nodes = report['graphs']['new']['nodes']
        hit = next(a for a in report['affected_calls'] if a['side'] == 'NEW'
                   and nodes[a['anchor']].get('line') == 361 and 'c28' in a['change_ids']
                   and 'close()' in nodes[a['anchor']].get('text', ''))
        site, outcome = (set(hit['guards_by_port'][p]) for p in ('site', 'outcome'))
        self.assertEqual(set(hit['guards']), site | outcome)
        self.assertEqual([357], [nodes[u]['line'] for u in hit['direct_control_guards']])
        self.assertTrue(set(hit['direct_control_guards']) <= site)
        self.assertEqual({418, 421, 425}, {nodes[u]['line'] for u in outcome - site})
        hit['guards_by_port']['site'] = sorted(outcome)
        with self.assertRaisesRegex(ValueError, 'incorrect guards by port'):
            verify(report, 'fix', 'new', SAMPLES['fix'][1])

    def test_history_statistics_count_production_locations_and_both_sides_of_pairs(self):
        report = read_report(ARCHIVE / 'fix')
        stats = historical_statistics(report)
        self.assertEqual(12, stats['change_location_sides']['new']['main']['eligible'])
        self.assertEqual(11, stats['change_location_sides']['new']['test']['eligible'])
        self.assertEqual(1865, stats['diagnostics']['test_related'])
        pair = next(row for row in report['statement_mappings'] if row['old_jimple'] and row['new_jimple'])
        baseline_pairs = stats['statement_pairs']['main']
        pair['old_jimple'] = []
        pairs = historical_statistics(report)['statement_pairs']['main']
        self.assertEqual(785, pairs['total'])
        self.assertEqual(baseline_pairs['both_located'] - 1, pairs['both_located'])
        self.assertEqual(baseline_pairs['unlocated'] + 1, pairs['unlocated'])
        self.assertEqual(pairs['both_located'], pairs['both_single'] + pairs['multiple'])
        self.assertEqual(baseline_pairs['total'], baseline_pairs['structural'] + baseline_pairs['executable_total'])
        self.assertEqual(baseline_pairs['executable_total'],
                         baseline_pairs['executable_both_located'] + baseline_pairs['executable_unlocated'])
        self.assertEqual(34, baseline_pairs['structural'])
        self.assertEqual(748, baseline_pairs['executable_both_located'])
        self.assertEqual(751, baseline_pairs['executable_total'])

        evidence = json.loads((ROOT / 'docs/evidence/m1/statement-evidence.json').read_text(encoding='utf-8'))
        merge_statement_evidence(stats, 'fix', ARCHIVE / 'fix' / REPORT, evidence, mode='archive')
        self.assertEqual(748, baseline_pairs['jimple_locatable_total'])
        self.assertEqual(748, baseline_pairs['jimple_locatable_both_located'])
        self.assertEqual(0, baseline_pairs['unexplained_unlocated'])
        self.assertEqual({'folded_boolean': 1, 'finally_inlined_continue': 2},
                         baseline_pairs['compiler_or_ir_non_direct'])
        tampered = json.loads(json.dumps(evidence))
        tampered['samples']['fix']['coverage_tiers']['compiler_or_ir_non_direct']['folded_boolean'] = 0
        tampered['samples']['fix']['coverage_tiers']['unexplained_unlocated'] = 1
        tampered['samples']['fix']['coverage_tiers']['jimple_locatable_total'] = 749
        with self.assertRaisesRegex(ValueError, 'unexplained unlocated'):
            merge_statement_evidence(historical_statistics(read_report(ARCHIVE / 'fix')),
                                     'fix', ARCHIVE / 'fix' / REPORT, tampered, mode='archive')

    def test_history_recovers_displaced_call_and_bound_local_definitions(self):
        fix = read_report(ARCHIVE / 'fix')
        pair = next(row for row in fix['statement_mappings']
                    if row['new_location']['method_name'] == 'getHeaders' and row['new_location']['line'] == 165)
        for side in ('old', 'new'):
            self.assertEqual('BYTECODE_INVOCATION', pair[side + '_jimple_basis'])
            [ref] = pair[side + '_jimple']
            node = fix['graphs'][side]['nodes'][ref]
            self.assertEqual((165, 166), (node['bytecode_call_line'], node['line']))
            self.assertIn('newBuilder()', node['text'])

        introduced = read_report(ARCHIVE / 'introduce')
        rows = [row for row in introduced['changes']
                if row.get('new_declaration_evidence', {}).get('basis') == 'LOCAL_DEFINITION'
                and row['declaration_targets']['new']['name'] == 'selectedRoute']
        self.assertEqual(2, len(rows))
        for row in rows:
            nodes = [introduced['graphs']['new']['nodes'][ref] for ref in row['new_declaration_evidence']['nodes']]
            self.assertEqual([160, 164], [node['line'] for node in nodes])
            self.assertEqual(1, len({node['local_definition'] for node in nodes}))

    def test_local_declaration_name_and_mapped_initializer_seed_only_bound_writes(self):
        source = """class C {
  Object first() { return this; }
  Object second() { return this; }
  Object choose(boolean flag) {
    Object value;
    if (flag) {
      value = first();
    } else {
      value = second();
    }
    return value;
  }
  Object renamed() {
    Object before;
    before = first();
    return before;
  }
  Object mixed(boolean flag) {
    Object other;
    if (flag) other = first();
    else other = null;
    return other;
  }
}
"""
        updated = source.replace('Object value;', 'Object value = null;').replace(
            'before', 'after').replace('other', 'mixedValue')
        paths, jars = [], []
        for side, text in [('old', source), ('new', updated)]:
            folder = self.tmp / side
            folder.mkdir()
            path = folder / 'C.java'
            path.write_text(text, encoding='utf-8')
            paths.append(folder)
            jars.append(self.compile(path, side))
        report = self.analyze(*jars, '--old', paths[0], '--new', paths[1], '--depth', '0')
        from verify_b_evidence import verify_locations
        for side in ('old', 'new'):
            nodes = report['graphs'][side]['nodes']
            verify_locations(report, side, nodes)
            edits = {row[side + '_location']['line']: row for row in report['changes']
                     if row.get(side + '_location')}
            self.assertEqual('GUMTREE_MAPPED_STATEMENT_EDIT', edits[5]['match_basis'])
            self.assertTrue(edits[5]['declaration_targets']['new']['null_initializer'])
            for line in (15, 16, 20, 22):
                self.assertNotIn(side, edits[line].get('declaration_targets', {}))
            expected = {5: [7, 9], 14: [15], 19: [20, 21]}
            for line, writes in expected.items():
                edit = edits[line]
                evidence = edit[side + '_declaration_evidence']
                self.assertEqual('LOCAL_DEFINITION', evidence['basis'])
                self.assertEqual(writes, [nodes[u]['line'] for u in evidence['nodes']])
                self.assertEqual(1, len({nodes[u]['local_definition'] for u in evidence['nodes']}))
                for site in evidence['nodes']:
                    if nodes[site].get('null_constant'):
                        self.assertEqual(21, nodes[site]['line'])
                        continue
                    self.assertTrue(any(h['anchor'] == site and h['side'] == side.upper()
                                        and edit['id'] in h['change_ids'] for h in report['affected_calls']))

    def test_constructor_copies_and_literal_writes(self):
        source = """class C {
  String choose(boolean flag) {
    String result;
    if (flag) {
      result = new String(
          "abc");
    } else {
      result = new String();
    }
    if (result.isEmpty()) {
      result = "/";
    }
    return result;
  }
}
"""
        paths, jars = [], []
        for side, name in [('old', 'before'), ('new', 'after')]:
            folder = self.tmp / side
            folder.mkdir()
            path = folder / 'C.java'
            path.write_text(source.replace('result', name), encoding='utf-8')
            paths.append(folder)
            jars.append(self.compile(path, side))
        report = self.analyze(*jars, '--old', paths[0], '--new', paths[1], '--depth', '0')
        from verify_b_evidence import verify_locations
        for side in ('old', 'new'):
            nodes = report['graphs'][side]['nodes']
            verify_locations(report, side, nodes)
            row = next(r for r in report['changes'] if (r[side + '_location'] or {}).get('line') == 3)
            writes = [nodes[u] for u in row[side + '_declaration_evidence']['nodes']]
            self.assertEqual([5, 8, None], [n.get('allocation_line') for n in writes])
            self.assertEqual(['java.lang.String#<init>(Ljava/lang/String;)V', 'java.lang.String#<init>()V'],
                             [n['constructor'] for n in writes[:2]])
            self.assertEqual('/', writes[-1]['string_constant'])
            self.assertEqual(1, len({n['local_definition'] for n in writes}))

    def test_local_evidence_requires_complete_unambiguous_writes(self):
        from analyze_changes import local_definition_candidates
        call = dict(line=1, invoke='C#get()Ljava/lang/String;')
        literal = dict(line=2, string='')
        nodes = [dict(id=1, line=1, local_definition='a'),
                 dict(id=2, line=2, local_definition='b', string_constant='')]

        def resolve(*definitions):
            return local_definition_candidates(dict(definitions=definitions), nodes, {1: call['invoke']})

        self.assertEqual([], resolve(literal))
        self.assertEqual([], resolve(call, literal))
        nodes.append(dict(nodes[1], id=3, local_definition='a'))
        self.assertEqual([1, 3], resolve(call, literal))
        self.assertEqual([], resolve(call, dict(line=2, null=True)))
        self.assertEqual([], resolve(call, literal, literal))
        nodes.append(dict(nodes[-1], id=4))
        self.assertEqual([], resolve(call, literal))

    def test_declarations_use_exact_method_and_field_evidence(self):
        old, new = self.tmp / 'old', self.tmp / 'new'
        jars = []
        for folder, body in ((old, ''), (new, '  int value;\n  int unused;\n'
                                               '  int read(int x) {\n    value = x;\n    return value;\n  }\n')):
            folder.mkdir()
            path = folder / 'C.java'
            path.write_text('public class C {\n' + body + '}\n', encoding='utf-8')
            jars.append(self.compile(path, folder.name))
        result = self.analyze(*jars, '--old', old, '--new', new)
        rows = {row['new_location']['line']: row for row in result['changes']
                if row.get('declaration_targets', {}).get('new') and row['new_location']}
        nodes = result['graphs']['new']['nodes']
        hits = rows[2]['new_declaration_evidence']['nodes']
        self.assertTrue(hits)
        self.assertTrue(all('<C: int value>' in nodes[i].get('reads', []) + nodes[i].get('writes', []) for i in hits))
        self.assertEqual([], rows[3]['new_declaration_evidence']['nodes'])
        self.assertTrue(any(d['code'] == 'FIELD_ACCESS_UNMAPPED' and d.get('change_id') == rows[3]['id']
                            for d in result['diagnostics']))
        [entry] = rows[4]['new_declaration_evidence']['nodes']
        self.assertEqual(('ENTRY', 'C#read(I)I'), (nodes[entry]['kind'], nodes[entry]['method']))
        self.assertFalse(rows[4]['new_jimple'])

    def test_parameter_addition_and_deletion_use_formal_index(self):
        old, new = self.tmp / 'old', self.tmp / 'new'
        jars = []
        original = ('public class C {\n  public int f(long seed, int value) {\n'
                    '    return value + (int) seed;\n  }\n}\n')
        for folder, content in ((old, original), (new, original.replace('int value', 'boolean enabled, int value'))):
            folder.mkdir()
            source = folder / 'C.java'
            source.write_text(content, encoding='utf-8')
            jars.append(self.compile(source, folder.name))
        for kind, first, second, inputs, side, other in (
            ('ADD', old, new, jars, 'new', 'old'), ('DELETE', new, old, jars[::-1], 'old', 'new')
        ):
            with self.subTest(kind=kind):
                result = self.analyze(*inputs, '--old', first, '--new', second)
                edits = [row for row in result['changes'] if 'parameter_indices' in row]
                self.assertEqual(1, len(edits))
                edit = edits[0]
                self.assertEqual(kind, edit['kind'])
                self.assertIsNone(edit[other + '_location'])
                self.assertEqual({side + '_index': 1, other + '_index': None}, edit['parameter_indices'])
                nodes = result['graphs'][side]['nodes']
                [matched] = edit[side + '_jimple']
                self.assertEqual(('C#f(JZI)I', 1), (nodes[matched]['method'], nodes[matched]['formal']))

    def test_real_a_to_b_outer_guard_exception_and_context(self):
        base = FIX / 'b-guard'
        source = (base / 'Retry.java').read_text()
        paths, jars = [], []
        for side, delta in [('old', '1'), ('new', '2')]:
            folder = self.tmp / side
            folder.mkdir()
            f = folder / 'Retry.java'
            f.write_text(source.replace('n + 1', 'n + ' + delta), encoding='utf-8')
            paths.append(folder)
            jars.append(self.compile(f, side))
        r = self.analyze(
            *jars,
            '--old',
            paths[0],
            '--new',
            paths[1],
            '--old-hooks',
            base / 'retry.hooks',
            '--new-hooks',
            base / 'retry.hooks'
        )
        for side in ('old', 'new'):
            rows = r['statement_mappings']
            self.assertTrue(any(row[side + '_location']['line'] == 9 and row.get(side + '_source_role') == 'IF_HEADER'
                                for row in rows))
            inline = [row for row in rows if row[side + '_location']['line'] == 21]
            self.assertTrue(inline)
            self.assertTrue(all(side + '_source_role' not in row for row in inline))
            graph = r['graphs'][side]
            ns = graph['nodes']
            site = next(c['site'] for c in graph['calls'] if '#send(' in c['declared'])
            other = next(c['site'] for c in graph['calls'] if '#fallback(' in c['declared'])
            hits = {a['anchor']: a for a in r['affected_calls'] if a['side'] == side.upper()}
            self.assertNotIn(other, hits)
            hit = hits[site]
            self.assertIn(9, [ns[u].get('line') for u in hit['guards']])
            guard = next(u for u in hit['guards'] if ns[u].get('line') == 9)
            self.assertEqual({'TRUE', 'FALSE'}, {label for u, _, label in graph['branches'] if u == guard})
            self.assertTrue(any(e[2] == 'EXCEPTION' for e in graph['cfg_edges']))
            self.assertTrue(any(e[2] == 'CAUGHT_VALUE' for e in graph['pdg_edges']))
            self.assertTrue(any(a['kind'] == 'EXCEPTION_EXIT' and a['id'] in hits for a in ns))
            self.assertTrue(any(e[2] == 'ACTUAL_FORMAL' for e in graph['pdg_edges']))
            w = next(iter(hit['forward_evidence'].values()))
            current = w['seed']
            kinds = []
            for idx in w['edges']:
                edge = graph['pdg_edges'][idx]
                self.assertEqual(current, edge[0])
                current = edge[1]
                kinds.append(edge[2])
            self.assertEqual(site, current)
            self.assertIn('RETURN', kinds)
            self.assertIn('DATA_LOCAL', kinds)
            self.assertTrue(
                any(
                    s['stage'] == 'SEND_REQ' and site in s['affected_anchors']
                    for s in r['stage_candidates']
                    if s['side'] == side.upper()
                )
            )
        self.assertTrue(any(s['status'] == 'NO_CORRESPONDENCE' for s in r['stage_comparison']))

    def test_wrong_artifact_and_no_line_table(self):
        base = FIX / 'change-set-minimal'
        old = self.compile(next((base / 'old').rglob('*.java')), 'old')
        new = self.compile(next((base / 'new').rglob('*.java')), 'new', False)
        raw = json.loads((base / 'change_set.json').read_text())
        for side, jar in [('old', old), ('new', new)]:
            raw[side + '_version']['jar_sha256'] = digest(jar)
        raw['changes'].append(
            dict(
                id='comment',
                kind='ADD',
                scope='COMMENT',
                old_location=None,
                new_location=raw['changes'][0]['new_location'],
            )
        )
        path = self.tmp / 'input.json'
        path.write_text(json.dumps(raw))
        r = self.analyze(new, new, '--change-set', path, '--depth', '0')
        self.assertEqual('FAILED', r['graphs']['old']['status'])
        self.assertEqual('PARTIAL', r['graphs']['new']['status'])
        self.assertTrue(
            {'ARTIFACT_HASH_MISMATCH', 'SOURCE_LINE_UNMAPPED'} <= {d['code'] for d in r['diagnostics']}
        )
        self.assertFalse(r['changes'][-1]['new_jimple'])
        self.assertFalse(r['affected_calls'])
        r = self.analyze(new, old, '--change-set', path, expect=1)
        self.assertEqual('FAILED', r['status'])

    def test_field_write_reaches_callee_read(self):
        old = 'final class Box {\n int value;\n int run(int n) {\n  value = n + 1;\n  return read();\n }\n int read() { return use(value); }\n int use(int n) { return n; }\n}\n'
        paths, jars = [], []
        for side, source in [('old', old), ('new', old.replace('n + 1', 'n + 2'))]:
            folder = self.tmp / side
            folder.mkdir()
            path = folder / 'Box.java'
            path.write_text(source)
            paths.append(folder)
            jars.append(self.compile(path, side))
        r = self.analyze(*jars, '--old', paths[0], '--new', paths[1])
        for side in ('old', 'new'):
            graph = r['graphs'][side]
            target = next(c['site'] for c in graph['calls'] if c['declared'] == 'Box#use(I)I')
            hit = next(a for a in r['affected_calls'] if a['side'] == side.upper() and a['anchor'] == target)
            self.assertTrue(
                any(
                    graph['pdg_edges'][i][2] == 'HEAP_IN'
                    for path in hit['forward_evidence'].values()
                    for i in path['edges']
                )
            )

    def test_complete_empty_scope_from_verified_commits(self):
        repo = self.tmp / 'history'
        repo.mkdir()

        def git(*args):
            return subprocess.check_output(['git', '-C', repo, *args], text=True).strip()

        git('init', '-q')
        git('config', 'user.name', 'M1 fixture')
        git('config', 'user.email', 'm1@example.invalid')
        ids, jars, manifests = [], [], []
        source = repo / 'Leaf.java'
        rules = self.tmp / 'leaf.hooks'
        rules.write_text('LEAF|enter|Leaf|score|(I)I\n')
        for side, value in [('old', 1), ('new', 2)]:
            source.write_text('interface Leaf {\n static int score(int n) {\n  return n + %d;\n }\n}\n' % value)
            git('add', 'Leaf.java')
            git('commit', '-qm', side)
            commit = git('rev-parse', 'HEAD')
            jar = self.compile(source, side)
            manifest = self.tmp / (side + '.manifest.json')
            manifest.write_text(
                json.dumps(
                    dict(
                        commit_sha=commit,
                        jar_sha256=digest(jar),
                        jdk=subprocess.check_output([JAVA / 'bin/javac', '-version'], text=True).strip(),
                        build_source='test fixture: javac --release 8 -g; package generated Leaf.class',
                        adaptation=[],
                    )
                )
            )
            ids.append(commit)
            jars.append(jar)
            manifests.append(manifest)
        r = self.analyze(
            *jars,
            '--repo',
            repo,
            '--old',
            ids[0],
            '--new',
            ids[1],
            '--old-manifest',
            manifests[0],
            '--new-manifest',
            manifests[1],
            '--old-hooks',
            rules,
            '--new-hooks',
            rules
        )
        self.assertEqual('OK', r['status'], r['diagnostics'])
        self.assertTrue(r['changes'] and all(c['old_jimple'] and c['new_jimple'] for c in r['changes']))
        self.assertEqual([], r['affected_calls'])

    def test_matching_call_site_and_depth(self):
        g = Graph({'methods': []}, lambda *args, **kwargs: None)
        g.edge(0, 1, 'CALL_ENTER', 0)
        g.edge(1, 2, 'DATA_LOCAL')
        g.edge(2, 3, 'RETURN', 0)
        g.edge(2, 4, 'RETURN', 9)
        self.assertEqual({0, 1, 2, 3}, set(g.walk([0], 1)[0]))
        self.assertEqual({0, 1, 2, 3}, set(g.walk([3], 1, True)[0]))
        first, _, cuts, used = g.walk([0], 0)
        self.assertEqual(({0}, [0], 0), (set(first), cuts, used))

    def test_depth_cutoff_retains_direct_call_site_and_guards(self):
        source = (
            'final class Chain {\n'
            '  private int helper(int x) {\n'
            '    if (x < 0) throw new IllegalStateException();\n'
            '    return x;\n'
            '  }\n'
            '  private void sink(int v) {}\n'
            '  private void middle(int v) {\n'
            '    int adjusted = v + 1;\n'
            '    sink(adjusted);\n'
            '  }\n'
            '  void entry(boolean allow, int x) {\n'
            '    int value = 0;\n'
            '    if (allow) {\n'
            '      try {\n'
            '        value = helper(x);\n'
            '      } catch (IllegalStateException e) {\n'
            '        middle(value);\n'
            '      }\n'
            '    }\n'
            '  }\n'
            '}\n'
        )
        paths, jars = [], []
        for side, delta in [('old', '1'), ('new', '2')]:
            folder = self.tmp / side
            folder.mkdir()
            path = folder / 'Chain.java'
            path.write_text(source.replace('v + 1', 'v + ' + delta), encoding='utf-8')
            paths.append(folder)
            jars.append(self.compile(path, side))
        r = self.analyze(*jars, '--old', paths[0], '--new', paths[1], '--depth', '1')
        graph = r['graphs']['new']
        nodes = graph['nodes']
        sink_site = next(c['site'] for c in graph['calls'] if c['declared'] == 'Chain#sink(I)V')
        helper_call = next(c for c in graph['calls'] if c['declared'] == 'Chain#helper(I)I')
        hit = next(a for a in r['affected_calls'] if a['side'] == 'NEW' and a['anchor'] == sink_site)
        sliced = set(hit['backward_slice'])
        self.assertIn(helper_call['outcome'], sliced)
        self.assertIn(helper_call['site'], sliced)
        self.assertIn(13, [nodes[u].get('line') for u in hit['guards']])
        self.assertTrue(any(d['code'] == 'DEPTH_LIMIT' and d.get('anchor') == sink_site
                            and helper_call['site'] in d.get('sites', [])
                            for d in r['diagnostics']))

    def test_multiline_change_recovers_displaced_invocation(self):
        old_src = (
            'final class Builder {\n'
            '  static Builder start() { return new Builder(); }\n'
            '  Builder add(int x) { return this; }\n'
            '  void finish() {}\n'
            '  void run(int x) {\n'
            '    int y = x;\n'
            '  }\n'
            '}\n'
        )
        new_src = (
            'final class Builder {\n'
            '  static Builder start() { return new Builder(); }\n'
            '  Builder add(int x) { return this; }\n'
            '  void finish() {}\n'
            '  void run(int x) {\n'
            '    start()\n'
            '        .add(x)\n'
            '        .finish();\n'
            '  }\n'
            '}\n'
        )
        paths, jars = [], []
        for side, text in [('old', old_src), ('new', new_src)]:
            folder = self.tmp / side
            folder.mkdir()
            path = folder / 'Builder.java'
            path.write_text(text, encoding='utf-8')
            paths.append(folder)
            jars.append(self.compile(path, side))
        r = self.analyze(*jars, '--old', paths[0], '--new', paths[1], '--depth', '0')
        graph = r['graphs']['new']
        nodes = graph['nodes']
        added = next(row for row in r['changes']
                     if row['kind'] == 'ADD' and row['new_location'] and row['new_location']['line'] == 6)
        self.assertTrue(added['new_jimple'])
        self.assertTrue(any('start()' in nodes[u]['text'] for u in added['new_jimple']))
        self.assertTrue(any(a['side'] == 'NEW' and 'finish()' in nodes[a['anchor']]['text']
                            for a in r['affected_calls']))

    def test_ambiguous_lambda_needs_unique_signature_and_cannot_widen(self):
        graph = Graph({'methods': []}, lambda *args, **kwargs: None)
        for i, target in enumerate(('C#use(I)V', 'C#use(Z)V')):
            method = f'C#lambda$run${i}()V'
            site = graph.node(method, 'CALL', line=8, unit_index=0)
            graph.lines[method, 8].append(site)
            graph.calls.append(dict(site=site, declared=target))
        loc = dict(binary_class_name='C', method_name='run', method_descriptor='()V', line=8)
        row = dict(id='c1', kind='ADD', scope='CODE', new_location=loc, new_in_lambda=True,
                   new_enclosing_statement=dict(start_line=7, end_line=9),
                   new_source_invocation=dict(end_line=8, target='C#use(Z)V'))
        report = dict(changes=[row], statement_mappings=[])
        self.assertEqual([1], locate(report, 'new', graph, lambda *a, **kw: None)['c1'])
        graph.calls[0]['declared'] = 'C#use(Z)V'
        row.pop('new_jimple_basis')
        self.assertFalse(locate(report, 'new', graph, lambda *a, **kw: None))
        self.assertEqual([], row['new_jimple'])

    def test_indirect_jump_and_folded_null_seeds(self):
        source = """class Flow {
  int consume(Object x) { return x == null ? 0 : 1; }
  int read() {
    final Object value = null;
    return consume(value);
  }
  Object fetch() throws Exception { return new Object(); }
  void handle() {
    Object result = null;
    try {
      result = fetch();
    } catch (Exception ex) {
      if (result != null) consume(result);
    }
  }
  int loop(int n) {
    while (n-- > 0) {
      if (n != 3) {
        consume(this);
      } else {
        break;
      }
      if (n != 2) {
        consume(this);
      } else {
        continue;
      }
      consume(this);
    }
    return n;
  }
}
"""
        paths, jars = [], []
        for side, filename, text in [('old', 'Empty.java', 'class Empty {}'), ('new', 'Flow.java', source)]:
            folder = self.tmp / side
            folder.mkdir()
            path = folder / filename
            path.write_text(text, encoding='utf-8')
            paths.append(folder)
            jars.append(self.compile(path, side))
        report = self.analyze(*jars, '--old', paths[0], '--new', paths[1], '--depth', '0')
        from verify_b_evidence import verify_locations
        nodes = report['graphs']['new']['nodes']
        verify_locations(report, 'new', nodes)
        rows = {r['new_location']['line']: r for r in report['changes'] if r.get('new_seed_hint')}
        for line, basis, target in [(4, 'NULL_ARGUMENT', 5), (9, 'NULL_GUARD', 13),
                                    (21, 'JUMP_GUARD', 18), (26, 'JUMP_GUARD', 23)]:
            row = rows[line]
            self.assertEqual(basis, row.get('new_jimple_basis'), row)
            self.assertEqual([target], [nodes[u]['line'] for u in row['new_jimple']])
        self.assertTrue(any(rows[4]['id'] in hit['change_ids'] and hit['anchor'] == rows[4]['new_jimple'][0]
                            for hit in report['affected_calls']))

    def test_constructor_edit_does_not_seed_sibling_arguments(self):
        source = """class Base {
  Base(Object... args) {}
}
class Item {}
class Worker extends Base {
  Worker() {
    super(new Object(),
          new Item(),
          new String());
  }
}
"""
        paths, jars = [], []
        for side, text in [('old', source), ('new', source.replace('new Item()', 'new Item() { int x; }'))]:
            folder = self.tmp / side
            folder.mkdir()
            path = folder / 'Worker.java'
            path.write_text(text, encoding='utf-8')
            paths.append(folder)
            jars.append(self.compile(path, side))
        report = self.analyze(*jars, '--old', paths[0], '--new', paths[1], '--depth', '0')
        row = next(r for r in report['changes'] if r['ast_node_type'] == 'AnonymousClassDeclaration')
        self.assertEqual('CONSTRUCTOR_CALL', row.get('old_jimple_basis'), row)
        graph = report['graphs']['old']
        calls = {c['site']: c['declared'] for c in graph['calls']}
        self.assertEqual(['Item#<init>()V'], [calls[u] for u in row['old_jimple']])
        self.assertTrue(any(h['anchor'] == row['old_jimple'][0] and h['side'] == 'OLD'
                            and row['id'] in h['change_ids'] for h in report['affected_calls']))

    def test_side_specific_constructor_requires_unique_target(self):
        from seed_evidence import SeedEvidence
        nodes = [dict(id=i, line=10, kind='CALL') for i in range(3)]
        evidence = SeedEvidence(nodes, [], [])
        calls = {0: 'C#<init>(I)V', 1: 'C#<init>()V', 2: 'Host$2#<init>(LHost;)V'}
        row = dict(ast_node_type='AnonymousClassDeclaration',
                   old_location=dict(line=11, binary_class_name='Host'),
                   old_enclosing_statement=dict(start_line=10, end_line=13),
                   old_seed_hint=dict(basis='CONSTRUCTOR_CALL', target='C#<init>()V'))
        self.assertEqual([1], evidence.resolve(row, 'old', nodes, calls))
        calls[0] = calls[1]
        self.assertEqual([], evidence.resolve(row, 'old', nodes, calls))
        row['old_seed_hint'] = dict(basis='ANONYMOUS_CREATION', owner='Host$2')
        self.assertEqual([2], evidence.resolve(row, 'old', nodes, calls))
        row['old_seed_hint']['owner'] = 'Other$2'
        self.assertEqual([], evidence.resolve(row, 'old', nodes, calls))

    def test_jump_requires_cfg_evidence(self):
        from seed_evidence import SeedEvidence
        nodes = [dict(id=0, line=3, kind='GUARD'), dict(id=1, line=5), dict(id=2, line=7)]
        hint = dict(basis='JUMP_GUARD', jump='BREAK', start_line=3, end_line=3, scope_start=2, scope_end=6)
        row = dict(old_seed_hint=hint, old_location=dict(line=4))
        graph = SeedEvidence(nodes, [(0, 1, 'TRUE'), (0, 2, 'FALSE')], [])
        self.assertEqual([0], graph.resolve(row, 'old', nodes, {}))
        hint['scope_end'] = 7
        self.assertEqual([], graph.resolve(row, 'old', nodes, {}))
        hint['jump'] = 'CONTINUE'
        self.assertEqual([], graph.resolve(row, 'old', nodes, {}))
        # Only the opposite arm, via line 5 after the jump, returns to the header.
        nodes.append(dict(id=3, line=2))
        graph = SeedEvidence(nodes, [(0, 1, 'TRUE'), (0, 2, 'FALSE')], [(1, 3, 'BRANCH')])
        self.assertEqual([], graph.resolve(row, 'old', nodes, {}))

    def test_statement_range_and_nested_lambda_seeds(self):
        source = """final class Worker {
  void send(int x, int y, int z) {}
  int value() { return 1; }
  void install(Runnable task) {}
  void run() {
    send(1,
         2,
         3 - 3);
    install(() -> {
      // insert
    });
  }
  static final Integer LIMIT = Integer.valueOf(
      42);
}
"""
        updated = source.replace("42);", "43);").replace("         2,", "         5,").replace(
            "// insert", """@SuppressWarnings("unused")
      int n = value();
      install(() -> value());""")
        paths, jars = [], []
        for side, text in [('old', source), ('new', updated)]:
            folder = self.tmp / side
            folder.mkdir()
            path = folder / 'Worker.java'
            path.write_text(text, encoding='utf-8')
            paths.append(folder)
            jars.append(self.compile(path, side))
        report = self.analyze(*jars, '--old', paths[0], '--new', paths[1], '--depth', '0')
        from verify_b_evidence import verify_locations
        for side in ('old', 'new'):
            nodes = report['graphs'][side]['nodes']
            verify_locations(report, side, nodes)
            edit = next(r for r in report['changes'] if (r.get(side + '_location') or {}).get('line') == 7)
            self.assertEqual({'start_line': 6, 'end_line': 8}, edit[side + '_enclosing_statement'])
            self.assertEqual('ENCLOSING_STATEMENT', edit[side + '_jimple_basis'])
            self.assertTrue(any('send(' in nodes[u]['text'] for u in edit[side + '_jimple']))
            field = next(r for r in report['changes']
                         if (r.get(side + '_location') or {}).get('method_name') == '<clinit>')
            self.assertEqual('ENCLOSING_STATEMENT', field[side + '_jimple_basis'])
            self.assertTrue(any('valueOf(' in nodes[u]['text'] for u in field[side + '_jimple']))
        additions = {r['new_location']['line']: r for r in report['changes'] if r['kind'] == 'ADD'}
        self.assertEqual('ENCLOSING_STATEMENT', additions[10]['new_jimple_basis'])
        self.assertEqual('LAMBDA_SYNTHETIC', additions[12]['new_jimple_basis'])
        outer = {nodes[u]['method'] for u in additions[10]['new_jimple']}
        self.assertEqual(1, len(outer))
        self.assertEqual(outer, {nodes[u]['method'] for u in additions[12]['new_jimple']})
        self.assertTrue(any('install(' in nodes[u]['text'] for u in additions[12]['new_jimple']))

    def test_lambda_body_change_locates_synthetic_method_and_preserves_catch_edge(self):
        old_src = (
            'final class Worker {\n'
            '  void step() throws InterruptedException {}\n'
            '  void record(InterruptedException ex) {}\n'
            '  void start(boolean enabled) {\n'
            '    Runnable task = () -> {\n'
            '      if (enabled) {\n'
            '        try {\n'
            '          step();\n'
            '        } catch (InterruptedException ex) {\n'
            '        }\n'
            '      }\n'
            '    };\n'
            '    task.run();\n'
            '  }\n'
            '}\n'
        )
        new_src = old_src.replace(
            '        } catch (InterruptedException ex) {\n        }\n',
            '        } catch (InterruptedException ex) {\n          record(ex);\n        }\n',
        )
        paths, jars = [], []
        for side, text in [('old', old_src), ('new', new_src)]:
            folder = self.tmp / side
            folder.mkdir()
            path = folder / 'Worker.java'
            path.write_text(text, encoding='utf-8')
            paths.append(folder)
            jars.append(self.compile(path, side))
        r = self.analyze(*jars, '--old', paths[0], '--new', paths[1], '--depth', '1')
        graph = r['graphs']['new']
        nodes = graph['nodes']
        added = next(row for row in r['changes']
                     if row['kind'] == 'ADD' and row['new_location'] and row['new_location']['line'] == 10)
        self.assertTrue(added.get('new_in_lambda'))
        self.assertEqual('LAMBDA_SYNTHETIC', added.get('new_jimple_basis'))
        self.assertTrue(added['new_jimple'])
        self.assertTrue(all('#lambda$start$' in nodes[u]['method'] for u in added['new_jimple']))
        hit = next(a for a in r['affected_calls']
                   if a['side'] == 'NEW' and 'record(' in nodes[a['anchor']]['text'])
        self.assertIn(added['id'], hit['change_ids'])
        self.assertIn(6, [nodes[u].get('line') for u in hit['guards']])
        slice_set = set(hit['backward_slice'])
        self.assertTrue(any(e[2] == 'CAUGHT_VALUE' and e[0] in slice_set and e[1] in slice_set
                            for e in graph['pdg_edges']))
        from verify_b_evidence import verify_locations
        verify_locations(r, 'old', r['graphs']['old']['nodes'])
        verify_locations(r, 'new', nodes)

    def test_multiline_declaration_and_invocation_edit_recover_displaced_call(self):
        old_src = (
            'final class Fluent {\n'
            '  static Fluent custom() { return new Fluent(); }\n'
            '  static Fluent altField() { return new Fluent(); }\n'
            '  static Fluent altLocal() { return new Fluent(); }\n'
            '  Fluent set(int x) { return this; }\n'
            '  Fluent build() { return this; }\n'
            '  Fluent field;\n'
            '  void assign(int x) {\n'
            '    this.field = custom()\n'
            '        .set(x)\n'
            '        .build();\n'
            '  }\n'
            '  Fluent make(int x) {\n'
            '    Fluent copy = custom()\n'
            '        .set(x)\n'
            '        .build();\n'
            '    return copy;\n'
            '  }\n'
            '}\n'
        )
        new_src = old_src.replace('this.field = custom()', 'this.field = altField()').replace(
            'Fluent copy = custom()', 'Fluent copy = altLocal()'
        )
        paths, jars = [], []
        for side, text in [('old', old_src), ('new', new_src)]:
            folder = self.tmp / side
            folder.mkdir()
            path = folder / 'Fluent.java'
            path.write_text(text, encoding='utf-8')
            paths.append(folder)
            jars.append(self.compile(path, side))
        r = self.analyze(*jars, '--old', paths[0], '--new', paths[1], '--depth', '0')
        nodes = r['graphs']['new']['nodes']
        decl_mapping = next(row for row in r['statement_mappings']
                            if row['new_location']['line'] == 14)
        self.assertEqual('BYTECODE_INVOCATION', decl_mapping.get('new_jimple_basis'))
        self.assertTrue(any('altLocal()' in nodes[u]['text'] for u in decl_mapping['new_jimple']))
        field_edits = [row for row in r['changes']
                       if row['scope'] == 'CODE' and row['new_location'] and row['new_location']['line'] == 9]
        self.assertTrue(field_edits)
        self.assertTrue(all(row['new_jimple'] for row in field_edits))
        from verify_b_evidence import verify_locations
        verify_locations(r, 'old', r['graphs']['old']['nodes'])
        verify_locations(r, 'new', nodes)

    def test_anonymous_and_local_class_changes_locate_bytecode_and_slice(self):
        old_src = (
            'final class Callback {\n'
            '  void retry() {}\n'
            '  void abort() {}\n'
            '  void run(boolean allowRetry) {\n'
            '    Runnable task = new Runnable() {\n'
            '      public void run() {\n'
            '        if (allowRetry) {\n'
            '          retry();\n'
            '        }\n'
            '      }\n'
            '    };\n'
            '    class Handler {\n'
            '      void onError(boolean fatal) {\n'
            '        if (!fatal) {\n'
            '          retry();\n'
            '        }\n'
            '      }\n'
            '    }\n'
            '    task.run();\n'
            '    new Handler().onError(false);\n'
            '  }\n'
            '}\n'
        )
        new_src = old_src.replace('          retry();', '          abort();')
        paths, jars = [], []
        for side, text in [('old', old_src), ('new', new_src)]:
            folder = self.tmp / side
            folder.mkdir()
            path = folder / 'Callback.java'
            path.write_text(text, encoding='utf-8')
            paths.append(folder)
            jars.append(self.compile(path, side))
        report = self.analyze(*jars, '--old', paths[0], '--new', paths[1], '--depth', '0')
        from verify_b_evidence import verify_locations
        for side in ('old', 'new'):
            graph = report['graphs'][side]
            self.assertIn('Callback$1', graph['owners'])
            self.assertIn('Callback$1Handler', graph['owners'])
            verify_locations(report, side, graph['nodes'])
        anon_edit = next(r for r in report['changes']
                         if r['scope'] == 'CODE' and (r.get('new_location') or {}).get('binary_class_name') == 'Callback$1'
                         and r['new_location'].get('line') == 8)
        local_edit = next(r for r in report['changes']
                          if r['scope'] == 'CODE' and (r.get('new_location') or {}).get('binary_class_name') == 'Callback$1Handler'
                          and r['new_location'].get('line') == 15)
        self.assertTrue(anon_edit['old_jimple'] and anon_edit['new_jimple'])
        self.assertTrue(local_edit['old_jimple'] and local_edit['new_jimple'])
        new_nodes = report['graphs']['new']['nodes']
        anon_hit = next(a for a in report['affected_calls']
                        if a['side'] == 'NEW' and new_nodes[a['anchor']]['method'] == 'Callback$1#run()V')
        local_hit = next(a for a in report['affected_calls']
                         if a['side'] == 'NEW' and new_nodes[a['anchor']]['method'] == 'Callback$1Handler#onError(Z)V')
        self.assertIn(anon_edit['id'], anon_hit['change_ids'])
        self.assertIn(local_edit['id'], local_hit['change_ids'])
        self.assertIn(7, [new_nodes[u].get('line') for u in anon_hit['guards']])
        self.assertIn(14, [new_nodes[u].get('line') for u in local_hit['guards']])


if __name__ == '__main__':
    unittest.main()
