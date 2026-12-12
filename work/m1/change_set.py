"""Resolve version inputs and run the M1 A source analyzer."""

import argparse
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'work/m1/out'
PACKAGE = re.compile(r'^\s*package\s+([\w.]+)\s*;', re.MULTILINE)
HUNK = re.compile(rb'^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@', re.MULTILINE)


def git(repo, *args, **kwargs):
    return subprocess.run(['git', '--no-replace-objects', '-C', str(repo), *args],
                          check=True, stdout=subprocess.PIPE, **kwargs).stdout


def resolve_commit(repo, ref):
    return git(repo, 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}').decode('ascii').strip()


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def checked_path(root, name):
    path = root / name
    if not path.resolve().is_relative_to(root.resolve()) or path.is_symlink():
        raise ValueError(f'Unsupported source path: {name}')
    return path


def extract_java(repo, commit, root, extra_paths=()):
    root.mkdir()
    entries = []
    for record in git(repo, 'ls-tree', '-rz', commit).split(b'\0'):
        if not record:
            continue
        meta, name = record.split(b'\t', 1)
        if not name.endswith(b'.java') and name not in extra_paths:
            continue
        mode, kind, oid = meta.split()
        if kind != b'blob' or mode not in (b'100644', b'100755'):
            raise ValueError(f'Unsupported source tree entry: {name!r}')
        entries.append((oid, name.decode('utf-8')))
    with tempfile.TemporaryFile(dir=root.parent) as requests:
        requests.write(b''.join(oid + b'\n' for oid, _ in entries))
        requests.seek(0)
        with subprocess.Popen(['git', '--no-replace-objects', '-C', str(repo), 'cat-file', '--batch'],
                              stdin=requests, stdout=subprocess.PIPE) as process:
            try:
                for oid, name in entries:
                    header = process.stdout.readline().split()
                    if len(header) != 3 or header[:2] != [oid, b'blob']:
                        raise ValueError(f'Cannot read Java blob for {name}: {header!r}')
                    size = int(header[2])
                    data = process.stdout.read(size)
                    if len(data) != size or process.stdout.read(1) != b'\n':
                        raise ValueError(f'Truncated Java blob: {name}')
                    path = checked_path(root, name)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open('xb') as target:
                        target.write(data)
            except BaseException:
                process.kill()
                raise
            if process.wait():
                raise ValueError(f'Git failed to extract Java blobs for {commit}')


def source_index(root):
    files = {}
    roots = set()
    for path in sorted(root.rglob('*.java')):
        name = path.relative_to(root).as_posix()
        checked_path(root, name)
        data = path.read_bytes()
        package = PACKAGE.search(data.decode('utf-8', errors='replace'))
        files[name] = hashlib.sha256(data).hexdigest()
        relative_parent = path.relative_to(root).parent.parts
        package_parts = tuple(package[1].split('.')) if package else ()
        if not package_parts:
            roots.add(str(path.parent))
        elif relative_parent[-len(package_parts):] == package_parts:
            roots.add(str(root.joinpath(*relative_parent[:-len(package_parts)])))
    return files, sorted(roots)


def file_pairs(old, new, renames):
    pairs = [[name, name, 'SAME_PATH'] for name in sorted(old.keys() & new.keys())
             if old[name] != new[name]]
    deleted, added = old.keys() - new.keys(), new.keys() - old.keys()
    for before, after in renames:
        if before in deleted and after in added:
            pairs.append([before, after, 'GIT_RENAME'])
            deleted.remove(before)
            added.remove(after)
    old_by_digest, new_by_digest = {}, {}
    for path in sorted(deleted):
        old_by_digest.setdefault(old[path], []).append(path)
    for path in sorted(added):
        new_by_digest.setdefault(new[path], []).append(path)
    for sha, paths in old_by_digest.items():
        candidates = new_by_digest.get(sha, [])
        if len(paths) == len(candidates) == 1:
            before, after = paths[0], candidates[0]
            pairs.append([before, after, 'IDENTICAL_FILE_BYTES'])
            deleted.remove(before)
            added.remove(after)
    return pairs + [[name, None, None] for name in sorted(deleted)] + [
        [None, name, None] for name in sorted(added)]


def git_renames(repo, old, new):
    fields = iter(git(repo, 'diff', '--no-ext-diff', '--no-textconv', '--name-status',
                      '-z', '-M', old, new, '--').decode('utf-8').split('\0'))
    for status in fields:
        if not status:
            break
        first = next(fields)
        if status.startswith(('R', 'C')):
            second = next(fields)
            if status.startswith('R'):
                yield first, second


def changed_lines(old, new):
    before = old.read_bytes().splitlines() if old else []
    after = new.read_bytes().splitlines() if new else []
    old_lines, new_lines = [], []
    matcher = difflib.SequenceMatcher(a=before, b=after, autojunk=False)
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag != 'equal':
            old_lines.extend(range(old_start + 1, old_end + 1))
            new_lines.extend(range(new_start + 1, new_end + 1))
    return old_lines, new_lines


def git_changed_lines(repo, commits, before, after):
    paths = list(dict.fromkeys(path for path in (before, after) if path is not None))
    patch = git(repo, '--literal-pathspecs', 'diff', '--unified=0', '--no-color', '--no-ext-diff',
                '--no-textconv', '--text', '--diff-algorithm=myers', '--indent-heuristic', '-M',
                *commits, '--', *paths)
    old_lines, new_lines = [], []
    for old_start, old_count, new_start, new_count in HUNK.findall(patch):
        for lines, start, count in ((old_lines, old_start, old_count), (new_lines, new_start, new_count)):
            line = int(start)
            lines.extend(range(line, line + int(count or b'1')))
    return old_lines, new_lines


