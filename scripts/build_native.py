"""Build a native Suite installer on the target OS with Python 3.12+ and Git."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import platform
import plistlib
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
import zipfile


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / 'scripts/native'
VERSION = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version']
PACKAGES = ('acp_adapter', 'agent', 'approval', 'bots', 'browser', 'cron', 'devtonic', 'gateway',
            'hermes_agent', 'hermes_cli', 'hermes_platform', 'hermes_sdk', 'hermes_secret_port',
            'persistence', 'plugins', 'pm', 'providers', 'session_rules', 'speech',
            'terminal_backends', 'tools', 'tui_gateway', 'utils')
ROOT_FILES = ('LICENSE', 'pyproject.toml', 'uv.lock')
MODULES = ('cli', 'lineage_adoption', 'model_tools', 'persistence_assembly', 'process_identity',
           'registration_lifecycle', 'run_agent', 'session_keys', 'session_rescue', 'session_retention',
           'sqlite_support', 'storage_errors', 'storage_limits', 'storage_space', 'storage_user_copy', 'toolsets',
           'toolset_distributions', 'trajectory_compressor')
DATA = ('locales/*.yaml', 'locales/*.json', 'gateway/assets/status_phrases.yaml',
        'hermes_cli/data/*.json', 'hermes_cli/local_runtime/*.json',
        'hermes_cli/observability/schemas/*.json', 'pm/lock.json', 'pm/artifact-mirror.json',
        'pm/pyproject.toml', 'pm/uv.lock')


def agent_revision(repo, expected):
    head = subprocess.check_output(['git', '-C', repo, 'rev-parse', '--verify', 'HEAD']).decode().strip()
    if not re.fullmatch('[0-9a-f]{40}', head) or (expected is not None and head != expected):
        raise ValueError('Agent checkout does not match the required full commit SHA')
    return head


def agent_archive(repo, revision):
    # Agent moved several subpackages to the top level. Git rejects an archive
    # if even one pathspec is absent. Consult the pinned tree, not the worktree.
    names = subprocess.check_output(['git', '-C', repo, 'ls-tree', '-z', '--name-only', revision])
    present = set(names.split(b'\0'))
    packages = [name for name in PACKAGES if name.encode('ascii') in present]
    return subprocess.check_output(['git', '-C', repo, 'archive', '--format=tar', revision, '--',
                                    ':(top,glob)*.py', *packages, 'locales', *ROOT_FILES])


def is_runtime_file(path):
    if path.is_absolute() or any(part.startswith('.') or ':' in part or '\\' in part for part in path.parts):
        return False
    if len(path.parts) == 1:
        return path.name in ROOT_FILES or (path.suffix == '.py' and (
            path.stem.startswith('hermes_') or path.stem in MODULES))
    if path.parts[0] in PACKAGES and path.suffix == '.py':
        return True
    if path.parts[0] == 'plugins':
        return path.name in ('plugin.yaml', 'plugin.yml') or (
            path.parts[:4] == ('plugins', 'config_backends', 'remote', 'vendor') and path.suffix == '.json')
    return any(path.match(pattern) and len(path.parts) == pattern.count('/') + 1 for pattern in DATA)


def unpack_agent(data, dest):
    # A committed tree, not a copy of the worktree or an editable installation.
    # The fork explicitly does not support wheel/sdist builds outside Nix.
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as archive:
        for member in archive:
            path = PurePosixPath(member.name)
            if member.isfile() and is_runtime_file(path):
                target = dest / path
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as source, target.open('xb') as output:
                    shutil.copyfileobj(source, output)
    for required in (*ROOT_FILES, 'pm/lock.json', 'devtonic/__init__.py', 'devtonic/session.py', 'run_agent.py'):
        if not (dest / required).is_file():
            raise ValueError(f'Missing committed Agent runtime file: {required}')


def sha256(path):
    with path.open('rb') as file:
        return hashlib.file_digest(file, 'sha256').hexdigest()


def download(pin, cache):
    url, digest = pin['url'], pin['sha256']
    if not re.fullmatch(r'https://github.com/astral-sh/(uv|python-build-standalone)/releases/download/[^/]+/[^/]+', url):
        raise ValueError('Expected a pinned Astral release asset')
    if not re.fullmatch('[0-9a-f]{64}', digest):
        raise ValueError('Missing SHA-256')
    path = cache / digest
    if path.exists():
        if path.is_symlink() or sha256(path) != digest:
            raise ValueError(f'Invalid cached asset: {path}')
        return path
    # Never publish an interrupted or unverified download to the shared cache.
    print('Downloading', url, flush=True)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        candidate = Path(tmp) / 'download'
        with urllib.request.urlopen(url, timeout=120) as response, candidate.open('xb') as output:
            shutil.copyfileobj(response, output)
        if sha256(candidate) != digest:
            raise ValueError(f'SHA-256 mismatch: {url}')
        candidate.replace(path)
    return path


def standalone_member(member):
    path = PurePosixPath(member.name)
    if path.parts[:1] != ('python',) or '..' in path.parts or path.suffix in ('.pdb', '.pyc', '.a'):
        return False
    if path.parts[:2] == ('python', 'bin'):
        return path.name in ('python3.14', 'python3', 'python')
    return not path.name.startswith('.') and not set(path.parts[1:]).intersection({
        'include', 'libs', 'share', 'Scripts', 'site-packages', 'ensurepip', 'idlelib',
        '__pycache__', 'test', 'tests', 'demos', 'pkgconfig',
    })


def install_python(payload, work, cache, target):
    runtime = payload / 'runtime'
    pins = json.loads((runtime / 'pm/lock.json').read_text(encoding='utf-8'))['packages']
    if not pins['python']['version'].startswith('3.14.'):
        raise ValueError('Review interpreter layout and dependency markers before changing Python series')
    python_archive = download(pins['python']['artifacts'][target], cache)
    with tarfile.open(python_archive, 'r:gz') as archive:
        archive.extractall(payload, members=filter(standalone_member, archive), filter='data')
    windows = target.startswith('win32-')
    prefix = payload / 'python'
    python = prefix / ('python.exe' if windows else 'bin/python3.14')
    site = prefix / ('Lib' if windows else 'lib/python3.14') / 'site-packages'
    site.mkdir(parents=True)

    # Use exactly the fork's reviewed tools and dependency closure, including
    # its platform markers and uv overrides. Neither uv nor pip ships in Suite.
    uv_archive = download(pins['uv']['artifacts'][target], cache)
    uv = work / ('uv.exe' if windows else 'uv')
    if windows:
        with zipfile.ZipFile(uv_archive) as archive:
            archive.extract('uv.exe', work)
    else:
        with tarfile.open(uv_archive, 'r:gz') as archive:
            member = next(m for m in archive if m.isfile() and m.name.endswith('/uv'))
            with archive.extractfile(member) as source, uv.open('xb') as output:
                shutil.copyfileobj(source, output)
        uv.chmod(0o755)
    requirements = work / 'requirements.txt'
    command = [uv, '--no-config', '--no-python-downloads', '--cache-dir', cache / 'wheels']
    subprocess.run([*command, 'export', '--frozen', '--no-default-groups', '--no-emit-project',
                    '--python', python, '-o', requirements], cwd=runtime, stdout=subprocess.DEVNULL, check=True)
    subprocess.run([*command, 'pip', 'install', '--python', python, '--target', site, '--link-mode', 'copy',
                    '--only-binary', ':all:', '--require-hashes', '--no-deps', '-r', requirements,
                    '-r', ASSETS / 'requirements.txt'],
                   cwd=work, check=True)
    # Check closure without re-resolving. The fork deliberately overrides some
    # dependency metadata in uv.lock. Never allow unreviewed overrides.
    check = subprocess.run([*command, 'pip', 'check', '--color', 'never', '--python', python],
                           cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if check.returncode:
        policy = runpy.run_path(str(runtime / 'pm/pip_check.py'))['unexpected_incompatibilities']
        if policy(check.stdout, runtime / 'uv.lock') != []:
            raise RuntimeError(check.stdout)
        print('Only lockfile-approved dependency overrides:', check.stdout)
    # Generated console wrappers have build-machine shebangs. Keep only libraries.
    for folder in ('bin', 'Scripts'):
        if (site / folder).is_dir():
            shutil.rmtree(site / folder)
    (site / '.lock').unlink(missing_ok=True)
    (site / 'openai/lib/.keep').unlink(missing_ok=True)
    if (site / 'fastapi/.agents').is_dir():
        shutil.rmtree(site / 'fastapi/.agents')
    subprocess.run([python, '-I', '-B', ASSETS / 'icon.py', payload], cwd=work, check=True)
    return pins['python']['version']


def linux(payload, work, output, target):
    deb = work / 'deb'
    app = deb / 'opt/devtonic-suite'
    app.parent.mkdir(parents=True)
    payload.rename(app)
    shutil.copyfile(ASSETS / 'devtonic-suite', app / 'devtonic-suite')
    (app / 'devtonic-suite').chmod(0o755)
    shutil.copyfile(ASSETS / 'install-deb', app / 'install-deb')
    (app / 'install-deb').chmod(0o755)
    (deb / 'usr/bin').mkdir(parents=True)
    (deb / 'usr/bin/devtonic-suite').symlink_to('../../opt/devtonic-suite/devtonic-suite')
    for source, name in [(ASSETS / 'devtonic-suite.desktop', 'applications/devtonic-suite.desktop'),
                         (app / 'suite.png', 'icons/hicolor/256x256/apps/devtonic-suite.png'),
                         (app / 'LICENSE', 'doc/devtonic-suite/copyright')]:
        dest = deb / 'usr/share' / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
    arch = {'linux-x64': 'amd64', 'linux-arm64': 'arm64'}[target]
    version = re.sub(r'(a|b|rc)(\d+)$', r'~\1\2', VERSION)
    (deb / 'DEBIAN').mkdir()
    (deb / 'DEBIAN/control').write_text(
        'Package: devtonic-suite\n'
        f'Version: {version}\nArchitecture: {arch}\n'
        'Section: devel\nPriority: optional\nMaintainer: Devtonic <devtonic0@users.noreply.github.com>\n'
        'Homepage: https://github.com/devtonic0/devtonic-suite\n'
        'Depends: libc6 (>= 2.39), libgcc-s1, libstdc++6, libx11-6, libxext6, libxft2, libxrender1, '
        'libgtk-3-0t64, libwebkit2gtk-4.1-0, libnotify4, libsdl2-2.0-0, libglu1-mesa, '
        'libfontconfig1, libxss1, ca-certificates, fonts-dejavu-core, python3-cryptography, pkexec\n'
        'Description: Native project chat with in-process Devtonic Agent\n', encoding='utf-8')
    # Keep Debian's tilde ordering in control, but use a portable release asset name.
    artifact = output / f'devtonic-suite_{VERSION}_{arch}.deb'
    subprocess.run(['dpkg-deb', '--root-owner-group', '-Zxz', '-z3', '--build', deb, artifact], check=True)
    return artifact


def macos(payload, work, output, target):
    volume = work / 'volume'
    contents = volume / 'Devtonic Suite.app/Contents'
    (contents / 'MacOS').mkdir(parents=True)
    payload.rename(contents / 'Resources')
    executable = contents / 'MacOS/devtonic-suite'
    subprocess.run(['xcrun', 'clang', '-Os', '-mmacosx-version-min=11.0', ASSETS / 'install-update-mac.c',
                    '-o', contents / 'Resources/install-update-mac'], check=True)
    subprocess.run(['xcrun', 'clang', '-Os', '-mmacosx-version-min=11.0', ASSETS / 'macos.c',
                    '-o', executable], check=True)
    (contents / 'Info.plist').write_bytes(plistlib.dumps({
        'CFBundleName': 'Devtonic Suite', 'CFBundleDisplayName': 'Devtonic Suite',
        'CFBundleIdentifier': 'com.devtonic0.suite', 'CFBundlePackageType': 'APPL',
        'CFBundleVersion': VERSION, 'CFBundleShortVersionString': re.match(r'[0-9.]+', VERSION).group(),
        'CFBundleExecutable': executable.name, 'CFBundleIconFile': 'suite.icns',
        'NSHighResolutionCapable': True, 'LSApplicationCategoryType': 'public.app-category.developer-tools',
    }))
    (volume / 'Applications').symlink_to('/Applications')
    artifact = output / f'Devtonic-Suite-{VERSION}-{target}.dmg'
    subprocess.run(['hdiutil', 'create', '-ov', '-volname', 'Devtonic Suite', '-srcfolder', volume,
                    '-format', 'UDZO', artifact], check=True)
    return artifact


def windows(payload, work, output, target):
    compiler = shutil.which('ISCC.exe') or Path(os.environ['ProgramFiles(x86)']) / 'Inno Setup 6/ISCC.exe'
    name = f'Devtonic-Suite-{VERSION}-{target}-Setup'
    subprocess.run([compiler, '/Qp', f'/DPayload={payload}', f'/DVersion={VERSION}',
                    f'/O{output}', f'/F{name}', ASSETS / 'windows.iss'], check=True)
    return output / (name + '.exe')


def copy_suite(payload):
    # Include new modules of the flat wheel package without sweeping in local
    # helpers, platform metadata, settings or generated files from the checkout.
    paths = subprocess.check_output(['git', '-C', ROOT, 'ls-files', '-z', '--', 'devtonic_suite'])
    dest = payload / 'devtonic_suite'
    dest.mkdir(parents=True)
    for path in paths.decode('utf-8').split('\0'):
        if not re.fullmatch(r'devtonic_suite/[A-Za-z_]\w*\.py', path):
            continue
        source = ROOT / path
        if source.is_symlink() or source.parent.is_symlink():
            raise ValueError(f'Unexpected Suite symlink: {path}')
        shutil.copyfile(source, dest / source.name)
    for name in ('__init__.py', '__main__.py', 'app.py', 'workspace.py'):
        if not (dest / name).is_file():
            raise ValueError(f'Missing Suite module: {name}')


def copy_ui(payload):
    source = ROOT / 'ui/dist'
    names = ('index.html', 'THIRD-PARTY.txt')
    if (source.is_symlink() or source.parent.is_symlink()
            or any((source / name).is_symlink() or not (source / name).is_file() for name in names)):
        raise ValueError('Build the local UI first: cd ui && npm ci --ignore-scripts && npm run build')
    (payload / 'ui').mkdir()
    for name in names:
        shutil.copyfile(source / name, payload / 'ui' / name)


def build(archive, revision, work, output, cache):
    arch = {'amd64': 'x64', 'x86_64': 'x64', 'arm64': 'arm64', 'aarch64': 'arm64'}[platform.machine().lower()]
    target = f'{sys.platform}-{arch}'
    if target not in ('linux-x64', 'darwin-arm64', 'darwin-x64', 'win32-x64'):
        raise ValueError(f'Unsupported target: {target}')
    payload = work / 'payload'
    unpack_agent(archive, payload / 'runtime')
    copy_suite(payload)
    copy_ui(payload)
    shutil.copyfile(ROOT / 'LICENSE', payload / 'LICENSE')
    shutil.copyfile(ASSETS / 'launch.py', payload / 'launch.py')
    helper = 'install-update.ps1' if sys.platform == 'win32' else 'install-update.sh'
    shutil.copyfile(ASSETS / helper, payload / helper)
    python_version = install_python(payload, work, cache, target)
    (payload / 'build.json').write_text(json.dumps({
        'suite': VERSION, 'agent': revision, 'python': python_version, 'target': target,
    }, indent=2) + '\n', encoding='utf-8')
    pack = {'linux': linux, 'darwin': macos, 'win32': windows}[sys.platform]
    artifact = pack(payload, work, output, target)
    checksum = sha256(artifact)
    (output / (artifact.name + '.sha256')).write_text(f'{checksum}  {artifact.name}\n', encoding='utf-8')
    print(f'{artifact} ({artifact.stat().st_size:,} bytes) SHA-256 {checksum}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--agent-dir', type=Path, required=True, help='Local Devtonic Agent Git checkout')
    parser.add_argument('--agent-sha', help='Require this exact HEAD (mandatory in release CI)')
    parser.add_argument('--work-dir', type=Path, default=ROOT / 'build/native')
    parser.add_argument('--output', type=Path, default=ROOT / 'dist/native')
    args = parser.parse_args()
    repo = args.agent_dir.resolve(strict=True)
    revision = agent_revision(repo, args.agent_sha)
    archive = agent_archive(repo, revision)
    cache = args.work_dir.resolve() / 'cache'
    cache.mkdir(parents=True, exist_ok=True)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache.parent) as stage:
        build(archive, revision, Path(stage), output, cache)


if __name__ == '__main__':
    main()
