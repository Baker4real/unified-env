"""Read-only Windows metadata gate for isolated pip transactions. JSON on stdout only.

The caller pins snapshot and preflight receipts, runs both fresh staged pip trials
and the real transaction under one identity, and retains exclusive access. File
metadata alone cannot attest which process ran pip or authorize a package change.
"""
import argparse
import base64
import csv
import ctypes as ct
from ctypes import wintypes as wt
from contextlib import contextmanager, ExitStack
import email.parser
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time


class Refusal(Exception):
    pass


def require(condition, code):
    if not condition:
        raise Refusal(code)


def digest(data):
    return hashlib.sha256(data).hexdigest()


if os.name == 'nt':
    kernel = ct.WinDLL('kernel32', use_last_error=True)
    security = ct.WinDLL('advapi32', use_last_error=True)
    kernel.CreateFileW.restype = wt.HANDLE
    kernel.CreateFileW.argtypes = (wt.LPCWSTR, wt.DWORD, wt.DWORD, ct.c_void_p,
                                  wt.DWORD, wt.DWORD, wt.HANDLE)
    kernel.CloseHandle.argtypes = (wt.HANDLE,)
    kernel.LocalFree.argtypes = (ct.c_void_p,)
    security.GetLengthSid.argtypes = (ct.c_void_p,)


class FileInfo(ct.Structure):
    _fields_ = [('attributes', wt.DWORD), ('created', wt.FILETIME), ('access', wt.FILETIME),
                ('written', wt.FILETIME), ('volume', wt.DWORD), ('sizeHigh', wt.DWORD),
                ('sizeLow', wt.DWORD), ('links', wt.DWORD), ('high', wt.DWORD), ('low', wt.DWORD)]


@contextmanager
def opened(path, directory):
    # OPEN_REPARSE_POINT | BACKUP_SEMANTICS. Hold parent handles without delete sharing.
    access = 0x20080 if directory else 0x80000000
    handle = kernel.CreateFileW(str(path), access, 3 if directory else 1, None, 3, 0x02200000, None)
    require(handle != wt.HANDLE(-1).value, 'path-unavailable')
    handle = wt.HANDLE(handle)
    try:
        info = FileInfo()
        require(kernel.GetFileInformationByHandle(handle, ct.byref(info)), 'stat-failed')
        require(not info.attributes & 0x400, 'reparse-point')
        require(bool(info.attributes & 0x10) == directory, 'wrong-kind')
        require(directory or info.links == 1, 'hardlink')
        yield handle, info
    finally:
        kernel.CloseHandle(handle)


def sid_hash(ptr):
    require(ptr.value and security.IsValidSid(ptr), 'missing-sid')
    return digest(ct.string_at(ptr, security.GetLengthSid(ptr)))


def descriptor(handle):
    owner, group, dacl, sd = (ct.c_void_p() for _ in range(4))
    # OWNER | GROUP | DACL. Hash the entire ACL, including inherited ACE flags.
    rc = security.GetSecurityInfo(handle, 1, 7, ct.byref(owner), ct.byref(group),
                                  ct.byref(dacl), None, ct.byref(sd))
    require(rc == 0 and sd.value, 'metadata-unavailable')
    try:
        flags, revision = wt.WORD(), wt.DWORD()
        require(security.GetSecurityDescriptorControl(sd, ct.byref(flags), ct.byref(revision)),
                'control-unavailable')
        require(flags.value & 4 and dacl.value and security.IsValidAcl(dacl), 'missing-dacl')
        length = wt.WORD.from_address(dacl.value + 2).value
        return {'owner': sid_hash(owner), 'group': sid_hash(group),
                'dacl': digest(ct.string_at(dacl, length)),
                'inheritance': digest((flags.value & 0x1500).to_bytes(2, 'little'))}
    finally:
        kernel.LocalFree(sd)


def file_data(path, capture=False, started=0):
    with opened(path, False) as (handle, info):
        require(created(info) >= started, 'stale-probe-file')
        size = (info.sizeHigh << 32) + info.sizeLow
        require(not capture or size <= 16 * 1024 * 1024, 'oversized-manifest')
        data = bytearray()
        sha = hashlib.sha256()
        buf, count = ct.create_string_buffer(65536), wt.DWORD()
        total = 0
        while True:
            require(kernel.ReadFile(handle, buf, len(buf), ct.byref(count), None), 'read-failed')
            if not count.value:
                break
            chunk = buf[:count.value]
            total += count.value
            sha.update(chunk)
            if capture:
                data.extend(chunk)
        require(total == size, 'size-drift')
        return dict(descriptor(handle), kind='file', sha256=sha.hexdigest(), size=size), bytes(data)


