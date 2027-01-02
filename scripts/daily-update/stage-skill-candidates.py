"""Stage or verify one skill from a local Git clone and a read-only active baseline.

Writes are confined to the current run's skills/staging/<name> before review.
The guarded installer still owns decision manifests, validation, and activation.
"""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time

sys.dont_write_bytecode = True
from evidence_io import RunEvidence


EVIDENCE_ROOT = Path('D:/agents/run-evidence')
CONFIG_FIELDS = {'run_directory', 'repository', 'active_root', 'name', 'mode', 'upstream_path',
                 'old_commit', 'new_commit'}
MAX_JSON = 8192
MAX_ATTEMPTS = 8
MAX_ENTRIES = 10000
MAX_LISTING = 8 * 1024 * 1024
MAX_FILE = 16 * 1024 * 1024
MAX_TREE = 128 * 1024 * 1024
MAX_SAMPLE_PATH_BYTES = 256
SOURCE = 'SOURCE.md'
SKILL = 'SKILL.md'
REFERENCE_MAP = 'reference-map.json'
VIBE_ROOT = 'plugins/qima/skills'
VIBE_STAGES = ('interaction', 'architecture', 'design', 'prototype', 'implement')
POTETO_EXTRAS = {'architect': 'references/design-shapes.md',
                 'benchmark-checklist': 'references/performance-evidence.md'}
REFERENCE_OWNERS = {
    'gsap-core': (r'gsap-([a-z0-9]+(?:-[a-z0-9]+)*)', 'references/{}.md'),
    'poteto-mode': (r'principle-([a-z0-9]+(?:-[a-z0-9]+)*)', 'references/principles/{}.md'),
    'how': ('why', 'references/history.md'),
    'improve-animations': ('find-animation-opportunities', 'references/opportunities/guide.md'),
    'transitions-dev': ('transitions-polish', 'references/polish/guide.md'),
    'animate': ('animation-vocabulary', 'references/vocabulary.md'),
    'sharpen': ('reframe', 'references/terminology.md'),
    'create-verification-skill': ('maintain-verification-skill', 'references/maintenance.md'),
    'vibe-idea': ('vibe-(' + '|'.join(VIBE_STAGES) + ')', 'stages/{}/guide.md'),
}
DIRECTORY = object()
NAME = re.compile(r'[a-z0-9][a-z0-9-]{0,63}')
WINDOWS_DEVICE = re.compile(r'CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]')
CANDIDATE_HASH_ALGORITHM = 'sha256-sorted-posix-directory-and-file-sha256-v1'


class StageError(ValueError):
    def __init__(self, status, **details):
        super().__init__(status)
        self.details = details


def sample_path(path):
    raw = path.encode('utf-8', errors='replace')
    return raw.decode('utf-8') if len(raw) <= MAX_SAMPLE_PATH_BYTES else '<long-path>'


def check_component(name, path):
    if (name in ('', '.', '..') or name.endswith((' ', '.'))
            or any(c in '<>:"\\/|?*' or not c.isprintable() for c in name)
            or WINDOWS_DEVICE.fullmatch(name.split('.', 1)[0].rstrip(' ').upper())
            or len(name.encode('utf-16-le')) > 510):
        raise StageError('unsafe-path', path=sample_path(path))


def check_relative(path):
    if len(path.encode('utf-16-le')) > 32000:
        raise StageError('unsafe-path', path='<long-path>')
    for part in path.split('/'):
        check_component(part, path)
        if part.casefold() == '.git' or re.fullmatch(r'git~[0-9]+', part.casefold()):
            raise StageError('unsafe-path', path=sample_path(path))


def absolute_d(value):
    if not isinstance(value, str) or len(value.encode('utf-8')) > 768:
        raise StageError('invalid-absolute-d-path')
    path = Path(value)
    if not path.is_absolute() or path.drive.casefold() != 'd:':
        raise StageError('invalid-absolute-d-path')
    for part in path.parts[1:]:
        check_component(part, part)
    return path


def disk(path):
    # All disk paths are validated, absolute D: paths. Extend them for deep resource trees.
    return Path('\\\\?\\' + str(path))


def ordinary_stat(path):
    try:
        info = disk(path).lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise StageError('reparse-path', path=sample_path(str(path)))
    return info


def checked_path(path):
    for parent in reversed(path.parents):
        info = ordinary_stat(parent)
        if info is not None and not stat.S_ISDIR(info.st_mode):
            raise StageError('expected-directory')
    return ordinary_stat(path)


def unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError('duplicate-json-key')
    return value


def read_json(path):
    info = checked_path(path)
    if info is None or not stat.S_ISREG(info.st_mode) or info.st_size > MAX_JSON:
        raise StageError('invalid-or-missing-json')
    with disk(path).open('rb') as stream:
        raw = stream.read(MAX_JSON + 1)
    if len(raw) > MAX_JSON:
        raise StageError('invalid-or-missing-json')
    try:
        value = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique_object)
    except (ValueError, RecursionError) as exc:
        raise StageError('invalid-or-missing-json') from exc
    if not isinstance(value, dict):
        raise StageError('invalid-or-missing-json')
    return value


def overlaps(left, right):
    return left.is_relative_to(right) or right.is_relative_to(left)


def config_context(config_path):
    config_path = absolute_d(config_path)
    if not config_path.is_relative_to(EVIDENCE_ROOT):
        raise StageError('outside-managed-evidence')
    config = read_json(config_path)
    if set(config) != CONFIG_FIELDS or config['mode'] not in ('update', 'install'):
        raise StageError('invalid-config')
    name, upstream = config['name'], config['upstream_path']
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise StageError('invalid-skill-name')
    check_component(name, name)
    if not isinstance(upstream, str) or '`' in upstream or len(upstream.encode('utf-8')) > 1024:
        raise StageError('invalid-upstream-path')
    if upstream != '.':
        check_relative(upstream)
    run, repo, active = (absolute_d(config[field]) for field in ('run_directory', 'repository', 'active_root'))
    if not config_path.is_relative_to(run) or not run.is_relative_to(EVIDENCE_ROOT):
        raise StageError('outside-current-run')
    checked_path(run)
    try:
        writer = RunEvidence(run)
    except ValueError as exc:
        if str(exc) in ('invalid-run-directory', 'run-directory-not-found', 'reparse-evidence'):
            raise StageError(str(exc)) from exc
        raise
    state_root = writer.root / 'skills' / 'staging'
    if any(overlaps(state_root, root) for root in (repo, active)):
        raise StageError('staging-overlaps-input')
    for root in (repo, active):
        info = checked_path(root)
        if info is None or not stat.S_ISDIR(info.st_mode):
            raise StageError('missing-input-directory')
    if config['mode'] == 'install' and config['old_commit'] is not None:
        raise StageError('install-requires-null-old-commit')
    config.update(run_directory=str(writer.root), repository=str(repo), active_root=str(active))
    return config, writer, repo, active / name


