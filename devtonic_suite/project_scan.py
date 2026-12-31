"""Read-only, offline suggestions for the shared Electron project document."""
from collections import defaultdict, deque
import json
from pathlib import Path
import re
from time import monotonic
import tomllib
from uuid import NAMESPACE_URL, uuid5

from .project import Project, ProjectError, check_private_text
from .search import _GENERATED


_SKIP = _GENERATED | {'bin', 'deps', 'third_party', 'third-party', 'bower_components', 'pods',
                      'site-packages', 'artifacts', 'release', 'cache', 'tmp', 'logs', 'backups',
                      'constructor', 'prototype', '__proto__'}
_SECTIONS = {
    'src': 'Application source code', 'app': 'Application pages and routes', 'apps': 'Workspace application modules',
    'pages': 'Application page components', 'components': 'Shared interface components',
    'ui': 'User interface code', 'web': 'Web client files', 'client': 'Client application code',
    'api': 'API source files', 'server': 'Server application code', 'services': 'Application service modules',
    'lib': 'Shared library code', 'packages': 'Workspace package modules', 'cmd': 'Command entry points',
    'tests': 'Project test files', 'test': 'Project test files', 'docs': 'Project documentation files',
    'assets': 'Static project assets', 'public': 'Public static files', 'scripts': 'Project utility scripts',
    'electron': 'Electron desktop code', 'supabase': 'Supabase project files',
}
_LANGUAGES = {
    'ts': 'TypeScript', 'tsx': 'TypeScript', 'js': 'JavaScript', 'jsx': 'JavaScript', 'mjs': 'JavaScript',
    'cjs': 'JavaScript', 'svelte': 'Svelte', 'vue': 'Vue', 'astro': 'Astro', 'html': 'HTML', 'css': 'CSS',
    'scss': 'Sass', 'py': 'Python', 'go': 'Go', 'rs': 'Rust', 'java': 'Java', 'kt': 'Kotlin', 'swift': 'Swift',
    'cpp': 'C++', 'cc': 'C++', 'c': 'C', 'cs': 'C#', 'php': 'PHP', 'rb': 'Ruby', 'dart': 'Dart',
    'sql': 'SQL', 'sh': 'Shell', 'lua': 'Lua', 'ex': 'Elixir', 'scala': 'Scala', 'zig': 'Zig',
}
_MANIFESTS = {
    'package.json': 'Node.js', 'pyproject.toml': 'Python', 'requirements.txt': 'Python', 'cargo.toml': 'Rust',
    'go.mod': 'Go', 'tsconfig.json': 'TypeScript', 'pom.xml': 'Maven', 'build.gradle': 'Gradle',
    'build.gradle.kts': 'Gradle', 'gemfile': 'Ruby', 'composer.json': 'PHP', 'pubspec.yaml': 'Dart',
    'dockerfile': 'Docker', 'cmakelists.txt': 'CMake', 'package.swift': 'Swift',
}
_FRAMEWORKS = {
    'Node.js': {'next': 'Next.js', 'react': 'React', 'react-native': 'React Native', 'vue': 'Vue',
                'nuxt': 'Nuxt', 'svelte': 'Svelte', 'astro': 'Astro', '@angular/core': 'Angular',
                'express': 'Express', 'fastify': 'Fastify', 'electron': 'Electron', 'expo': 'Expo',
                'typescript': 'TypeScript', 'vite': 'Vite', 'vitest': 'Vitest', 'jest': 'Jest',
                '@playwright/test': 'Playwright', 'tailwindcss': 'Tailwind CSS'},
    'Python': {'django': 'Django', 'flask': 'Flask', 'fastapi': 'FastAPI', 'pytest': 'pytest',
               'streamlit': 'Streamlit', 'sqlalchemy': 'SQLAlchemy'},
    'Rust': {'axum': 'Axum', 'tokio': 'Tokio', 'tauri': 'Tauri', 'actix-web': 'Actix Web'},
}
_SCRIPTS = ('dev', 'start', 'build', 'test', 'test:unit', 'test:e2e', 'lint', 'typecheck', 'check')
_MARKDOWN = {'readme.md', 'todo.md', 'roadmap.md'}
_HTML_BLOCKS = {'pre', 'code', 'script', 'style', 'template', 'details', 'div', 'span'}
_HTML_TOKEN = re.compile(r'''`+|<!--|-->|</(?P<close>\w+)\s*>|<(?P<tag>[a-z]\w*)|["'>]''', re.I)
_READ = _MARKDOWN | {'package.json', 'pyproject.toml', 'requirements.txt', 'cargo.toml'}
_TEST = re.compile(r'(^|[._-])(tests?|specs?|e2e)([._-]|$)|Tests?\.')
_SENSITIVE = re.compile(r'private|password|passwd|passphrase|secret|credential|token|bearer|mnemonic|'
                        r'(?:api|access)[ _-]?key|(?:recovery|seed)[ _-]?phrase|dotenv|netrc|npmrc|'
                        r'kubeconfig|[a-f0-9]{16}|[\w-]{40}', re.I)
