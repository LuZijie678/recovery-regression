"""Statement dependence graphs. All exported integer node IDs are local to one version."""

from collections import defaultdict, deque


def reachable(start, edges):
    seen = set(start)
    queue = deque(seen)
    while queue:
        for nxt in edges[queue.popleft()]:
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return seen


def control_dependences(successors, exit_id, branch_targets=None):
    """A successor's postdominators, minus the branch's strict postdominators.

    Give non-exiting regions a conservative edge to the virtual exit, so
    postdominance does not become vacuously true in an endless loop.
    """
    predecessors = defaultdict(list)
    for u, dests in enumerate(successors):
        for v in dests:
            predecessors[v].append(u)
    no_exit = set(range(exit_id)) - reachable([exit_id], predecessors)
    for u in no_exit:
        successors[u].add(exit_id)
    full = (1 << len(successors)) - 1
    post = [full] * exit_id + [1 << exit_id]
    changed = True
    while changed:
        changed = False
        for u in reversed(range(exit_id)):
            common = full
            for v in successors[u]:
                common &= post[v]
            mask = common | (1 << u)
            if mask != post[u]:
                post[u] = mask
                changed = True
    edges = set()
    for u, dests in enumerate(successors[:-1]):
        if len(dests) < 2:
            continue
        for v in dests:
            mask = post[v] & ~(post[u] & ~(1 << u))
            while mask:
                bit = mask & -mask
                target = bit.bit_length() - 1
                edges.add((u, target))
                if branch_targets is not None and u in branch_targets:
                    branch_targets[u][target].add(v)
                mask -= bit
    return sorted(edges), sorted(no_exit)


class ExpansionLimit(Exception):
    """Discard a trial graph rather than publishing a truncated method or edge set."""