@contextmanager
def physical_directory(root):
    require(root.is_absolute() and re.fullmatch('[A-Za-z]:', root.drive)
            and kernel.GetDriveTypeW(str(root.anchor)) == 3, 'nonlocal-root')
    with ExitStack() as stack:
        current = Path(root.anchor)
        for part in root.parts[1:]:
            require(part not in ('.', '..') and ':' not in part and not part.endswith((' ', '.')),
                    'unsafe-directory')
            current /= part
            handle, info = stack.enter_context(opened(current, True))
        require(current != Path(root.anchor), 'unsafe-directory')
        yield handle, info


def check_ownership(root, dist, managed):
    for other in root.iterdir():
        if not other.name.lower().endswith('.dist-info') or other.name == dist:
            continue
        with opened(other, True):
            _, raw = file_data(other / 'RECORD', True)
        for row in csv.reader(io.StringIO(raw.decode('utf-8')), strict=True):
            require(len(row) == 3 and row[0], 'invalid-foreign-record')
            path = Path(os.path.abspath(root / row[0]))
            if path.is_relative_to(root):
                relative = path.relative_to(root)
                require(relative.parts and relative.parts[0].casefold() not in managed,
                        'shared-ownership')


def package_entries(root, package, version, started=0):
    require(re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', package) and
            re.fullmatch(r'\d+(?:\.\d+)+', version), 'invalid-identity')
    normalized = package.replace('-', '_')
    dist = f'{normalized}-{version}.dist-info'
    record = dist + '/RECORD'
    roots = [p.name for p in root.iterdir() if p.name.lower().startswith(normalized + '-')
             and p.name.lower().endswith('.dist-info')]
    require(roots == [dist], 'ambiguous-distribution')
    with opened(root / dist, True):
        _, raw = file_data(root / record, True)
    rows = {}
    seen = set()
    for row in csv.reader(io.StringIO(raw.decode('utf-8')), strict=True):
        require(len(row) == 3, 'invalid-record')
        path, checksum, size = row
        parts = path.split('/')
        require(len(parts) > 1 and all(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.+-]*', part)
                and not part.endswith('.') and not os.path.isreserved(part) for part in parts),
                'unsafe-record-path')
        require(path.lower() not in seen, 'duplicate-record')
        seen.add(path.lower())
        require(parts[0] == dist or re.fullmatch('[A-Za-z_][A-Za-z0-9_]*', parts[0]), 'foreign-root')
        rows[path] = checksum, size
    require(rows.get(record) == ('', '') and dist + '/INSTALLER' in rows
            and dist + '/METADATA' in rows, 'incomplete-record')
    require(dist + '/direct_url.json' not in rows, 'unknown-provenance')
    expected = {parent.as_posix() for p in rows for parent in Path(p).parents if parent.parts}
    managed = {p.partition('/')[0] for p in rows}
    require(len(managed) > 1, 'empty-payload')
    check_ownership(root, dist, {p.casefold() for p in managed})
    entries = {}

    def walk(rel):
        if rel in expected:
            with opened(root / rel, True) as (handle, info):
                require(created(info) >= started, 'stale-probe-directory')
                entries[rel] = dict(descriptor(handle), kind='directory')
                for child in (root / rel).iterdir():
                    walk(rel + '/' + child.name)
            return
        require(rel in rows, 'unowned-entry')
        payload, content = file_data(root / rel, rel in (dist + '/INSTALLER', dist + '/METADATA'), started)
        if rel != record:
            checksum = base64.urlsafe_b64encode(bytes.fromhex(payload['sha256'])).decode().rstrip('=')
            require(rows[rel] == ('sha256=' + checksum, str(payload['size'])), 'record-mismatch')
        else:
            require(payload['sha256'] == digest(raw), 'record-drift')
        if rel == dist + '/INSTALLER':
            require(content.strip() == b'pip', 'unmanaged-installer')
        if rel == dist + '/METADATA':
            headers = email.parser.BytesHeaderParser().parsebytes(content)
            require(headers.get_all('Version') == [version] and len(headers.get_all('Name', [])) == 1
                    and re.sub('[-_.]+', '-', headers['Name'].lower()) == package, 'identity-mismatch')
        entries[rel] = payload

    for top in sorted(managed):
        walk(top)
    require(set(entries) == set(rows) | expected, 'missing-entry')
    return entries