def run_tree_listing(argv, options, timeout):
    # Bound the output before buffering, including when an oversized subtree is supplied.
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, **options) as process:
        expired = threading.Event()

        def expire():
            expired.set()
            process.kill()

        timer = threading.Timer(timeout, expire)
        timer.start()
        try:
            raw = process.stdout.read(MAX_LISTING + 1)
            if len(raw) > MAX_LISTING:
                raise StageError('git-tree-listing-limit')
            code = process.wait()
            if expired.is_set():
                raise subprocess.TimeoutExpired(argv, timeout)
            return subprocess.CompletedProcess(argv, code, raw)
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()


def _read_exact(stream, size):
    chunks = []
    remaining = size
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            raise EOFError('unexpected EOF from git cat-file')
        chunks.append(chunk)
        remaining -= len(chunk)
    return b''.join(chunks)


class Git:
    def __init__(self, repo):
        self._batch_check_proc = None
        self._batch_proc = None
        self._blob_cache = {}
        # Address a clone itself, so Git cannot discover an unrelated parent repository.
        git_dir = repo / '.git'
        info = ordinary_stat(git_dir)
        if info is None:
            git_dir = repo
        elif not stat.S_ISDIR(info.st_mode):
            raise StageError('expected-local-clone')
        self.git_dir = git_dir
        self.argv = ['git', '--no-pager', '-c', 'core.longpaths=true', '--git-dir', str(git_dir)]
        self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
        self.env.update(GIT_NO_REPLACE_OBJECTS='1', GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='',
                        GIT_TERMINAL_PROMPT='0', GIT_OPTIONAL_LOCKS='0', GIT_CONFIG_NOSYSTEM='1',
                        GIT_CONFIG_GLOBAL=os.devnull)
        self.deadline = time.monotonic() + 120
        try:
            object_format = self._detect_object_format()
            if object_format not in (b'sha1', b'sha256'):
                raise StageError('unsupported-git-object-format')
            self.oid = re.compile('[0-9a-f]{' + ('40' if object_format == b'sha1' else '64') + '}')
        except BaseException:
            self.close()
            raise

    def _detect_object_format(self):
        # GIT_CONFIG_NOSYSTEM=1 and GIT_CONFIG_GLOBAL=devnull confine format config to <git_dir>/config.
        cfg = self.git_dir / 'config'
        info = ordinary_stat(cfg)
        if info is not None and stat.S_ISREG(info.st_mode) and info.st_size <= 65536:
            with disk(cfg).open('rb') as stream:
                raw = stream.read(65537)
            if len(raw) <= 65536:
                lowered = raw.lower()
                if (b'repositoryformatversion' in lowered
                        and b'objectformat' not in lowered
                        and b'include' not in lowered
                        and b'worktreeconfig' not in lowered):
                    return b'sha1'
        return self.run('rev-parse', '--show-object-format').strip()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def _close_proc(self, attr):
        proc = getattr(self, attr, None)
        if proc is None:
            return
        setattr(self, attr, None)
        for pipe in (proc.stdin, proc.stdout):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        else:
            try:
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def close(self):
        self._close_proc('_batch_check_proc')
        self._close_proc('_batch_proc')
        self._blob_cache.clear()

    def _ensure_batch_proc(self, attr, *cat_args):
        proc = getattr(self, attr, None)
        if proc is not None and proc.poll() is None:
            return proc
        self._close_proc(attr)
        try:
            proc = subprocess.Popen(
                [*self.argv, 'cat-file', *cat_args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=self.env,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except FileNotFoundError as exc:
            raise StageError('git-not-found') from exc
        setattr(self, attr, proc)
        return proc

    def batch_check(self, expr):
        if '\n' in expr or '\r' in expr or '\x00' in expr:
            raise StageError('git-failed', git_operation='rev-parse', git_exit_code=128)
        proc = self._ensure_batch_proc('_batch_check_proc', '--batch-check')
        timeout = max(0.01, min(45, self.deadline - time.monotonic()))
        expired = threading.Event()

        def expire():
            expired.set()
            try:
                proc.kill()
            except OSError:
                pass

        timer = threading.Timer(timeout, expire)
        timer.start()
        try:
            proc.stdin.write(expr.encode('utf-8') + b'\n')
            proc.stdin.flush()
            line = proc.stdout.readline()
        except OSError as exc:
            self._close_proc('_batch_check_proc')
            if expired.is_set():
                raise StageError('git-timeout', git_operation='cat-file') from exc
            raise StageError('git-failed', git_operation='cat-file', git_exit_code=128) from exc
        finally:
            timer.cancel()
        if expired.is_set():
            self._close_proc('_batch_check_proc')
            raise StageError('git-timeout', git_operation='cat-file')
        if not line or not line.endswith(b'\n'):
            self._close_proc('_batch_check_proc')
            raise StageError('git-failed', git_operation='cat-file', git_exit_code=128)
        trimmed = line.rstrip(b'\r\n')
        parts = trimmed.rsplit(b' ', 2)
        if len(parts) == 3 and parts[1] in (b'blob', b'tree', b'commit', b'tag') and parts[2].isdigit():
            oid_str = parts[0].decode('ascii', errors='replace')
            if self.oid.fullmatch(oid_str):
                return oid_str, parts[1].decode('ascii'), int(parts[2])
        return None

    def run(self, operation, *args, data=None, merge_path=None):
        argv = [*self.argv, operation, *args]
        options = dict(stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=self.env,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        timeout = max(0.01, min(45, self.deadline - time.monotonic()))
        try:
            if operation == 'ls-tree':
                result = run_tree_listing(argv, options, timeout)
            else:
                result = subprocess.run(argv, input=data, stdin=subprocess.DEVNULL if data is None else None,
                                        timeout=timeout, **options)
        except subprocess.TimeoutExpired as exc:
            raise StageError('git-timeout', git_operation=operation) from exc
        except FileNotFoundError as exc:
            raise StageError('git-not-found') from exc
        if result.returncode:
            conflict = merge_path is not None and 1 <= result.returncode <= 127
            status = 'text-merge-conflict' if conflict else 'git-failed'
            details = {} if merge_path is None else {'path': sample_path(merge_path)}
            raise StageError(status, git_operation=operation, git_exit_code=result.returncode, **details)
        return result.stdout

    def subtree(self, commit, path):
        if not isinstance(commit, str) or not self.oid.fullmatch(commit):
            raise StageError('full-commit-id-required')
        commit_info = self.batch_check(f'{commit}^{{commit}}')
        if commit_info is None:
            raise StageError('git-failed', git_operation='rev-parse', git_exit_code=128)
        resolved, resolved_kind, _ = commit_info
        if resolved_kind != 'commit' or resolved != commit:
            raise StageError('commit-object-id-required')
        expr = f'{commit}^{{tree}}' if path == '.' else f'{commit}:{path}'
        tree_info = self.batch_check(expr)
        if tree_info is None:
            raise StageError('git-failed', git_operation='rev-parse', git_exit_code=128)
        tree, tree_kind, _ = tree_info
        if not self.oid.fullmatch(tree) or tree_kind != 'tree':
            raise StageError('upstream-path-is-not-tree')
        return tree

    def read_tree(self, tree, *paths, modes=None):
        payload, files, objects = {}, {}, {}
        total_size = 0
        raw = self.run('ls-tree', '-r', '-t', '-z', '-l', tree, '--', *paths)
        if raw and (not raw.endswith(b'\0') or raw.count(b'\0') > MAX_ENTRIES):
            raise StageError('git-tree-listing-limit')
        for entry in raw.split(b'\0')[:-1]:
            header, name = entry.split(b'\t', 1)
            mode, kind, oid, size = header.decode('ascii').split()
            path = name.decode('utf-8')
            check_relative(path)
            if path in payload or path in files or not self.oid.fullmatch(oid):
                raise StageError('invalid-git-tree')
            if mode == '040000' and kind == 'tree':
                payload[path] = DIRECTORY
            elif mode in ('100644', '100755') and kind == 'blob' and size.isdecimal():
                if modes is not None:
                    modes[path] = mode
                size = int(size)
                total_size += size
                if size > MAX_FILE or total_size > MAX_TREE:
                    raise StageError('skill-payload-size-limit')
                files[path] = oid
                objects[oid] = size
            else:
                raise StageError('unsupported-git-tree-entry', path=sample_path(path))
            if excluded(path.rsplit('/', 1)[-1], is_directory=path in payload):
                raise StageError('unsupported-upstream-metadata', path=sample_path(path))
        values = {}
        batch = {}
        batch_size = 0
        for oid, size in objects.items():
            if batch and (batch_size + size > MAX_FILE or len(batch) >= 256):
                values.update(self.read_blobs(batch))
                batch, batch_size = {}, 0
            batch[oid] = size
            batch_size += size
        if batch:
            values.update(self.read_blobs(batch))
        payload.update((path, values[oid]) for path, oid in files.items())
        check_tree(payload)
        return payload

    def read_blobs(self, objects):
        blobs = {}
        missing = []
        for oid, size in objects.items():
            cached = self._blob_cache.get((oid, size))
            if cached is not None:
                blobs[oid] = cached
            else:
                missing.append((oid, size))
        # Chunk stdin writes to stay well below Windows' 4 KiB pipe buffer so bidirectional pipes never deadlock.
        for offset in range(0, len(missing), 32):
            chunk = missing[offset:offset + 32]
            proc = self._ensure_batch_proc('_batch_proc', '--batch')
            timeout = max(0.01, min(45, self.deadline - time.monotonic()))
            expired = threading.Event()

            def expire():
                expired.set()
                try:
                    proc.kill()
                except OSError:
                    pass

            timer = threading.Timer(timeout, expire)
            timer.start()
            try:
                proc.stdin.write(('\n'.join(oid for oid, _ in chunk) + '\n').encode('ascii'))
                proc.stdin.flush()
                for oid, size in chunk:
                    header = proc.stdout.readline()
                    expected = f'{oid} blob {size}\n'.encode('ascii')
                    if header != expected:
                        raise StageError('invalid-git-blob')
                    body = _read_exact(proc.stdout, size + 1)
                    if body[-1:] != b'\n':
                        raise StageError('invalid-git-blob')
                    data = body[:-1]
                    blobs[oid] = data
                    self._blob_cache[(oid, size)] = data
            except StageError:
                self._close_proc('_batch_proc')
                if expired.is_set():
                    raise StageError('git-timeout', git_operation='cat-file')
                raise
            except (EOFError, OSError) as exc:
                self._close_proc('_batch_proc')
                if expired.is_set():
                    raise StageError('git-timeout', git_operation='cat-file') from exc
                raise StageError('invalid-git-blob') from exc
            finally:
                timer.cancel()
            if expired.is_set():
                self._close_proc('_batch_proc')
                raise StageError('git-timeout', git_operation='cat-file')
        return blobs

    def merge(self, path, attempt, local, base, incoming):
        for value in (local, base, incoming):
            try:
                value.decode('utf-8')
            except UnicodeDecodeError as exc:
                raise StageError('binary-merge-conflict', path=sample_path(path)) from exc
            if re.search(rb'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', value):
                raise StageError('binary-merge-conflict', path=sample_path(path))
        with ExitStack() as stack:
            args = []
            for value in (local, base, incoming):
                stream = stack.enter_context(tempfile.NamedTemporaryFile(dir=disk(attempt), delete_on_close=False))
                stream.write(value)
                stream.flush()
                args.append(str(attempt / Path(stream.name).name))
            return self.run('merge-file', '-p', '--', *args, merge_path=path)


def excluded(name, *, is_directory):
    return name.casefold() in ('.git', '__pycache__') or (not is_directory and name.casefold().endswith('.pyc'))


def check_tree(payload):
    aliases = set()
    for path in payload:
        key = path.casefold()
        if key in aliases:
            raise StageError('case-colliding-path', path=sample_path(path))
        aliases.add(key)
        parent, sep, _ = path.rpartition('/')
        if sep and payload.get(parent) is not DIRECTORY:
            raise StageError('tree-merge-conflict', path=sample_path(path))


def read_disk_tree(root, *, active=False):
    info = checked_path(root)
    if info is None:
        return None
    if not stat.S_ISDIR(info.st_mode):
        raise StageError('expected-directory')
    payload, pending = {}, [(root, '')]
    total_size = entry_count = 0
    while pending:
        directory, relative = pending.pop()
        info = ordinary_stat(directory)
        if info is None or not stat.S_ISDIR(info.st_mode):
            raise StageError('tree-changed-during-read')
        for child in disk(directory).iterdir():
            path = relative + child.name
            check_component(child.name, path)
            info = ordinary_stat(directory / child.name)
            if info is None:
                raise StageError('tree-changed-during-read')
            is_directory = stat.S_ISDIR(info.st_mode)
            if not is_directory and not stat.S_ISREG(info.st_mode):
                raise StageError('unsupported-file-type', path=sample_path(path))
            entry_count += 1
            if entry_count > MAX_ENTRIES:
                raise StageError('skill-payload-entry-limit')
            if active and excluded(child.name, is_directory=is_directory):
                continue
            check_relative(path)
            if is_directory:
                payload[path] = DIRECTORY
                pending.append((directory / child.name, path + '/'))
                continue
            if info.st_size > MAX_FILE or total_size + info.st_size > MAX_TREE:
                raise StageError('skill-payload-size-limit')
            with child.open('rb') as stream:
                raw = stream.read(min(MAX_FILE, MAX_TREE - total_size) + 1)
            if len(raw) != info.st_size:
                raise StageError('tree-changed-during-read', path=sample_path(path))
            payload[path] = raw
            total_size += len(raw)
    check_tree(payload)
    return payload


def seal(payload):
    if payload is None:
        return None
    lines = []
    files = directories = 0
    for path, data in payload.items():
        if data is DIRECTORY:
            lines.append(f'D\t{path}\n')
            directories += 1
        else:
            lines.append(f'F\t{path}\t{hashlib.sha256(data).hexdigest()}\n')
            files += 1
    h = hashlib.sha256()
    for line in sorted(lines):
        h.update(line.encode('utf-8'))
    return {'tree_sha256': h.hexdigest(), 'file_count': files, 'directory_count': directories}


def mapped_references(config, active):
    owner = config['name']
    if config['mode'] != 'update' or not active:
        return {}
    if REFERENCE_MAP not in active:
        if owner == 'vibe-idea' and 'stages' in active:
            raise StageError('missing-reference-map')
        return {}
    raw = active[REFERENCE_MAP]
    root = VIBE_ROOT if owner == 'vibe-idea' else 'skills'
    if (owner not in REFERENCE_OWNERS or config['upstream_path'] != f'{root}/{owner}'
            or not isinstance(raw, bytes) or len(raw) > MAX_JSON):
        raise StageError('invalid-reference-map')
    try:
        mapping = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique_object)
    except (ValueError, RecursionError) as exc:
        raise StageError('invalid-reference-map') from exc
    if (not isinstance(mapping, dict) or set(mapping) != {'schema_version', 'owner', 'entries'}
            or type(mapping['schema_version']) is not int or mapping['schema_version'] != 1
            or mapping['owner'] != owner or not isinstance(mapping['entries'], list) or not mapping['entries']):
        raise StageError('invalid-reference-map')
    pattern, target_path = REFERENCE_OWNERS[owner]
    targets = {}
    for item in mapping['entries']:
        if not isinstance(item, dict) or set(item) != {'name', 'upstream_path', 'target'}:
            raise StageError('invalid-reference-map')
        name = item['name']
        if not isinstance(name, str) or not NAME.fullmatch(name) or name == owner:
            raise StageError('invalid-reference-map')
        if owner == 'poteto-mode' and name in POTETO_EXTRAS:
            target = POTETO_EXTRAS[name]
        elif match := re.fullmatch(pattern, name):
            target = target_path.format(*match.groups())
        else:
            raise StageError('invalid-reference-map')
        source = f'{root}/{name}'
        check_relative(target)
        if source in targets or item['upstream_path'] != source or item['target'] != target:
            raise StageError('invalid-reference-map')
        require_reference(active, target)
        targets[source] = target
    if owner == 'vibe-idea' and len(targets) != len(VIBE_STAGES):
        raise StageError('invalid-reference-map')
    return targets


def require_reference(payload, target):
    raw = payload.get(target)
    text = raw.decode('utf-8-sig').strip() if isinstance(raw, bytes) else ''
    if not text:
        raise StageError('missing-reference-target', path=target)
    if '\x00' in text or text.partition('\n')[0].strip() == '---':
        raise StageError('invalid-reference-target', path=target)


def retired_routes(targets):
    names = {path.rsplit('/', 1)[1] for path in targets}
    patterns = []
    # The two pstack owners call one another's skills. Ordinary questions and headings are not routes.
    if names.intersection({'why', *POTETO_EXTRAS}):
        names.difference_update(('why', 'architect'))
        names.add('benchmark-checklist')
        word = rb'(?:why|architect)(?![a-z0-9_-]|\.[a-z0-9])'
        marked = rb'[`*"\x27]+'
        patterns.extend((
            rb'(?<![a-z0-9_./-])/' + word,
            rb'(?<![a-z0-9_-])' + word + rb'[/\\]SKILL\.md\b',
            rb'\bskill\s*\(\s*(?:(?:name|skill)\s*=\s*)?["\x27]?' + word,
            rb'(?:\bthe[ \t]+|[`*]+)' + word + rb'[`*]*[ \t]+(?:skill|command)\b',
            rb'\b(?:invoke|run|call|load|route to|route through|skill[:=]?)[ \t]+(?:the[ \t]+)?[`*"\x27]*' + word,
            rb'\buse[ \t]+(?:the[ \t]+)?' + marked + word,
            rb'\buse[ \t]+' + word + rb'(?=[.,;:]|\s+(?:first|skill|command)\b|\Z)',
            '(?:调用|执行|加载|转到|路由到|→|->)'.encode() + rb'[ \t`*]*' + word,
            rb'(?:`architect`|\*\*architect\*\*)(?=[ \t]+(?:first|for|unless|or)\b)',
        ))
    if names:
        literals = b'|'.join(name.encode('ascii') for name in sorted(names))
        patterns.append(rb'(?<![a-z0-9_-])(?:' + literals + rb')(?![a-z0-9_-])')
    return re.compile(b'|'.join(patterns), re.I)


def emil_footer(git, binding, active, targets, incoming):
    # Only the mapped upstream body can supply the exact documentation suffix.
    # Local edits and arbitrary Markdown links cannot introduce an exception.
    if binding['name'] not in ('animate', 'improve-animations') or not targets:
        return {}
    (source, target), = targets.items()
    footer = f'\n\n---\n\nBefore/after examples and docs for this skill: https://aiforui.dev/{source}\n'.encode()
    if not incoming[target].endswith(footer):
        return {}
    group = bind_update_source(git, binding, active, 'emilkowalski/skills')
    resources = group.get('resource_paths')
    if not isinstance(resources, list) or resources.count(source) != 1:
        raise StageError('invalid-source-binding')
    return {target: footer}


def check_references(payload, active, targets, footers, *, staged=None):
    if not targets:
        return
    if payload.get(REFERENCE_MAP) != active[REFERENCE_MAP]:
        raise StageError('reference-map-drift')
    for target in targets.values():
        require_reference(payload, target)
    protected = set()
    if 'skills/transitions-polish' in targets:
        protected.update(f'references/polish/{name}' for name in ('_root.css', '_refine-rules.md', 'LICENSE.txt'))
    if any(source.startswith(VIBE_ROOT + '/') for source in targets):
        prefixes = tuple(f'stages/{slug}/references/' for slug in VIBE_STAGES)
        protected.update(path for path in active.keys() | payload.keys() if path.startswith(prefixes))
    for path in sorted(protected):
        if active.get(path) != payload.get(path):
            raise StageError('reference-resource-drift', path=sample_path(path))
    route = retired_routes(targets)
    for path, raw in payload.items():
        if path == SOURCE or not path.lower().endswith('.md') or not isinstance(raw, bytes):
            continue
        # The original Refine resource starts with a label, not an invocation.
        if path == 'references/polish/_refine-rules.md' and raw == active.get(path):
            raw = raw.removeprefix(b'Polish rules (transitions-polish)')
        if path in footers and (staged is None or raw == staged[path]):
            raw = raw.removesuffix(footers[path])
        if route.search(raw):
            raise StageError('reference-route-review-required', path=sample_path(path))


def reference_body(raw, source):
    match = re.match(rb'(?:\xef\xbb\xbf)?---[ \t]*\r?\n(.*?)^---[ \t]*\r?\n(?:[ \t]*\r?\n)*', raw, re.S | re.M)
    if not match or b'\x00' in raw or not raw[match.end():].strip():
        raise StageError('invalid-reference-source', path=source)
    names = re.findall(rb'^name[ \t]*:[ \t]*([^\r\n]*)', match[1], re.M)
    name = source.rsplit('/', 1)[1].encode('ascii')
    if len(names) != 1 or names[0].strip() not in (name, b'"' + name + b'"', b"'" + name + b"'"):
        raise StageError('invalid-reference-identity', path=source)
    raw.decode('utf-8')
    return raw[match.end():]


def project_references(git, binding, targets, before, incoming, active):
    # Only the mapped siblings participate. Feed their bodies into the owner's normal three-way merge.
    same_siblings = binding['old_commit'] == binding['new_commit']
    if not same_siblings:
        same_siblings = True
        for source in targets:
            old_info = git.batch_check(f"{binding['old_commit']}:{source}")
            new_info = git.batch_check(f"{binding['new_commit']}:{source}")
            if old_info is None or new_info is None or old_info[1] != 'tree' or old_info != new_info:
                same_siblings = False
                break
    resources = []
    if same_siblings:
        modes = {}
        siblings = git.read_tree(binding['old_commit'], *targets, modes=modes)
        for payload in (before, incoming):
            if REFERENCE_MAP in payload:
                raise StageError('reference-target-collision', path=REFERENCE_MAP)
        projected = {}
        for source, target in targets.items():
            path = f'{source}/{SKILL}'
            if target in before or target in incoming:
                raise StageError('reference-target-collision', path=target)
            if not isinstance(siblings.get(path), bytes):
                raise StageError('missing-reference-source', path=path)
            projected[target] = reference_body(siblings.pop(path), source)
        for payload in (before, incoming):
            payload.update(projected)
        res_map = {path: (mode, siblings.get(path)) for path, mode in modes.items()}
        resources.append(res_map)
        resources.append(res_map)
    else:
        for key, payload in (('old_commit', before), ('new_commit', incoming)):
            modes = {}
            siblings = git.read_tree(binding[key], *targets, modes=modes)
            if REFERENCE_MAP in payload:
                raise StageError('reference-target-collision', path=REFERENCE_MAP)
            for source, target in targets.items():
                path = f'{source}/{SKILL}'
                if target in payload:
                    raise StageError('reference-target-collision', path=target)
                if not isinstance(siblings.get(path), bytes):
                    raise StageError('missing-reference-source', path=path)
                payload[target] = reference_body(siblings.pop(path), source)
            resources.append({path: (mode, siblings.get(path)) for path, mode in modes.items()})
    old, new = resources
    for path in sorted(old.keys() | new.keys()):
        if old.get(path) != new.get(path):
            raise StageError('reference-resources-changed', path=sample_path(path))
    if binding['name'] == 'vibe-idea':
        # The files may contain local link rewrites. Require coverage, not upstream byte equality.
        for source, target in targets.items():
            for path in old:
                if not path.startswith(source + '/references/'):
                    continue
                local = target.rsplit('/', 1)[0] + path[len(source):]
                if not isinstance(active.get(local), bytes):
                    raise StageError('missing-reference-resource', path=sample_path(local))
    # Reject legacy receipts that bound only the owner trees even when both commits match.
    binding['reference_projection_sha256'] = seal({target: incoming[target] for target in targets.values()})['tree_sha256']


def replay_overlay(git, attempt, before, active, incoming):
    result = {}
    size = 0
    for path in sorted(before.keys() | active.keys() | incoming.keys()):
        base, local, new = before.get(path), active.get(path), incoming.get(path)
        if path == SOURCE or new == base or new == local:
            value = local
        elif local == base:
            value = new
        elif all(isinstance(data, bytes) for data in (base, local, new)):
            value = git.merge(path, attempt, local, base, new)
        else:
            raise StageError('tree-merge-conflict', path=sample_path(path))
        if value is not None:
            result[path] = value
            if isinstance(value, bytes):
                size += len(value)
                if len(value) > MAX_FILE or size > MAX_TREE:
                    raise StageError('skill-payload-size-limit')
            if len(result) > MAX_ENTRIES:
                raise StageError('skill-payload-entry-limit')
    check_tree(result)
    return result


def require_file(payload, file, status):
    if payload is None or not isinstance(payload.get(file), bytes):
        raise StageError(status)


def source_bytes(path, limit):
    info = checked_path(path)
    if not info or not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        raise StageError('invalid-source-binding')
    with disk(path).open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) != info.st_size:
        raise StageError('invalid-source-binding')
    return data


def bind_update_source(git, binding, active, repo):
    # A fetch by URL need not create an origin. Cross-check its two commit IDs
    # with the live ledger and latest installed provenance, including on reuse.
    url = 'https://github.com/' + repo
    name, path = binding['name'], binding['upstream_path']
    old, new = binding['old_commit'], binding['new_commit']
    require_file(active, SOURCE, 'active-source-missing')
    record = active[SOURCE].decode('utf-8-sig').replace('\r\n', '\n').rsplit('\n---\n', 1)[-1].strip()
    expected = {'Skill': f'`{name}`', 'Source type': 'github', 'Source repository': f'`{url}`',
                'Upstream path': f'`{path}`', 'Ref': '`main`'}
    commits = re.findall(r'^Commit or revision:[ \t]*`([^`\n]+)`$', active[SOURCE].decode('utf-8-sig').replace('\r\n', '\n'), re.M)
    if not commits or commits[-1] != old:
        raise StageError('invalid-source-binding')
    if not record.startswith('# Source Provenance\n') or any(
            re.findall(rf'^{key}:[ \t]*(.*)$', record, re.M | re.I) != [value]
            for key, value in expected.items()):
        raise StageError('invalid-source-binding')
    ledger = Path(binding['active_root']) / '.downloaded-skills-source-state.json'
    data = json.loads(source_bytes(ledger, MAX_FILE).decode('utf-8-sig'), object_pairs_hook=unique_object)
    groups = data.get('sources') if isinstance(data, dict) else None
    if not isinstance(groups, list) or not all(isinstance(g, dict) and isinstance(g.get('skills'), list)
                                               for g in groups):
        raise StageError('invalid-source-binding')
    owners = [g for g in groups if name in g['skills']]
    if len(owners) != 1:
        raise StageError('invalid-source-binding')
    group = owners[0]
    if (group['skills'].count(name) != 1 or group.get('repo') != url or group.get('ref') != 'main'
            or group.get('id') != repo.replace('/', '-') or group.get('type') != 'github'
            or group.get('last_checked_commit') != old or group.get('catalog_ref') != old):
        raise StageError('invalid-source-binding')
    fetched = source_bytes(git.git_dir / 'FETCH_HEAD', MAX_JSON).decode('utf-8').splitlines()
    if sorted(fetched) != sorted(f"{oid}\t\t'{oid}' of {url}" for oid in (old, new)):
        raise StageError('invalid-source-fetch')
    binding['source_repository'] = url
    return group


def bro_parts(raw):
    # This source ships a self-contained document with a one-line description.
    # If its format or resource contract changes, require a new review.
    text = raw.decode('utf-8')
    eol = '\r\n' if '\r\n' in text else '\n'
    lines = text.split(eol)
    prose = re.sub(r'(?<![\w./-])/bro(?![\w./-])', '', text)
    if (len(lines) < 6 or lines[:2] != ['---', 'name: bro'] or lines[3:5] != ['license: MIT', '---']
            or not re.fullmatch(r'description: "[^"\r\n]+"', lines[2]) or not any(lines[5:])
            or any('\r' in line or '\n' in line for line in lines)
            or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f/\\]|\]\(|\b\w+\.[a-z0-9]+\b|\blicense\b(?!:)',
                         prose, re.I)):
        raise StageError('invalid-single-file-skill')
    return lines, eol