class Graph:
    def __init__(self, raw, note, node_limit=4000, edge_limit=20000):
        self.note = note
        self.guard_branches = defaultdict(list)
        self.control_branches = {}
        self.expanded_nodes = set()
        self.remaining_edges = edge_limit
        self.nodes = []
        self.cfg = []
        self.pdg = []
        self.calls = []
        self.traps = []
        self.branches = []
        self.methods = {}
        self.lines = defaultdict(list)
        self.outgoing = defaultdict(list)
        self.incoming = defaultdict(list)
        self.outcomes = {}
        self.anchors = {}
        self.entries = {}
        self.cfg_forward = defaultdict(list)
        self.cfg_backward = defaultdict(list)
        self.heap = defaultdict(lambda: [[], []])
        expanded = set(raw.get('expanded_owners', []))
        for method in sorted(raw['methods'], key=lambda m: m['method']):
            if method['method'].split('#')[0] in expanded:
                size = 3 + len(method['units']) + sum('invoke' in unit for unit in method['units'])
                if size + len(self.expanded_nodes) > node_limit:
                    raise ExpansionLimit('nodes')
                start = len(self.nodes)
                self.expanded_nodes.update(range(start, start + size))
                self.remaining_edges -= sum(e[2] not in ('DATA_LOCAL', 'CAUGHT_VALUE') for e in method['edges'])
                self.remaining_edges -= 1 + sum((u['kind'] == 'RETURN') + bool(u.get('escapes'))
                                                for u in method['units'])
                if self.remaining_edges < 0:
                    raise ExpansionLimit('edges')
            self.add_method(method)
        self.link_calls()
        # Across procedures, field identity alone does not tell us which receiver or
        # invocation wrote the value. Keep this limitation attached to the field.
        for field, (writes, reads) in sorted(self.heap.items()):
            if writes and reads and len({self.nodes[u]['method'] for u in writes + reads}) > 1:
                note('HEAP_SCOPE_LIMIT', field=field, example_write=writes[0], example_read=reads[0])

    def node(self, method, kind, **fields):
        index = len(self.nodes)
        self.nodes.append(dict(id=index, method=method, kind=kind, **fields))
        return index

    def edge(self, u, v, kind, call=None):
        if u in self.expanded_nodes or v in self.expanded_nodes:
            self.remaining_edges -= 1
            if self.remaining_edges < 0:
                raise ExpansionLimit('edges')
        edge = [u, v, kind]
        if call is not None:
            edge.append(call)
        index = len(self.pdg)
        self.pdg.append(edge)
        self.outgoing[u].append(index)
        self.incoming[v].append(index)

    def value_node(self, u):
        return self.outcomes.get(u, u)

    def add_method(self, raw):
        method, units = raw['method'], raw['units']
        start = len(self.nodes)
        local = range(len(units))
        calls = {}
        for i, item in enumerate(units):
            unit = dict(item)
            call = unit.pop('invoke', None)
            u = self.node(method, unit.pop('kind'), unit_index=i, **unit)
            if call:
                calls[u] = dict(call, site=u)
            if line := unit.get('line'):
                self.lines[method, line].append(u)
        entry = self.node(method, 'ENTRY')
        normal = self.node(method, 'NORMAL_EXIT')
        exceptional = self.node(method, 'EXCEPTION_EXIT')
        self.anchors[exceptional] = exceptional
        for u, call in calls.items():
            self.anchors[u] = u
            self.outcomes[u] = self.node(method, 'CALL_OUTCOME', call_site=u)
            call['outcome'] = self.outcomes[u]
            call['actual_defs'] = {p: [start + d for d in ds] for p, ds in call['actual_defs'].items()}
            if 'lambda_factory' in call:
                call['lambda_factory'] += start
            self.calls.append(call)
        ids = [start + i for i in local]
        self.methods[method] = dict(entry=entry, normal_exit=normal, exception_exit=exceptional, units=ids)
        self.entries[method] = dict(formals={}, returns=[])
        successors = [set() for _ in range(len(units) + 1)]
        flow = defaultdict(list)
        for i, j, kind in raw['edges']:
            u, v = start + i, start + j
            if kind in ('DATA_LOCAL', 'CAUGHT_VALUE'):
                self.edge(self.value_node(u), v, kind)
            else:
                successors[i].add(j)
                flow[u].append(v)
                self.cfg_forward[u].append(v)
                self.cfg_backward[v].append(u)
                self.cfg.append([u, v, kind])
        reads = defaultdict(set)
        virtual = len(units)
        if ids:
            self.cfg.append([entry, ids[0], 'ENTRY'])
        for i, unit in enumerate(units):
            u = start + i
            if 'formal' in unit:
                self.entries[method]['formals'][str(unit['formal'])] = u
            if unit['kind'] == 'RETURN':
                self.cfg.append([u, normal, 'RETURN'])
                successors[i].add(virtual)
                self.entries[method]['returns'].append(u)
            if unit.get('escapes'):
                successors[i].add(virtual)
                self.cfg.append([u, exceptional, 'ESCAPE'])
                self.edge(self.value_node(u), exceptional, 'EXCEPTION_VALUE')
                if unit['kind'] == 'THROW':
                    self.anchors[u] = u
            for field in unit.get('reads', []):
                reads[field].add(u)
                self.heap[field][1].append(u)
        branch_targets = {}
        for b, t, label in raw['branches']:
            if t in successors[b]:
                self.guard_branches[start + b].append(dict(target=start + t, label=label))
                branch_targets.setdefault(b, defaultdict(set))
        control, no_exit = control_dependences(successors, virtual, branch_targets)
        if no_exit:
            self.note('NONEXITING_REGION', method=method, units=[start + i for i in no_exit])
        for i, j in control:
            if j == virtual:
                continue
            u, v = start + i, start + j
            self.edge(self.value_node(u), v, 'CONTROL')
            if i in branch_targets:
                targets = branch_targets[i][j]
                self.control_branches[u, v] = [b['label'] for b in self.guard_branches[u]
                                               if b['target'] - start in targets]
        # Entry controls the whole activation. The local control edges above retain
        # the additional predicates that decide whether a particular statement runs.
        for u in ids:
            self.edge(entry, u, 'ENTRY_CONTROL')
        for i, unit in enumerate(units):
            u = start + i
            if writes := unit.get('writes'):
                later = reachable(flow[u], flow)
                for field in writes:
                    self.heap[field][0].append(u)
                    for r in sorted(later & reads[field]):
                        self.edge(u, r, 'DATA_HEAP_MAY')
        self.branches.extend([start + b, start + t, label] for b, t, label in raw['branches'])
        self.traps.extend([method, start + b, start + e, start + h, t] for b, e, h, t in raw['traps'])

    def link_calls(self):
        for call in self.calls:
            site, outcome = call['site'], call['outcome']
            supported = sorted(set(call['targets']) & self.methods.keys())
            call['analyzed_targets'] = supported
            if call['resolution'] == 'LAMBDA_FACTORY':
                # Creating a functional object does not execute its implementation.
                target = self.methods.get(call['lambda_target'])
                call['lambda_entry'] = target['entry'] if target else None
                self.edge(site, outcome, 'LAMBDA_FACTORY_SUMMARY')
                if not target:
                    self.note('LAMBDA_TARGET_UNAVAILABLE', node=site, target=call['lambda_target'])
                continue
            if call['resolution'] != 'DIRECT' or len(supported) != len(call['targets']) or not supported:
                self.note(
                    'CALL_TARGET_INCOMPLETE', node=site, target=call['declared'], resolution=call['resolution']
                )
                self.edge(site, outcome, 'UNKNOWN_CALL_SUMMARY')
            else:
                self.edge(site, outcome, 'DEPTH_CUTOFF_SUMMARY')
            # Execution and data returned by an invocation are separate ports.
            # Returning to one call site must never enter another site's activation.
            if supported:
                previous = reachable(self.cfg_backward[site], self.cfg_backward)
                after = reachable(self.cfg_forward[site], self.cfg_forward)
            for method in supported:
                callee = self.methods[method]
                self.edge(site, callee['entry'], 'CALL_ENTER', site)
                # All receiver objects of a declared field may alias. Connect a
                # caller write before this call to callee reads, and callee writes
                # to caller reads after this call. Keep the call-site token.
                for u in callee['units']:
                    for field in self.nodes[u].get('reads', []):
                        for w in self.heap[field][0]:
                            if w in previous:
                                self.edge(w, u, 'HEAP_IN', site)
                    for field in self.nodes[u].get('writes', []):
                        for r in self.heap[field][1]:
                            if r in after:
                                self.edge(u, r, 'HEAP_OUT', site)
                info = self.entries[method]
                for p, formal in info['formals'].items():
                    for d in call['actual_defs'].get(p, []):
                        self.edge(self.value_node(d), formal, 'ACTUAL_FORMAL', site)
                for u in info['returns']:
                    self.edge(u, outcome, 'RETURN', site)
                self.edge(callee['exception_exit'], outcome, 'EXCEPTION_RETURN', site)

    def export(self):
        return dict(
            nodes=self.nodes,
            methods=self.methods,
            cfg_edges=self.cfg,
            branches=self.branches,
            traps=self.traps,
            pdg_edges=self.pdg,
            calls=self.calls,
            call_scope='Concrete methods of selected owners in this artifact. Virtual dispatch over selected receivers.',
        )

    def walk(self, seeds, depth, backward=False):
        """Search realizable paths from an interior point. Initial callers are unknown.
        A state records unmatched outward frames and the active stack of known sites.
        """
        edges = self.incoming if backward else self.outgoing
        pred = {(u, 0, ()): None for u in seeds}
        queue = deque(pred)
        first = {}
        cuts = set()
        used = 0
        while queue:
            state = queue.popleft()
            u, outer, stack = state
            first.setdefault(u, state)
            for index in edges[u]:
                e = self.pdg[index]
                v = e[0] if backward else e[1]
                frames, outside = stack, outer
                if e[2] == 'DEPTH_CUTOFF_SUMMARY':
                    if outer + len(stack) < depth:
                        continue
                elif len(e) == 4:
                    site = e[3]
                    entering = e[2] in ('CALL_ENTER', 'ACTUAL_FORMAL', 'HEAP_IN')
                    if entering != backward:
                        if outer + len(stack) >= depth:
                            cuts.add(site)
                            continue
                        frames = stack + (site,)
                    elif stack:
                        if stack[-1] != site:
                            continue
                        frames = stack[:-1]
                    else:
                        if outer >= depth:
                            cuts.add(site)
                            continue
                        outside += 1
                nxt = (v, outside, frames)
                if nxt not in pred:
                    pred[nxt] = (state, index)
                    used = max(used, outside + len(frames))
                    queue.append(nxt)
        return first, pred, sorted(cuts), used


def witness(state, pred):
    path = []
    while pred[state] is not None:
        state, edge = pred[state]
        path.append(edge)
    return dict(seed=state[0], edges=list(reversed(path)))
