"""Regression cases for M2 export, Lambda dispatch, owner scope and hook-free stages."""

import json
import unittest

import test_program_analysis as integration
from analyze_changes import slice_anchors
from dependence import ExpansionLimit, Graph
from recovery_stages import infer_stages


class ExtensionTests(unittest.TestCase):
    setUp = integration.AnalysisTests.setUp
    compile = integration.AnalysisTests.compile
    analyze = integration.AnalysisTests.analyze

    def run_fixture(self, source, *options):
        path = self.tmp / 'Client.java'
        path.write_text(source, encoding='utf-8')
        jar = self.compile(path, 'app')
        data = dict(schema_version=1, old_version={}, new_version={}, statement_mappings=[],
                    diagnostics=[], changes=[])
        for line, text in enumerate(source.splitlines(), 1):
            if '// seed' in text:
                loc = dict(binary_class_name='Client', method_name='run', method_descriptor='(I)I', line=line)
                data['changes'].append(dict(id=f'c{line}', scope='CODE', kind='UPDATE',
                                            old_location=loc, new_location=loc))
        change_set = self.tmp / 'input.json'
        change_set.write_text(json.dumps(data), encoding='utf-8')
        return self.analyze(jar, jar, '--change-set', change_set, *options)

    def test_lambda_captures_method_reference_and_owner_scope(self):
        report = self.run_fixture("""import java.util.function.IntUnaryOperator;
final class Client {
  int run(int value) {
    IntUnaryOperator plus = v -> v + value; // seed
    IntUnaryOperator twice = Helper::twice;
    return twice.applyAsInt(plus.applyAsInt(value));
  }
  IntUnaryOperator unused() { return Helper::twice; }
  int getter(Config config) { return config.limit(); }
  int direct(Policy policy) { return policy.check(2); }
  int ambiguous(boolean b, IntUnaryOperator op) {
    IntUnaryOperator fn = b ? op : Helper::twice;
    return fn.applyAsInt(3);
  }
}
final class Helper {
  static int twice(int v) { return v * 2; }
}
final class Config { int limit() { return 4; } }
final class Policy { int check(int n) { return n; } }
final class Unrelated {}
""")
        graph = report['graphs']['new']
        self.assertEqual(['Client'], graph['requested_owners'])
        self.assertEqual(['Config', 'Helper', 'Policy'], graph['expanded_owners'])
        self.assertIn('Config#limit()I', graph['methods'])
        calls = {c['site']: c for c in graph['calls']}
        bound = [c for c in calls.values() if 'lambda_factory' in c]
        self.assertEqual(2, len(bound))
        self.assertTrue(any(c['analyzed_targets'] == ['Helper#twice(I)I'] for c in bound))
        for call in bound:
            factory = calls[call['lambda_factory']]
            target = factory['lambda_target']
            self.assertEqual([target], call['analyzed_targets'])
            site = call['site']
            self.assertIn([site, graph['methods'][target]['entry'], 'CALL_ENTER', site], graph['pdg_edges'])
            self.assertTrue(any(e[1:] == [call['outcome'], 'RETURN', site] for e in graph['pdg_edges']))
            self.assertIn([graph['methods'][target]['exception_exit'], call['outcome'],
                           'EXCEPTION_RETURN', site], graph['pdg_edges'])
            if '#lambda$' in target:
                self.assertEqual({'0', '1'}, set(call['actual_defs']))
                self.assertEqual(2, sum(e[2:] == ['ACTUAL_FORMAL', site] for e in graph['pdg_edges']))
        for c in calls.values():
            if c['resolution'] == 'LAMBDA_FACTORY':
                self.assertFalse(any(e[0] == c['site'] and e[2] == 'CALL_ENTER' for e in graph['pdg_edges']))
        self.assertTrue(any(c['declared'].endswith('#applyAsInt(I)I') and 'lambda_factory' not in c
                            and [c['site'], c['outcome'], 'UNKNOWN_CALL_SUMMARY'] in graph['pdg_edges']
                            for c in calls.values()))

    def test_hook_free_io_and_retry(self):
        report = self.run_fixture("""import java.net.*;
import java.io.*;
final class Client {
  Socket socket;
  SocketAddress address;
  InputStream in;
  int run(int n) throws IOException {
    socket.connect(address, n); // seed
    while (true) {
      try {
        return in.read(); // seed
      } catch (SocketTimeoutException ex) {
        if (--n <= 0) throw ex;
      }
    }
  }
  int read() { return 1; }
  int other() { return read(); }
}
""")
        rows = report['stage_candidates']
        for side in ('OLD', 'NEW'):
            candidates = [c for c in rows if c['side'] == side]
            self.assertCountEqual(['CONNECT', 'READ_RESP', 'RECOVER_EXCEPTION', 'RETRY'],
                                  [c['stage'] for c in candidates])
            self.assertTrue(all(c['status'] == 'HEURISTIC_CANDIDATE' for c in candidates))
            hits = {a['anchor']: a for a in report['affected_calls'] if a['side'] == side}
            for c in candidates:
                self.assertTrue(c['affected_anchors'], c)
                for u in c['affected_anchors']:
                    self.assertIn(rows.index(c), hits[u]['stage_candidate_indices'])
                    self.assertIn(c['hook_nodes'][0], hits[u]['backward_slice'])
        self.assertTrue(all(x['old'] and x['new'] for x in report['stage_comparison']))

    def test_expansion_budget_reverts_whole_scope(self):
        report = self.run_fixture("""final class Client {
  int run(int n) { return Helper.get(n); } // seed
}
final class Helper { static int get(int n) { return n; } }
""", '--owner-node-limit', '1')
        for graph in report['graphs'].values():
            self.assertEqual(['Client'], graph['owners'])
            self.assertFalse(graph['expanded_owners'])
            call = next(c for c in graph['calls'] if c['declared'] == 'Helper#get(I)I')
            self.assertIn([call['site'], call['outcome'], 'UNKNOWN_CALL_SUMMARY'], graph['pdg_edges'])
        self.assertEqual(2, sum(d['code'] == 'OWNER_GRAPH_LIMIT' for d in report['diagnostics']))

    def test_manual_scope_and_if_polarity(self):
        report = self.run_fixture("""final class Client {
  int run(int n) {
    if (n > 0) { // seed
      return Policy.yes(n);
    }
    return Config.no(n);
  }
}
final class Policy { static int yes(int n) { return n; } }
final class Config { static int no(int n) { return -n; } }
""", '--owner-limit', '0', '--old-owner', 'Policy')
        self.assertEqual(['Client', 'Policy'], report['graphs']['old']['owners'])
        self.assertEqual(['Client'], report['graphs']['new']['owners'])
        graph = report['graphs']['new']
        calls = {c['site'] for c in graph['calls'] if c['declared'].startswith(('Policy#', 'Config#'))}
        hits = [h for h in report['affected_calls'] if h['side'] == 'NEW' and h['anchor'] in calls]
        self.assertEqual(2, len(hits))
        labels = []
        for hit in hits:
            detail, = hit['guard_details']
            label, = detail['direct_labels']
            labels.append(label)
            self.assertIn([detail['node'], hit['anchor'], label], graph['branches'])
        self.assertCountEqual(['TRUE', 'FALSE'], labels)

    def test_switch_shared_target_and_edge_budget(self):
        call = dict(declared='Client#read()I', resolution='DIRECT', targets=[], actual_defs={})
        method = dict(method='Client#run(I)I',
                      units=[dict(kind='GUARD'), dict(kind='CALL', invoke=call), dict(kind='RETURN')],
                      branches=[[0, 1, '3'], [0, 1, '7'], [0, 2, 'DEFAULT']],
                      edges=[[0, 1, 'BRANCH'], [0, 2, 'BRANCH'], [1, 2, 'NORMAL']], traps=[])
        raw = dict(methods=[method], expanded_owners=['Client'])
        def notes(*args, **kwargs):
            pass

        with self.assertRaises(ExpansionLimit):
            Graph(raw, notes, edge_limit=5)
        graph = Graph(raw, notes)
        hits, _ = slice_anchors(graph, {'c1': [0]}, 1, notes)
        detail = hits[0]['guard_details'][0]
        self.assertEqual(['3', '7'], detail['direct_labels'])
        self.assertEqual(['3', '7', 'DEFAULT'], [b['label'] for b in detail['branches']])
        self.assertEqual(['site', 'outcome'], detail['ports'])
        self.assertEqual([], infer_stages(graph, hits, {}))


if __name__ == '__main__':
    unittest.main()