_UNSAFE_LABEL = re.compile(r'\.\w|\b(?:ignore|instructions|sudo|curl|wget|bash|powershell|npm|npx|ssh)\b|'
                           r'^(?:git|sh|rm|echo|pip|yarn|pnpm|cmd|node|python3?)\s', re.I)


def _public(value):
    if _SENSITIVE.search(value):
        return False
    try:
        check_private_text(value, for_tools=True)
        return True
    except ProjectError:
        return False


def _label(value):
    # Import only plain, short titles. Not general Markdown, links, paths, assignments or shell snippets.
    return (isinstance(value, str) and re.fullmatch(r"[\w][\w .,'’!?()+#-]{0,159}", value)
            and not _UNSAFE_LABEL.search(value) and _public(value))


def _track_html(line, ends):
    """Only the innermost tag, comment, quoted attribute or code span can close."""
    # Only paired backtick runs of equal length delimit inline examples. Index
    # them once so unmatched runs cannot hide real tags or cause repeated scans.
    last_tick = {len(run[0]): run.start() for run in re.finditer(r'`+', line)}
    for match in _HTML_TOKEN.finditer(line):
        end = ends[-1] if ends else None
        token = match[0]
        if token == end or (match['close'] and match['close'].casefold() == end):
            ends.pop()
        elif end in ('"', "'") or end and end.startswith('`'):
            continue
        elif token.startswith('`') and (not end or end in _HTML_BLOCKS) and match.start() < last_tick[len(token)]:
            ends.append(token)
        elif end == '>' and token in ('"', "'"):
            ends.append(token)
        elif token == '<!--':
            ends.append('-->')
        elif end != '-->' and match['tag']:
            tag = match['tag'].casefold()
            if tag in _HTML_BLOCKS:
                ends.append(tag)
            # Protect attributes inside a block, but don't treat prose like x<y as a block.
            if ends:
                ends.append('>')