def principal():
    # Bind the process's default owner, primary group and logon session, not just a username.
    token = wt.HANDLE()
    require(security.OpenProcessToken(wt.HANDLE(-1), 8, ct.byref(token)), 'token-unavailable')
    try:
        def token_field(kind):
            size = wt.DWORD()
            security.GetTokenInformation(token, kind, None, 0, ct.byref(size))
            require(0 < size.value < 65536, 'token-unavailable')
            data = ct.create_string_buffer(size.value)
            require(security.GetTokenInformation(token, kind, data, len(data), ct.byref(size)),
                    'token-unavailable')
            return data
        user, owner, group = token_field(1), token_field(4), token_field(5)
        return {'owner': sid_hash(ct.c_void_p.from_buffer(owner)),
                'group': sid_hash(ct.c_void_p.from_buffer(group)),
                'user': sid_hash(ct.c_void_p.from_buffer(user)),
                'elevation': digest(token_field(18).raw),
                'logon': digest(token_field(10).raw[8:16])}
    finally:
        kernel.CloseHandle(token)


def environment():
    require(os.name == 'nt', 'windows-only')
    prefix = Path(sys.prefix)
    require(sys.prefix != sys.base_prefix and sys.flags.isolated and sys.dont_write_bytecode
            and prefix.drive.upper() == 'D:' and Path(sys.executable) == prefix / 'Scripts/python.exe',
            'isolated-d-venv-required')
    root = prefix / 'Lib/site-packages'
    with physical_directory(root) as (handle, info):
        for location in (prefix, root.parent, root):
            require(not any(p.name.upper() == 'EXTERNALLY-MANAGED' for p in location.iterdir()),
                    'externally-managed')
        _, config = file_data(prefix / 'pyvenv.cfg', True)
        settings = [line.partition(b'=')[2].strip() for line in config.lower().splitlines()
                    if line.partition(b'=')[0].strip() == b'include-system-site-packages']
        require(settings == [b'false'], 'shared-site')
        with opened(prefix / 'Scripts', True):
            exe, _ = file_data(prefix / 'Scripts/python.exe')
        identity = (str(root).lower(), info.volume, info.high, info.low, sys.version,
                    digest(config), exe['sha256'])
        context = dict(principal(), root=digest(repr(identity).encode()), security=descriptor(handle))
    return root, context


def check_probe(stage, root, state, version, label):
    require(stage == root.parent / state[label], 'foreign-probe')
    with physical_directory(stage) as (handle, info):
        require(descriptor(handle) == state['context']['security'], 'probe-root-mismatch')
        require(created(info) >= state['started'], 'stale-probe')
        entries = package_entries(stage, state['package'], version, state['started'])
        require({p.name for p in stage.iterdir()} == {p.split('/')[0] for p in entries},
                'probe-incomplete')
        for metadata in entries.values():
            require(all(metadata[k] == state['context'][k] for k in ('owner', 'group')),
                    'probe-principal-mismatch')
        return entries


def created(info):
    # FILETIME is measured in 100 ns ticks since 1601.
    return (info.created.dwHighDateTime << 32) + info.created.dwLowDateTime


