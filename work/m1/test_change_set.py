"""Integration checks for the schema v1 handoff. Run tools/m1.ps1 -Action Build first."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

from change_set import OUT, ROOT


FIXTURE = ROOT / 'work/m1/fixtures/change-set-minimal'
ENTRY = ROOT / 'work/m1/change_set.py'
BUILD = ROOT / 'work/m1/build_okhttp_snapshot.py'


class ChangeSetTests(unittest.TestCase):
    def setUp(self):
        OUT.mkdir(parents=True, exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=OUT)
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.result = self.work / 'change_set.json'

    def run_changes(self, old, new, *extra, check=True):
        process = subprocess.run([sys.executable, ENTRY, '--old', str(old), '--new', str(new),
                                  '--output', self.result, *extra], check=check, capture_output=True, text=True)
        return json.loads(self.result.read_text(encoding='utf-8')) if check else process

    def run_sources(self, before, after):
        old, new = self.work / 'old', self.work / 'new'
        for directory, source in [(old, before), (new, after)]:
            directory.mkdir()
            (directory / 'C.java').write_text(source, encoding='utf-8')
        return self.run_changes(old, new)

    def test_reused_overload_descriptor_is_unresolved(self):
        result = self.run_sources(
            'class C {\n  int f(int x) { return 11; }\n  int f(String x) { return 22; }\n}\n',
            'class C {\n  int f(int x, boolean y) { return 11; }\n  int f(int x) { return 22; }\n}\n')
        self.assertFalse(result['method_mappings'])
        self.assertFalse(result['statement_mappings'])
        self.assertTrue(any(item['code'] == 'METHOD_MAPPING_UNRESOLVED'
                            and item['location']['method_descriptor'] == '(I)I' for item in result['diagnostics']))

    def test_import_reordering_preserves_real_import_changes(self):
        result = self.run_sources(
            'import java.util.List;\nimport java.util.Map;\nimport java.util.Set;\nclass C {}\n',
            'import java.util.Map;\nimport java.util.List;\nimport java.util.Queue;\nclass C {}\n')
        imports = [row for row in result['changes'] if row['ast_node_type'] == 'ImportDeclaration']
        self.assertFalse(any(row['kind'] == 'MOVE' for row in imports))
        self.assertTrue(any((row['old_location'] or {}).get('line') == 3 for row in result['changes']))
        self.assertTrue(any((row['new_location'] or {}).get('line') == 3 for row in result['changes']))

    def test_changed_return_stays_under_matching_guard(self):
        result = self.run_sources(
            'class C {\n  boolean f(int kind, boolean timeout) {\n'
            '    if (kind == 1) {\n      return false;\n    }\n'
            '    return true;\n  }\n}\n',
            'class C {\n  boolean f(int kind, boolean timeout) {\n'
            '    if (kind == 1) {\n      return timeout;\n    }\n'
            '    if (kind == 2) {\n      if (timeout) {\n        return false;\n      }\n    }\n'
            '    return true;\n  }\n}\n')
        destinations = [pair['new_location']['line'] for pair in result['statement_mappings']
                        if pair['old_location']['line'] == 4]
        self.assertEqual([4], destinations)
        self.assertTrue(any(edit['kind'] == 'UPDATE' and edit['old_location']['line'] == 4
                            and edit['new_location']['line'] == 4 for edit in result['changes']))
        self.assertFalse(any(edit['kind'] == 'MOVE' and edit['old_location']['line'] in (3, 4)
                             and edit['new_location']['line'] >= 6 for edit in result['changes']))

    def test_unsupported_syntax_reports_both_files(self):
        result = self.run_sources('record C(int x) { int f() { return x + 1; } }',
                                  'record C(int x) { int f() { return x + 2; } }')
        diagnostics = [item for item in result['diagnostics'] if item['code'] == 'SOURCE_PARSE_FAILED']
        self.assertEqual({'OLD', 'NEW'}, {item['side'] for item in diagnostics})
        self.assertTrue(all(item['location']['path'] == 'C.java' and item['location']['line'] == 1 for item in diagnostics))

    def test_renamed_method_with_unchanged_body_has_move_diagnostic(self):
        source = 'class C {\n  boolean retry() {\n    return allow(1);\n  }\n  boolean allow(int n) { return true; }\n}\n'
        result = self.run_sources(source, source.replace('retry()', 'tryAgain()'))
        self.assertTrue(any(item['code'] == 'MOVE_MAPPING_UNRESOLVED' and item['location']['method_name'] == 'retry'
                            and 'tryAgain:2' in item['message'] for item in result['diagnostics']))

    def test_initializers_use_jvm_methods_when_unique(self):
        source = ('class C {\n  static int x = 1;\n  static { x += 1; }\n  { x += 1; }\n'
                  '  static final int CONSTANT = 1;\n  C() { this(0); }\n  C(int n) {}\n}\n'
                  'class Multiple { static int x;\n  { x += 1; }\n  Multiple() {}\n  Multiple(int n) {}\n}\n')
        result = self.run_sources(source, source.replace('= 1;', '= 2;'))
        anchors = {item['new_location']['line']: (item['new_location']['method_name'],
                                                 item['new_location']['method_descriptor'])
                   for item in result['changes'] if item['new_location']}
        self.assertEqual(('<clinit>', '()V'), anchors[2])
        self.assertEqual(('<clinit>', '()V'), anchors[3])
        self.assertEqual(('<init>', '(I)V'), anchors[4])
        self.assertEqual((None, None), anchors[5])
        self.assertEqual(('<init>', None), anchors[10])
        self.assertTrue(any(item['code'] == 'JVM_LOCATION_UNRESOLVED' and item['location']['line'] == 10
                            for item in result['diagnostics']))

    def test_okhttp_build_manifest_from_exact_git_commit(self):
        repo = self.work / 'repo'
        template = repo / 'okhttp/src/main/java-templates/okhttp3/internal/Version.java'
        template.parent.mkdir(parents=True)
        template.write_text('package okhttp3.internal; class Version { String v = "${project.version}"; }', encoding='utf-8')
        (repo / 'pom.xml').write_text('<project xmlns="http://maven.apache.org/POM/4.0.0"><version>test</version></project>',
                                      encoding='utf-8')
        source = repo / 'okhttp/src/main/java/C.java'
        source.parent.mkdir(parents=True)
        source.write_text('public class C { public int run() { return 1; } }', encoding='utf-8')

        def git(*args):
            return subprocess.check_output(['git', '-C', repo, *args], text=True).strip()

        git('init', '-q')
        git('config', 'user.name', 'M1 Test')
        git('config', 'user.email', 'm1-test@example.invalid')
        git('add', '.')
        git('commit', '-qm', 'build source')
        source.write_text('invalid uncommitted Java source', encoding='utf-8')
        okio = self.work / 'empty-dependency.jar'
        with zipfile.ZipFile(okio, 'w'):
            pass
        assets = Path(os.environ.get('RECOVERY_ASSETS', ROOT / '.assets'))
        jdk = os.environ.get('JAVA_HOME', assets / 'tools/jdk17')
        jar = self.work / 'output.jar'
        subprocess.run([sys.executable, BUILD, '--repo', repo, '--ref', 'HEAD', '--okio', okio,
                        '--jdk', jdk, '--output', jar], check=True, capture_output=True, text=True)
        manifest = jar.with_suffix('.manifest.json')
        result = self.run_changes('HEAD', 'HEAD', '--repo', repo, '--old-jar', jar, '--old-manifest', manifest)
        self.assertEqual(git('rev-parse', 'HEAD'), result['old_version']['commit_sha'])
        self.assertTrue(any(item['code'] == 'ARTIFACT_PROVENANCE_DECLARED' and item['side'] == 'OLD'
                            for item in result['diagnostics']))

    def test_fixture_positions_and_ambiguous_return(self):
        old, new = FIXTURE / 'old', FIXTURE / 'new'
        result = self.run_changes(old, new)
        self.assertEqual(1, result['schema_version'])
        edits = [edit for edit in result['changes'] if edit['scope'] == 'CODE']

        def has(kind, descriptor, before, after):
            return any(edit['kind'] == kind and all(
                ((edit[side + '_location'] or {}).get('line'), (edit[side + '_location'] or {}).get('method_descriptor'))
                == (line, descriptor if line is not None else None)
                for side, line in [('old', before), ('new', after)]) for edit in edits)

        self.assertTrue(has('ADD', '(I)I', None, 5))
        self.assertTrue(has('UPDATE', '(I)I', 5, 6))
        self.assertTrue(has('DELETE', '(Ljava/lang/String;)I', 10, None))
        self.assertTrue(has('UPDATE', '(ZI)I', 15, None))
        self.assertTrue(any(mapping['old_location']['line'] == 6 and mapping['new_location']['line'] == 7
                            and mapping['match_basis'] == 'IDENTICAL_STATEMENT_TEXT'
                            for mapping in result['statement_mappings']))
        reverse = self.run_changes(new, old)
        self.assertTrue(any(item['code'] == 'STATEMENT_MAPPING_UNRESOLVED' and item['side'] == 'OLD'
                            for item in reverse['diagnostics']))

    def assert_comment_edits(self, report, expected):
        edits = [edit for edit in report['changes'] if edit['scope'] == 'COMMENT']

        def position(location):
            if location is None:
                return None
            self.assertEqual(('C.java', 'C', 'f', '()I'),
                             tuple(location[key] for key in ('path', 'binary_class_name', 'method_name',
                                                            'method_descriptor')))
            return location['line'], location['column']

        self.assertEqual(expected, [(edit['kind'], position(edit['old_location']), position(edit['new_location']))
                                    for edit in edits])

    def test_duplicate_comment_added_and_deleted_in_snapshots(self):
        before = ('class C {\n  int f() {\n    // retry\n    int n = 1;\n'
                  '    // retry\n    return n;\n  }\n}\n')
        after = before.replace('    // retry\n', '', 1)
        self.assert_comment_edits(self.run_sources(before, after), [('DELETE', (3, 5), None)])
        self.assert_comment_edits(self.run_changes(self.work / 'new', self.work / 'old'),
                                  [('ADD', None, (3, 5))])

    def test_duplicate_comment_edits_follow_git_hunks(self):
        repo = self.work / 'repo'
        repo.mkdir()

        def git(*args):
            return subprocess.check_output(['git', '-C', repo, *args], text=True).strip()

        def commit(source):
            (repo / 'C.java').write_bytes(source.encode('utf-8'))
            git('add', 'C.java')
            git('commit', '-qm', 'Java snapshot')
            return git('rev-parse', 'HEAD')

        git('init', '-q')
        git('config', 'user.name', 'M1 Test')
        git('config', 'user.email', 'm1-test@example.invalid')
        git('config', 'core.autocrlf', 'false')
        source = ('class C {\n  int f() {\n    // retry\n    int n = 1;\n'
                  '    // retry\n    n++;\n    return n;\n  }\n}\n')
        before = commit(source)
        without_first = source.replace('    // retry\n', '', 1)
        deleted = commit(without_first)
        added = commit(without_first.replace('    return n;', '    // retry\n    return n;'))
        self.assert_comment_edits(self.run_changes(before, deleted, '--repo', repo),
                                  [('DELETE', (3, 5), None)])
        self.assert_comment_edits(self.run_changes(deleted, added, '--repo', repo),
                                  [('ADD', None, (6, 5))])
        self.assert_comment_edits(self.run_changes(before, added, '--repo', repo),
                                  [('DELETE', (3, 5), None), ('ADD', None, (6, 5))])

    def test_duplicate_inline_block_comment_deleted_from_replaced_line(self):
        before = 'class C {\n  int f() {\n    /* retry */ int n = 1; /* retry */ return n;\n  }\n}\n'
        after = before.replace('/* retry */ ', '', 1)
        self.assert_comment_edits(self.run_sources(before, after), [('DELETE', (3, 5), None)])
        self.assert_comment_edits(self.run_changes(self.work / 'new', self.work / 'old'),
                                  [('ADD', None, (3, 5))])

    def test_git_ref_rename_comment_and_manifest(self):
        repo = self.work / 'repo'
        shutil.copytree(FIXTURE / 'old', repo)

        def git(*args):
            return subprocess.run(['git', '-C', str(repo), *args], check=True,
                                  capture_output=True, text=True).stdout.strip()

        git('init', '-q')
        git('config', 'user.name', 'M1 Test')
        git('config', 'user.email', 'm1-test@example.invalid')
        git('config', 'core.autocrlf', 'false')
        git('add', '.')
        git('commit', '-qm', 'old')
        git('tag', '-a', 'before', '-m', 'old snapshot')
        source = repo / 'src/example/RecoveryPolicy.java'
        source.write_text(source.read_text().replace('        int offset', '        // explain offset\n        int offset'),
                          encoding='utf-8')
        git('mv', 'src/example/RecoveryPolicy.java', 'src/example/Renamed.java')
        git('commit', '-qam', 'new')
        # Confirm extraction uses the named Git object despite an uncommitted worktree edit.
        (source.parent / 'Renamed.java').write_text('this worktree file must not be read', encoding='utf-8')

        jar = self.work / 'old.jar'
        # This archive is intentionally a stand-in to exercise manifest agreement, not compilation.
        with zipfile.ZipFile(jar, 'w') as archive:
            archive.writestr('example/RecoveryPolicy.class', b'fixture')
        manifest = self.work / 'old.manifest.json'
        declared = dict(commit_sha=git('rev-parse', 'before^{commit}'), jar_sha256=hashlib.sha256(jar.read_bytes()).hexdigest(),
                        build_source='Manifest validation fixture', jdk='test', adaptation=[])
        manifest.write_text(json.dumps(declared), encoding='utf-8')
        args = ('--repo', repo, '--old-jar', jar, '--old-manifest', manifest)
        report = self.run_changes('before', 'HEAD', *args)
        self.assertEqual(declared['commit_sha'], report['old_version']['commit_sha'])
        self.assertEqual(git('rev-parse', 'HEAD'), report['new_version']['commit_sha'])
        self.assertEqual(declared['jar_sha256'], report['old_version']['jar_sha256'])
        self.assertEqual('GIT_RENAME', report['file_mappings'][0]['match_basis'])
        self.assertEqual([('CODE', 'MOVE'), ('COMMENT', 'ADD')],
                         [(item['scope'], item['kind']) for item in report['changes']])

        original_result = self.result.read_bytes()
        declared['jar_sha256'] = '0' * 64
        manifest.write_text(json.dumps(declared), encoding='utf-8')
        rejected = self.run_changes('before', 'HEAD', *args, check=False)
        self.assertNotEqual(0, rejected.returncode)
        self.assertIn('manifest disagrees', rejected.stderr)
        self.assertEqual(original_result, self.result.read_bytes())

    def test_overload_conflict_and_two_sided_invocation_edit(self):
        old, new = self.work / 'old', self.work / 'new'
        old.mkdir()
        new.mkdir()
        (old / 'C.java').write_text('class C {\n'
                                   '  static int value(int x) { return 0; }\n'
                                   '  static int value(boolean x) { return 0; }\n'
                                   '  int run() { return value(1); }\n}\n', encoding='utf-8')
        (new / 'C.java').write_text('class C {\n'
                                   '  static int value(int x, boolean y) { return 0; }\n'
                                   '  int run() { return value(1, true); }\n}\n', encoding='utf-8')
        result = self.run_changes(old, new)
        unresolved = [item for item in result['diagnostics'] if item['code'] == 'METHOD_MAPPING_UNRESOLVED']
        self.assertEqual({'(I)I', '(Z)I'}, {item['location']['method_descriptor'] for item in unresolved})
        self.assertEqual(['run'], [mapping['old_location']['method_name'] for mapping in result['method_mappings']])
        self.assertTrue(any(edit['kind'] == 'UPDATE' and edit['old_location']['line'] == 4
                            and edit['new_location']['line'] == 3
                            and edit['match_basis'] == 'GUMTREE_MAPPED_STATEMENT_EDIT' for edit in result['changes']))

    def test_change_set_json_bytes_are_deterministic_for_declaration_targets(self):
        old, new = self.work / 'old', self.work / 'new'
        old.mkdir()
        new.mkdir()
        (old / 'C.java').write_text('class C {\n  int f() { return 0; }\n}\n', encoding='utf-8')
        (new / 'C.java').write_text(
            'class C {\n'
            '  int field;\n'
            '  int helper() { return field; }\n'
            '  int f(boolean flag) {\n'
            '    int value;\n'
            '    if (flag) {\n'
            '      value = field;\n'
            '    } else {\n'
            '      value = helper();\n'
            '    }\n'
            '    return value;\n'
            '  }\n'
            '}\n',
            encoding='utf-8',
        )
        first = self.work / 'first.json'
        second = self.work / 'second.json'
        for target in (first, second):
            subprocess.run([sys.executable, ENTRY, '--old', str(old), '--new', str(new),
                            '--output', str(target)], check=True, capture_output=True, text=True)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        parsed = json.loads(first.read_text(encoding='utf-8'))
        bases = {
            row.get('declaration_targets', {}).get('new', {}).get('basis')
            for row in parsed['changes']
        }
        self.assertTrue({'FIELD_ACCESS', 'LOCAL_DEFINITION'} <= bases)

    def test_structural_only_role_marks_only_instructionless_headers(self):
        source = (
            'class C {\n'
            '  int f(int kind, boolean flag) {\n'
            '    int uninitialized;\n'
            '    int initialized = 0;\n'
            '    do {\n'
            '      try {\n'
            '        while (true) {\n'
            '          switch (kind) {\n'
            '            case 1:\n'
            '              uninitialized = 1;\n'
            '              break;\n'
            '            case 2: return 2;\n'
            '            default:\n'
            '              continue;\n'
            '          }\n'
            '          break;\n'
            '        }\n'
            '      } catch (RuntimeException e) {\n'
            '        uninitialized = 3;\n'
            '      }\n'
            '    } while (flag);\n'
            '    return uninitialized + initialized;\n'
            '  }\n'
            '}\n'
        )
        result = self.run_sources(source, source.replace('return uninitialized + initialized;',
                                                         'return uninitialized + initialized + 1;'))
        roles = {row['old_location']['line']: row.get('old_source_role')
                 for row in result['statement_mappings']}
        for line in (3, 5, 6, 7, 9, 13):
            self.assertEqual('STRUCTURAL_ONLY', roles[line], f'expected STRUCTURAL_ONLY at line {line}')
        for line in (4, 10, 12, 14, 16):
            self.assertIsNone(roles.get(line), f'unexpected source role at executable line {line}')

    def test_lambda_body_marks_in_lambda_excluding_nested_anonymous_class(self):
        old_src = (
            'class C {\n'
            '  void run(int x) {\n'
            '    int outer = x;\n'
            '    Runnable r = () -> {\n'
            '      int kept = outer;\n'
            '      int inside = kept;\n'
            '      Runnable inner = new Runnable() {\n'
            '        public void run() {\n'
            '          int nested = 1;\n'
            '        }\n'
            '      };\n'
            '    };\n'
            '    r.run();\n'
            '  }\n'
            '}\n'
        )
        new_src = old_src.replace('int inside = kept;', 'int inside = kept + 1;').replace(
            'int nested = 1;', 'int nested = 2;'
        )
        result = self.run_sources(old_src, new_src)
        by_line = {row['new_location']['line']: row for row in result['statement_mappings']}
        self.assertTrue(by_line[5].get('new_in_lambda'))
        self.assertNotIn('new_in_lambda', by_line[3])
        self.assertNotIn('new_in_lambda', by_line[13])
        lambda_edits = [row for row in result['changes']
                        if row['new_location'] and row['new_location']['line'] == 6]
        self.assertTrue(lambda_edits)
        self.assertTrue(all(row.get('new_in_lambda') for row in lambda_edits))
        nested_edits = [row for row in result['changes']
                        if row['new_location'] and row['new_location']['line'] == 9]
        self.assertTrue(nested_edits)
        self.assertTrue(all('new_in_lambda' not in row for row in nested_edits))

    def test_multiline_declaration_and_return_emit_source_invocation(self):
        old_src = (
            'final class Builder {\n'
            '  static Builder start() { return new Builder(); }\n'
            '  Builder add(int x) { return this; }\n'
            '  Builder finish() { return this; }\n'
            '  Builder make(int x) {\n'
            '    Builder b = start()\n'
            '        .add(x)\n'
            '        .finish();\n'
            '    return start()\n'
            '        .add(x)\n'
            '        .finish();\n'
            '  }\n'
            '}\n'
        )
        new_src = old_src.replace('.add(x)', '.add(x + 1)')
        result = self.run_sources(old_src, new_src)
        by_line = {row['new_location']['line']: row for row in result['statement_mappings']}
        self.assertEqual(
            {'end_line': 8, 'target': 'Builder#start()LBuilder;'},
            by_line[6].get('new_source_invocation'),
        )
        self.assertEqual(
            {'end_line': 11, 'target': 'Builder#start()LBuilder;'},
            by_line[9].get('new_source_invocation'),
        )

    def test_anonymous_and_local_class_binary_names_and_nesting(self):
        old_src = (
            'package p;\n'
            'enum E {\n'
            '  A { int f() { return 1; } },\n'
            '  B { int f() { return 2; } };\n'
            '  abstract int f();\n'
            '}\n'
            'class Outer {\n'
            '  Runnable field = new Runnable() {\n'
            '    public void run() { int a = 1; }\n'
            '  };\n'
            '  void m1(int cap) {\n'
            '    class Local {\n'
            '      Local() {}\n'
            '      class Member {\n'
            '        int z() { return 1; }\n'
            '      }\n'
            '      int g() {\n'
            '        Runnable inner = new Runnable() {\n'
            '          public void run() { int b = 1; }\n'
            '        };\n'
            '        return cap;\n'
            '      }\n'
            '    }\n'
            '    class Other {\n'
            '      int h() { return 1; }\n'
            '    }\n'
            '    Runnable r = new Runnable() {\n'
            '      public void run() {\n'
            '        class InAnon {\n'
            '          int q() { return 1; }\n'
            '        }\n'
            '        Runnable nested = new Runnable() {\n'
            '          public void run() { int c = 1; }\n'
            '        };\n'
            '      }\n'
            '    };\n'
            '    Runnable lam = () -> {\n'
            '      Runnable inLam = new Runnable() {\n'
            '        public void run() { int d = 1; }\n'
            '      };\n'
            '    };\n'
            '  }\n'
            '  void m2() {\n'
            '    class Local {\n'
            '      int k() { return 1; }\n'
            '    }\n'
            '  }\n'
            '}\n'
        )
        new_src = (old_src
                   .replace('return 1;', 'return 10;')
                   .replace('int a = 1;', 'int a = 2;')
                   .replace('int b = 1;', 'int b = 2;')
                   .replace('int c = 1;', 'int c = 2;')
                   .replace('int d = 1;', 'int d = 2;')
                   .replace('Local() {}', 'Local() { int init = 1; }'))
        old, new = self.work / 'old', self.work / 'new'
        for directory, source in [(old, old_src), (new, new_src)]:
            pkg = directory / 'p'
            pkg.mkdir(parents=True)
            (pkg / 'Outer.java').write_text(source, encoding='utf-8')
        result = self.run_changes(old, new)
        mapped = {
            (row['new_location']['binary_class_name'], row['new_location']['method_name'],
             row['new_location']['method_descriptor'])
            for row in result['method_mappings']
        }
        expected_methods = {
            ('p.E$1', 'f', '()I'),
            ('p.E$2', 'f', '()I'),
            ('p.Outer$1', 'run', '()V'),
            ('p.Outer$1Local', 'g', '()I'),
            ('p.Outer$1Local$Member', 'z', '()I'),
            ('p.Outer$1Local$1', 'run', '()V'),
            ('p.Outer$1Other', 'h', '()I'),
            ('p.Outer$2', 'run', '()V'),
            ('p.Outer$2$1InAnon', 'q', '()I'),
            ('p.Outer$2$1', 'run', '()V'),
            ('p.Outer$3', 'run', '()V'),
            ('p.Outer$2Local', 'k', '()I'),
        }
        self.assertTrue(expected_methods <= mapped, f'missing: {expected_methods - mapped}')
        # Local class constructors capture outer/local values; their JVM descriptor must remain unresolved.
        local_ctor_edits = [
            row for row in result['changes']
            if row['new_location'] and row['new_location']['binary_class_name'] == 'p.Outer$1Local'
            and row['new_location']['method_name'] == '<init>'
        ]
        self.assertTrue(local_ctor_edits)
        self.assertTrue(all(row['new_location']['method_descriptor'] is None for row in local_ctor_edits))

    def test_jar_cross_check_resolves_reordered_anonymous_and_skips_missing(self):
        old_src = (
            'package p;\n'
            'enum Kind { A, B }\n'
            'public class Chain {\n'
            '  void call(Runnable r) { r.run(); }\n'
            '  void test(Kind k) {\n'
            '    switch (k) {\n'
            '      case A: break;\n'
            '      case B: break;\n'
            '    }\n'
            '    class UnusedLocal {\n'
            '      int v() { return 1; }\n'
            '    }\n'
            '    new Chain() { int tag() { return 1; } }.call(new Runnable() { public void run() { int x = 1; } });\n'
            '  }\n'
            '}\n'
        )
        new_src = old_src.replace('return 1;', 'return 2;').replace('int x = 1;', 'int x = 2;')
        assets = Path(os.environ.get('RECOVERY_ASSETS', ROOT / '.assets'))
        jdk = Path(os.environ.get('JAVA_HOME', assets / 'tools/jdk17'))
        javac = jdk / 'bin' / ('javac.exe' if os.name == 'nt' else 'javac')
        jars = {}
        for side, source in [('old', old_src), ('new', new_src)]:
            src_dir = self.work / side
            pkg = src_dir / 'p'
            pkg.mkdir(parents=True)
            java_file = pkg / 'Chain.java'
            java_file.write_text(source, encoding='utf-8')
            cls_dir = self.work / f'{side}_classes'
            cls_dir.mkdir()
            subprocess.run([str(javac), '--release', '8', '-g', '-d', str(cls_dir), str(java_file)],
                           check=True, capture_output=True)
            jar_path = self.work / f'{side}.jar'
            with zipfile.ZipFile(jar_path, 'w') as archive:
                for cls in sorted(cls_dir.rglob('*.class')):
                    # Intentionally omit UnusedLocal from the new JAR to test missing-class handling.
                    if side == 'new' and 'UnusedLocal' in cls.name:
                        continue
                    archive.write(cls, cls.relative_to(cls_dir).as_posix())
            jars[side] = jar_path

        result = self.run_changes(self.work / 'old', self.work / 'new',
                                  '--old-jar', jars['old'], '--new-jar', jars['new'])
        # javac numbers the argument Runnable ($1) before the receiver Chain ($2) and puts $SwitchMap at $3.
        by_method = {
            (row['new_location']['method_name'], row['new_location']['method_descriptor']):
                row['new_location']['binary_class_name']
            for row in result['changes']
            if row['scope'] == 'CODE' and row['new_location'] and row['new_location']['method_name'] in ('run', 'tag')
        }
        self.assertEqual('p.Chain$1', by_method[('run', '()V')])
        self.assertEqual('p.Chain$2', by_method[('tag', '()I')])
        # Missing local class in new JAR must stay unresolved on NEW while resolved on OLD.
        local_edits = [
            row for row in result['changes']
            if row['scope'] == 'CODE' and row['new_location'] and row['new_location']['method_name'] == 'v'
        ]
        self.assertTrue(local_edits)
        self.assertTrue(all(row['new_location']['binary_class_name'] is None for row in local_edits))
        old_local_edits = [
            row for row in result['changes']
            if row['scope'] == 'CODE' and row['old_location'] and row['old_location']['method_name'] == 'v'
        ]
        self.assertTrue(old_local_edits)
        self.assertTrue(all(row['old_location']['binary_class_name'] == 'p.Chain$1UnusedLocal'
                            for row in old_local_edits))


if __name__ == '__main__':
    unittest.main()
