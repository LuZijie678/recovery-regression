"""Build a main-module JAR and M1 build manifest from a Git commit for supported HTTP libraries."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from change_set import digest, extract_java, resolve_commit, source_digest, source_index


MAVEN_NS = '{http://maven.apache.org/POM/4.0.0}'


def pom_version(pom_path):
    tree = ET.parse(pom_path)
    root = tree.getroot()
    version = root.findtext(f'{MAVEN_NS}version')
    if not version:
        parent = root.find(f'{MAVEN_NS}parent')
        if parent is not None:
            version = parent.findtext(f'{MAVEN_NS}version')
    if not version:
        raise ValueError(f'POM does not declare a version: {pom_path.name}')
    return version.strip()


def collect_sources(library, source, work):
    adaptation = []
    extra_files = []
    if library == 'httpclient':
        roots = [
            source / 'httpclient/src/main/java',
            source / 'httpclient/src/main/java-deprecated',
        ]
        selected = [root for root in roots if root.is_dir()]
        if not selected:
            raise ValueError('Missing httpclient/src/main/java in snapshot')
        files = sorted(path for root in selected for path in root.rglob('*.java'))
        rel_roots = [root.relative_to(source).as_posix() for root in selected]
        adaptation.append('Compile main and deprecated source roots: ' + ', '.join(rel_roots) + '.')
        return files, extra_files, adaptation, 'httpclient'

    if library == 'httpclient5':
        roots = [source / 'httpclient5/src/main/java']
        selected = [root for root in roots if root.is_dir()]
        if not selected:
            raise ValueError('Missing httpclient5/src/main/java in snapshot')
        files = sorted(path for root in selected for path in root.rglob('*.java'))
        adaptation.append('Compile httpclient5/src/main/java main Java sources.')
        return files, extra_files, adaptation, 'httpclient5'

    if library == 'okhttp':
        project_version = pom_version(source / 'pom.xml')
        template = source / 'okhttp/src/main/java-templates/okhttp3/internal/Version.java'
        if template.is_file():
            generated = work / 'generated/okhttp3/internal/Version.java'
            generated.parent.mkdir(parents=True, exist_ok=True)
            generated.write_text(
                template.read_text(encoding='utf-8').replace('${project.version}', project_version),
                encoding='utf-8',
            )
            extra_files.append(generated)
            adaptation.append('Expand okhttp3/internal/Version.java from template using root POM version.')
        root = source / 'okhttp/src/main/java'
        if not root.is_dir():
            raise ValueError('Missing okhttp/src/main/java in snapshot')
        files = sorted(root.rglob('*.java'))
        adaptation.append('Compile okhttp/src/main/java main Java sources.')
        return files, extra_files, adaptation, 'okhttp'

    raise ValueError(f'Unsupported library: {library}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--library', required=True, choices=('httpclient', 'httpclient5', 'okhttp'))
    parser.add_argument('--repo', type=Path, required=True, help='Git repository for --ref')
    parser.add_argument('--ref', required=True, help='Git commit or tag expression to build')
    parser.add_argument('--classpath', type=Path, action='append', default=[], help='Compile-time dependency JARs')
    parser.add_argument('--jdk', type=Path, required=True, help='JDK home directory')
    parser.add_argument('--release', default='8', help='javac --release target (default: 8)')
    parser.add_argument('--output', type=Path, required=True, help='Output JAR path')
    parser.add_argument('--manifest-output', type=Path, help='Output manifest JSON path')
    options = parser.parse_args()

    classpath = [path.resolve(strict=True) for path in options.classpath]
    javac = options.jdk.resolve(strict=True) / 'bin' / ('javac.exe' if os.name == 'nt' else 'javac')
    output = options.output.resolve()
    manifest = options.manifest_output.resolve() if options.manifest_output else output.with_suffix('.manifest.json')
    if manifest == output:
        parser.error('--manifest-output must differ from --output')
    jdk_version = subprocess.check_output([str(javac), '-version'], text=True).strip()
    output.parent.mkdir(parents=True, exist_ok=True)
    manifest.parent.mkdir(parents=True, exist_ok=True)

    extra_paths = (b'pom.xml',)
    if options.library == 'okhttp':
        extra_paths = (b'pom.xml', b'okhttp/src/main/java-templates/okhttp3/internal/Version.java')

    with tempfile.TemporaryDirectory(dir=output.parent) as working:
        work = Path(working)
        commit = resolve_commit(options.repo, options.ref)
        source = work / 'source'
        extract_java(options.repo, commit, source, extra_paths=extra_paths)

        files, extra_files, adaptation, module_desc = collect_sources(options.library, source, work)
        classes = work / 'classes'
        classes.mkdir()
        arguments = work / 'sources.txt'
        arguments.write_text(
            ''.join(f'"{path.as_posix()}"\n' for path in [*files, *extra_files]),
            encoding='utf-8',
        )

        cmd = [
            str(javac),
            '-J-Dfile.encoding=UTF-8',
            '--release',
            str(options.release),
            '-g',
            '-proc:none',
            '-encoding',
            'UTF-8',
            '-d',
            str(classes),
        ]
        if classpath:
            cmd.extend(['-classpath', os.pathsep.join(str(p) for p in classpath)])
        cmd.append(f'@{arguments}')
        subprocess.run(cmd, check=True)

        staged = work / 'compiled.jar'
        with zipfile.ZipFile(staged, 'w', compression=zipfile.ZIP_DEFLATED) as jar:
            for path in sorted(classes.rglob('*.class')):
                name = path.relative_to(classes).as_posix()
                jar.writestr(zipfile.ZipInfo(name), path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)

        index, _ = source_index(source)
        evidence = dict(
            commit_sha=commit,
            source_tree_sha256=source_digest(index),
            jar_sha256=digest(staged),
            jdk=jdk_version,
            dependency_sha256={p.name: digest(p) for p in classpath},
            build_source=f'build_library_snapshot.py with javac --release {options.release} -g -proc:none; '
                         f'{module_desc} main Java sources',
            adaptation=adaptation + ['Package class files from the selected main source roots for bytecode analysis.'],
        )
        output.write_bytes(staged.read_bytes())
        manifest.write_text(json.dumps(evidence, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
