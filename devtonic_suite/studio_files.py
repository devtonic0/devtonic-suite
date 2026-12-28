"""One project-scoped editor snapshot and the latest bounded search, without UI imports."""
from secrets import token_hex

from .project import ProjectError
from .search import read_hit, search


_REQUEST = 'Invalid file request. Refresh Files and try again.'
_STALE = 'Search changed. Search again.'


def _path(value, *, root=False):
    # Do not let pathlib silently normalize aliases from the renderer. Project
    # still applies its full portable name and filesystem policy on every use.
    if (not isinstance(value, str) or len(value) > 4096 or '\\' in value
            or (value or not root) and any(part in ('', '.', '..') for part in value.split('/'))):
        raise ProjectError('Choose a relative path in the project tree.')
    return value


class FilesController:
    def __init__(self, project):
        self.project = project
        self.document = None
        self.revision = ''
        self._sequence = 0
        self._search_id = ''
        self._hits = ()

    def handle(self, name, args):
        if self.project is None:
            raise ProjectError('Open a project folder first.')
        if not isinstance(name, str) or not isinstance(args, dict):
            raise ProjectError(_REQUEST)
        keys = args.keys()
        if name == 'files.list' and keys == {'path'}:
            path = _path(args['path'], root=True)
            entries, limited = self.project.listing(path)
            return {'entries': [{'path': f'{path}/{item}' if path else item,
                                 'name': item, 'folder': folder} for item, folder in entries],
                    'limited': limited}
        if name == 'files.search' and keys == {'seq', 'query', 'names'}:
            return self._search(args['seq'], args['query'], args['names'])
        if name == 'files.open':
            if keys == {'path'}:
                return self._open(self.project.read(_path(args['path'])))
            if keys == {'search', 'index'}:
                return self._open_hit(args['search'], args['index'])
        if name == 'files.save' and keys == {'path', 'revision', 'text'}:
            if (self.document is None or not isinstance(args['path'], str) or not isinstance(args['revision'], str)
                    or args['revision'] != self.revision or args['path'] != self.document.path.as_posix()):
                raise ProjectError('File is no longer current. Copy your edits before using Reload.')
            if not isinstance(args['text'], str):
                raise ProjectError('Save requires plain text.')
            return self._publish(self.project.save(self.document, args['text']))
        raise ProjectError(_REQUEST)

    def _publish(self, document):
        # Only completed, guarded reads/saves change the identity. Even reopening
        # identical bytes must retire an earlier editor's right to save.
        self.document = document
        self.revision = token_hex(16)
        return {'path': document.path.as_posix(), 'revision': self.revision,
                'encoding': document.encoding, 'newline': document.newline}

    def _open(self, document, line=None):
        return {**self._publish(document), 'text': document.text, 'line': line}

    def _search(self, seq, query, names):
        # The renderer orders requests; Python owns the result identities.
        if type(seq) is not int or not self._sequence < seq < 2**53:
            raise ProjectError(_STALE)
        self._sequence = seq
        self._search_id, self._hits = '', ()
        if not isinstance(query, str) or type(names) is not bool:
            raise ProjectError(_REQUEST)
        if len(query) > 256 or not query.replace('\t', ' ').isprintable():
            raise ProjectError('Enter one line of text (1–256 characters).')
        result = search(self.project, query, names=names)
        if seq != self._sequence:
            raise ProjectError(_STALE)
        self._search_id, self._hits = token_hex(16), result.hits
        return {'search': self._search_id, 'limit': result.limit, 'skipped': result.skipped,
                'hits': [{'path': hit.path.as_posix(), 'line': hit.line, 'preview': hit.preview}
                         for hit in result.hits]}

    def _open_hit(self, search_id, index):
        if (not isinstance(search_id, str) or search_id != self._search_id
                or type(index) is not int or not 0 <= index < len(self._hits)):
            raise ProjectError(_STALE)
        hit = self._hits[index]
        document = read_hit(hit, self.project)
        if search_id != self._search_id:
            raise ProjectError(_STALE)
        return self._open(document, hit.line)
