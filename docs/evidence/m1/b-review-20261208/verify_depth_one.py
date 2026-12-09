"""Independently replay M1's depth-one PDG reachability on the versioned reports."""
import argparse
from collections import defaultdict
import gzip
import hashlib
import json
from pathlib import Path

PUSH = {'CALL_ENTER', 'ACTUAL_FORMAL', 'HEAP_IN'}
POP = {'RETURN', 'EXCEPTION_RETURN', 'HEAP_OUT'}
ARCHIVES = {'introduce': '2e40f81a76cb39880da57460dad103a03ca93aa1',
            'fix': '06a8e6258910cb333d4919aaa63e1c934d9afb44'}


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def check_witness(path, site, calls, edges, valid_seeds):
    current = path['seed']
    require(current in valid_seeds, 'unexpected witness seed')
    active, outside = [], 0
    for index in path['edges']:
        require(0 <= index < len(edges), 'unknown edge index')
        u, v, kind, *token = edges[index]
        require(u == current, 'disconnected witness')
        if kind == 'DEPTH_CUTOFF_SUMMARY':
            require(len(active) + outside == 1, 'cutoff summary before bound')
        if token:
            if kind in PUSH:
                active.append(token[0])
            elif active:
                require(active.pop() == token[0], 'wrong return site')
            else:
                outside += 1
            require(len(active) + outside <= 1, 'depth exceeded')
        current = v
    require(current == site or current == calls.get(site, {}).get('outcome'), 'wrong endpoint')


def reachable_at_one(starts, adjacency, backward):
    # Three depth-one contexts: interior root, one known call, or its unknown caller.
    root, caller = -1, -2
    pending = [(u, root) for u in starts]
    visited, result, cuts = set(), set(), set()
    while pending:
        u, frame = pending.pop()
        if (u, frame) in visited:
            continue
        visited.add((u, frame))
        result.add(u)
        for v, kind, *site in adjacency[u]:
            dest = frame
            if kind == 'DEPTH_CUTOFF_SUMMARY' and frame == root:
                continue
            if site:
                require(len(site) == 1 and kind in PUSH | POP, (u, kind, site))
                token = site[0]
                if kind in (POP if backward else PUSH):
                    if frame != root:
                        cuts.add(token)
                        continue
                    dest = token
                elif frame == root:
                    dest = caller
                elif frame == caller:
                    cuts.add(token)
                    continue
                elif frame == token:
                    dest = root
                else:
                    continue
            pending.append((v, dest))
    return result, cuts