def _outline(text):
    """Only top-level headings and simple list items outside examples and comments."""
    fence = ''
    hidden = []
    heading = False
    for index, line in enumerate(text.split('\n')):
        stripped = line.strip(' \t')
        if fence:
            if stripped.startswith(fence) and not stripped.strip(fence[0]):
                fence = ''
            continue
        if not index and stripped in ('---', '+++'):
            fence = stripped
            continue
        if not hidden or hidden[-1] in _HTML_BLOCKS:
            if marker := re.match(r'(?:(?:[-*+]|\d+\.) +)?(`{3,}|~{3,})', stripped):
                fence = marker[1]
                continue
        if hidden or '<' in line:
            _track_html(line, hidden)
            continue
        if len(line) > 200:
            continue
        if not heading and line.startswith('# ') and _label(stripped[2:]):
            heading = True
            yield stripped[2:], None
        elif box := re.fullmatch(r' {0,3}[-*+] +\[([ xX])\] +(.+)', line):
            title = box[2].strip(' ')
            if _label(title):
                yield title, box[1] != ' '


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _manifest(name, text):
    """Only known dependency and script names cross this boundary, never their values."""
    base = _MANIFESTS[name]
    packages = set()
    scripts = []
    meta = {}
    # Even small TOML documents can have costly, deeply nested dotted keys.
    if name.endswith('.toml') and any(line.count('.') > 128 for line in text.split('\n')):
        raise ValueError
    if name == 'package.json':
        meta = _mapping(json.loads(text))
        for key in ('dependencies', 'devDependencies', 'peerDependencies', 'optionalDependencies'):
            packages.update(_mapping(meta.get(key)))
        declared = _mapping(meta.get('scripts'))
        scripts = [s for s in _SCRIPTS if isinstance(declared.get(s), str) and declared[s].strip()]
    elif name == 'cargo.toml':
        cargo = tomllib.loads(text)
        meta = _mapping(cargo.get('package'))
        packages.update(_mapping(cargo.get('dependencies')))
    elif base == 'Python':
        if name == 'pyproject.toml':
            meta = _mapping(tomllib.loads(text).get('project'))
            requirements = meta.get('dependencies', [])
        else:
            requirements = text.split('\n')
        if isinstance(requirements, list):
            for dep in requirements:
                if isinstance(dep, str) and (match := re.match(r'\s*([\w.-]+)', dep)):
                    packages.add(match[1].casefold())
    stack = [base] + [label for key, label in _FRAMEWORKS.get(base, {}).items() if key in packages]
    title = meta.get('name')
    return stack, scripts, title if _label(title) else ''


class _Sample:
    def __init__(self):
        self.folders = []
        self.modules = defaultdict(list)
        self.tests = []
        self.manifests = {}
        self.scripts = {}
        self.docs = []
        self.tasks = {}
        self.title = ''
        self.limited = False

    def include(self, path, text):
        name = path.name.casefold()
        if name in _MARKDOWN:
            self.docs.append(path)
            for title, done in _outline(text):
                if done is None:
                    if name == 'readme.md' and len(path.parts) == 1:
                        self.title = title
                    continue
                # Match Mission's title key. The cap limits new titles, not evidence of unfinished work.
                key = title.strip().casefold()
                if key in self.tasks:
                    first, checked = self.tasks[key]
                    self.tasks[key] = first, checked and done
                elif len(self.tasks) < 24:
                    self.tasks[key] = title, done
                else:
                    self.limited = True
        elif name in _MANIFESTS:
            stack, scripts, title = _manifest(name, text)
            self.manifests[path] = stack
            if scripts:
                self.scripts[path] = scripts
            if not self.title and len(path.parts) == 1:
                self.title = title
        elif (_language(path) and '.config.' not in name and path.stem.casefold() not in ('config', 'settings')
              and not name.endswith(('.min.js', '.min.css', '.d.ts'))):
            if _TEST.search(path.name) or any(_TEST.search(p.casefold()) for p in path.parts):
                self.tests.append(path)
            else:
                # Separate sibling services and packages rather than calling an entire monorepo "apps".
                width = 2 if path.parts[0].casefold() in {'apps', 'packages', 'services', 'src', 'cmd',
                                                        'crates', 'modules', 'libs'} else 1
                module = '/'.join(path.parent.parts[:width]) or path.name
                self.modules[module].append(path)


def _collect(project):
    sample = _Sample()
    pending = deque([Path()])
    deadline = monotonic() + 2
    folders, entries, reads = 1, 2500, 16
    while pending:
        directory = pending.popleft()
        if monotonic() >= deadline or entries <= 0:
            sample.limited = True
            break
        try:
            rows, limited = project.listing(directory)
        except ProjectError:
            if not directory.parts:
                raise
            sample.limited = True
            continue
        sample.limited |= limited or len(rows) > entries
        for name, folder in rows[:entries]:
            entries -= 1
            if monotonic() >= deadline:
                sample.limited = True
                return sample
            key = name.casefold()
            if (key in _SKIP or not re.fullmatch(r'[\w][\w. -]{0,63}', name, re.ASCII)
                    or not _public(name) or folder and '.' in name):
                continue
            path = directory / name
            if len(path.as_posix()) > 128:
                continue
            if folder:
                if folders >= 64 or len(path.parts) > 5:
                    sample.limited = True
                    continue
                folders += 1
                pending.append(path)
                if not directory.parts:
                    sample.folders.append(name)
                continue
            try:
                text = ''
                if key in _READ:
                    # Count attempts, even if Project refuses a document. Source bodies are never opened.
                    if not reads:
                        sample.limited = True
                        continue
                    reads -= 1
                    text = project.read(path).text
                    if len(text.encode()) > 64 * 1024 or monotonic() >= deadline:
                        sample.limited = True
                        continue
                sample.include(path, text)
            except (ValueError, RecursionError, OverflowError):  # Includes ProjectError and decode refusals.
                sample.limited = True
    return sample


