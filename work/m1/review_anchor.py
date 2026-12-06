"""Read an archived anchor, its forward witness and unchanged guards."""

import argparse
import gzip
import json
from pathlib import Path
import sys


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('report', type=Path)
    p.add_argument('--side', choices=['old', 'new'], required=True)
    method = p.add_mutually_exclusive_group(required=True)
    method.add_argument('--method', help='Substring of binary.owner#method(descriptor)')
    method.add_argument('--exact-method', help='Full binary.owner#method(descriptor)')
    p.add_argument('--line', type=int, required=True)
    p.add_argument('--change', help='Display a particular A change ID (default: first associated change)')
    args = p.parse_args()
    opener = gzip.open if args.report.suffix == '.gz' else open
    with opener(args.report, 'rt', encoding='utf-8') as f:
        result = json.load(f)
    g = result['graphs'][args.side]
    nodes = g.get('nodes', [])

    def label(i):
        node = nodes[i]
        return f"{node['method']} L{node.get('line','?')}  {node.get('text',node['kind'])}"

    if args.exact_method:
        methods = {args.exact_method}
    else:
        methods = {name for name in g.get('methods', {}) if args.method in name}
        if len(methods) > 1:
            print(
                'Method substring matches multiple methods; use --exact-method to select one:\n'
                + '\n'.join(f'  {name}' for name in sorted(methods)),
                file=sys.stderr,
            )
    matches = []
    print(f"{args.side.upper()}  status={g['status']}  commit={result[args.side+'_version'].get('commit_sha')}")
    for a in result['affected_calls']:
        if a['side'] != args.side.upper():
            continue
        u = nodes[a['anchor']]
        if u['method'] not in methods or u.get('line') != args.line:
            continue
        cid = args.change or a['change_ids'][0]
        if cid not in a['forward_evidence']:
            continue
        matches.append((a, cid))
    if not matches:
        p.exit(1, 'No matching affected anchor in this report.\n')
    if len({nodes[a['anchor']]['method'] for a, _ in matches}) > 1:
        p.exit(2, 'Multiple methods match this anchor query; use --exact-method.\n')
    for a, cid in matches:
        print(f"\nANCHOR {a['anchor']}  {label(a['anchor'])}\nCHANGES {', '.join(a['change_ids'])}")
        path = a['forward_evidence'][cid]
        print(f"FORWARD {cid}  {label(path['seed'])}")
        for index in path['edges']:
            _, target, kind, *_ = g['pdg_edges'][index]
            print(f"  {kind} -> {label(target)}")
        print(f"BACKWARD {len(a['backward_slice'])} nodes; {len(a['guards'])} guards")
        if 'guards_by_port' in a:
            site, outcome = (set(a['guards_by_port'][k]) for k in ('site', 'outcome'))
            for title, group in [('DIRECT control of call site', a['direct_control_guards']),
                                 ('SITE only', site - outcome), ('OUTCOME only', outcome - site),
                                 ('BOTH ports', site & outcome)]:
                print(f"  {title} ({len(group)})")
                for i in sorted(group):
                    print(f"    {label(i)}")
        else:
            for i in a['guards']:
                print(f"  {label(i)}")
        print('STAGES', sorted({result['stage_candidates'][i]['stage'] for i in a['stage_candidate_indices']}))


if __name__ == '__main__':
    main()
