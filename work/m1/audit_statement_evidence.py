"""Audit uncaptured statement pairs against same-commit class files and archived Jimple."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import functools
import json
import os
from pathlib import Path
import re
import subprocess

from change_set import ROOT, digest, git
from verify_b_evidence import ARCHIVE, REPORT, SAMPLES, method_id, read_report, require, source_scope

SIDES = ('old', 'new')
JAVA_TOKEN = re.compile(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[{}]', re.S)
LOCAL = re.compile(r'(?:final\s+)?[\w.$<>\[\], ?]+\s+(\w+)\s*;\Z')
BOOLEAN = re.compile(r'(?:boolean\s+)?(\w+)\s*=\s*(true|false)\s*;\Z')


@dataclass
class Method:
    instructions: dict = field(default_factory=dict)
    lines: dict = field(default_factory=dict)
    locals: list = field(default_factory=list)
    handlers: list = field(default_factory=list)
    switches: dict = field(default_factory=lambda: defaultdict(dict))

    def line_at(self, pc):
        return self.lines.get(max((start for start in self.lines if start <= pc), default=-1))


def disassembly(text, owner):
    methods = {}
    header = section = method = switch = None
    for raw in text.splitlines():
        line = raw.strip()
        if re.match(r'^  \S', raw):
            header, section, method, switch = line, None, None, None
        if line.startswith('descriptor:'):
            descriptor = line.split()[-1]
            if descriptor.startswith('('):
                name = '<clinit>' if header == 'static {};' else header.split('(')[0].split()[-1]
                method = methods.setdefault(owner + '#' + ('<init>' if name == owner else name) + descriptor, Method())
        if method is None:
            continue
        if line in ('Code:', 'LineNumberTable:', 'LocalVariableTable:', 'Exception table:'):
            section = line
        if section == 'Code:':
            row = re.match(r'(\d+):\s+([a-z][\w]*)\s*(.*?)\s*(?://.*)?$', line)
            case = re.fullmatch(r'(-?\d+|default):\s+(\d+)', line)
            if row:
                pc, op, operand = row.groups()
                method.instructions[int(pc)] = (op, operand)
                switch = int(pc) if op in ('lookupswitch', 'tableswitch') else None
            elif case and switch is not None:
                label, target = case.groups()
                method.switches[switch][label] = int(target)
        elif section == 'LineNumberTable:':
            row = re.fullmatch(r'line (\d+): (\d+)', line)
            if row:
                number, pc = map(int, row.groups())
                method.lines[pc] = number
        elif section == 'LocalVariableTable:':
            row = re.fullmatch(r'(\d+)\s+(\d+)\s+(\d+)\s+(\S+)\s+(\S+)', line)
            if row:
                start, length, slot, name, signature = row.groups()
                method.locals.append((int(start), int(start) + int(length), int(slot), name, signature))
        elif section == 'Exception table:':
            row = re.fullmatch(r'(\d+)\s+(\d+)\s+(\d+)\s+(?:Class )?(\S+)', line)
            if row:
                start, end, handler, caught = row.groups()
                method.handlers.append((int(start), int(end), int(handler), caught.replace('/', '.')))
    return methods


def slot_at(op, operand, operation):
    match = re.fullmatch(r'[ialfd](?:' + operation + r')(?:_(\d+)|_w)?', op)
    return int(match[1] or operand.split()[0]) if match else None


def local_stores(method, name, line, signature=None):
    pcs = list(method.instructions)
    following = dict(zip(pcs, pcs[1:]))
    for pc, (op, operand) in method.instructions.items():
        slot = slot_at(op, operand, 'store')
        matching = [
            (start, end) for start, end, index, variable, typ in method.locals
            if index == slot and variable == name and (signature is None or typ == signature)
            and (start <= pc < end or start == following.get(pc))
            and (signature is not None or (method.line_at(start) or 0) >= line)
        ]
        if len(matching) == 1 and (method.line_at(pc) or 0) >= line:
            yield pc, slot, matching[0]


def reaching_reads(method, store, slot, scope):
    """Follow control flow until this value is overwritten or leaves its local-variable scope."""
    pcs = list(method.instructions)
    following = dict(zip(pcs, pcs[1:]))
    pending = [following.get(store)]
    seen, reads = set(), []
    while pending:
        pc = pending.pop()
        if pc in seen or pc not in method.instructions or not scope[0] <= pc < scope[1]:
            continue
        seen.add(pc)
        op, operand = method.instructions[pc]
        if slot_at(op, operand, 'store') == slot or op.startswith('iinc') and int(operand.split(',')[0]) == slot:
            continue
        if slot_at(op, operand, 'load') == slot:
            consumer = following.get(pc)
            next_op, next_operand = method.instructions.get(consumer, ('', ''))
            entry = dict(pc=pc, line=method.line_at(pc), consumer_pc=consumer, consumer_opcode=next_op)
            if next_op.startswith('if'):
                target = int(next_operand.split()[0])
                entry['branch_target_pc'] = target
                entry['branch_target_line'] = method.line_at(target)
                entry['fallthrough_line'] = method.line_at(following[consumer])
            reads.append(entry)
        if pc in method.switches:
            pending.extend(method.switches[pc].values())
        elif op.startswith(('if', 'goto')):
            pending.append(int(operand.split()[0]))
            if op.startswith('if'):
                pending.append(following.get(pc))
        elif not op.endswith('return') and op != 'athrow':
            pending.append(following.get(pc))
        pending.extend(handler for start, end, handler, _ in method.handlers if start <= pc < end)
    return sorted(reads, key=lambda entry: entry['pc'])


def block_end(lines, first):
    text = '\n'.join(lines[first - 1:])
    depth = 0
    for token in JAVA_TOKEN.finditer(text):
        if token[0] == '{':
            depth += 1
        elif token[0] == '}':
            depth -= 1
            if depth == 0:
                return first + text.count('\n', 0, token.start())
    return None


def bytecode_back_edges(method, first, end):
    return [dict(source_pc=pc, target_pc=target, source_line=method.line_at(pc), target_line=method.line_at(target))
            for pc, (op, operand) in method.instructions.items() if op.startswith(('goto', 'if'))
            and (target := int(operand.split()[0])) < pc
            and first <= (method.line_at(target) or 0) <= (method.line_at(pc) or 0) <= end]


def audit_side(location, lines, method, nodes, graph, constants):
    line = location['line']
    text = lines[line - 1][location['column'] - 1:].strip()
    result = dict(location=location, source=text, status='unresolved')
    if match := BOOLEAN.fullmatch(text):
        name, value = match.groups()
        pcs = list(method.instructions)
        previous = dict(zip(pcs[1:], pcs))
        stores = [(pc, slot, scope) for pc, slot, scope in local_stores(method, name, line, 'Z')
                  if method.line_at(pc) == line
                  and method.instructions.get(previous.get(pc), ('', ''))[0] == 'iconst_' + ('1' if value == 'true' else '0')]
        require(len(stores) == 1, f'cannot verify Boolean store in {method_id(location)} line {line}')
        pc, slot, scope = stores[0]
        reads = reaching_reads(method, pc, slot, scope)
        for read in reads:
            nodes_at_read = [
                node['id'] for node in nodes
                if read['consumer_opcode'] in ('ifeq', 'ifne') and node.get('line') == read['line']
                and node['kind'] == 'GUARD'
            ]
            operator = {'ifeq': '==', 'ifne': '!='}.get(read['consumer_opcode'])
            literal = int(value == 'true')
            matches = []
            for ref in nodes_at_read:
                node = graph['nodes'][ref]
                if not node['text'].startswith(f'if {literal} {operator} 0 goto '):
                    continue
                successors = {label: graph['nodes'][target].get('line')
                              for origin, target, label in graph['branches'] if origin == ref}
                if successors == {'TRUE': read['branch_target_line'], 'FALSE': read['fallthrough_line']}:
                    matches.append(ref)
            read['jimple_guard_candidates'] = nodes_at_read
            if len(matches) == 1:
                read['matched_jimple_use'] = matches[0]
        status = 'bytecode_and_jimple_use' if reads and all('matched_jimple_use' in read for read in reads) else 'bytecode_only'
        return dict(result, kind='boolean_store', status=status, variable=name, value=value == 'true',
                    constant_pc=previous[pc], store_pc=pc, slot=slot, slot_scope=scope, reachable_reads=reads)

    if re.match(r'^(try\b|do\s*\{|(?:for|while)\s*\()', text) and '{' in text:
        end = block_end(lines, line)
        require(end is not None, f'no closing brace in {method_id(location)} line {line}')
        if text.startswith('try'):
            catches = [entry for entry in method.handlers
                       if line <= (method.line_at(entry[0]) or 0) <= end
                       and (method.line_at(entry[2]) or 0) >= end]
            trap_candidates = []
            for key, begin, finish, handler, caught in graph['traps']:
                if key != method_id(location):
                    continue
                protected_lines = {
                    node['line'] for node in nodes if begin <= node['id'] < finish and node.get('line')
                }
                if any(method.line_at(start) in protected_lines
                       and (caught == kind or kind == 'any' and caught == 'java.lang.Throwable')
                       for start, _, _, kind in catches):
                    trap_candidates.append(dict(begin=begin, end=finish, handler=handler, caught=caught))
            return dict(result, kind='try_block', status='structural' if catches else 'unresolved', end_line=end,
                        exception_table=[
                            dict(start_pc=a, end_pc=b, handler_pc=c, caught=t, start_line=method.line_at(a),
                                 handler_line=method.line_at(c)) for a, b, c, t in catches
                        ], jimple_trap_candidates=trap_candidates)
        back_edges = bytecode_back_edges(method, line, end)
        return dict(result, kind='loop_header', status='structural' if back_edges else 'unresolved', end_line=end,
                    bytecode_back_edges=back_edges, jimple_back_edges=[
                        dict(source=a, target=b, kind=kind)
                        for a, b, kind in graph['cfg_edges'] if b < a and kind in ('NORMAL', 'BRANCH')
                        and graph['nodes'][a]['method'] == method_id(location)
                        and line <= (graph['nodes'][b].get('line') or 0)
                        <= (graph['nodes'][a].get('line') or 0) <= end
                    ])

    if match := re.fullmatch(r'(?:case\s+(\w+)|(default))\s*:\s*(?://.*)?', text):
        label = (constants.get(match[1]) if match[1] is not None else 'default')
        targets = [(pc, cases[label]) for pc, cases in method.switches.items() if label in cases]
        refs = [entry for entry in graph['branches']
                if label is not None and entry[2] == ('DEFAULT' if label == 'default' else label)
                and graph['nodes'][entry[0]]['method'] == method_id(location)]
        return dict(result, kind='switch_label', status='structural' if len(targets) == 1 and len(refs) == 1 else 'unresolved',
                    selector=label, bytecode_targets=[dict(switch_pc=a, target_pc=b, target_line=method.line_at(b))
                                                     for a, b in targets], jimple_branches=refs)

    if not text.startswith('continue') and (match := LOCAL.fullmatch(text)):
        stores = list(local_stores(method, match[1], line))
        return dict(result, kind='local_declaration', status='structural' if stores else 'unresolved',
                    variable=match[1], stores=[dict(pc=pc, slot=slot, line=method.line_at(pc), scope=scope)
                                              for pc, slot, scope in stores])
    if text == 'continue;':
        for first in range(line - 1, 0, -1):
            if not re.match(r'^\s*(?:while|for)\s*\(.*\{', lines[first - 1]):
                continue
            end = block_end(lines, first)
            if end is not None and end >= line:
                edges = bytecode_back_edges(method, first, end)
                return dict(result, kind='continue', status='context_only' if edges else 'unresolved',
                            enclosing_loop=dict(first_line=first, last_line=end), bytecode_back_edges=edges)
        return dict(result, kind='continue')
    return dict(result, kind='other')


def multi_candidate_samples(report, source, sample):
    categories = ('CALL', 'GUARD', 'RETURN', 'THROW')
    chosen, seen = [], set()
    graphs = report['graphs']
    anchor_line = 357 if sample == 'introduce' else 361
    focus = set().union(*(
        set(hit['backward_slice']) for hit in report['affected_calls'] if hit['side'] == 'NEW'
        and graphs['new']['nodes'][hit['anchor']].get('line') == anchor_line
        and '#recover(' in graphs['new']['nodes'][hit['anchor']]['method']
        and 'close()' in graphs['new']['nodes'][hit['anchor']].get('text', '')
    ))
    require(focus, f'{sample}: missing recovery close() slice')
    exception = {a for a, _, kind in graphs['new']['cfg_edges'] if kind == 'EXCEPTION'}
    rows = [row for row in report['statement_mappings']
            if source_scope(row['old_location'], row['new_location']) == 'main'
            and all(row[side + '_jimple'] for side in SIDES)
            and any(len(row[side + '_jimple']) > 1 for side in SIDES)]
    for category in categories:
        eligible = []
        for row in rows:
            ids = row['new_jimple']
            kinds = {graphs['new']['nodes'][ref]['kind'] for ref in ids}
            if category == 'THROW':
                if not (set(ids) & exception or 'THROW' in kinds):
                    continue
                explicit_throw = int('THROW' in kinds)
            elif category in kinds:
                explicit_throw = 0
            else:
                continue
            loc = row['new_location']
            eligible.append(((-explicit_throw, -len(set(ids) & focus), loc['path'], loc['line'], loc['column']), row))
        count = 0
        for _, row in sorted(eligible, key=lambda item: item[0]):
            loc = row['new_location']
            key = (method_id(loc), loc['line'])
            if key in seen:
                continue
            seen.add(key)
            evidence = {}
            for side in SIDES:
                loc = row[side + '_location']
                commit = report[side + '_version']['commit_sha']
                candidates = [graphs[side]['nodes'][ref] for ref in row[side + '_jimple']]
                evidence[side] = dict(location=loc, source=source(commit, loc['path'])[loc['line'] - 1].strip(),
                                      nodes=candidates, caught_exception_nodes=[
                                          node['id'] for node in candidates if '@caughtexception' in node.get('text', '')
                                      ])
            chosen.append(dict(category='exception' if category == 'THROW' else category.lower(),
                               in_recovery_slice=sorted(set(row['new_jimple']) & focus), **evidence))
            count += 1
            if count == 2:
                break
        require(count == 2, f'{sample}: insufficient candidates for {category}')
    return chosen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--history', type=Path, required=True, help='Local OkHttp Git repository')
    parser.add_argument('--artifacts', type=Path, required=True, help='Directory containing the sample JARs')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    assets = Path(os.environ.get('RECOVERY_ASSETS') or ROOT / '.assets')
    jdk = Path(os.environ.get('JAVA_HOME') or assets / 'tools/jdk17')
    javap = jdk / 'bin' / ('javap.exe' if os.name == 'nt' else 'javap')

    @functools.cache
    def source(commit, path):
        return git(args.history, 'show', f'{commit}:{path}').decode('utf-8').splitlines()

    @functools.cache
    def class_text(jar, owner):
        return subprocess.check_output([javap, '-c', '-l', '-p', '-s', '-constants', '-classpath', jar, owner],
                                       encoding='utf-8')

    @functools.cache
    def methods(jar, owner):
        return disassembly(class_text(jar, owner), owner)

    @functools.cache
    def imported_constants(jar, commit, path):
        constants = {}
        for line in source(commit, path):
            match = re.fullmatch(r'import static ([\w.]+)\.(HTTP_\w+);', line.strip())
            if match:
                owner, name = match.groups()
                value = re.search(r'\b' + name + r' = (\d+);', class_text(jar, owner))
                if value:
                    constants[name] = value[1]
        return constants

    result = dict(path_base='repository root', samples={})
    for sample, commits in SAMPLES.items():
        report = read_report(ARCHIVE / sample)
        jars = {side: args.artifacts / sample / f'{side}.jar' for side in SIDES}
        for side, commit in zip(SIDES, commits):
            version = report[side + '_version']
            require(commit == version['commit_sha'] and digest(jars[side]) == version['jar_sha256'],
                    f'{sample}/{side}: audit JAR or commit differs from archive')
        graphs = report['graphs']
        by_method = {side: defaultdict(list) for side in SIDES}
        for side in SIDES:
            for node in graphs[side]['nodes']:
                by_method[side][node['method']].append(node)
        gaps = []
        for index, row in enumerate(report['statement_mappings']):
            if source_scope(row['old_location'], row['new_location']) != 'main':
                continue
            if all(row[side + '_jimple'] for side in SIDES):
                continue
            entry = dict(mapping_index=index)
            for side, commit in zip(SIDES, commits):
                loc = row[side + '_location']
                method = methods(jars[side], loc['binary_class_name'])[method_id(loc)]
                entry[side] = audit_side(loc, source(commit, loc['path']), method,
                                         by_method[side][method_id(loc)], graphs[side],
                                         imported_constants(jars[side], commit, loc['path']))
            if all(row.get(side + '_source_role') == 'STRUCTURAL_ONLY' for side in SIDES):
                require(entry['old']['status'] == 'structural' and entry['new']['status'] == 'structural',
                        f'{sample}: STRUCTURAL_ONLY pair {index} lacks bytecode structural confirmation')
                entry['source_role'] = 'STRUCTURAL_ONLY'
            gaps.append(entry)
        statuses = Counter(
            entry['old']['status'] if entry['old']['status'] == entry['new']['status'] else 'mixed_evidence'
            for entry in gaps
        )
        main_pairs = [row for row in report['statement_mappings']
                      if source_scope(row['old_location'], row['new_location']) == 'main']
        both_located = sum(1 for row in main_pairs if all(row[side + '_jimple'] for side in SIDES))
        structural_only = sum(1 for entry in gaps if entry.get('source_role') == 'STRUCTURAL_ONLY')
        folded_boolean = sum(
            1 for entry in gaps
            if entry['old']['kind'] == 'boolean_store' and entry['new']['kind'] == 'boolean_store'
            and entry['old']['status'] == 'bytecode_and_jimple_use'
            and entry['new']['status'] == 'bytecode_and_jimple_use'
        )
        finally_inlined_continue = sum(
            1 for entry in gaps
            if entry['old']['kind'] == 'continue' and entry['new']['kind'] == 'continue'
            and entry['old']['status'] == 'context_only'
            and entry['new']['status'] == 'context_only'
        )
        explained = structural_only + folded_boolean + finally_inlined_continue
        unexplained = len(gaps) - explained
        executable_total = len(main_pairs) - structural_only
        jimple_locatable_total = executable_total - folded_boolean - finally_inlined_continue
        coverage_tiers = dict(
            ast_total=len(main_pairs),
            ast_both_located=both_located,
            structural_only=structural_only,
            executable_total=executable_total,
            executable_both_located=both_located,
            compiler_or_ir_non_direct=dict(
                folded_boolean=folded_boolean,
                finally_inlined_continue=finally_inlined_continue,
            ),
            jimple_locatable_total=jimple_locatable_total,
            jimple_locatable_both_located=both_located,
            unexplained_unlocated=unexplained,
        )
        result['samples'][sample] = dict(commits=dict(zip(SIDES, commits)),
                                         archive_sha256=digest(ARCHIVE / sample / REPORT),
                                         jar_sha256={side: report[side + '_version']['jar_sha256'] for side in SIDES},
                                         coverage_tiers=coverage_tiers,
                                         gap_summary=dict(statuses),
                                         gaps=gaps, multi_candidate_samples=multi_candidate_samples(report, source, sample))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