def bro_projection(git, binding, active):
    group = bind_update_source(git, binding, active, 'luchasarie/bro-skill')
    require_file(active, SKILL, 'active-skill-missing')
    if (group.get('path') != SKILL or group.get('resource_paths') != [SKILL]
            or set(active) != {SOURCE, SKILL}):
        raise StageError('single-file-scope-changed')
    trees = []
    for side in ('old', 'new'):
        tree = binding[side + '_tree']
        modes = {}
        payload = git.read_tree(tree, modes=modes)
        if (modes.get(SKILL) != '100644' or any(
                p not in (SKILL, 'LICENSE', 'README.md', 'install.sh', 'examples')
                and not re.fullmatch(r'examples/[^/]+\.md', p) for p in payload)):
            raise StageError('single-file-scope-changed')
        blob_info = git.batch_check(f'{tree}:{SKILL}')
        if blob_info is None or blob_info[1] != 'blob':
            raise StageError('git-failed', git_operation='rev-parse', git_exit_code=128)
        binding[side + '_blob'] = blob_info[0]
        trees.append((modes, payload))
    (old_modes, before), (new_modes, incoming) = trees
    if old_modes != new_modes or any(before[p] != incoming[p] for p in before if p not in
                                    (SKILL, 'README.md', 'install.sh')):
        raise StageError('single-file-scope-changed')
    local, eol = bro_parts(active[SKILL])
    base, _ = bro_parts(before[SKILL])
    updated, _ = bro_parts(incoming[SKILL])
    base[2] = updated[2] = local[2]
    if local != base:
        raise StageError('single-file-overlay-conflict')
    return {SKILL: active[SKILL]}, {SKILL: eol.join(updated).encode('utf-8')}


