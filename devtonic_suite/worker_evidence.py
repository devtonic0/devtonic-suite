"""Stage-local coverage of approved file results. Never open a file or retain its text."""
from hashlib import sha256
from pathlib import Path
import re

from .review import check_review_path


# Bind the public subject before discovery, not a keyword chosen from the results.
# Also accept the older “Missing the X needed to verify the Y.” handoff form;
# both X and Y must be present together, not spread over unrelated lines.
_MISSING = re.compile(r'\bmissing\b', re.I)
_CLAUSE_END = re.compile(r'\n|[.;!?](?=\s|$)')
_SUBJECT = re.compile(r'[\w-]+(?: [\w-]+){0,7}')


def _subjects(reason):
    """None means no declaration. An empty tuple is an unresolvable declaration."""
    marker = _MISSING.search(reason)
    if not marker:
        return None
    # Count across the entire handoff before isolating the subject. A second
    # declaration, even an incomplete one in the same sentence, is ambiguous.
    if _MISSING.search(reason, marker.end()):
        return ()
    clause = _CLAUSE_END.split(reason[marker.start():], maxsplit=1)[0]
    first = ' '.join(clause.casefold().split())
    if first.startswith('missing: '):
        subject = first.removeprefix('missing: ')
        if ' ' not in subject:
            return ()  # Only legacy prose permits a one-word match in HANDOFF.md.
        subjects = [subject]
    elif first.startswith('missing '):
        subject = re.sub(r'^missing (?:(?:a|an|the) )?(?:required )?', '', first)
        subjects = re.split(r' needed to \w+ (?:the )?', subject, maxsplit=1)
    else:
        return ()
    if not all(3 <= len(s) <= 96 and _SUBJECT.fullmatch(s) and any(c.isalpha() for c in s)
               and s not in ('the', 'required') and not {'and', 'or'}.intersection(s.split()) for s in subjects):
        return ()
    return subjects


def _path_key(path):
    return sha256(check_review_path(Path(path)).encode()).digest()


class WorkerEvidence:
    def __init__(self):
        # At most one range per read and one point per visible search hit,
        # bounded by MAX_DISCOVERY and MAX_RESULTS. Never evict older coverage.
        self._pages = {}
        self._hits = set()
        self._subjects = None
        self._source = None
        self._found = False

    @property
    def observed(self):
        return bool(self._pages or self._hits)

    @property
    def required(self):
        return self._subjects is not None

    def require(self, reason, *, explicit=False):
        subjects = _subjects(reason)
        if subjects is None:
            if explicit:
                return  # Only the tool check or handoff format needs correction.
            subjects = ()
        # A single word is too weak a selector for an arbitrary project file.
        if len(subjects) == 1 and ' ' not in subjects[0]:
            self._source = _path_key('HANDOFF.md')
        self._subjects = tuple(re.compile(r'(?<![\w-])' + re.escape(s) + r'(?![\w-])') for s in subjects)

    def _matches(self, text):
        text = ' '.join(text.casefold().split())
        return all(subject.search(text) for subject in self._subjects)

    def supports(self, summary):
        return not self.required or (self._found and self._matches(summary))

    def _consider(self, key, number, line):
        if (self._subjects and not self._found and self._source in (None, key) and (key, number) not in self._hits
                and not any(lo <= number < hi for lo, hi in self._pages.get(key, ()))
                and self._matches(line)):
            self._found = True

    def observe(self, name, args, data):
        # A preview covers its entire source line even if a later query shifts
        # the excerpt. Only lines actually returned, not the requested limit.
        if data.get('redacted'):
            return
        if name == 'read_file':
            if not data['content'].strip():
                return
            key = _path_key(data['path'])
            start = args.get('offset', 1)
            lines = data['content'].splitlines()
            if self._subjects:
                for number, line in enumerate(lines, start):
                    self._consider(key, number, line)
            self._pages.setdefault(key, []).append((start, start + len(lines)))
        elif name == 'search_files':
            for hit in data['hits']:
                number, text = hit['line'], hit['preview'].strip()
                if number is None or hit.get('redacted') or not text or text.startswith('[Preview omitted.'):
                    continue
                key = _path_key(hit['path'])
                # Only the host's original search result knows if a word was
                # cut. Even a fragment still consumes this line's coverage.
                bounds = getattr(hit, 'whole_words', None)
                if isinstance(bounds, slice):
                    self._consider(key, number, text[bounds])
                self._hits.add((key, number))