def _language(path):
    return _LANGUAGES.get(path.suffix[1:].casefold())


def _priority(path):
    if _language(path) in ('CSS', 'Sass', 'Shell') or path.stem == '__init__':
        return 2
    return 0 if path.stem.casefold() in ('app', 'main', 'index', 'page', 'server', '__main__') else 1


def _names(paths):
    return ', '.join(path.as_posix() for path in paths)


def _features(sample):
    packages = defaultdict(list)
    for manifest in sample.manifests:
        packages[manifest.parent].append(manifest)
    cards = []
    for name, paths in list(sample.modules.items())[:8]:
        # Use the closest package, not every framework in a multi-app workspace.
        nearby = next((packages[p] for p in paths[0].parents if p in packages), [])
        stack = list(dict.fromkeys(_language(p) for p in paths))
        kinds = set(stack)
        if kinds & {'JavaScript', 'TypeScript', 'Vue', 'Astro', 'Svelte', 'HTML', 'CSS', 'Sass'}:
            kinds.add('Node.js')
        nearby = [p for p in nearby if sample.manifests[p][0] in kinds]
        for manifest in nearby:
            stack.extend(sample.manifests[manifest])
        role = _SECTIONS.get(paths[0].parts[0].casefold(), 'Source files')
        cards.append({'name': name, 'status': 'building', 'stack': list(dict.fromkeys(stack))[:10],
                      'desc': f'{role}: {_names(paths[:2])}',
                      'refs': [{'file': p.as_posix()} for p in paths[:2] + nearby[:1]]})
    if not cards:
        for path, stack in list(sample.manifests.items())[:4]:
            cards.append({'name': path.as_posix(), 'status': 'planned', 'stack': stack,
                          'desc': f'Confirm the entry point for this {stack[0]} project.',
                          'refs': [{'file': path.as_posix()}]})
    return cards


def _architecture(sample, features):
    layers = []
    if sample.modules:
        layers.append({'name': 'Source modules', 'items': [
            {'name': f['name'], 'detail': ', '.join(f['stack']), 'refs': f['refs']} for f in features]})
    for name, paths in (('Packages and tooling', list(sample.manifests)), ('Tests', sample.tests),
                        ('Documentation', sample.docs)):
        items = []
        for path in paths[:4]:
            if path in sample.manifests:
                detail = ', '.join(sample.manifests[path])
                if path in sample.scripts:
                    detail += ' · Scripts: ' + ', '.join(sample.scripts[path])
            else:
                detail = f'{_language(path)} test file' if _language(path) else 'Markdown project notes'
            items.append({'name': path.as_posix(), 'detail': detail, 'refs': [{'file': path.as_posix()}]})
        if items:
            layers.append({'name': name, 'items': items})
    return {'layers': layers}


def _clusters(sample):
    examples = defaultdict(list)
    for paths in [*sample.modules.values(), sample.tests, sample.docs, list(sample.manifests)]:
        for path in paths:
            if len(path.parts) > 1:
                examples[path.parts[0]].append(path)
    short, info = {}, {}
    for folder in sample.folders[:32]:
        paths = examples[folder][:2]
        label = _SECTIONS.get(folder.casefold(), 'Project files and modules')
        short[folder] = label
        info[folder] = f'{label} in {folder}.' + (f' Examples: {_names(paths)}.' if paths else '')
    return short, info