def evidence_path(writer, relative):
    candidate = writer.root / relative
    checked_path(candidate)
    return writer.output_path(relative)


def take_attempt(writer, scope):
    parent = evidence_path(writer, scope)
    parent.mkdir(parents=True, exist_ok=True)
    for number in range(1, MAX_ATTEMPTS + 1):
        attempt = evidence_path(writer, scope / f'attempt-{number:02}')
        try:
            disk(attempt).mkdir()
        except FileExistsError:
            info = checked_path(attempt)
            if not info or not stat.S_ISDIR(info.st_mode):
                raise StageError('invalid-attempt-directory')
        else:
            return number, attempt
    raise StageError('attempt-limit-reached')


def materialize(candidate, payload):
    disk(candidate).mkdir()
    for path, data in sorted(payload.items()):
        target = disk(candidate / path)
        if data is DIRECTORY:
            target.mkdir()
        else:
            with target.open('xb') as stream:
                stream.write(data)


def check_decision(decision, binding, tree_sha256, skill_md_sha256):
    if decision.get('skills') != [binding['name']]:
        raise StageError('decision-skill-mismatch')
    source = decision.get('source')
    # Git.subtree already resolved the full, immutable commit ID in this binding.
    if not isinstance(source, dict) or source.get('commit') != binding['new_commit']:
        raise StageError('decision-source-commit-mismatch')
    if source.get('upstream_path') != binding['upstream_path']:
        raise StageError('decision-upstream-path-mismatch')
    integrity = decision.get('candidate_integrity')
    if not isinstance(integrity, dict) or integrity.get('tree_sha256') != tree_sha256:
        raise StageError('decision-tree-mismatch')
    if integrity.get('skill_md_sha256') != skill_md_sha256:
        raise StageError('decision-skill-md-mismatch')


