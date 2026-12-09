import functools, gzip, hashlib, json, os, subprocess, sys
from collections import Counter
from pathlib import Path

repo, history, jars = map(Path,sys.argv[1:])
sys.path.insert(0,str(repo/'work/m1'))
from audit_statement_evidence import audit_side, disassembly, method_id

@functools.cache
def source(commit,path):
    return subprocess.check_output(['git','-C',history,'show',f'{commit}:{path}']).decode().splitlines()

@functools.cache
def methods(jar,owner):
    return disassembly(subprocess.check_output(['javap','-p','-s','-l','-c','-constants','-classpath',jar,owner],encoding='utf8'),owner)

base=repo/'docs/evidence/m1'
evidence=json.loads((base/'statement-evidence.json').read_bytes())
for case,expected in evidence['samples'].items():
    data=(base/'b-history'/case/'program_analysis.json.gz').read_bytes()
    assert hashlib.sha256(data).hexdigest()==expected['archive_sha256']
    r=json.loads(gzip.decompress(data))
    gaps={row['mapping_index']:row for row in expected['gaps']}
    counts=Counter()
    unmatched=set()
    for side in ('old','new'):
        jar=jars/case/(side+'.jar')
        m=json.loads(jar.with_suffix('.manifest.json').read_bytes())
        assert m['commit_sha']==r[side+'_version']['commit_sha'] and m['source_tree_sha256']==r[side+'_version']['source_tree_sha256']
        assert hashlib.sha256(jar.read_bytes()).hexdigest()==m['jar_sha256']
        print(case,side,'independent build',m['jar_sha256'])
    for i,row in enumerate(r['statement_mappings']):
        paths=[row[s+'_location']['path'].split('/') for s in ('old','new')]
        if not all(p[0] in ('okhttp','okhttp-urlconnection','okhttp-ws') and p[1:4]==['src','main','java'] for p in paths): continue
        counts['all']+=1
        if all(row[s+'_jimple'] for s in ('old','new')):
            counts['located']+=1
            continue
        unmatched.add(i)
        gap=gaps[i]
        if all(row.get(s+'_source_role')=='STRUCTURAL_ONLY' and gap[s]['status']=='structural' for s in ('old','new')):
            counts['structural']+=1
            continue
        for s in ('old','new'):
            loc=row[s+'_location']; side=gap[s]; graph=r['graphs'][s]; method=method_id(loc)
            assert side['location']==loc
            commit=r[s+'_version']['commit_sha']
            lines=source(commit,loc['path'])
            fresh=audit_side(loc,lines,methods(jars/case/(s+'.jar'),loc['binary_class_name'])[method],
                             [n for n in graph['nodes'] if n['method']==method],graph,{})
            assert json.loads(json.dumps(fresh))==side,(case,i,s)
        assert gap['old']['kind']==gap['new']['kind']
        counts[gap['old']['kind']]+=1
    assert unmatched==set(gaps)
    exe=counts['all']-counts['structural']
    direct=exe-counts['boolean_store']-counts['continue']
    assert counts['located']==direct
    print(case,dict(counts),'AST/executable/direct denominators:',counts['all'],exe,direct,'unknown:',direct-counts['located'])
