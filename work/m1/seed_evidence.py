"""Resolve optional, side-specific source evidence when no exact unit survives."""

from collections import defaultdict


class SeedEvidence:
    def __init__(self, nodes, branches, cfg):
        self.nodes = nodes
        self.branches = defaultdict(set)
        self.normal = defaultdict(set)
        self.handlers = defaultdict(set)
        self.switches = set()
        for guard, target, label in branches:
            self.branches[guard].add(target)
            if label == 'DEFAULT':
                self.switches.add(guard)
        for src, dst, kind in cfg:
            if kind in ('NORMAL', 'BRANCH'):
                self.normal[src].add(dst)
            elif kind == 'EXCEPTION':
                self.handlers[src].add(dst)

    def reaches(self, starts, goal, allowed):
        seen = set()
        pending = list(starts)
        while pending:
            node = pending.pop()
            if node in seen or not allowed(node):
                continue
            if goal(node):
                return True
            seen.add(node)
            pending.extend(self.normal[node])
        return False

    def jump_guard(self, hint, line, candidates):
        low, high = hint.get('scope_start'), hint.get('scope_end')
        if not (type(low) is int and type(high) is int
                and 0 < low <= hint['start_line'] <= hint['end_line'] <= line <= high):
            return []

        def inside(node):
            return low <= self.nodes[node].get('line', 0) <= high

        def on_return_path(node):
            source = self.nodes[node].get('line')
            if source is None:
                # Iterator copies inserted at loop latches often carry no line.
                return len(self.normal[node]) == 1
            # Do not prove re-entry by falling through the code after continue.
            return low <= source <= line or source == high

        matches = []
        for guard in candidates:
            targets = self.branches.get(guard, set())
            if self.nodes[guard]['kind'] != 'GUARD' or len(targets) < 2:
                continue
            if bool(hint.get('switch')) != (guard in self.switches):
                continue
            if hint.get('jump') == 'BREAK':
                # An unnumbered intermediate unit is not proof of a loop exit.
                if any(inside(t) for t in targets) and any(
                        self.nodes[t].get('line') and not inside(t) for t in targets):
                    matches.append(guard)
            elif hint.get('jump') == 'CONTINUE' and self.reaches(
                    targets, lambda t: self.nodes[t].get('line') == low,
                    lambda t: t != guard and on_return_path(t)):
                matches.append(guard)
        return matches

    def resolve(self, row, side, nodes, calls):
        hint = row.get(side + '_seed_hint')
        if not isinstance(hint, dict) or row.get(side + '_in_lambda') or side in row.get('declaration_targets', {}):
            return []
        basis = hint.get('basis')
        line = row[side + '_location']['line']
        ctor = basis in ('CONSTRUCTOR_CALL', 'ANONYMOUS_CREATION')
        span = row.get(side + '_enclosing_statement') if ctor else hint
        if not isinstance(span, dict):
            return []
        start, end = span.get('start_line'), span.get('end_line')
        if not (type(start) is int and type(end) is int and 0 < start <= end):
            return []
        ids = [n['id'] for n in nodes if start <= n.get('line', 0) <= end]
        if ctor and not start <= line <= end:
            return []
        if basis == 'CONSTRUCTOR_CALL':
            target = hint.get('target')
            if not isinstance(target, str) or '#<init>(' not in target:
                return []
            matches = [u for u in ids if calls.get(u) == target]
        elif basis == 'ANONYMOUS_CREATION':
            owner = hint.get('owner')
            if not isinstance(owner, str) or not owner.startswith(row[side + '_location']['binary_class_name'] + '$'):
                return []
            matches = [u for u in ids if calls.get(u, '').startswith(owner + '#<init>(')]
        elif basis == 'JUMP_GUARD':
            matches = self.jump_guard(hint, line, ids)
        elif basis == 'NULL_ARGUMENT' and start > line:
            matches = [u for u in ids if calls.get(u) == hint.get('target')
                       and hint.get('argument') in self.nodes[u].get('null_arguments', [])]
        elif basis == 'NULL_GUARD' and start > line:
            sites = [n['id'] for n in nodes if n.get('line') == hint.get('call_line')
                     and n['id'] in calls and calls[n['id']] == hint.get('target')]
            if len(sites) != 1:
                return []
            matches = [u for u in ids if self.nodes[u].get('null_comparison')
                       and self.reaches(self.handlers[sites[0]], lambda t: t == u,
                                        lambda t: t == u or len(self.normal[t]) == 1)]
        else:
            return []
        return matches if len(matches) == 1 else []