def candidate_result(status, binding, receipt, candidate, active, payload, candidate_seal, decision=None):
    if decision is not None:
        check_decision(decision, binding, candidate_seal['tree_sha256'], hashlib.sha256(payload[SKILL]).hexdigest())
    baseline = active or {}
    changed = [path for path in sorted(payload.keys() | baseline.keys()) if payload.get(path) != baseline.get(path)]
    samples = [path for path in changed[:8] if sample_path(path) == path]
    return dict(ok=True, status=status, name=binding['name'], receipt_path=str(receipt), candidate_path=str(candidate),
                candidate_tree_sha256=candidate_seal['tree_sha256'], changed_path_count=len(changed),
                changed_paths=samples, omitted_path_count=len(changed) - len(samples))


def validate_line_endings(payload, incoming, staged=None, unchanged=None):
    for path, data in sorted(payload.items()):
        if unchanged and path in unchanged and staged is not None and payload.get(path) == staged.get(path):
            continue  # Zero-payload upstream: preserving the active bytes introduces no line-ending drift.
        if path == SOURCE or not isinstance(data, bytes) or b'\r\n' not in data:
            continue
        try:
            data.decode('utf-8')
        except UnicodeDecodeError:
            continue
        if re.search(rb'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', data):
            continue
        baseline = incoming.get(path, (staged or {}).get(path))
        if isinstance(baseline, bytes):
            crlf = baseline.count(b'\r\n')
            if crlf and baseline.count(b'\n') == crlf:
                continue  # The authoritative file already uses CRLF throughout.
            if crlf and data.count(b'\r\n') <= crlf:
                continue  # Preserve pre-existing mixed endings without increasing CRLF.
        raise StageError('candidate-line-ending-crlf', path=sample_path(path))


