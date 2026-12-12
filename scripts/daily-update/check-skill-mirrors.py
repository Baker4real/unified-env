"""Read-only consistency check for the four independently shipped skill resources."""
import argparse
import hashlib
from itertools import zip_longest
import json
import os
from pathlib import Path
import stat


ANIMATION_COPIES = ('emil-design-eng', 'review-animations', 'improve-animations')
GROUPS = (
    ('animate', 'CHOREOGRAPH.md', ANIMATION_COPIES),
    ('animate', 'CHOREOGRAPH-RECIPES.md', ANIMATION_COPIES),
    ('to-spec', 'scripts/glossary_hits.py', ('to-tickets',)),
    ('to-spec', 'scripts/pending_hits.py', ('to-tickets',)),
)


class InvalidResource(Exception):
    pass


def checked_stat(path):
    # Never resolve a link, including one in the root's own ancestry.
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise InvalidResource('link')
        if part != path and not stat.S_ISDIR(info.st_mode):
            raise InvalidResource('not-directory')
    if not stat.S_ISREG(info.st_mode):
        raise InvalidResource('not-regular')
    if info.st_nlink != 1:
        raise InvalidResource('hardlink')
    return info


def identity(info):
    return (info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode), info.st_nlink, info.st_size, info.st_mtime_ns)


def checked_blocks(root, row):
    """Publish a fingerprint only when the full stream and path identity are verified."""
    path = root / row['path']
    try:
        info = checked_stat(path)
        digest = hashlib.sha256()
        size = 0
        with path.open('rb') as stream:
            if identity(os.fstat(stream.fileno())) != identity(info):
                raise InvalidResource('changed')
            while block := stream.read(65536):
                size += len(block)
                if size > info.st_size:
                    raise InvalidResource('changed')
                digest.update(block)
                yield block
            if size != info.st_size or identity(os.fstat(stream.fileno())) != identity(info):
                raise InvalidResource('changed')
        if identity(checked_stat(path)) != identity(info):
            raise InvalidResource('changed')
        row.update(bytes=size, sha256=digest.hexdigest(), status='ok' if size else 'empty')
    except InvalidResource as exc:
        row['status'] = str(exc)
    except FileNotFoundError:
        row['status'] = 'missing'
    except OSError:
        row['status'] = 'unreadable'


def check_group(root, owner, resource, copies):
    rows = [dict(path=f'{name}/{resource}', bytes=None, sha256=None) for name in (owner, *copies)]
    source, *mirrors = rows
    differences = set()
    # Exhaust even unequal streams so every file gets its own full digest or error.
    for reference, *blocks in zip_longest(*(checked_blocks(root, row) for row in rows)):
        for item, block in zip(mirrors, blocks, strict=True):
            if block != reference:
                differences.add(item['path'])
    for item in mirrors:
        if item['status'] == 'ok':
            if source['status'] != 'ok':
                item['status'] = 'no-authority'
            elif item['path'] in differences or item['sha256'] != source['sha256']:
                item['status'] = 'mismatch'
    ok = source['status'] == 'ok' and all(item['status'] == 'ok' for item in mirrors)
    return dict(ok=ok, authoritative=source, mirrors=mirrors)


class JsonParser(argparse.ArgumentParser):
    def error(self, message):
        print(json.dumps(dict(ok=False, status='invalid-arguments', groups=[])))
        self.exit(2)


def main():
    parser = JsonParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--root', action='append', required=True, help='Local skills directory')
    roots = parser.parse_args().root
    if len(roots) != 1 or not roots[0].strip():
        parser.error('expected one root')
    root = Path(roots[0])
    if '..' in root.parts or root.drive.startswith('\\\\') or (root.drive and not root.is_absolute()):
        parser.error('ambiguous or remote root')
    root = root.absolute()
    groups = [check_group(root, *group) for group in GROUPS]
    ok = all(group['ok'] for group in groups)
    print(json.dumps(dict(ok=ok, groups=groups), separators=(',', ':')))
    return 0 if ok else 2


if __name__ == '__main__':
    raise SystemExit(main())
