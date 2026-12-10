"""Rebuild both Wave CPU readers and verify the packaged Maven files."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
patch_runtime = runpy.run_path(str(HERE / 'patch_runtime.py'))['patch_runtime']
BASE = '4f3419fb05743856ad4f03f2fe208113bbd3782a'  # latest virtual-wall DEX
NATIVE_BASE = '560f0725d150546c72f8d6bb3388941ba73305da'  # before the CPU reader replacements
PREVIOUS_RUNTIME_SHA256 = '94743b7a02ee1d3312108c6d6d9c490baf484acf2f478ddd5ed4992db555eca0'
RUNTIME = 'lib/arm64-v8a/libwvr_runtime.so'
IDENTITY_CLASSES = (
    'com/sandboxvr/wave/CompositorSettings.class',
    'com/sandboxvr/wave/PatchedRuntimeIdentity.class',
)
spec = importlib.util.spec_from_file_location('wave_packaging', HERE.parent / 'client-sdk-p1/build.py')
pack = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pack)


def original(path, revision=BASE):
    return subprocess.check_output(['git', 'show', f'{revision}:{path.as_posix()}'], cwd=ROOT)


def replace_members(archive, replacements):
    output = pack.replace_zip(archive, replacements)
    if set(pack.changed_members(archive, output)) != set(replacements):
        raise ValueError('Changed ZIP members differ from the requested replacements')
    return output


def update_runtime_identity(jar, before, after):
    # Java inlines the private static final String into the code that reads it.
    # Replace its complete, fixed-length CONSTANT_Utf8 entry in both classes.
    old = b'\x01\x00\x40' + pack.sha(before).encode('ascii')
    new = b'\x01\x00\x40' + pack.sha(after).encode('ascii')
    replacements = {}
    for path in IDENTITY_CLASSES:
        data = pack.read_zip(jar, path)
        if data.count(old) != 1:
            raise ValueError(f'Unexpected previous runtime identity in {path}')
        replacements[path] = data.replace(old, new)
    return replace_members(jar, replacements)


def build(aar, work, ndk):
    module = pack.read_zip(aar, pack.MODULE)
    before = pack.read_zip(module, RUNTIME)
    if pack.sha(before) != PREVIOUS_RUNTIME_SHA256:
        raise ValueError('Unexpected input runtime in the virtual-wall Maven artifact')
    native_module = pack.read_zip(original(pack.CLIENT, NATIVE_BASE), pack.MODULE)
    after = patch_runtime(pack.read_zip(native_module, RUNTIME), ndk, work)
    module = replace_members(module, {RUNTIME: after})
    classes = update_runtime_identity(pack.read_zip(aar, 'classes.jar'), before, after)
    aar = replace_members(aar, {pack.MODULE: module, 'classes.jar': classes})
    print('Patched runtime SHA-256:', pack.sha(after))
    print('Embedded module SHA-256:', pack.sha(module))
    return aar


def maven_files(aar):
    metadata_path = pack.CLIENT.with_suffix('.module')
    metadata = json.loads(original(metadata_path))
    digest = {alg: hashlib.new(alg, aar).hexdigest() for alg in pack.ALGS}
    for variant in metadata['variants']:
        entry, = [f for f in variant['files'] if f['name'] == pack.CLIENT.name]
        entry.update(digest, size=len(aar))
    outputs = {pack.CLIENT: aar, metadata_path: pack.json_bytes(metadata)}
    for path, data in list(outputs.items()):
        for alg in pack.ALGS:
            outputs[Path(f'{path}.{alg}')] = hashlib.new(alg, data).hexdigest().encode('ascii')
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='write the verified Maven artifacts')
    parser.add_argument('--ndk', type=Path, help='Android NDK 25.1.8937393 directory')
    args = parser.parse_args()
    ndk = args.ndk or os.environ.get('ANDROID_NDK_HOME')
    if not ndk and os.environ.get('ANDROID_HOME'):
        ndk = Path(os.environ['ANDROID_HOME']) / 'ndk/25.1.8937393'
    if not ndk:
        parser.error('set ANDROID_HOME or pass --ndk')

    with tempfile.TemporaryDirectory() as tmp:
        aar = build(original(pack.CLIENT), Path(tmp), Path(ndk).resolve())
    outputs = maven_files(aar)
    for rel, data in outputs.items():
        current = (ROOT / rel).read_bytes()
        if current != data and not (args.apply and current == original(rel)):
            raise ValueError(f'Checked-in artifact differs from the expected build: {rel}')
    if args.apply:
        for rel, data in outputs.items():
            (ROOT / rel).write_bytes(data)
    print('Verified Wave client AAR SHA-256:', pack.sha(aar))


if __name__ == '__main__':
    main()
