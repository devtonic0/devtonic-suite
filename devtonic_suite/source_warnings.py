"""Bounded, name-only credential notices. Never use a masked view as an edit source."""
from dataclasses import dataclass
from pathlib import Path
import re


_CODE = frozenset(('.rs', '.blood', '.c', '.cpp', '.h', '.hpp', '.py', '.go', '.java', '.kt',
                   '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.swift', '.rb', '.cs', '.sh'))
# Only report a complete, short identifier, never a matched value, line or path.
# No arbitrary text from a label or the redactor's partially visible token masks.
_NAME = (r'(?:[a-z][a-z0-9]{0,11}_){0,3}(?:api_?key|signing_?key|private_?key|access_?key|'
         r'secret|token|password|passwd|passphrase|authorization|database_url|credential)')
_START = r'^[ \t]*(?:(?:const|let|var|static|export|pub|mut)[ \t]+){0,3}'
_FIELD = re.compile(rf'''{_START}["']?({_NAME})["']?[ \t]*[:=](?!:)''', re.I | re.ASCII | re.M)
# A complete declaration, not a substring in prose. Do not try to recover a
# prefix/suffix from escaped, continued, multiline or otherwise ambiguous data.
_LITERAL = re.compile(rf'''{_START}({_NAME})(?:[ \t]*:[ \t]*&?(?:str|string))?[ \t]*=[ \t]*'''
                      r'''(?:"([^"\\\r\n]*)"|'([^'\\\r\n]*)')[ \t]*;?[ \t]*(?=\r?$)''', re.I | re.ASCII | re.M)
# Rust-style method calls are expressions, not stored credential values. Keep
# all identifiers in the second scan; remove only the assignment punctuation.
_KEY = r'[a-z][a-z_]{0,31}_key'
_SYMBOL = r'[A-Za-z_]\w{0,63}'
_FILL = r'\[[0-9]{1,3}(?:u8)?;[ \t]*[0-9]{1,3}\]'
_CALL = (rf'{_SYMBOL}(?:(?:\.|::){_SYMBOL}){{0,6}}\([ \t]*(?:&?{_SYMBOL}|&{_FILL})?[ \t]*\)'
         r'(?:\.unwrap\(\)|\?)?')
# Blood declarations can end at a newline instead of a semicolon. Match
# only a complete call or array expression, never a string or a fallback.
_BINDING = re.compile(rf'((?:^|[;{{}}])[ \t]*let[ \t]+(?:mut[ \t]+)?(?:{_KEY}|token|secret))'
                      rf'[ \t]*=[ \t]*(?=(?:{_CALL}|{_FILL})[ \t]*(?:;|\r?$))', re.ASCII | re.M)
_ASSERT = re.compile(rf'^([ \t]*assert[ \t]+(?:{_KEY}|token|secret))[ \t]*==[ \t]*'
                     rf'(?={_SYMBOL}[ \t]*;?[ \t]*\r?$)', re.ASCII | re.M)
_TYPE = re.compile(rf'^([ \t]*(?:pub[ \t]+)?{_KEY}):[ \t]*(?=&?(?:SigningKey|VerifyingKey|PublicKey|'
                   r'SecretKey|Keypair|Pubkey),[ \t]*\r?$)', re.ASCII | re.M)
_ENV_NAME = r'[A-Z][A-Z_0-9]{1,63}'
# A Rust binding must end after the lookup or its no-argument result handler.
# Keep the quoted variable name in the strict scan, just like every other literal.
_RUST_ENV_READ = re.compile(rf'((?:^|[;{{}}])[ \t]*let[ \t]+(?:mut[ \t]+)?(?:{_KEY}|(?i:{_NAME})))[ \t]*=[ \t]*'
                            rf'(?=(?:std::)?env::var\([ \t]*"{_ENV_NAME}"[ \t]*\)(?:\.unwrap\(\)|\?)?[ \t]*;)',
                            re.ASCII | re.M)
_ENV_READ = re.compile(rf'''({_START}(?i:{_NAME}))[ \t]*=[ \t]*(?=(?:process\.env\.{_ENV_NAME}|'''
                       rf'''os\.environ\[(["']){_ENV_NAME}\2\]|os\.getenv\((["']){_ENV_NAME}\3\))'''
                       r'[ \t]*;?[ \t]*\r?$)', re.ASCII | re.M)


@dataclass(frozen=True)
class Preview:
    path: Path
    text: str
    names: tuple[str, ...]


def is_source(path):
    return path.suffix.lower() in _CODE


def has_literal(text):
    return _LITERAL.search(text) is not None


def references(text):
    for declaration in (_BINDING, _ASSERT, _TYPE, _ENV_READ, _RUST_ENV_READ):
        text = declaration.sub(r'\1 ', text)
    return text


def names_in(text):
    names = []
    for match in _FIELD.finditer(text):
        name = match[1]
        if name not in names:
            names.append(name)
            if len(names) == 4:
                break
    return tuple(names)


def preview(path, text):
    if not is_source(path):
        return None
    names = []
    omitted = set()

    def omit(match):
        omitted.add(match[2] or match[3] or '')
        if match[1] not in names and len(names) < 4:
            names.append(match[1])
        return '[credential omitted]'

    cleaned = _LITERAL.sub(omit, text)
    # Don't share a second, unlabelled occurrence. Bound work for generated
    # files with very many assignments; omit the view rather than part of it.
    if not names or len(omitted) > 16 or any(value and value in cleaned for value in omitted):
        return None
    return Preview(path, cleaned, tuple(names))


def warning(names, *, tool=None):
    origin = {'terminal': 'command output', 'search_files': 'a file checked during search'}.get(tool, 'a file')
    label = ', '.join(names) if names else f'possible credential in {origin} (field name unknown; text withheld)'
    return (f'Credential warning — {label}. If genuine, revoke it and create a new credential. '
            'Keep the replacement in .env, not in source or logs.')