def audit(report, side, sample, repo):
    graph = report['graphs'][side]
    require(graph['max_call_depth'] == 1, 'requires depth one')
    calls = {c['site']: c for c in graph['calls']}
    nodes = graph['nodes']
    forward, reverse = defaultdict(list), defaultdict(list)
    direct, unknown = set(), set()
    for u, v, kind, *site in graph['pdg_edges']:
        forward[u].append((v, kind, *site))
        reverse[v].append((u, kind, *site))
        if kind in ('DEPTH_CUTOFF_SUMMARY', 'UNKNOWN_CALL_SUMMARY'):
            require(v == calls[u]['outcome'] and not site, (u, v, kind))
            (direct if kind == 'DEPTH_CUTOFF_SUMMARY' else unknown).add(u)
    expected_direct = {u for u,c in calls.items() if c['resolution'] == 'DIRECT'
                       and c['targets'] and set(c['targets']) == set(c['analyzed_targets'])}
    require(direct == expected_direct and unknown == calls.keys()-direct, 'summary classification')
    anchors = set(calls) | {n['id'] for n in nodes if n['kind'] == 'EXCEPTION_EXIT'
                            or n['kind'] == 'THROW' and n.get('escapes')}
    by_anchor = defaultdict(set)
    case = f'{sample}/{side}'
    diags = {(d['direction'], d.get('anchor', d.get('change_id'))):set(d['sites'])
             for d in report['diagnostics'] if d['code']=='DEPTH_LIMIT' and d['side']==side.upper()}
    seeds_by_id = {}
    for change in report['changes']:
        if change['scope'] != 'CODE':
            continue
        seeds = change[side+'_jimple'] or change.get(side+'_declaration_evidence',{}).get('nodes',[])
        if not seeds:
            continue
        seeds_by_id[change['id']] = set(seeds)
        reached, cuts = reachable_at_one(seeds, forward, False)
        require(cuts == diags.get(('FORWARD',change['id']),set()), (case,change['id'],'cut diagnostics'))
        for anchor in anchors:
            if anchor in reached or anchor in calls and calls[anchor]['outcome'] in reached:
                by_anchor[anchor].add(change['id'])
    hits = [h for h in report['affected_calls'] if h['side']==side.upper()]
    require(by_anchor.keys()=={h['anchor'] for h in hits}, (case,'anchor set'))
    rules = {i:r for i,r in enumerate(report['stage_candidates']) if r['side']==side.upper()}
    hook_lines = (repo/'work/harness/hooks'/graph['hook_table']).read_text(encoding='utf-8-sig').splitlines()
    require(len(rules)==11, (case,'hook count'))
    for i,r in rules.items():
        stage,mode,owner,method,desc=hook_lines[r['hook_line']-1].split('|')
        name=owner.replace('/','.')+'#'+method+desc
        info=graph['methods'][name]
        if mode=='enter':
            expected={info['entry']}
        else:
            expected={u for u in info['units'] if (nodes[u]['kind']=='RETURN' if mode=='exit'
                                                   else nodes[u].get('formal')==0)}
        require(r['status']=='STATIC_MATCH' and expected and set(r['hook_nodes'])==expected and
                (r['stage'],r['mode'],r['method'])==(stage,mode,name), (case,'hook',i))
    for hit in hits:
        site=hit['anchor']
        require(set(hit['change_ids'])==by_anchor[site], (case,site,'forward'))
        require(set(hit['forward_evidence'])==by_anchor[site], (case,site,'witness set'))
        for cid, witness in hit['forward_evidence'].items():
            check_witness(witness, site, calls, graph['pdg_edges'], seeds_by_id[cid])
        reached,cuts=reachable_at_one([site], reverse, True)
        guards={u for u in reached if nodes[u]['kind']=='GUARD'}
        if site in calls:
            outcome,cut2=reachable_at_one([calls[site]['outcome']], reverse, True)
            outcome_guards={u for u in outcome if nodes[u]['kind']=='GUARD'}
            require(guards==set(hit['guards_by_port']['site']) and
                    outcome_guards==set(hit['guards_by_port']['outcome']), (case,site,'ports'))
            expected={e[0] for e in reverse[site] if e[1]=='CONTROL' and nodes[e[0]]['kind']=='GUARD'}
            require(set(hit['direct_control_guards'])==expected, (case,site,'direct control'))
            reached |= outcome
            guards |= outcome_guards
            cuts |= cut2
        require(set(hit['backward_slice'])==reached and set(hit['guards'])==guards, (case,site,'slice'))
        require(cuts==diags.get(('BACKWARD',site),set()), (case,site,'cut diagnostics'))
        expected={i for i,r in rules.items() if reached.intersection(r['hook_nodes']) or
                  r['method'] in calls.get(site,{}).get('analyzed_targets',[])}
        require(expected==set(hit['stage_candidate_indices']), (case,site,'stage links'))
    print(f'{case}: {len(hits)} anchors, {sum(map(len,by_anchor.values()))} change-anchor pairs, '
          f'{len(direct)} direct summary sites, {len(rules)} static hooks. PASS')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repo',type=Path)
    repo = parser.parse_args().repo
    for sample, oid in ARCHIVES.items():
        file=repo/'docs/evidence/m1/b-history'/sample/'program_analysis.json.gz'
        data=file.read_bytes()
        require(hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()==oid, str(file))
        report=json.loads(gzip.decompress(data))
        print(f'{sample} archive SHA256 {hashlib.sha256(data).hexdigest()}')
        for side in ('old','new'):
            audit(report,side,sample,repo)
