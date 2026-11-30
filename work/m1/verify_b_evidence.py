"""Check the two versioned historical reports without a JDK or build assets."""

import argparse
from collections import Counter
import gzip
import json
from pathlib import Path

from change_set import ROOT

SAMPLES = {
    'introduce': ('00c9db7859ed4edac380b25c3be61afd9ece0e5d', '3b44fa37675c1d68298283ae4b8b45cd5771888d'),
    'fix': ('c9ad163e92fe252f23b743d694f68967a29eae7c', '51e4e39842596ece3d0d2c327911a7702607cb3e'),
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def verify(report, sample, side, sha):
    graph = report['graphs'][side]
    version = report[side + '_version']
    require(
        version['commit_sha'] == sha and graph['actual_jar_sha256'] == version['jar_sha256'],
        f'{side} version provenance',
    )
    nodes, pdg = graph['nodes'], graph['pdg_edges']
    require(all(n['id'] == i for i, n in enumerate(nodes)), 'node index mismatch')
    for edge in [*graph['cfg_edges'], *pdg]:
        require(all(0 <= n < len(nodes) for n in edge[:2]), 'dangling graph edge')
    changes = {r['id']: r for r in report['changes']}
    hits = [r for r in report['affected_calls'] if r['side'] == side.upper()]
    close_line, guard_line = (361, 357) if sample == 'fix' else ((379, 375) if side == 'old' else (357, 353))
    found_guard = False
    for hit in hits:
        anchor = nodes[hit['anchor']]
        same_guard = any(
            nodes[u]['method'] == anchor['method'] and nodes[u].get('line') == guard_line for u in hit['guards']
        )
        if (
            'HttpEngine#recover(Ljava/io/IOException;' in anchor['method']
            and anchor.get('line') == close_line
            and ' close()' in anchor.get('text', '')
            and same_guard
        ):
            found_guard = True
        require(set(hit['guards']) <= set(hit['backward_slice']), 'guard outside slice')
        require(all(nodes[u]['kind'] == 'GUARD' for u in hit['guards']), 'invalid guard')
        require(set(hit['forward_evidence']) == set(hit['change_ids']), 'missing witness')
        for cid, path in hit['forward_evidence'].items():
            current = path['seed']
            require(
                current in changes[cid][side + '_jimple'] and changes[cid]['scope'] == 'CODE', 'invalid seed'
            )
            stack = []
            for index in path['edges']:
                edge = pdg[index]
                require(edge[0] == current, 'disconnected forward witness')
                current = edge[1]
                if len(edge) == 4:
                    if edge[2] in ('CALL_ENTER', 'ACTUAL_FORMAL', 'HEAP_IN'):
                        stack.append(edge[3])
                    elif stack:
                        require(stack.pop() == edge[3], 'returned to wrong invocation')
            require(
                current == anchor['id'] or nodes[current].get('call_site') == anchor['id'],
                'witness does not reach anchor',
            )
        for i in hit['stage_candidate_indices']:
            s = report['stage_candidates'][i]
            require(s['side'] == side.upper() and hit['anchor'] in s['affected_anchors'], 'invalid hook link')
    require(found_guard, f'{sample}/{side}: retry switch missing from close() slice')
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
        f"  close L{close_line} <- retry guard L{guard_line}"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--root',
        type=Path,
        default=ROOT / 'docs/evidence/m1/b-history',
        help='Parent of introduce/ and fix/ report folders',
    )
    args = parser.parse_args()
    for sample, commits in SAMPLES.items():
        with gzip.open(args.root / sample / 'program_analysis.json.gz', 'rt', encoding='utf-8') as f:
            report = json.load(f)
        require(
            report['schema_version'] == 1 and report['status'] == 'PARTIAL', 'unexpected schema or coverage'
        )
        for side, sha in zip(('old', 'new'), commits):
            verify(report, sample, side, sha)
        require(
            any(s['status'] == 'NO_CORRESPONDENCE' for s in report['stage_comparison']),
            'missing cross-version diagnostic',
        )
    print('Verified both historical pairs.')


if __name__ == '__main__':
    main()
