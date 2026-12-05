"""Build affected OkHttp main modules from a snapshot or an exact Git commit."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from change_set import digest, extract_java, resolve_commit, source_digest, source_index


MAIN_MODULES = ('okhttp', 'okhttp-urlconnection', 'okhttp-ws')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--source', type=Path, help='Local snapshot directory')
    inputs.add_argument('--repo', type=Path, help='Git repository for --ref')
    parser.add_argument('--ref', help='Git commit expression to build')
    parser.add_argument('--okio', type=Path, required=True)
    parser.add_argument('--jdk', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--manifest-output', type=Path, help='Write the build manifest to this path')
    options = parser.parse_args()
    if bool(options.repo) != bool(options.ref):
        parser.error('--repo and --ref must be provided together')
    okio = options.okio.resolve(strict=True)
    javac = options.jdk.resolve(strict=True) / 'bin/javac'
    output = options.output.resolve()
    manifest = options.manifest_output.resolve() if options.manifest_output else output.with_suffix('.manifest.json')
    if manifest == output:
        parser.error('--manifest-output must differ from --output')
    jdk_version = subprocess.check_output([javac, '-version'], text=True).strip()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as working:
        work = Path(working)
        commit = None
        if options.repo:
            commit = resolve_commit(options.repo, options.ref)
            source = work / 'source'
            extract_java(options.repo, commit, source, extra_paths=(b'pom.xml',))
        else:
            source = options.source.resolve(strict=True)
        pom = ET.parse(source / 'pom.xml')
        project_version = pom.findtext('{http://maven.apache.org/POM/4.0.0}version')
        if not project_version:
            parser.error('root POM must declare its version')

        classes = work / 'classes'
        classes.mkdir()
        generated = work / 'generated/okhttp3/internal/Version.java'
        generated.parent.mkdir(parents=True)
        template = source / 'okhttp/src/main/java-templates/okhttp3/internal/Version.java'
        generated.write_text(template.read_text(encoding='utf-8').replace('${project.version}', project_version),
                             encoding='utf-8')
        stub = work / 'stub/android/util/Log.java'
        stub.parent.mkdir(parents=True)
        stub.write_text('package android.util;\npublic class Log {\n'
                        '    public static int d(String tag, String message) { return 0; }\n}\n', encoding='utf-8')

        modules = [module for module in MAIN_MODULES
                   if (source / module / 'src/main/java').is_dir()]
        files = sorted(path for module in modules for path in (source / module / 'src/main/java').rglob('*.java'))
        # The length of the source list exceeds the Windows process argument limit.
        arguments = work / 'sources.txt'
        arguments.write_text(''.join(f'"{path.as_posix()}"\n' for path in [*files, generated, stub]), encoding='utf-8')
        subprocess.run([javac, '-J-Dfile.encoding=UTF-8', '--release', '8', '-g', '-proc:none', '-encoding', 'UTF-8',
                        '-d', classes, '-classpath', okio, f'@{arguments}'], check=True)
        staged = work / 'compiled.jar'
        with zipfile.ZipFile(staged, 'w', compression=zipfile.ZIP_DEFLATED) as jar:
            for path in sorted(classes.rglob('*.class')):
                name = path.relative_to(classes).as_posix()
                if not name.startswith('android/'):
                    jar.writestr(zipfile.ZipInfo(name), path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)

        index, _ = source_index(source)
        evidence = dict(commit_sha=commit, source_tree_sha256=source_digest(index), jar_sha256=digest(staged),
                        jdk=jdk_version, dependency_sha256={okio.name: digest(okio)},
                        build_source='build_okhttp_snapshot.py with javac --release 8 -g -proc:none; '
                                     + ', '.join(modules) + ' main Java sources',
                        adaptation=['Expand okhttp3/internal/Version.java from the template using the root POM version.',
                                    'Compile against a temporary android.util.Log stub and exclude the stub from the JAR.',
                                    'Package class files from the selected main source roots for bytecode analysis.'])
        output.write_bytes(staged.read_bytes())
        manifest.write_text(json.dumps(evidence, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
