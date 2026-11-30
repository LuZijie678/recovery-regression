"""Populate the locked JARs used by A+B, the Soot baseline and historical builds."""

import argparse
import csv
import os
from pathlib import Path
import shutil
import tempfile
from urllib.request import urlopen

from change_set import ROOT, digest

CENTRAL = 'https://repo.maven.apache.org/maven2/'
RENAMED = {
    'soot-4.5.0-all': 'org/soot-oss/soot/4.5.0/soot-4.5.0-jar-with-dependencies',
    'gumtree-core-3.0.0': 'com/github/gumtreediff/core/3.0.0/core-3.0.0',
    'gumtree-gen.jdt-3.0.0': 'com/github/gumtreediff/gen.jdt/3.0.0/gen.jdt-3.0.0',
    'jdt-core-3.26.0': 'org/eclipse/jdt/org.eclipse.jdt.core/3.26.0/org.eclipse.jdt.core-3.26.0',
}
GROUPS = {
    'classindex': 'org/atteo/classindex',
    'failureaccess': 'com/google/guava',
    'fastutil-core': 'it/unimi/dsi',
    'gson': 'com/google/code/gson',
    'guava': 'com/google/guava',
    'jgrapht-core': 'org/jgrapht',
    'org.osgi.service.prefs': 'org/osgi',
    'simmetrics-core': 'com/github/mpkorstanje',
    'okio': 'com/squareup/okio',
    'okhttp': 'com/squareup/okhttp3',
}


def artifact(stem):
    if stem in RENAMED:
        return RENAMED[stem]
    # The first hyphen followed by a digit starts the Maven version (e.g. 33.2.1-jre).
    import re

    name, version = re.split(r'-(?=\d)', stem, maxsplit=1)
    group = 'org/eclipse/platform' if name.startswith('org.eclipse.') else GROUPS[name]
    return f'{group}/{name}/{version}/{stem}'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Verify without downloading.')
    args = parser.parse_args()
    assets = Path(os.environ.get('RECOVERY_ASSETS', ROOT / '.assets')).resolve()
    with (ROOT / 'tools/dependency-lock.csv').open(encoding='utf-8-sig') as lock:
        for row in csv.DictReader(lock):
            path = Path(row['path'])
            if path.parent.as_posix() != 'work/m1/tools/lib' and path.name not in {
                'okio-1.6.0.jar',
                'okio-1.7.0.jar',
                'okhttp-3.2.0.jar',
            }:
                continue
            target = assets / path
            if target.is_file():
                if digest(target) != row['sha256']:
                    raise ValueError(f'SHA-256 mismatch in existing file: {target}')
            elif args.check:
                raise FileNotFoundError(target)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=target.parent) as d:
                    temp = Path(d) / path.name
                    with urlopen(CENTRAL + artifact(path.stem) + '.jar', timeout=90) as response, temp.open(
                        'wb'
                    ) as f:
                        shutil.copyfileobj(response, f)
                    if digest(temp) != row['sha256']:
                        raise ValueError(f'Downloaded SHA-256 mismatch: {path.name}')
                    os.replace(temp, target)
            print('verified', path)


if __name__ == '__main__':
    main()