def source_digest(index):
    encoded = json.dumps(index, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def version(side, commit, index, jar, manifest, diagnostics):
    jar_sha = None
    if jar:
        with zipfile.ZipFile(jar) as archive:
            if not any(name.endswith('.class') for name in archive.namelist()):
                raise ValueError(f'{side} JAR contains no class files: {jar}')
        jar_sha = digest(jar)
    provenance = None
    source_sha = source_digest(index)
    if manifest:
        provenance = json.loads(manifest.read_text(encoding='utf-8-sig'))
        manifest_commit = provenance.get('commit_sha')
        manifest_source = provenance.get('source_tree_sha256')
        if (not jar_sha or provenance.get('jar_sha256') != jar_sha or manifest_commit != commit
                or (manifest_source is not None and manifest_source != source_sha)
                or (commit is None and manifest_source is None)):
            raise ValueError(f'{side} artifact manifest disagrees with the resolved commit or JAR SHA-256')
        if (not all(isinstance(provenance.get(key), str) and provenance[key].strip()
                    for key in ('build_source', 'jdk')) or not isinstance(provenance.get('adaptation'), list)
                or not all(isinstance(item, str) for item in provenance['adaptation'])):
            raise ValueError(f'{side} manifest needs build_source, jdk and an adaptation list of strings')
        basis = 'Commit' if commit else 'Java source tree digest'
        diagnostics.append(dict(code='ARTIFACT_PROVENANCE_DECLARED', side=side,
                                message=f'{basis} and JAR hash agree with the supplied build manifest.'))
        if commit is None:
            diagnostics.append(dict(code='VERSION_PROVENANCE_UNAVAILABLE', side=side,
                                    message='Snapshot build has no locally resolved Git commit.'))
    else:
        diagnostics.append(dict(code='VERSION_PROVENANCE_UNAVAILABLE', side=side,
                                message='No build manifest establishes a source commit and JAR correspondence.'))
    return dict(commit_sha=commit, jar_sha256=jar_sha, source_tree_sha256=source_sha,
                build_source=provenance['build_source'] if provenance else None,
                jdk=provenance['jdk'] if provenance else None,
                adaptation=provenance['adaptation'] if provenance else [])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, help='Git repository for --old/--new')
    parser.add_argument('--old', required=True, help='Git ref, or snapshot directory without --repo')
    parser.add_argument('--new', required=True, help='Git ref, or snapshot directory without --repo')
    parser.add_argument('--output', type=Path, required=True)
    for side in ('old', 'new'):
        parser.add_argument(f'--{side}-jar', type=Path)
        parser.add_argument(f'--{side}-manifest', type=Path)
        parser.add_argument(f'--{side}-classpath', type=Path, action='append', default=[])
    options = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix='change-set-', dir=OUT) as directory:
            temporary = Path(directory)
            request = dict(diagnostics=[])
            indexes, commits = [], []
            for side in ('old', 'new'):
                value = getattr(options, side)
                commit = None
                if options.repo:
                    commit = resolve_commit(options.repo, value)
                    root = temporary / side
                    extract_java(options.repo, commit, root)
                else:
                    root = Path(value).resolve(strict=True)
                    if not root.is_dir():
                        raise ValueError(f'Expected a snapshot directory: {root}')
                jar = getattr(options, f'{side}_jar')
                manifest = getattr(options, f'{side}_manifest')
                index, source_roots = source_index(root)
                request[f'{side}_version'] = version(side.upper(), commit, index, jar, manifest, request['diagnostics'])
                classpath = getattr(options, f'{side}_classpath')
                # Source bindings take their dependencies from the explicit, side-specific classpath.
                request[side] = dict(root=str(root), source_roots=source_roots,
                                     classpath=[str(path.resolve(strict=True)) for path in classpath],
                                     jar=str(jar.resolve(strict=True)) if jar else None)
                indexes.append(index)
                commits.append(commit)
            renames = git_renames(options.repo, *commits) if options.repo else []
            old_root = Path(request['old']['root'])
            new_root = Path(request['new']['root'])
            request['files'] = []
            for before, after, basis in file_pairs(*indexes, renames):
                if options.repo:
                    lines = git_changed_lines(options.repo, commits, before, after)
                else:
                    lines = changed_lines(old_root / before if before else None, new_root / after if after else None)
                request['files'].append([before, after, basis, *lines])
            input_path = temporary / 'request.json'
            input_path.write_text(json.dumps(request, ensure_ascii=False), encoding='utf-8')
            report = temporary / 'change_set.json'
            subprocess.run(['pwsh', '-NoProfile', '-File', str(ROOT / 'tools/m1.ps1'),
                            '-Action', 'ChangeSet', '-Request', str(input_path), '-Report', str(report)], check=True)
            output = options.output.resolve()
            output.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as result:
                staged = Path(result.name)
            try:
                staged.write_bytes(report.read_bytes())
                os.replace(staged, output)
            finally:
                staged.unlink(missing_ok=True)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        parser.exit(1, f'change_set: {error}\n')


if __name__ == '__main__':
    main()
