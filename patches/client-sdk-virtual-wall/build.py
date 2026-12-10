"""Rebuild the virtual-wall DEX and verify the Maven artifacts with the current native readers."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import urllib.request


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BASE = 'd76cbbb280bd1b02e5012cc17bc3fe1984281c66'
PATCH9 = '03e7aeef94ac1a3627a19a6155340cbf25e0e084'
ready = runpy.run_path(str(HERE.parent / 'client-sdk-vr-ready/build.py'))
pack = ready['pack']
jar_classes = ready['jar']


def original(rel, revision=BASE):
    return subprocess.check_output(['git', 'show', f'{revision}:{rel.as_posix()}'], cwd=ROOT)


def tool_dependencies():
    directory = pack.BUILD / 'deps'
    directory.mkdir(parents=True, exist_ok=True)
    jars = []
    for name, (url, digest) in pack.DEPS.items():
        path = directory / name
        if path.exists():
            if pack.sha(path.read_bytes()) != digest:
                raise ValueError(f'Unexpected dependency checksum: {name}')
        else:
            with urllib.request.urlopen('https://repo.maven.apache.org/maven2/' + url) as response:
                data = response.read()
            if pack.sha(data) != digest:
                raise ValueError(f'Unexpected dependency checksum: {name}')
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as out:
                out.write(data)
            Path(out.name).replace(path)
        jars.append(str(path))
    return os.pathsep.join(jars)


def rebuild_client(work, jdk, sdk):
    java, javac = jdk / 'bin/java', jdk / 'bin/javac'
    android = sdk / 'platforms/android-36/android.jar'
    d8 = sdk / 'build-tools/36.1.0/lib/d8.jar'
    tools, donor, tests = (work / name for name in ('tools', 'donor', 'tests'))
    for directory in (tools, donor, tests):
        directory.mkdir()

    dependencies = tool_dependencies()
    pack.run([javac, '-cp', dependencies, '-d', tools, pack.HERE / 'tools/Graft.java',
              HERE / 'tools/WireVirtualWall.java'])
    tool_cp = os.pathsep.join((str(tools), dependencies))
    pack.run([javac, '--release', '8', '-cp', android, '-d', donor, *sorted((HERE / 'src').rglob('*.java'))])
    pack.run([javac, '--release', '8', '-cp', os.pathsep.join((str(donor), str(android))),
              '-d', tests, *sorted((HERE / 'tests').rglob('*.java'))])
    pack.run([java, '-ea', '-cp', os.pathsep.join((str(tests), str(donor))), 'com.htc.vr.sdk.VirtualWallRegression'])

    donor_jar = work / 'donor.jar'
    jar_classes(donor, donor_jar)
    pack.run([java, '-cp', d8, 'com.android.tools.r8.D8', '--release', '--min-api', '29',
              '--lib', android, '--output', work, donor_jar])
    before = original(pack.CLIENT)
    module = pack.read_zip(before, pack.MODULE)
    source = work / 'original.dex'
    source.write_bytes(pack.read_zip(module, 'classes.dex'))
    grafted, patched = work / 'grafted.dex', work / 'patched.dex'
    tool = [java, '-Xmx2g', f'-Dandroid.jar={android}', '-cp', tool_cp]
    pack.run([*tool, 'Graft', 'dex', HERE / 'graft-manifest.json', source, grafted, work / 'classes.dex'])
    pack.run([*tool, 'WireVirtualWall', grafted, patched])

    updated_module = pack.replace_zip(module, {'classes.dex': patched.read_bytes()})
    after = pack.replace_zip(before, {pack.MODULE: updated_module})
    if pack.changed_members(module, updated_module) != ['classes.dex']:
        raise ValueError('Unexpected change outside the embedded classes.dex')
    if pack.changed_members(before, after) != [pack.MODULE]:
        raise ValueError('Unexpected change outside the embedded client module')
    return after


def maven_files(aar):
    metadata_path = pack.CLIENT.with_suffix('.module')
    metadata = json.loads(original(metadata_path))
    checksums = {algorithm: hashlib.new(algorithm, aar).hexdigest() for algorithm in pack.ALGS}
    for variant in metadata['variants']:
        entry, = [item for item in variant['files'] if item['name'] == pack.CLIENT.name]
        entry.update(size=len(aar), **checksums)
    files = {pack.CLIENT: aar, metadata_path: pack.json_bytes(metadata)}
    for path, data in list(files.items()):
        for algorithm in pack.ALGS:
            files[Path(f'{path}.{algorithm}')] = hashlib.new(algorithm, data).hexdigest().encode('ascii')
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--java-home', type=Path, default=os.environ.get('JAVA_HOME'))
    parser.add_argument('--android-sdk', type=Path, default=os.environ.get('ANDROID_HOME'))
    parser.add_argument('--ndk', type=Path, default=os.environ.get('ANDROID_NDK_HOME'))
    args = parser.parse_args()
    if not args.java_home or not args.android_sdk:
        parser.error('set JAVA_HOME and ANDROID_HOME or pass --java-home and --android-sdk')

    sdk = args.android_sdk.resolve()
    ndk = args.ndk or sdk / 'ndk/25.1.8937393'
    cpu = runpy.run_path(str(HERE.parent / 'client-sdk-cpu-counters/build.py'))
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        wall_aar = rebuild_client(work, args.java_home.resolve(), sdk)
        aar = cpu['build'](wall_aar, work / 'native', ndk.resolve())
    outputs = maven_files(aar)
    for rel, data in outputs.items():
        current = (ROOT / rel).read_bytes()
        if current != data and not (args.apply and any(current == original(rel, rev)
                                                       for rev in (BASE, PATCH9, cpu['BASE']))):
            raise ValueError(f'Checked-in artifact differs from expected build: {rel}')
    if args.apply:
        for rel, data in outputs.items():
            (ROOT / rel).write_bytes(data)
    print('Verified Wave client AAR SHA-256:', pack.sha(aar))


if __name__ == '__main__':
    main()
