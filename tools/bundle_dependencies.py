"""Build a dependency-only payload for local CPython 3.10–3.13 x64.

Run with Python 3.12 on Windows. This build step downloads dependencies;
the generated application never runs pip to install these dependencies.
"""
from pathlib import Path
import argparse
import importlib.metadata
import json
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parent.parent
NATIVE = {'brotli', 'charset-normalizer', 'pillow', 'protobuf', 'pycryptodome', 'pyyaml'}


def normalized(name):
    return name.lower().replace('_', '-')


def build():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=ROOT/'build/dependencies.zip')
    args = parser.parse_args()
    target = ROOT/'build/vendor-base'
    target.mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, '-m', 'pip', 'install', '--upgrade', '--no-compile',
                    '--disable-pip-version-check', '--target', str(target),
                    '-r', str(ROOT/'requirements-vendor.lock')], check=True)
    excluded, native_versions = set(), {}
    for distribution in importlib.metadata.distributions(path=[str(target)]):
        name = normalized(distribution.metadata['Name'])
        if name in NATIVE:
            native_versions[name] = distribution.version
            excluded.update(str(f).replace('\\','/') for f in distribution.files or [])
    if set(native_versions) != NATIVE:
        raise RuntimeError('Native dependency list does not match the installed wheels')
    wheel_sets = {}
    for version in ['3.10','3.11','3.12','3.13']:
        wheels = ROOT/'build/wheels'/version
        wheels.mkdir(parents=True, exist_ok=True)
        subprocess.run([sys.executable, '-m', 'pip', 'download', '--disable-pip-version-check',
                        '--only-binary=:all:', '--no-deps', '--platform', 'win_amd64',
                        '--implementation', 'cp', '--python-version', version,
                        '--abi', 'cp'+version.replace('.',''), '--dest', str(wheels),
                        *[name+'=='+value for name,value in sorted(native_versions.items())]], check=True)
        wheel_sets[version] = sorted(wheels.glob('*.whl'))
        if len(wheel_sets[version]) != len(NATIVE):
            raise RuntimeError('Unexpected wheel count; clear build/wheels and rebuild')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(args.output, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(target.rglob('*')):
            if not path.is_file() or '__pycache__' in path.parts:
                continue
            relative = path.relative_to(target).as_posix()
            if relative in excluded or relative.endswith(('.pyc','.pyo')) or relative.startswith('bin/'):
                continue
            if path.name == 'direct_url.json':
                continue
            archive.write(path, 'common/'+relative)
        for version, paths in wheel_sets.items():
            for path in paths:
                with zipfile.ZipFile(path) as wheel:
                    for entry in wheel.infolist():
                        if entry.is_dir() or entry.filename.endswith(('.pyc','.pyo')):
                            continue
                        archive.writestr('native/'+version+'/'+entry.filename, wheel.read(entry))
        archive.writestr('manifest.json', json.dumps({
            'python_versions':list(wheel_sets), 'architecture':'x64',
            'contains_python_interpreter':False,
            'requirements':(ROOT/'requirements-vendor.lock').read_text(encoding='utf-8')}, indent=2))
    with zipfile.ZipFile(args.output) as archive:
        if archive.testzip() is not None:
            raise RuntimeError('Dependency archive integrity check failed')
        names = archive.namelist()
        if any(Path(name).name.lower() in {'python.exe','pythonw.exe','python312.dll','credentials.bin'} for name in names):
            raise RuntimeError('Unexpected interpreter or local credential in dependency bundle')
    print(json.dumps({'payload':str(args.output),'bytes':args.output.stat().st_size,'python_bundled':False}))


if __name__ == '__main__':
    build()