def stage_or_verify(action, config_path, reviewed_path=None, decision_path=None):
    config, writer, repo, active_path = config_context(config_path)
    decision = None
    if decision_path is not None:
        manifest = absolute_d(decision_path)
        if (action != 'verify' or not manifest.is_relative_to(writer.root)
                or any(overlaps(manifest, root) for root in (repo, active_path.parent))):
            raise StageError('invalid-decision-manifest-path')
        decision = read_json(manifest)
    reviewed = None
    if reviewed_path is not None:
        reviewed = absolute_d(reviewed_path)
        if (action != 'verify' or not reviewed.is_relative_to(writer.root)
                or overlaps(reviewed, writer.root / 'skills' / 'staging')
                or any(overlaps(reviewed, root) for root in (repo, active_path.parent))):
            raise StageError('invalid-reviewed-candidate-path')
    with Git(repo) as git:
        single_file = config['upstream_path'] == SKILL
        if single_file and (config['mode'] != 'update' or config['name'] != 'bro'):
            raise StageError('invalid-single-file-update')
        root = '.' if single_file else config['upstream_path']
        old_tree = git.subtree(config['old_commit'], root) if config['mode'] == 'update' else None
        new_tree = git.subtree(config['new_commit'], root)
        binding = dict(config, old_tree=old_tree, new_tree=new_tree)
        scope = Path('skills/staging') / config['name']
        receipt = evidence_path(writer, scope / 'receipt.json')
        receipt_exists = ordinary_stat(receipt) is not None
        active = read_disk_tree(active_path, active=True)
        active_seal = seal(active)
        targets = mapped_references(config, active)
        if single_file:
            before, incoming = bro_projection(git, binding, active)
        else:
            before = git.read_tree(old_tree) if old_tree is not None else None
            if old_tree is not None and new_tree == old_tree:
                incoming = dict(before)
            else:
                incoming = git.read_tree(new_tree)
        if targets:
            project_references(git, binding, targets, before, incoming, active)
        footers = emil_footer(git, binding, active, targets, incoming)

        def verify(status):
            record = read_json(receipt)
            if record.get('binding') != binding:
                raise StageError('receipt-input-drift')
            if record.get('active_payload') != active_seal:
                raise StageError('active-payload-drift')
            number = record.get('attempt')
            if type(number) is not int or not 1 <= number <= MAX_ATTEMPTS:
                raise StageError('invalid-receipt')
            candidate = evidence_path(writer, scope / f'attempt-{number:02}' / 'candidate')
            payload = read_disk_tree(candidate)
            candidate_seal = seal(payload)
            if payload is None or record.get('candidate_payload') != candidate_seal:
                raise StageError('candidate-payload-drift')
            require_file(payload, SKILL, 'invalid-candidate')
            if config['mode'] == 'update':
                require_file(active, SOURCE, 'invalid-update-baseline')
                if payload.get(SOURCE) != active[SOURCE]:
                    raise StageError('candidate-provenance-drift')
            elif active is not None:
                raise StageError('active-skill-already-exists')
            expected_record = receipt_record(binding, number, active_seal, candidate_seal)
            if json.dumps(record, sort_keys=True) != json.dumps(expected_record, sort_keys=True):
                raise StageError('invalid-receipt')
            check_references(payload, active, targets, footers)
            unchanged = {path for path in incoming if before is not None and before.get(path) == incoming[path]}
            validate_line_endings(payload, incoming, active, unchanged)
            if reviewed is None:
                return candidate_result(status, binding, receipt, candidate, active, payload, candidate_seal, decision)
            review_payload = read_disk_tree(reviewed)
            require_file(review_payload, SKILL, 'invalid-reviewed-candidate')
            if review_payload.get(SOURCE) != payload.get(SOURCE):
                raise StageError('candidate-provenance-drift')
            if single_file:
                lines, eol = bro_parts(review_payload[SKILL])
                staged_lines, staged_eol = bro_parts(payload[SKILL])
                lines[2] = staged_lines[2]
                if set(review_payload) != {SKILL, SOURCE} or eol != staged_eol or lines != staged_lines:
                    raise StageError('single-file-review-drift')
            check_references(review_payload, active, targets, footers, staged=payload)
            validate_line_endings(review_payload, incoming, payload, unchanged)
            result = candidate_result('reviewed', binding, receipt, reviewed, active, review_payload,
                                      seal(review_payload), decision)
            result['skill_md_sha256'] = hashlib.sha256(review_payload[SKILL]).hexdigest()
            return result

        if receipt_exists:
            return verify('reused' if action == 'stage' else 'verified')
        if action == 'verify':
            raise StageError('receipt-not-found')

        require_file(incoming, SKILL, 'upstream-skill-missing')
        if config['mode'] == 'update':
            require_file(active, SKILL, 'active-skill-missing')
            require_file(active, SOURCE, 'active-source-missing')
            require_file(before, SKILL, 'upstream-baseline-missing')
        elif active is not None:
            raise StageError('active-skill-already-exists')

        number, attempt = take_attempt(writer, scope)
        candidate = evidence_path(writer, attempt.relative_to(writer.root) / 'candidate')
        payload = replay_overlay(git, attempt, before, active, incoming) if old_tree is not None else incoming
        require_file(payload, SKILL, 'candidate-skill-missing')
        check_references(payload, active, targets, footers)
        unchanged = {path for path in incoming if before is not None and before.get(path) == incoming[path]}
        validate_line_endings(payload, incoming, active, unchanged)
        candidate_seal = seal(payload)
        materialize(candidate, payload)
        if seal(read_disk_tree(candidate)) != candidate_seal:
            raise StageError('candidate-payload-drift')
        if seal(read_disk_tree(active_path, active=True)) != active_seal:
            raise StageError('active-payload-drift')

        # Windows rename publishes an already written receipt and refuses any existing destination.
        # Interrupted attempts are never traversed for reuse without a valid published receipt.
        prepared = attempt / 'receipt-prepared.json'
        writer.write_json_new(prepared, receipt_record(binding, number, active_seal, candidate_seal))
        receipt = evidence_path(writer, scope / 'receipt.json')
        checked_path(prepared)
        try:
            os.rename(disk(prepared), disk(receipt))
        except FileExistsError:
            if seal(read_disk_tree(active_path, active=True)) != active_seal:
                raise StageError('active-payload-drift')
            return verify('reused')
        return candidate_result('staged', binding, receipt, candidate, active, payload, candidate_seal)