def snapshot(package, version):
    root, context = environment()
    challenge = secrets.token_hex(16)
    with physical_directory(root):
        entries = package_entries(root, package, version)
    return {'schema': 1, 'ok': True, 'status': 'snapshot', 'write_allowed': False,
            'package': package, 'version': version, 'context': context, 'entries': entries,
            'candidate': 'candidate-' + challenge, 'rollback': 'rollback-' + challenge,
            'started': time.time_ns() // 100 + 116444736000000000}


def compare_layout(old, new, package, before, after):
    # Only a versioned dist-info directory may be renamed. Never extrapolate permissions
    # from siblings, a successful import, a matching wheel, or a partial file list.
    name = package.replace('-', '_')
    prefix = f'{name}-{before}.dist-info'
    replacement = f'{name}-{after}.dist-info'
    expected = {(replacement + p[len(prefix):] if p.split('/')[0] == prefix else p): meta
                for p, meta in old.items()}
    require(expected.keys() == new.keys(), 'layout-drift')
    for path, metadata in new.items():
        for key in ('kind', 'owner', 'group', 'dacl', 'inheritance'):
            require(metadata[key] == expected[path][key], 'metadata-drift-' + key)


def unique_object(pairs):
    fields = dict(pairs)
    require(len(fields) == len(pairs), 'duplicate-field')
    return fields


def check(args):
    if args.action == 'snapshot':
        return snapshot(args.package, args.version)
    require(args.before.drive.upper() == 'D:' and ':' not in args.before.name
            and not os.path.isreserved(args.before.name), 'invalid-evidence-path')
    with physical_directory(args.before.parent):
        _, raw = file_data(args.before, True)
    require(digest(raw) == args.sha256, 'baseline-hash-mismatch')
    state = json.loads(raw, object_pairs_hook=unique_object)
    fields = {'schema', 'ok', 'status', 'write_allowed', 'package', 'version', 'context',
              'entries', 'candidate', 'rollback', 'started'}
    if args.action == 'verify':
        fields |= {'target', 'candidate_entries', 'snapshot_sha256'}
        require(re.fullmatch('[a-f0-9]{64}', state['snapshot_sha256']), 'invalid-schema')
    require(set(state) == fields and type(state['schema']) is int and type(state['started']) is int,
            'invalid-schema')
    root, context = environment()
    require(state['context'] == context and state['schema'] == 1 and state['ok'] is True,
            'context-mismatch')
    require(re.fullmatch(r'candidate-[a-f0-9]{32}', state['candidate'])
            and state['rollback'] == 'rollback-' + state['candidate'][10:], 'invalid-challenge')
    now = time.time_ns() // 100 + 116444736000000000
    require(0 <= now - state['started'] <= 3600 * 10000000, 'stale-baseline')
    package, old = state['package'], state['version']
    if args.action == 'preflight':
        require(state['status'] == 'snapshot' and state['write_allowed'] is False, 'wrong-phase')
        target = args.version
        require(tuple(map(int, target.split('.'))) > tuple(map(int, old.split('.'))), 'not-upgrade')
    else:
        require(state['status'] == 'metadata-ready' and state['write_allowed'] is True, 'wrong-phase')
        target = state['target']
    candidate = check_probe(args.candidate if args.action == 'preflight' else root.parent / state['candidate'],
                            root, state, target, 'candidate')
    rollback = check_probe(args.rollback if args.action == 'preflight' else root.parent / state['rollback'],
                           root, state, old, 'rollback')
    require(rollback == state['entries'], 'rollback-mismatch')
    compare_layout(state['entries'], candidate, package, old, target)
    with physical_directory(root):
        if args.action == 'preflight':
            require(package_entries(root, package, old) == state['entries'], 'baseline-drift')
            return dict(state, status='metadata-ready', write_allowed=True, target=target,
                        candidate_entries=candidate, snapshot_sha256=args.sha256)
        require(candidate == state['candidate_entries'], 'candidate-drift')
        actual = package_entries(root, package, target)
        compare_layout(state['entries'], actual, package, old, target)
        require(actual == candidate, 'installed-payload-drift')
        return {'ok': True, 'status': 'metadata-verified', 'write_allowed': False,
                'package': package, 'version': target, 'entries': actual, 'plan_sha256': args.sha256}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    first = actions.add_parser('snapshot')
    first.add_argument('--package', required=True)
    first.add_argument('--version', required=True)
    prepare = actions.add_parser('preflight')
    prepare.add_argument('--version', required=True)
    prepare.add_argument('--candidate', type=Path, required=True)
    prepare.add_argument('--rollback', type=Path, required=True)
    for action in (prepare, actions.add_parser('verify')):
        action.add_argument('--before', type=Path, required=True)
        action.add_argument('--sha256', required=True)
    args = parser.parse_args()
    try:
        result = check(args)
    except Exception as exc:
        result = {'ok': False, 'status': 'blocked', 'write_allowed': False,
                  'reason': str(exc) if isinstance(exc, Refusal) else 'inspection-failed'}
    print(json.dumps(result, sort_keys=True, separators=(',', ':')))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
