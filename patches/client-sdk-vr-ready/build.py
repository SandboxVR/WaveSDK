"""Build and test the Wave VR-ready patch. --apply updates the checked-in Maven artifacts."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BASE = 'ffb127a5a69261659225d0e641e995d2fbc06a3e'
P1 = HERE.parent / 'client-sdk-p1'
spec = importlib.util.spec_from_file_location('wave_packaging', P1 / 'build.py')
pack = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pack)


def run(*args):
    subprocess.run([str(arg) for arg in args], check=True)


def jar(folder, output):
    with zipfile.ZipFile(output, 'w') as archive:
        for path in sorted(folder.rglob('*.class')):
            entry = zipfile.ZipInfo(path.relative_to(folder).as_posix())
            archive.writestr(entry, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)


def original(rel):
    return subprocess.check_output(['git', 'show', f'{BASE}:{rel.as_posix()}'], cwd=ROOT)


def patched_module(work, jdk, sdk):
    java, javac = jdk / 'bin/java', jdk / 'bin/javac'
    android = sdk / 'platforms/android-36/android.jar'
    d8 = sdk / 'build-tools/36.1.0/lib/d8.jar'
    deps = HERE / '.build/deps'
    deps.mkdir(parents=True, exist_ok=True)
    for name, (url, digest) in pack.DEPS.items():
        path = deps / name
        if not path.exists():
            urllib.request.urlretrieve('https://repo.maven.apache.org/maven2/' + url, path)
        if pack.sha(path.read_bytes()) != digest:
            raise ValueError(f'Unexpected digest for {name}')
    cp = os.pathsep.join(str(deps / name) for name in pack.DEPS)
    run(javac, '-cp', cp, '-d', work, P1 / 'tools/Graft.java')
    tool_cp = os.pathsep.join((str(work), cp))

    def graft(kind, manifest, src, output, donor):
        run(java, '-Xmx2g', f'-Dandroid.jar={android}', '-cp', tool_cp, 'Graft',
            kind, HERE / (manifest + '.json'), src, output, donor)

    classes = work / 'classes'
    classes.mkdir()
    run(javac, '--release', '8', '-cp', android, '-d', classes, *sorted((HERE / 'src').rglob('*.java')))
    donor = work / 'donor.jar'
    jar(classes, donor)

    # Exercise the identical donor methods on host fixtures with HTC's call sites and signatures.
    tests = work / 'tests'
    tests.mkdir()
    run(javac, '--release', '8', '-d', tests, *sorted((HERE / 'tests').rglob('*.java')),
        HERE / 'src/com/htc/vr/sdk/VRPlatformInterface.java')
    fixture = work / 'fixture.jar'
    jar(tests, fixture)
    graft('jar', 'original-methods', fixture, work / 'aliased.jar', fixture)
    graft('jar', 'graft-manifest', work / 'aliased.jar', work / 'tested.jar', donor)
    run(java, '-ea', '-cp', work / 'tested.jar', 'com.htc.vr.sdk.ReadyRegression')

    before = original(pack.CLIENT)
    module = pack.read_zip(before, pack.MODULE)
    old = work / 'original.dex'
    old.write_bytes(pack.read_zip(module, 'classes.dex'))
    run(java, '-cp', d8, 'com.android.tools.r8.D8', '--release', '--min-api', '29',
        '--lib', android, '--output', work, donor)
    # Keep the original vendor method bodies under distinct names for the lifecycle wrappers.
    graft('dex', 'original-methods', old, work / 'aliased.dex', old)
    graft('dex', 'graft-manifest', work / 'aliased.dex', work / 'patched.dex', work / 'classes.dex')
    patched = pack.replace_zip(module, {'classes.dex': (work / 'patched.dex').read_bytes()})
    after = pack.replace_zip(before, {pack.MODULE: patched})
    assert pack.changed_members(before, after) == [pack.MODULE]
    assert pack.changed_members(module, patched) == ['classes.dex']
    return after


def artifacts(aar):
    module_path = pack.CLIENT.with_suffix('.module')
    metadata = json.loads(original(module_path))
    entries = [entry for variant in metadata['variants'] for entry in variant.get('files', [])
               if entry['name'] == pack.CLIENT.name]
    assert entries
    for entry in entries:
        entry.update(size=len(aar), **{a: hashlib.new(a, aar).hexdigest() for a in pack.ALGS})
    outputs = {pack.CLIENT: aar, module_path: pack.json_bytes(metadata)}
    for path, data in list(outputs.items()):
        for alg in pack.ALGS:
            outputs[Path(f'{path}.{alg}')] = hashlib.new(alg, data).hexdigest().encode()
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        aar = patched_module(Path(tmp), Path(os.environ['JAVA_HOME']), Path(os.environ['ANDROID_HOME']))
    updates = artifacts(aar)
    if args.apply:
        for rel, data in updates.items():
            current = (ROOT / rel).read_bytes()
            if current != original(rel) and current != data:
                raise ValueError(f'Unexpected local changes to {rel}')
        for rel, data in updates.items():
            (ROOT / rel).write_bytes(data)
    else:
        for rel, data in updates.items():
            if (ROOT / rel).read_bytes() != data:
                raise ValueError(f'Checked-in artifact differs from rebuild: {rel}')
    print('Verified client AAR SHA-256:', pack.sha(aar))
    print('Embedded module SHA-256:', pack.sha(pack.read_zip(aar, pack.MODULE)))


if __name__ == '__main__':
    main()