def receipt_record(binding, number, active, candidate):
    return dict(schema_version=1, status='staged', hash_algorithm=CANDIDATE_HASH_ALGORITHM,
                binding=binding, attempt=number, active_payload=active, candidate_payload=candidate)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise StageError('invalid-arguments')


def main(argv=None):
    parser = Parser(description=__doc__)
    parser.add_argument('action', choices=('stage', 'verify'))
    parser.add_argument('--config', required=True, help='Absolute path to a same-run one-skill JSON config')
    parser.add_argument('--reviewed-candidate', help='Check a separate same-run review copy against the pinned upstream tree')
    parser.add_argument('--decision-manifest', help='Verify the same-run guarded decision against the pinned source and selected candidate')
    try:
        args = parser.parse_args(argv)
        result = stage_or_verify(args.action, args.config, args.reviewed_candidate, args.decision_manifest)
        code = 0
    except StageError as exc:
        result, code = dict(ok=False, status=str(exc), **exc.details), 2
    except UnicodeError:
        result, code = dict(ok=False, status='invalid-utf8-path-or-git-metadata'), 2
    except ValueError:
        result, code = dict(ok=False, status='invalid-run-evidence-or-git-metadata'), 2
    except OSError as exc:
        result, code = dict(ok=False, status='filesystem-error', errno=exc.errno, winerror=exc.winerror), 2
    except KeyboardInterrupt:
        result, code = dict(ok=False, status='interrupted'), 130
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n')
    return code


if __name__ == '__main__':
    raise SystemExit(main())