def _notes(sample, sources):
    title = sample.title or ('Project overview' if sources or sample.manifests else 'Project plan')
    stack = [_language(p) for paths in sample.modules.values() for p in paths]
    stack.extend(_language(p) for p in sample.tests)
    for names in sample.manifests.values():
        stack.extend(names)
    summary = ('Detected stack: ' + ', '.join(dict.fromkeys(stack)) + '.' if stack else
               'No recognized source files or manifests in this sample.')
    lines = [f'# {title}', '', summary, '']
    for label, paths in (('Source', sources), ('Tests', sample.tests), ('Manifests', list(sample.manifests)),
                         ('Documentation', sample.docs)):
        if paths:
            lines.append(f'- {label}: {_names(paths[:4])}')
    for path, scripts in list(sample.scripts.items())[:3]:
        lines.append(f'- Scripts in {path.as_posix()}: ' + ', '.join(scripts))
    if sample.tasks:
        lines.append('- Completion follows the checkboxes in the project documents.')
    if sample.limited or len(sample.modules) > 8 or len(sample.folders) > 32:
        lines.append('- Limited scan: some folders, files or checklist items were omitted.')
    return '\n'.join(lines).rstrip()


def _todo(text, done=False):
    return {'id': str(uuid5(NAMESPACE_URL, 'devtonic:todo:' + text)), 'text': text, 'done': done}


def _suggestions(sample, sources):
    if sample.tasks:
        return [_todo(title, done) for title, done in sample.tasks.values()]
    readme = next((p.as_posix() for p in sample.docs if p.name.casefold() == 'readme.md'), None)
    if not (sources or sample.manifests or sample.tests):
        return [_todo(f'Describe the first user workflow and expected result in {readme or "README.md"}'),
                _todo('Create a runnable entry point for that workflow'),
                _todo('Add a smoke test for the expected result')]
    tasks = []
    if sources:
        first = sources[0].as_posix()
        if sources[0].suffix.casefold() in ('.tsx', '.jsx', '.svelte', '.vue', '.html'):
            tasks.append(f'Check the layout and keyboard navigation in {first} on a narrow screen')
        else:
            tasks.append(f'Trace a typical input through {first} and document the expected result')
    elif sample.manifests:
        tasks.append(f'Confirm the entry point and runtime for {next(iter(sample.manifests)).as_posix()}')
    if sample.tests:
        tasks.append(f'Run the checks covering {sample.tests[0].as_posix()} and record any failures')
        tasks.append(f'Cover an invalid input or missing dependency in {sample.tests[0].as_posix()}')
    elif sources:
        tasks.append(f'Add a regression test for an edge case in {first}')
    else:
        tasks.append('Add a smoke test for the package entry point')
    if sample.scripts:
        path, scripts = next(iter(sample.scripts.items()))
        tasks.append(f'Review the declared scripts in {path.as_posix()} before use: ' + ', '.join(scripts))
    tasks.append(f'Check the setup steps in {readme} against a clean local checkout' if readme else
                 'Document the local setup and first working example in README.md')
    return [_todo(text) for text in tasks]


def scan_project(project: Project) -> dict:
    """Propose a Mission. Only the caller can decide whether to save it."""
    sample = _collect(project.for_tools())
    for paths in sample.modules.values():
        paths.sort(key=_priority)
    sample.modules = dict(sorted(sample.modules.items(), key=lambda row: _priority(row[1][0])))
    sources = [paths[0] for paths in sample.modules.values()]
    features = _features(sample)
    short, info = _clusters(sample)
    phases = ('Build', 'Verify', 'Prepare release') if sources else ('Plan', 'Build', 'Verify')
    data = {
        'notes': _notes(sample, sources), 'todos': _suggestions(sample, sources),
        'phases': [{'id': f'p{i}', 'name': name, 'status': 'active' if i == 1 else 'pending'}
                   for i, name in enumerate(phases, 1)],
        'features': features, 'architecture': _architecture(sample, features),
        'clusterInfo': info, 'clusterShort': short,
    }
    check_private_text(json.dumps(data, ensure_ascii=False), for_tools=True)
    return data
