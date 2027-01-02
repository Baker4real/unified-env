"""Stage Magpie delivery of a guarded shared skill through DeepSeek Harness first."""
import argparse
import contextlib
from copy import copy
import errno
from fnmatch import fnmatch
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import subprocess
import sys
import time
from datetime import datetime

from evidence_io import RunEvidence, _is_reparse

ROOT = Path(__file__).resolve().parents[2]
ACTIVE = Path('D:/agents/skills-manager/skills')
CODEX_SKILLS = Path('D:/Codex/.codex/skills')
EVIDENCE = Path('D:/agents/run-evidence')
MAGPIE_SCOPE_EXE = Path('D:/Dev/tools/magpie-scoped-library/magpie-scoped-library.exe')
MAGPIE_STATE = Path('D:/UserData/.config/magpie/library.json')
SUPPORTED_AGENTS = frozenset(('dsh', 'claude', 'claude-desktop', 'codex', 'antigravity'))
MAGPIE_MARKER = '.magpie-library'


class DeliveryError(ValueError):
    """A bounded business failure that is safe to put in a receipt."""


def require(condition, reason):
    if not condition:
        raise DeliveryError(reason)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def file_hash(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def activated_record(receipt, name, digest):
    records = receipt.get('directory_records')
    require(isinstance(records, list) and all(isinstance(r, dict) for r in records),
            'invalid-directory-records')
    current = [r for r in records if r.get('name') == name]
    require(len(current) == 1 and current[0].get('activated') is True
            and current[0].get('retired', False) is False
            and Path(current[0]['active']) == ACTIVE / name, 'activation-does-not-bind-skill')
    merge = receipt.get('merge_retirement')
    proof = receipt.get('merge_retirement_verification')
    if merge is None and proof is None:
        require(len(records) == 1, 'unexpected-directory-records')
        return current[0]

    # A merge update also records the previous skill. Its backup is transient.
    require(receipt['decision']['decision'] == 'update' and len(records) == 2
            and isinstance(merge, dict) and isinstance(proof, dict), 'invalid-merge-retirement')
    old = next(r for r in records if r is not current[0])
    retired = merge.get('retired')
    require(isinstance(retired, dict) and isinstance(retired.get('name'), str)
            and re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', retired['name'])
            and isinstance(retired.get('source_id'), str) and retired['source_id'].strip()
            and isinstance(retired.get('skill_md_sha256'), str)
            and re.fullmatch(r'[a-f0-9]{64}', retired['skill_md_sha256'])
            and old.get('name') == retired['name'] and Path(old['active']) == ACTIVE / retired['name']
            and old.get('activated') is False and old.get('retired') is True
            and old.get('had_existing') is True and old.get('backup_moved') is True
            and isinstance(retired.get('tree_seal'), dict) and old.get('backup_seal') == retired['tree_seal'],
            'invalid-retired-directory')
    verified = proof.get('retired')
    checks = ('active_absent', 'catalog_absent', 'ledger_live_coverage_absent', 'source_deleted_skills_recorded')
    require(isinstance(verified, dict) and all(verified.get(k) is True for k in checks)
            and {k: v for k, v in verified.items() if k not in checks} == retired, 'retirement-not-verified')
    survivors = merge.get('survivors')
    require(isinstance(survivors, list) and proof.get('survivors') == survivors
            and all(isinstance(s, dict) and s.get('name') != retired['name'] for s in survivors)
            and [s for s in survivors if s.get('name') == name] == [dict(name=name, skill_md_sha256=digest)],
            'survivor-not-verified')
    return current[0]


class GuardedActivation:
    def __init__(self, name, manifest):
        require(re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name) and len(name) <= 64, 'invalid-skill-name')
        require(manifest.is_absolute() and manifest.is_relative_to(EVIDENCE) and manifest.name == 'manifest.json'
                and '..' not in manifest.parts, 'invalid-transaction-path')
        require(not any(_is_reparse(path) for path in (manifest, *manifest.parents)), 'transaction-reparse-point')
        raw = manifest.read_bytes()
        receipt = json.loads(raw.decode('utf-8-sig'))
        require(receipt['schema_version'] == 1 and receipt['status'] == 'succeeded'
                and receipt['targets'] == [name] and receipt['target_scope'] == 'active'
                and Path(receipt['active_root']).resolve(strict=True) == ACTIVE.resolve(strict=True),
                'guarded-install-required')
        # An update is accepted for read-only verification. Mutating commands check `new_install`.
        self.source = ACTIVE / name
        rows = receipt['catalog_verification']['skills']
        bundled = receipt['decision'].get('bundled_skills') or []
        require(isinstance(bundled, list) and all(isinstance(b, dict) and set(b) == {'path', 'name'} for b in bundled),
                'catalog-does-not-bind-skill')
        expected_bundled = [(f"{name}/{b['path']}", b['name']) for b in bundled]
        require(isinstance(rows, list) and len(rows) == 1 + len(expected_bundled)
                and all(isinstance(row, dict) for row in rows)
                and rows[0].get('name') == name and rows[0].get('path') == name
                and [(r.get('path'), r.get('name')) for r in rows[1:]] == expected_bundled,
                'catalog-does-not-bind-skill')
        self.sha256 = rows[0]['skill_md_sha256']
        record = activated_record(receipt, name, self.sha256)
        self.seal = record['activated_payload_seal']
        operation = receipt['decision']['decision']
        require((operation == 'install' and record['had_existing'] is False)
                or (operation == 'update' and record['had_existing'] is True), 'invalid-guarded-operation')
        self.new_install = operation == 'install'
        self.operation = operation
        self.transaction = receipt['transaction_id']
        self.manifest = manifest
        self.manifest_sha256 = sha256(raw)
        self.name = name

    def verify(self):
        # Reuse the guarded transaction's full activated-tree hashing contract.
        sys.path.insert(0, str(ROOT / 'modules/skill-supply-chain/implementation'))
        from install_skill_guarded_base import InstallError
        from install_skill_guarded_tree import verify_tree_seal
        try:
            verify_tree_seal(self.source, seal=self.seal, label=self.name)
        except InstallError:
            raise DeliveryError('guarded-payload-drift') from None
        require(file_hash(self.source / 'SKILL.md') == self.sha256 and file_hash(self.manifest) == self.manifest_sha256,
                'guarded-payload-drift')


class GuardedSkill(GuardedActivation):
    def __init__(self, name, manifest, preset, cwd, model_invocable, user_invocable):
        require(cwd.is_absolute() and cwd.is_dir(), 'invalid-workspace')
        super().__init__(name, manifest)
        self.cwd = cwd
        self.presets = select_presets(preset, cwd)
        self.preset = self.presets[0]
        self.model_invocable = model_invocable
        self.user_invocable = user_invocable


def same_dsh_policy(result, skill, preset=None):
    expected = {
        'ok': True,
        'preset': preset or skill.preset,
        'source': 'user-dsh',
        'sha256': skill.sha256,
        'modelInvocable': skill.model_invocable,
        'userInvocable': skill.user_invocable,
        'bodyLoaded': True,
    }
    return (all(result.get(key) == value and type(result.get(key)) is type(value) for key, value in expected.items())
            and result.get('path') and Path(result['path']) == (skill.source / 'SKILL.md').resolve())


def advance(mode, skill, agents, magpie, probe):
    """Use fresh runtime acceptance before calling Magpie's secondary distribution."""
    skill.verify()
    initial = magpie.selected(skill)
    first = ('dsh',)
    if mode == 'register':
        require(initial in (None, first), 'registration-already-has-other-agents')
        if initial is None:
            magpie.install(skill)
    else:
        require(initial in (first, agents), 'dsh-registration-required' if initial is None else 'magpie-selection-drift')
    try:
        counts = magpie.verify_delivery(skill, first)
    except DeliveryError:
        if mode != 'register' or initial != first:
            raise
        magpie.distribute(skill, first)
        counts = magpie.verify_delivery(skill, first)
    observations = []
    for preset in getattr(skill, 'presets', [skill.preset]):
        target = copy(skill)
        target.preset = preset
        observed = probe(target)
        require(same_dsh_policy(observed, skill, preset), 'dsh-acceptance-mismatch')
        observations.append(observed)
    skill.verify()
    status = 'dsh-verified'
    if mode == 'deliver' and agents != first:
        current = magpie.selected(skill)
        require(current == initial, 'magpie-selection-drift')
        if current == agents:
            try:
                counts = magpie.verify_delivery(skill, agents)
            except DeliveryError:
                magpie.distribute(skill, agents)
                counts = magpie.verify_delivery(skill, agents)
        else:
            magpie.distribute(skill, agents)
            counts = magpie.verify_delivery(skill, agents)
    if mode == 'deliver':
        status = 'distributed'
    elif mode == 'verify':
        require(initial == agents, 'magpie-selection-drift')
        if agents != first:
            counts = magpie.verify_delivery(skill, agents)
        status = 'verified'
    skill.verify()
    return dict(ok=True, status=status, dsh=observations[0], dsh_results=observations, verified_target_counts=counts)


def _discover_windows_dsh_root():
    candidates = []
    local = os.environ.get('LOCALAPPDATA')
    if local:
        candidates.append(Path(local) / 'Programs/DeepSeek Harness')
    if os.name == 'nt':
        try:
            import winreg
            key_path = r'Software\Microsoft\Windows\CurrentVersion\Uninstall'
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as parent:
                count = winreg.QueryInfoKey(parent)[0]
                for idx in range(count):
                    sub_name = winreg.EnumKey(parent, idx)
                    with winreg.OpenKey(parent, sub_name) as sub:
                        try:
                            display, _ = winreg.QueryValueEx(sub, 'DisplayName')
                            location, _ = winreg.QueryValueEx(sub, 'InstallLocation')
                        except FileNotFoundError:
                            continue
                        if display == 'DeepSeek Harness' and isinstance(location, str) and location.strip():
                            candidates.append(Path(location.strip()))
        except OSError:
            pass
    for root in candidates:
        exe = root / 'DeepSeek Harness.exe'
        host_dir = root / 'resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host'
        if exe.is_file():
            return exe, host_dir
    return None, None


def resolve_dsh_probe_env():
    home = Path(os.environ['USERPROFILE'])
    dsh_home = str(Path(os.environ.get('DSH_HOME') or home / '.dsh'))
    profile = os.environ.get('DSH_PROFILE') or 'desktop'
    executable = os.environ.get('DSH_NODE_EXECUTABLE')
    install_dir = os.environ.get('DSH_INSTALL_DIR')
    if not executable or not install_dir:
        discovered_exe, discovered_dir = _discover_windows_dsh_root()
        if not executable and discovered_exe is not None:
            executable = str(discovered_exe)
        if not install_dir and discovered_dir is not None:
            install_dir = str(discovered_dir)
    require(executable and Path(executable).is_file(), 'dsh-runtime-unavailable')
    require(install_dir and Path(install_dir).is_absolute(), 'dsh-runtime-unavailable')
    return dict(os.environ, ELECTRON_RUN_AS_NODE='1', DSH_HOME=dsh_home, DSH_PROFILE=profile,
                DSH_NODE_EXECUTABLE=str(executable), DSH_INSTALL_DIR=str(install_dir))


def run_dsh_probe(preset, cwd, *arguments):
    env = resolve_dsh_probe_env()
    return subprocess.run([env['DSH_NODE_EXECUTABLE'], '--expose-internals',
                           str(Path(__file__).with_name('probe-dsh-skill.mjs')), preset, str(cwd), *arguments],
                          stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=40,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def probe_json(child):
    if child.returncode != 0:
        try:
            reason = json.loads(child.stdout).get('reason')
        except (ValueError, AttributeError):
            reason = None
        raise DeliveryError(reason if isinstance(reason, str) and re.fullmatch(r'[a-z]+(?:-[a-z]+)+', reason)
                            else 'dsh-runtime-probe-failed')
    result = json.loads(child.stdout, object_pairs_hook=unique_menu_fields)
    require(isinstance(result, dict), 'invalid-dsh-probe-output')
    return result


def probe_dsh(skill):
    return probe_json(run_dsh_probe(skill.preset, skill.cwd, skill.name))


def select_presets(requested, cwd):
    if requested is None:
        result = probe_json(run_dsh_probe('--list-presets', cwd))
        require(result.get('ok') is True, 'invalid-preset-list')
        ids = result.get('presets')
    else:
        ids = [requested] if isinstance(requested, str) else requested
    require(isinstance(ids, list) and ids
            and all(isinstance(p, str) and re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', p) for p in ids)
            and len(ids) == len(set(ids)), 'invalid-preset' if requested is not None else 'invalid-preset-list')
    return ids


def unique_menu_fields(items):
    obj = dict(items)
    require(len(obj) == len(items), 'duplicate-menu-field')
    return obj


def menu_history(ledger):
    """Resolve both historical lists. An old deletion alone cannot prove a later reinstall."""
    def rows(value):
        require(isinstance(value, list) and all(isinstance(r, dict) for r in value), 'invalid-menu-ledger')
        return value

    def names(value):
        require(isinstance(value, list) and all(isinstance(n, str) and re.fullmatch(
            r'(?:\.system/)?[a-z0-9]+(?:-[a-z0-9]+)*(?:/[a-z0-9]+(?:-[a-z0-9]+)*)*', n) for n in value),
            'invalid-ledger-skill-name')
        return [n.removeprefix('.system/') for n in value]

    require(isinstance(ledger, dict) and ledger.get('sources'), 'invalid-menu-ledger')
    history = list(rows(ledger.get('deleted')))
    installed = {}
    for source in rows(ledger.get('sources')):
        history.extend(rows(source.get('deleted_skills', [])))
        current = names(source.get('skills'))
        require(isinstance(source.get('status'), str) and source['status']
                and (source['status'] != 'deleted-by-user' or not current),
                'invalid-ledger-source')
        for name in current:
            require(name not in installed, 'duplicate-active-skill')
            installed[name] = source.get('last_guarded_install')
    retired, restored = set(), set()
    for row in history:
        require(('name' in row) != ('skills' in row), 'invalid-retirement-record')
        removed = names([row['name']] if 'name' in row else row.get('skills'))
        require(removed, 'empty-retirement-record')
        for name in removed:
            if name in installed:
                try:
                    before = datetime.fromisoformat(row['deleted_at'])
                    after = datetime.fromisoformat(installed[name])
                except (KeyError, TypeError, ValueError) as exc:
                    raise DeliveryError('ambiguous-reinstallation') from exc
                require(before.tzinfo and after.tzinfo and after > before, 'ambiguous-reinstallation')
                restored.add(name)
            else:
                retired.add(name)
    require(retired, 'empty-retirement-list')
    return sorted(retired), sorted(restored)


def menu_result(child, preset, retired, active):
    try:
        report = json.loads(child.stdout, object_pairs_hook=unique_menu_fields)
    except ValueError as exc:
        raise DeliveryError('invalid-menu-probe-output') from exc
    require(isinstance(report, dict), 'invalid-menu-probe-output')
    if child.returncode and isinstance(report.get('reason'), str) and re.fullmatch(r'[a-z-]+', report['reason']):
        raise DeliveryError(report['reason'])
    require(report.get('preset') == preset and report.get('active') == active and report.get('retired') == retired,
            'menu-probe-request-mismatch')
    for field, requested in [('unexpected', retired), ('missing', active)]:
        items = report.get(field)
        require(isinstance(items, list) and all(i in requested for i in items)
                and len(items) == len(set(items)), 'invalid-menu-probe-output')
    ok = not report['unexpected'] and not report['missing']
    count, manual = report.get('user_invocable'), report.get('user_only')
    require(report.get('ok') is ok and child.returncode == (0 if ok else 1)
            and type(count) is int and type(manual) is int and 0 <= manual <= count
            and count >= len(active) - len(report['missing']), 'inconsistent-menu-probe-result')
    return {k: report[k] for k in ('preset', 'ok', 'user_invocable', 'user_only', 'unexpected', 'missing')}


def menu_cli(argv):
    parser = argparse.ArgumentParser(description='Check fresh Desktop skill discovery without accessing a live session.',
                                     allow_abbrev=False)
    parser.add_argument('--preset', action='append', help='Repeat to select presets; default: all enabled skill providers')
    parser.add_argument('--cwd', required=True, type=Path)
    parser.add_argument('--active', required=True, help='Comma-separated expected user skills, including manual skills')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--retired', help='Comma-separated retired names instead of the source ledger')
    source.add_argument('--ledger', type=Path, default=ACTIVE / '.downloaded-skills-source-state.json')
    args = parser.parse_args(argv)
    output = dict(ok=False, scope='fresh-discovery', results=[])
    try:
        require(args.cwd.is_absolute() and args.cwd.is_dir(), 'invalid-menu-workspace')
        presets = select_presets(args.preset, args.cwd)
        active = args.active.split(',')
        if args.retired is None:
            raw = args.ledger.read_bytes()
            retired, restored = menu_history(json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique_menu_fields))
            output.update(ledger_sha256=sha256(raw), restored=restored)
        else:
            retired = args.retired.split(',')
        output.update(retired_count=len(retired), active=active)
        for preset in presets:
            child = run_dsh_probe(preset, args.cwd, '--check-menu', '--retired', ','.join(retired), '--active', args.active)
            output['results'].append(menu_result(child, preset, retired, active))
        if args.retired is None:
            require(file_hash(args.ledger) == output['ledger_sha256'], 'menu-ledger-changed')
        output['ok'] = all(r['ok'] for r in output['results'])
    except DeliveryError as exc:
        output['reason'] = str(exc)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        output['reason'] = 'menu-check-unavailable'
    print(json.dumps(output))
    return 0 if output['ok'] else 1


def skills_inventory(root, ignore_marker=False):
    """The regular payload bytes of a delivery copy, ignoring Magpie's ownership marker."""
    def walk_error(error):
        raise error

    result = {}
    require(root.is_dir() and not _is_reparse(root), 'invalid-delivery-copy')
    for parent, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
        base = Path(parent)
        require(not any(_is_reparse(base / item) for item in dirs + files), 'invalid-delivery-copy')
        for item in files:
            path = base / item
            relative = path.relative_to(root).as_posix()
            if ignore_marker and relative == MAGPIE_MARKER:
                continue
            require(path.is_file(), 'invalid-delivery-copy')
            result[relative] = file_hash(path)
    return result


def verify_target(path, skill, library, *, agent=None):
    if agent == 'claude-desktop':
        manifest = path.parents[1] / 'manifest.json'
        require(manifest.is_file() and not _is_reparse(manifest), 'desktop-skill-manifest-unavailable')
        rows = json.loads(manifest.read_text(encoding='utf-8-sig'))['skills']
        matched = [row for row in rows if row['name'] == skill.name]
        require(len(matched) == 1 and matched[0].get('enabled') is True, 'desktop-skill-not-enabled')
    if path.resolve(strict=True) == skill.source.resolve(strict=True):
        if path.is_symlink():
            link = os.readlink(path)
            if os.name == 'nt':
                link = link.removeprefix('\\\\?\\')
            target = Path(os.path.abspath(path.parent / link))
            require(target == library.absolute(), 'consumer-link-not-owned-by-magpie')
        else:
            require(path == CODEX_SKILLS / skill.name, 'unexpected-direct-delivery')
        return
    marker = path / MAGPIE_MARKER
    require(marker.is_file() and not _is_reparse(marker), 'unmanaged-consumer-copy')
    require(skills_inventory(path, ignore_marker=True) == skills_inventory(skill.source), 'consumer-copy-drift')


def consumer_paths(agent, name):
    home = Path(os.environ['USERPROFILE'])
    roots = {
        'dsh': Path(os.environ.get('DSH_HOME') or home / '.dsh'),
        'claude': Path(os.environ.get('CLAUDE_CONFIG_DIR') or home / '.claude'),
        'codex': CODEX_SKILLS.parent,
        'antigravity': home / '.gemini/config',
    }
    if agent != 'claude-desktop':
        return [roots[agent] / 'skills' / name]
    data_dirs = {Path(os.environ[x]) / folder for x in ('LOCALAPPDATA', 'APPDATA') for folder in ('Claude', 'Claude-3p')}
    accounts = []
    for data in sorted(data_dirs):
        root = data / 'local-agent-mode-sessions/skills-plugin'
        for path in sorted(root.glob('*/*')):
            if (path / 'manifest.json').is_file() or (path / '.claude-plugin/plugin.json').is_file():
                accounts.append(path / 'skills' / name)
    return accounts


# This is a fixed Windows observation scope, separate from write authorization.
AUDIT_EXCLUSIONS = (
    'other-hosts-and-profiles', 'other-skills-and-linked-payloads',
    'field-level-attribution-and-other-artifacts', 'projects-and-shared-or-router-skills',
    'backups-and-temporary-files', 'concurrent-or-restored-writes',
    'gui-instance-and-follow-up-sync-not-attributed',
    'antigravity-mcp-and-skill-files-shared-with-agy-if-installed',
)
AUDIT_FIELDS = {'present', 'missing', 'unknown', 'inventory_sha256', 'sha256'}
AUDIT_CONFIG_ARTIFACTS = {'library.state', 'claude-desktop.manifest'} | {f'{host}.mcp' for host in SUPPORTED_AGENTS}


def audit_stat(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def audit_reparse(info):
    return bool(getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT) or stat.S_ISLNK(info.st_mode)


def audit_identity(info, *, handle=False):
    # On Windows lstat synthesizes executable bits from the filename (.cmd/.bat), fstat cannot.
    mode = stat.S_IFMT(info.st_mode) if handle and os.name == 'nt' else info.st_mode
    return (info.st_dev, info.st_ino, mode, info.st_size, info.st_mtime_ns)


def audit_digest(value):
    return sha256(json.dumps(value, ensure_ascii=True, separators=(',', ':')).encode('ascii'))


def audit_parents(path, junctions):
    require(path.is_absolute() and '..' not in path.parts, 'magpie-audit-path-unknown')
    links = []
    for parent in reversed(path.parents):
        info = audit_stat(parent)
        if info is None:
            break
        require(stat.S_ISDIR(info.st_mode), 'magpie-audit-parent-not-directory')
        if audit_reparse(info):
            require(parent in junctions and parent.is_junction(), 'magpie-audit-unexpected-reparse')
            destination = Path(os.readlink(parent).removeprefix('\\\\?\\'))
            require(destination == junctions[parent] and not audit_parents(destination, {}),
                    'magpie-audit-junction-mismatch')
            resolved = audit_stat(destination)
            require(resolved is not None and stat.S_ISDIR(resolved.st_mode) and not audit_reparse(resolved),
                    'magpie-audit-junction-mismatch')
            links.append((str(parent), str(destination), audit_identity(info), resolved.st_ino))
    return links


def audit_regular_file(path, info):
    require(stat.S_ISREG(info.st_mode) and not audit_reparse(info), 'magpie-audit-not-regular-file')
    identity = audit_identity(info, handle=True)
    with path.open('rb') as stream:
        require(audit_identity(os.fstat(stream.fileno()), handle=True) == identity, 'magpie-audit-file-drift')
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        require(audit_identity(os.fstat(stream.fileno()), handle=True) == identity, 'magpie-audit-file-drift')
    current = path.lstat()
    require(not audit_reparse(current) and audit_identity(current) == audit_identity(info), 'magpie-audit-file-drift')
    return (audit_identity(info), digest)


def audit_skill_artifact(path, info):
    if audit_reparse(info):
        require(path.is_symlink() or path.is_junction(), 'magpie-audit-unexpected-reparse')
        target = os.readlink(path)  # Record link identity without following its payload.
        require(audit_identity(path.lstat()) == audit_identity(info), 'magpie-audit-link-drift')
        return ('link', audit_identity(info), target)
    require(stat.S_ISDIR(info.st_mode), 'magpie-audit-not-skill-directory')

    def walk_error(error):
        raise error

    rows = []
    for parent, dirs, files in os.walk(path, followlinks=False, onerror=walk_error):
        base = Path(parent)
        for name in sorted(dirs):
            child = base / name
            metadata = child.lstat()
            require(stat.S_ISDIR(metadata.st_mode) and not audit_reparse(metadata), 'magpie-audit-unexpected-reparse')
            rows.append((str(child.relative_to(path)), audit_identity(metadata)))
        for name in sorted(files):
            child = base / name
            rows.append((str(child.relative_to(path)), audit_regular_file(child, child.lstat())))
    require(audit_identity(path.lstat()) == audit_identity(info), 'magpie-audit-skill-drift')
    return ('tree', audit_identity(info), sorted(rows))


def audit_fingerprint(paths, junctions, *, skill=False):
    paths = sorted(set(paths))
    counts = dict(present=0, missing=0, unknown=0)
    fingerprints = []
    for path in paths:
        try:
            links = audit_parents(path, junctions)
            info = audit_stat(path)
            if info is None:
                status, value = 'missing', None
            else:
                status = 'present'
                value = audit_skill_artifact(path, info) if skill else audit_regular_file(path, info)
            require(links == audit_parents(path, junctions), 'magpie-audit-parent-drift')
        except (OSError, DeliveryError):
            status, value, links = 'unknown', None, []
        counts[status] += 1
        fingerprints.append((status, value, links))
    return dict(counts, inventory_sha256=audit_digest([str(path) for path in paths]),
                sha256=audit_digest(fingerprints))


def audit_subdirs(root, junctions, patterns=None):
    audit_parents(root, junctions)
    info = audit_stat(root)
    if info is None:
        return []
    require(stat.S_ISDIR(info.st_mode) and not audit_reparse(info), 'magpie-audit-directory-unavailable')
    result = []
    for entry in sorted(root.iterdir()):
        if patterns is not None and not any(fnmatch(entry.name, pattern) for pattern in patterns):
            continue
        metadata = entry.lstat()
        require(not audit_reparse(metadata), 'magpie-audit-unexpected-reparse')
        if stat.S_ISDIR(metadata.st_mode):
            result.append(entry)
    return result


def audit_artifacts(state, kind, name):
    home = Path(os.environ['USERPROFILE'])
    roaming, local = (Path(os.environ[key]) for key in ('APPDATA', 'LOCALAPPDATA'))
    dsh = Path(os.environ.get('DSH_HOME') or home / '.dsh')
    claude = Path(os.environ.get('CLAUDE_CONFIG_DIR') or home / '.claude')
    codex = Path(os.environ.get('CODEX_HOME') or home / '.codex')
    antigravity = home / '.gemini/config'
    junctions = {
        CODEX_SKILLS: ACTIVE,
        antigravity / 'skills': Path('D:/agents/hosts/antigravity/config/skills'),
        local / 'Claude-3p': Path('D:/agents/hosts/claude/AppData/Local/Claude-3p'),
    }
    artifacts = {
        'library.state': [state],
        'antigravity.mcp': [antigravity / 'mcp_config.json'],
        'claude.mcp': [(claude if os.environ.get('CLAUDE_CONFIG_DIR') else home) / '.claude.json'],
        'codex.mcp': [codex / 'config.toml'],
    }
    unavailable = set()
    try:
        profiles = audit_subdirs(dsh / 'profiles', junctions)
        patches = [p / 'cordis.patch.yml' for p in profiles if audit_stat(p / 'cordis.patch.yml') is not None]
        artifacts['dsh.mcp'] = patches or [dsh / 'config.yaml']
    except (OSError, DeliveryError):
        unavailable.add('dsh.mcp')

    desktop_data = {base / folder for base in (roaming, local) for folder in ('Claude', 'Claude-3p')}
    desktop_accounts = set()
    try:
        for package in audit_subdirs(local / 'Packages', junctions, ('Claude_*', 'AnthropicPBC.Claude_*')):
            desktop_data.update(package / 'LocalCache' / folder
                                for folder in ('Roaming/Claude', 'Local/Claude', 'Local/Claude-3p'))
    except (OSError, DeliveryError):
        unavailable.update(('claude-desktop.mcp', 'claude-desktop.manifest'))
        if kind == 'skill':
            unavailable.add('claude-desktop.skill')
    artifacts['claude-desktop.mcp'] = [p / 'claude_desktop_config.json' for p in desktop_data]
    try:
        for data in desktop_data:
            plugin = data / 'local-agent-mode-sessions/skills-plugin'
            for org in audit_subdirs(plugin, junctions):
                for account in audit_subdirs(org, junctions):
                    for marker in (account / 'manifest.json', account / '.claude-plugin/plugin.json'):
                        audit_parents(marker, junctions)
                        info = audit_stat(marker)
                        if info is not None:
                            require(stat.S_ISREG(info.st_mode) and not audit_reparse(info), 'magpie-audit-desktop-marker-unknown')
                            desktop_accounts.add(account)
    except (OSError, DeliveryError):
        unavailable.add('claude-desktop.manifest')
        if kind == 'skill':
            unavailable.add('claude-desktop.skill')
    artifacts['claude-desktop.manifest'] = [p / 'manifest.json' for p in desktop_accounts]
    if kind == 'skill':
        artifacts.update({f'{host}.skill': [base / 'skills' / name] for host, base in {
            'library': state.parent / 'library', 'antigravity': antigravity, 'claude': claude,
            'codex': codex, 'dsh': dsh,
        }.items()})
        artifacts['claude-desktop.skill'] = [p / 'skills' / name for p in desktop_accounts]
    return artifacts, junctions, unavailable


def magpie_audit_before(state, kind, name, agents):
    require(kind in ('mcp', 'skill'), 'invalid-magpie-audit-kind')
    require((kind == 'mcp' and name is None) or (kind == 'skill' and isinstance(name, str)
            and len(name) <= 64 and re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name)), 'invalid-magpie-audit-name')
    require(isinstance(agents, (list, tuple)) and all(isinstance(a, str) and a in SUPPORTED_AGENTS for a in agents)
            and len(set(agents)) == len(agents), 'invalid-magpie-audit-agents')
    report = dict(schema_version=1, receipt_kind='magpie-write-audit', kind=kind, name=name,
                  intended_agents=sorted(agents), limitations=list(AUDIT_EXCLUSIONS), fingerprints={})
    try:
        artifacts, junctions, unavailable = audit_artifacts(state, kind, name)
        report['fingerprints'] = {key: audit_fingerprint(paths, junctions, skill=key.endswith('.skill'))
                                  for key, paths in artifacts.items()}
    except (OSError, DeliveryError, KeyError):
        report.update(ok=False, status='preflight-incomplete', unavailable_artifacts=['inventory'],
                      reason='magpie-audit-inventory-unavailable')
        return report
    unavailable |= {key for key, value in report['fingerprints'].items() if value['unknown']}
    if report['fingerprints']['library.state']['present'] != 1:
        unavailable.add('library.state')
    report.update(ok=not unavailable, status='preflight-incomplete' if unavailable else 'preflight-ready',
                  unavailable_artifacts=sorted(unavailable))
    return report


def verify_passive_link(state, before, after, manifest, reported):
    # Only the Codex parent junction exposes a full tree to audit_skill_artifact.
    # Other consumers are either physical copies or individually fingerprinted links.
    name = before['name']
    agents = before['intended_agents']
    require(before['kind'] == 'skill' and 'codex' in agents and 'codex' not in reported
            and manifest.parent.parent == EVIDENCE / 'skill-install-guarded', 'invalid-activation-scope')
    skill = GuardedActivation(name, manifest)
    source, _ = transaction_source(skill)
    skill.verify()
    individual_commit(skill, source)
    receipt = status_record(manifest)
    require(skill.operation == 'update' and Path(receipt['active_root']) == ACTIVE
            and len(receipt['directory_records']) == 1 and receipt['magpie_library']['status'] == 'present',
            'invalid-activation-scope')
    sync = receipt['magpie_copy_sync']
    copies = sorted(set(agents) & {'antigravity', 'claude-desktop'})
    require(sync['status'] == 'synced' and copies and reported <= set(copies)
            and sync['skills'] == [dict(name=name, copy_agents=copies, changed=sorted(reported), problems=[])],
            'guarded-copy-report-mismatch')

    record = receipt['directory_records'][0]
    backup = manifest.parent / 'backups/active-skills' / name
    require(record['backup_moved'] is True and Path(record['backup']) == backup, 'invalid-activation-backup')
    audit_parents(backup, {})
    from install_skill_guarded_base import InstallError
    from install_skill_guarded_tree import verify_directory_identity, verify_tree_seal
    try:
        verify_tree_seal(backup, seal=record['backup_seal'], label=name)
        verify_directory_identity(skill.source, expected=record['activated_payload_identity'], label=name)
    except InstallError:
        raise DeliveryError('guarded-activation-drift') from None

    # Replay the pre-activation fingerprint with the *current* junction identity.
    # A replaced link (even to the same root), different backup or unrelated baseline cannot match.
    path = CODEX_SKILLS / name
    links = audit_parents(path, {CODEX_SKILLS: ACTIVE})
    require(len(links) == 1 and path.resolve(strict=True) == skill.source, 'activation-junction-mismatch')
    previous = audit_skill_artifact(backup, backup.lstat())
    require(before['fingerprints']['codex.skill'] == dict(present=1, missing=0, unknown=0,
            inventory_sha256=audit_digest([str(path)]), sha256=audit_digest([('present', previous, links)])),
            'activation-baseline-mismatch')
    magpie = Magpie(state)
    require(magpie.selected(skill) == tuple(agents), 'magpie-selection-drift')
    library = magpie.library_root / name
    require(library.is_symlink() and Path(os.readlink(library).removeprefix('\\\\?\\')) == skill.source,
            'activation-library-redirected')
    magpie.verify_delivery(skill, agents)
    for host in copies:
        paths = sorted(set(consumer_paths(host, name)))
        require(audit_digest([str(p) for p in paths]) == after['fingerprints'][host + '.skill']['inventory_sha256']
                and all(not audit_reparse(p.lstat()) for p in paths), 'guarded-copy-coverage-mismatch')
    skill.verify()
    require(magpie_audit_before(state, 'skill', name, agents) == after, 'activation-readback-drift')
    return dict(passive_link_hosts=['codex'], activation_transaction_id=skill.transaction,
                activation_manifest_sha256=skill.manifest_sha256)


def magpie_audit_after(state, before, result, *, transaction_manifest=None):
    after = magpie_audit_before(state, before['kind'], before['name'], before['intended_agents'])
    baseline, current = before['fingerprints'], after['fingerprints']
    unavailable = set(before.get('unavailable_artifacts', ())) | set(after.get('unavailable_artifacts', ()))
    unavailable |= {key for key in baseline.keys() | current.keys() if key not in baseline or key not in current
                    or baseline[key]['inventory_sha256'] != current[key]['inventory_sha256']}
    changes = {key: dict(before=baseline[key], after=current[key]) for key in baseline.keys() & current.keys()
               if key not in unavailable and baseline[key] != current[key]}
    reported = result.get('changed') if isinstance(result, dict) else None
    problems = result.get('problems') if isinstance(result, dict) else None
    result_complete = (isinstance(reported, list) and all(host is None or isinstance(host, str) and host for host in reported)
                       and isinstance(problems, list)
                       and all(isinstance(problem, dict) and isinstance(problem.get('agent'), str)
                               for problem in problems))
    reported = [host for host in reported if isinstance(host, str)] if isinstance(reported, list) else []
    result_complete = result_complete and len(set(reported)) == len(reported)
    problems = problems if isinstance(problems, list) else []
    reported_hosts = set(reported) & SUPPORTED_AGENTS
    unknown_reported_count = (sum(not isinstance(host, str) or host not in SUPPORTED_AGENTS for host in result['changed'])
                              if isinstance(result, dict) and isinstance(result.get('changed'), list) else 0)
    problem_hosts = {p['agent'] for p in problems if isinstance(p, dict) and isinstance(p.get('agent'), str)
                     and p['agent'] in SUPPORTED_AGENTS}
    observed_hosts = {key.split('.')[0] for key in changes} & SUPPORTED_AGENTS
    intended = set(before['intended_agents'])
    unexpected_hosts = (reported_hosts | observed_hosts) - intended
    expected_roles = {'skill', 'manifest'} if before['kind'] == 'skill' else {'mcp'}
    unexpected_artifacts = [key for key in changes if not key.startswith('library.')
                            and (key.split('.')[0] not in intended or key.split('.')[1] not in expected_roles)]
    unverified_hosts = reported_hosts - observed_hosts
    unreported_hosts = observed_hosts - reported_hosts
    activation = {}
    if transaction_manifest is not None:
        try:
            require(unreported_hosts == {'codex'} and 'codex.skill' in changes and 'library.skill' not in changes
                    and result_complete and not problems and not unknown_reported_count and not unavailable
                    and not unexpected_hosts and not unexpected_artifacts and not unverified_hosts,
                    'unverified-activation-scope')
            activation = verify_passive_link(state, before, after, transaction_manifest, reported_hosts)
            unreported_hosts -= set(activation['passive_link_hosts'])
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            activation['activation_error'] = (str(error) if isinstance(error, DeliveryError)
                                              else 'invalid-activation-evidence')
    ok = (before['ok'] and after['ok'] and result_complete and not problems and not unknown_reported_count
          and not unavailable and not unexpected_hosts and not unexpected_artifacts
          and not unverified_hosts and not unreported_hosts and 'activation_error' not in activation)
    return dict(schema_version=1, receipt_kind='magpie-write-audit', kind=before['kind'], name=before['name'],
                intended_agents=before['intended_agents'], limitations=list(AUDIT_EXCLUSIONS), ok=ok,
                status='observed-within-scope' if ok else 'review-required', result_complete=result_complete,
                reported_changed_hosts=sorted(reported_hosts), unknown_reported_host_count=unknown_reported_count,
                problem_count=len(problems), problem_hosts=sorted(problem_hosts),
                backup_reported=(isinstance(result, dict) and bool(result.get('backup') or result.get('backup_reported'))),
                unexpected_changed_hosts=sorted(unexpected_hosts), unverified_reported_hosts=sorted(unverified_hosts),
                unreported_observed_hosts=sorted(unreported_hosts), unexpected_artifacts=sorted(unexpected_artifacts),
                changed_artifacts=sorted(changes), unavailable_artifacts=sorted(unavailable),
                compared_artifacts=sorted(baseline.keys() & current.keys() - unavailable),
                changed_fingerprints={key: changes[key] for key in sorted(changes)}, **activation)


class Magpie:
    def __init__(self, state=MAGPIE_STATE, executable=MAGPIE_SCOPE_EXE):
        self.state = state
        self.executable = executable
        self.write_audits = []

    @contextlib.contextmanager
    def audit_write(self, operation, kind, name, agents):
        before = magpie_audit_before(self.state, kind, name, agents)
        if not before['ok']:
            self.write_audits.append(dict(before, operation=operation))
            raise DeliveryError('magpie-write-audit-preflight-incomplete')
        result = None

        def capture(response):
            nonlocal result
            result = response.get('result') if isinstance(response, dict) else None
            return result

        try:
            yield capture
        finally:
            audit = magpie_audit_after(self.state, before, result)
            self.write_audits.append(dict(audit, operation=operation))
        require(audit['ok'], 'magpie-write-audit-needs-review')

    def read(self):
        # Keep library credentials in process. Only per-skill results leave this adapter.
        return json.loads(self.state.read_text(encoding='utf-8-sig'))

    def entry(self, state, name):
        matches = [row for row in state.get('skills', []) if row['name'].casefold() == name]
        require(len(matches) <= 1, 'duplicate-magpie-entry')
        return matches[0] if matches else None

    def selected(self, skill):
        entry = self.entry(self.read(), skill.name)
        if entry is None:
            return None
        source = entry['source']
        require(source['kind'] == 'folder' and Path(source['dir']) == skill.source
                and not entry.get('offHere'), 'magpie-source-or-local-state-mismatch')
        agents = tuple(sorted(entry['agents']))
        require(len(agents) == len(set(agents)), 'invalid-magpie-selection')
        return agents

    @property
    def library_root(self):
        return self.state.parent / 'library/skills'

    def verify_delivery(self, skill, agents):
        current = self.selected(skill)
        require(current is not None and set(agents) <= set(current), 'magpie-selection-mismatch')
        state = self.read()
        self.require_direct_delivery(state)
        library = self.library_root / skill.name
        require(library.is_symlink() and library.resolve(strict=True) == skill.source.resolve(strict=True), 'magpie-library-link-mismatch')
        counts = {}
        for agent in agents:
            require(skill.name in state.get('applied', {}).get(agent, {}).get('skills', []), 'magpie-application-not-confirmed')
            paths = consumer_paths(agent, skill.name)
            require(paths, 'consumer-skill-location-unavailable')
            for path in paths:
                require(path.is_dir(), 'consumer-skill-missing')
                verify_target(path, skill, library, agent=agent)
            counts[agent] = len(paths)
        return counts

    @contextlib.contextmanager
    def write_lock(self):
        require(os.name == 'nt', 'magpie-scoped-writer-windows-required')
        import msvcrt

        require(not any(_is_reparse(path) for path in (self.state, *self.state.parents)),
                'magpie-config-root-mismatch')
        lock_path = self.state.resolve(strict=True).with_name('library.scoped.lock')
        metadata = audit_stat(lock_path)
        require(metadata is None or stat.S_ISREG(metadata.st_mode) and not audit_reparse(metadata),
                'invalid-magpie-scoped-lock')
        # Keep the file in place so every process locks the same identity.
        # Closing the handle releases the OS lock, including on process exit.
        with lock_path.open('a+b') as lock:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                if error.errno in (errno.EACCES, errno.EAGAIN):
                    raise DeliveryError('magpie-scoped-write-busy') from error
                raise
            yield

    @contextlib.contextmanager
    def endpoint(self):
        config_home = os.environ.get('XDG_CONFIG_HOME')
        require(self.executable.is_file(), 'magpie-scoped-writer-unavailable')
        executable = self.executable.resolve(strict=True)
        require(config_home and self.state == Path(config_home) / 'magpie/library.json'
                and not (executable.parent / '.portable').exists() and not (executable.parent / 'data').is_dir(),
                'magpie-config-root-mismatch')
        env = {k: v for k, v in os.environ.items() if not k.startswith('MAGPIE_WEB_')}
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        version = subprocess.run([str(executable), '--version'], env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=flags,
                                 timeout=6, check=False)
        require(version.returncode == 0 and re.fullmatch(rb'magpie v\d+\.\d+\.\d+\+libraryscope\.1',
                                                         version.stdout.strip()), 'magpie-scoped-writer-unavailable')
        with socket.socket() as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
        key = secrets.token_hex(32)
        env['MAGPIE_WEB_KEY'] = key
        with subprocess.Popen([str(executable), 'web', '--library-scoped', '--addr', f'127.0.0.1:{port}'],
                              env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              creationflags=flags) as process:
            try:
                deadline = time.monotonic() + 12
                while True:
                    require(process.poll() is None, 'magpie-endpoint-exited')
                    try:
                        with socket.create_connection(('127.0.0.1', port), timeout=0.25):
                            break
                    except OSError:
                        require(time.monotonic() < deadline, 'magpie-endpoint-timeout')
                        time.sleep(0.10)

                def request(method, suffix='', payload=None):
                    require(process.poll() is None, 'magpie-endpoint-exited')
                    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=30)
                    try:
                        body = json.dumps(payload) if payload is not None else None
                        connection.request(method, f'/api/library/scoped{suffix}', body,
                                           {'Content-Type': 'application/json', 'Cookie': f'magpie_web_{port}={key}'})
                        reply = connection.getresponse()
                        require(reply.status == 200, 'magpie-scoped-library-request-failed')
                        response = reply.read(2_000_001)
                        require(len(response) <= 2_000_000, 'magpie-response-too-large')
                        return json.loads(response)
                    finally:
                        connection.close()

                capability = request('GET')
                require(isinstance(capability, dict) and type(capability.get('scopeVersion')) is int
                        and capability['scopeVersion'] == 1 and isinstance(capability.get('statePath'), str),
                        'magpie-scoped-writer-capability-mismatch')
                require(Path(capability['statePath']) == self.state, 'magpie-config-root-mismatch')
                yield lambda route, payload: request('POST', f'/{route}', payload)
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=6)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=6)

    @staticmethod
    def require_direct_delivery(state):
        require(state.get('sharedSkills', False) is False and state.get('skillRouter', False) is False,
                'magpie-per-agent-delivery-required')

    def install(self, skill):
        before = self.read()
        self.require_direct_delivery(before)
        library = self.library_root / skill.name
        orphan = (library.is_symlink() and library.resolve() == skill.source.resolve())
        require(self.entry(before, skill.name) is None and (not os.path.lexists(library) or orphan),
                'magpie-initial-registration-conflict')
        # Scoped startup and the capability probe perform no host reconciliation.
        with self.write_lock(), self.endpoint() as post, self.audit_write('skills/install', 'skill', skill.name, ('dsh',)) as capture:
            probe = post('skills/probe', {'source': str(skill.source)})
            candidates = probe['candidates']
            require(probe['kind'] == 'folder' and len(candidates) == 1, 'magpie-folder-probe-mismatch')
            candidate = candidates[0]
            require(candidate['name'] == skill.name and candidate['path'] == '' and not candidate.get('have')
                    and not candidate.get('as'), 'magpie-folder-probe-mismatch')
            require(self.read() == before, 'magpie-state-changed-during-registration')
            skill.verify()
            result = capture(post('skills/install', {'source': str(skill.source), 'paths': [''], 'agents': ['dsh']}))
            require(isinstance(result, dict) and result.get('installed') == [skill.name], 'magpie-install-not-acknowledged')
            require(self.selected(skill) == ('dsh',), 'magpie-dsh-only-registration-mismatch')

    def distribute(self, skill, agents):
        state = self.read()
        self.require_direct_delivery(state)
        before = self.selected(skill)
        require(before in (('dsh',), agents), 'magpie-selection-drift')
        with self.write_lock(), self.endpoint() as post, self.audit_write('skills/agents', 'skill', skill.name, agents) as capture:
            require(self.read() == state and self.selected(skill) == before, 'magpie-selection-drift')
            skill.verify()
            capture(post('skills/agents', {'name': skill.name, 'agents': list(agents)}))
            require(self.selected(skill) == agents, 'magpie-selection-mismatch')

    def set_mcp_agents(self, names, agents, on):
        route = 'servers/agents-some'
        with self.write_lock(), self.endpoint() as post, self.audit_write(route, 'mcp', None, agents) as capture:
            capture(post(route, {'names': list(names), 'agents': list(agents), 'on': on}))
            selected = {server['name']: set(server.get('agents') or ()) for server in self.read().get('mcp', [])}
            require(all(name in selected and all((agent in selected[name]) == on for agent in agents) for name in names),
                    'magpie-mcp-selection-mismatch')


def enabled_agents(args, magpie):
    if args.agents:
        requested = args.agents.split(',')
    else:
        sibling = magpie.entry(magpie.read(), args.like)
        require(sibling and not sibling.get('offHere'), 'distribution-reference-unavailable')
        requested = sorted(set(sibling['agents']) | {'dsh'})
    require('dsh' in requested and len(set(requested)) == len(requested)
            and set(requested) <= SUPPORTED_AGENTS, 'unsupported-distribution-targets')
    return tuple(sorted(requested))


def validate_audit_baseline(before):
    require(isinstance(before, dict) and set(before) == {
        'schema_version', 'receipt_kind', 'kind', 'name', 'intended_agents', 'limitations', 'fingerprints',
        'ok', 'status', 'unavailable_artifacts',
    } and type(before['schema_version']) is int and before['schema_version'] == 1
        and before['receipt_kind'] == 'magpie-write-audit' and before['ok'] is True
        and before['status'] == 'preflight-ready' and before['unavailable_artifacts'] == []
        and before['limitations'] == list(AUDIT_EXCLUSIONS), 'invalid-magpie-audit-baseline')
    artifacts = AUDIT_CONFIG_ARTIFACTS | ({f'{host}.skill' for host in SUPPORTED_AGENTS | {'library'}}
                                         if before['kind'] == 'skill' else set())
    require(isinstance(before['fingerprints'], dict) and set(before['fingerprints']) == artifacts,
            'invalid-magpie-audit-baseline')
    for fingerprint in before['fingerprints'].values():
        require(isinstance(fingerprint, dict) and set(fingerprint) == AUDIT_FIELDS
                and all(type(fingerprint[k]) is int and 0 <= fingerprint[k] < 10000
                        for k in ('present', 'missing', 'unknown')) and fingerprint['unknown'] == 0
                and all(isinstance(fingerprint[k], str) and re.fullmatch(r'[0-9a-f]{64}', fingerprint[k])
                        for k in ('sha256', 'inventory_sha256')), 'invalid-magpie-audit-baseline')
    require(before['fingerprints']['library.state']['present'] == 1, 'invalid-magpie-audit-baseline')


def unique_audit_keys(items):
    obj = dict(items)
    require(len(obj) == len(items), 'duplicate-magpie-audit-field')
    return obj


class AuditParser(argparse.ArgumentParser):
    def error(self, message):
        raise DeliveryError('invalid-magpie-audit-arguments')


def audit_cli(mode, argv):
    parser = AuditParser(prog=f'{Path(__file__).name} {mode}', description='Read-only local Magpie fingerprint audit.')
    if mode == 'audit-before':
        parser.add_argument('--kind', required=True, choices=('mcp', 'skill'))
        parser.add_argument('--name', help='One skill name; required only for --kind skill')
        parser.add_argument('--agents', required=True,
                            help='Exact comma-separated Magpie writer IDs; empty for none. Not write authority or '
                                 'impact isolation: antigravity files also serve agy if installed.')
    else:
        parser.add_argument('--transaction-manifest', type=Path,
                            help='Prove passive Codex junction changes from one guarded skill update')
        parser.epilog = ('stdin JSON: {"before": <audit-before output>, "result": '
                         '{"changed": [<host ID or null>], "problems": [{"agent": <host ID or empty string>}], '
                         '"backup_reported": <optional boolean>}}. Use result:null for missing action evidence.')
    try:
        args = parser.parse_args(argv)
        if mode == 'audit-before':
            agents = args.agents.split(',') if args.agents else []
            output = magpie_audit_before(MAGPIE_STATE, args.kind, args.name, agents)
        else:
            raw = sys.stdin.buffer.read(65_537)
            require(len(raw) <= 65_536, 'magpie-audit-input-too-large')
            request = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique_audit_keys)
            require(isinstance(request, dict) and set(request) == {'before', 'result'}, 'invalid-magpie-audit-input')
            before, result = request['before'], request['result']
            validate_audit_baseline(before)
            safe_projection = (result is None or (isinstance(result, dict)
                and set(result) <= {'changed', 'problems', 'backup_reported'}
                and type(result.get('backup_reported', False)) is bool
                and isinstance(result.get('changed'), list)
                and all(host is None or isinstance(host, str) and host in SUPPORTED_AGENTS for host in result['changed'])
                and isinstance(result.get('problems'), list)
                and all(isinstance(p, dict) and set(p) == {'agent'} and isinstance(p['agent'], str)
                        and (not p['agent'] or p['agent'] in SUPPORTED_AGENTS) for p in result['problems'])))
            output = magpie_audit_after(MAGPIE_STATE, before, result if safe_projection else None,
                                        transaction_manifest=args.transaction_manifest)
            if not safe_projection:
                output.update(status='input-invalid', reason='invalid-magpie-audit-projection')
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as error:
        output = dict(schema_version=1, receipt_kind='magpie-write-audit', ok=False, status='input-invalid',
                      reason=str(error) if isinstance(error, DeliveryError) else 'invalid-magpie-audit-input')
    sys.stdout.buffer.write(json.dumps(output, ensure_ascii=True).encode('ascii') + b'\n')
    return 0 if output['ok'] else 1


def record_operation(run_directory, receipt, output, perform):
    try:
        require(run_directory.is_relative_to(EVIDENCE), 'invalid-run-directory')
        run = RunEvidence(run_directory)
        destination = run.output_path(receipt)
        require(destination.suffix == '.json', 'expected-json-receipt')
        destination.parent.mkdir(parents=True, exist_ok=True)
        with run.output_path(destination).open('x', encoding='utf-8') as stream:
            try:
                perform()
            except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError,
                    http.client.HTTPException) as error:
                output.update(status='pending', reason=str(error) if isinstance(error, DeliveryError) else type(error).__name__)
            audits = output.get('magpie_write_audits')
            if audits:
                output['magpie_write_audit_status'] = ('observed-within-scope' if all(a['ok'] for a in audits)
                                                      else 'review-required')
            json.dump(output, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
        output['receipt'] = str(destination)
    except (OSError, ValueError) as error:
        output.update(status='receipt-not-created', ok=False,
                      reason=str(error) if isinstance(error, DeliveryError) else type(error).__name__)
    sys.stdout.buffer.write(json.dumps(output, ensure_ascii=False).encode('utf-8') + b'\n')
    return 0 if output['ok'] else 1


def scoped_mcp_cli(argv):
    parser = argparse.ArgumentParser(prog=f'{Path(__file__).name} scoped-mcp',
                                     description='Set named Library MCP servers for explicitly authorized local agents.')
    parser.add_argument('--run-directory', required=True, type=Path)
    parser.add_argument('--receipt', required=True)
    parser.add_argument('--agents', required=True, help='Exact comma-separated Magpie agent IDs')
    parser.add_argument('--servers', required=True, help='Exact comma-separated Library MCP server names')
    change = parser.add_mutually_exclusive_group(required=True)
    change.add_argument('--enable', dest='enabled', action='store_true')
    change.add_argument('--disable', dest='enabled', action='store_false')
    args = parser.parse_args(argv)
    output = dict(schema_version=1, receipt_kind='magpie-mcp-delivery', ok=False,
                  enabled=args.enabled, magpie_write_audit_status='not-observed')

    def perform():
        agents, names = sorted(args.agents.split(',')), sorted(args.servers.split(','))
        require(len(set(agents)) == len(agents) and set(agents) <= SUPPORTED_AGENTS, 'unsupported-distribution-targets')
        require(len(set(names)) == len(names) and all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', name) for name in names),
                'invalid-magpie-mcp-server-names')
        magpie = Magpie()
        output.update(intended_agents=agents, servers=names, magpie_write_audits=magpie.write_audits)
        magpie.set_mcp_agents(names, agents, args.enabled)
        output.update(ok=True, status='applied')

    return record_operation(args.run_directory, args.receipt, output, perform)


DELIVERY_STAGES = {'register': 'dsh-verified', 'deliver': 'distributed', 'verify': 'verified'}


def delivery_binding(skill, agents):
    return dict(name=skill.name, intended_agents=list(agents), preset=skill.preset, cwd=str(skill.cwd),
                presets=getattr(skill, 'presets', [skill.preset]),
                expected_model_invocable=skill.model_invocable, expected_user_invocable=skill.user_invocable,
                transaction_id=skill.transaction, transaction_manifest=str(skill.manifest),
                transaction_manifest_sha256=skill.manifest_sha256, guarded_operation=skill.operation)


def status_record(path):
    require(path.is_file() and not _is_reparse(path), 'invalid-status-record')
    return json.loads(path.read_bytes().decode('utf-8-sig'), object_pairs_hook=unique_audit_keys)


def transaction_source(skill):
    manifest = status_record(skill.manifest)
    require(type(manifest['schema_version']) is int and re.fullmatch('[0-9a-f]{32}', skill.transaction)
            and re.fullmatch(r'install-\d{8}T\d{6}-' + skill.transaction, skill.manifest.parent.name)
            and Path(manifest['evidence']) == skill.manifest.parent, 'invalid-transaction-identity')
    snapshot = manifest['decision_manifest_snapshot']
    path = skill.manifest.with_name('decision-manifest.json')
    require(Path(snapshot['path']) == path and not _is_reparse(path)
            and file_hash(path) == snapshot['sha256'] and status_record(path) == manifest['decision']
            and manifest['decision']['skills'] == [skill.name], 'decision-snapshot-mismatch')
    source = manifest['decision']['source']
    local = ('repo' not in source and 'commit' not in source
             and source.get('id') in (f'local-candidate-{skill.name}', f'local-retained-{skill.name}'))
    keys = ('id', 'ref' if local else 'repo', 'upstream_path')
    require(all(isinstance(source.get(k), str) and source[k].strip() for k in keys),
            'incomplete-transaction-source')
    completed = datetime.fromisoformat(manifest['completed_at'])
    require(completed.tzinfo is not None, 'invalid-transaction-time')
    return source, completed


def individual_commit(skill, source):
    # GuardedSkill.verify has checked the seal of SOURCE.md and loaded the installer modules.
    from skill_source_record import parse_current_source_record
    record = parse_current_source_record((skill.source / 'SOURCE.md').read_text(encoding='utf-8-sig'))
    fields = record.fields
    local = 'repo' not in source
    repository = 'local candidate supplied by the user' if local else source['repo']
    if local:
        require(fields['source_type'] == 'local-candidate' and fields['ref'] == source['ref']
                and not fields.get('commit_or_revision'), 'source-record-mismatch')
    require(not record.conflicts and fields['skill'] == skill.name
            and Path(fields['guarded_transaction_evidence']) == skill.manifest.parent
            and Path(fields['decision_manifest']) == skill.manifest.with_name('decision-manifest.json')
            and fields['source_repository'] == repository and fields['upstream_path'] == source['upstream_path'],
            'source-record-mismatch')
    groups = status_record(ACTIVE / '.downloaded-skills-source-state.json')['sources']
    require(isinstance(groups, list) and all(isinstance(row['skills'], list) for row in groups), 'invalid-source-ledger')
    owners = [row for row in groups if skill.name in row['skills']]
    require(len(owners) == 1 and owners[0]['skills'].count(skill.name) == 1
            and owners[0].get('status') != 'deleted-by-user'
            and owners[0]['id'] == source['id']
            and owners[0]['repo'] == ('local candidate' if local else source['repo']),
            'active-source-mismatch')
    if local:
        require(owners[0]['type'] == 'local-candidate' and owners[0]['ref'] == source['ref']
                and owners[0]['status'] == 'installed-by-guarded-wrapper', 'active-source-mismatch')
        return None
    # A group checkpoint can predate (or postdate) a single member's installation.
    commit = source.get('commit')
    require(not commit or not fields.get('commit_or_revision') or commit == fields['commit_or_revision'],
            'source-commit-conflict')
    if commit and fields.get('commit_or_revision') == commit and re.fullmatch('[0-9a-f]{40}', commit):
        return commit
    return None


def check_write_audit(row, targets):
    audits = row.get('magpie_write_audits', []) if row['phase'] == 'verify' else row['magpie_write_audits']
    status = 'observed-within-scope' if audits else 'not-observed'
    require(isinstance(audits, list) and row['magpie_write_audit_status'] == status
            and (not audits or row['phase'] != 'verify'), 'unverified-magpie-write')
    for audit in audits:
        operations = ('skills/install', 'skills/agents') if row['phase'] == 'register' else ('skills/agents',)
        require(audit['ok'] is True and audit['status'] == status and audit['result_complete'] is True
                and audit['receipt_kind'] == 'magpie-write-audit' and audit['kind'] == 'skill'
                and audit['operation'] in operations and audit['name'] == row['name']
                and audit['intended_agents'] == list(targets) and audit['problem_count'] == 0
                and audit['unknown_reported_host_count'] == 0 and set(audit['reported_changed_hosts']) <= set(targets)
                and all(audit[key] == [] for key in ('unexpected_changed_hosts', 'unverified_reported_hosts',
                    'unreported_observed_hosts', 'unexpected_artifacts', 'unavailable_artifacts', 'problem_hosts')),
                'unverified-magpie-write')


def recorded_stages(args, run, skill, agents):
    binding = delivery_binding(skill, agents)
    stages = {}
    for phase, status in DELIVERY_STAGES.items():
        custom = getattr(args, phase + '_receipt')
        default = run.output_path(f'delivery/{skill.name}-{phase}.json')
        path = run.output_path(custom) if custom else default
        require(path.suffix == '.json' and (path == default or not default.exists()), 'ambiguous-delivery-receipt')
        if not custom and audit_stat(path) is None:
            continue
        row = status_record(path)
        require(skill.new_install or phase == 'verify', 'invalid-update-stage')
        # Legacy receipts bind one concrete preset. Never infer the others from the first.
        if 'presets' not in row and 'dsh_results' not in row:
            row.update(presets=[row['preset']], dsh_results=[row['dsh']])
        results = row['dsh_results']
        require(all(row.get(k) == v and type(row.get(k)) is type(v) for k, v in binding.items())
                and type(row['schema_version']) is int and row['schema_version'] == 1
                and row['receipt_kind'] == 'shared-skill-delivery' and row['phase'] == phase
                and row['ok'] is True and row['status'] == status and same_dsh_policy(row['dsh'], skill)
                and isinstance(results, list) and len(results) == len(skill.presets) and results[0] == row['dsh']
                and all(same_dsh_policy(r, skill, preset) for r, preset in zip(results, skill.presets)),
                'delivery-receipt-mismatch')
        targets = ('dsh',) if phase == 'register' else agents
        check_write_audit(row, targets)
        counts = row['verified_target_counts']
        require(isinstance(counts, dict) and set(counts) == set(targets)
                and all(type(n) is int and n > 0 for n in counts.values()), 'invalid-delivery-counts')
        stages[phase] = counts
    return stages


def superseding_transaction(skill, source, completed):
    """Only the current sealed provenance may identify a replacement for an old run."""
    from skill_source_record import parse_current_source_record
    path = skill.source / 'SOURCE.md'
    require(not _is_reparse(skill.source) and not _is_reparse(path), 'invalid-source-record')
    record = parse_current_source_record(path.read_text(encoding='utf-8-sig'))
    manifest = Path(record.fields['guarded_transaction_evidence']) / 'manifest.json'
    require(manifest != skill.manifest, 'guarded-payload-drift')
    active = GuardedSkill(skill.name, manifest, skill.preset, skill.cwd, skill.model_invocable, skill.user_invocable)
    latest, when = transaction_source(active)
    require(when > completed and active.transaction != skill.transaction
            and all(source.get(k) == latest.get(k) for k in ('id', 'repo', 'upstream_path')), 'replacement-unverified')
    active.verify()
    individual_commit(active, latest)
    return active.transaction


def delivery_status(args, magpie):
    require(args.run_directory.is_relative_to(EVIDENCE), 'invalid-run-directory')
    run = RunEvidence(args.run_directory)
    skill = GuardedSkill(args.name, args.transaction_manifest, args.preset, args.cwd,
                         args.model_invocable == 'yes', args.user_invocable == 'yes')
    agents = enabled_agents(args, magpie)
    source, completed = transaction_source(skill)
    stages = recorded_stages(args, run, skill, agents)
    sequence = list(DELIVERY_STAGES) if skill.new_install else ['verify']
    try:
        skill.verify()
    except DeliveryError:
        require(list(stages) == sequence and file_hash(skill.manifest) == skill.manifest_sha256,
                'guarded-payload-drift')
        new_id = superseding_transaction(skill, source, completed)
        return dict(ok=False, status='superseded', name=skill.name, transaction_id=skill.transaction,
                    active_transaction_id=new_id, completed_phases=list(stages), next_phase=None,
                    individual_commit=None, commit_source='unknown')
    commit = individual_commit(skill, source)
    selected = magpie.selected(skill)
    result = dict(name=skill.name, transaction_id=skill.transaction, guarded_operation=skill.operation,
                  intended_agents=list(agents), completed_phases=list(stages), individual_commit=None,
                  commit_source='unknown')
    next_phase = sequence[len(stages)] if len(stages) < len(sequence) else None
    if skill.new_install and ('register' not in stages or 'verify' in stages and 'deliver' not in stages):
        # An absent receipt is not proof that a writer never ran. No implicit retry.
        return dict(result, ok=False, next_phase=None,
                    status='written-without-receipt' if selected else 'missing-receipt')
    expected = ('dsh',) if next_phase == 'deliver' else agents
    if next_phase == 'deliver' and selected == agents and selected != expected:
        return dict(result, ok=False, status='written-without-receipt', next_phase=None)
    require(selected == expected, 'magpie-selection-drift')
    live = magpie.verify_delivery(skill, expected)
    require(all(live.get(agent) == count for counts in stages.values() for agent, count in counts.items()),
            'delivery-counts-changed')
    skill.verify()
    if commit:
        result.update(individual_commit=commit, commit_source='guarded-decision')
    return dict(result, ok=True, status=DELIVERY_STAGES[next(reversed(stages))] if stages else 'activated',
                next_phase=next_phase)


def main():
    if sys.argv[1:2] == ['check-menu']:
        return menu_cli(sys.argv[2:])
    if sys.argv[1:2] in (['audit-before'], ['audit-after']):
        return audit_cli(sys.argv[1], sys.argv[2:])
    if sys.argv[1:2] == ['scoped-mcp']:
        return scoped_mcp_cli(sys.argv[2:])
    inspecting = sys.argv[1:2] == ['status']
    if inspecting:
        parser = argparse.ArgumentParser(prog=f'{Path(__file__).name} status', allow_abbrev=False,
            description='Read-only recovery check for one guarded transaction and its original run receipts.',
            epilog='Only use next_phase on success. A null individual_commit never authorizes a group fallback.')
    else:
        parser = argparse.ArgumentParser(description=__doc__,
            epilog='Additional modes: status (read-only), check-menu, scoped-mcp, audit-before, audit-after (see --help).')
        parser.add_argument('mode', choices=tuple(DELIVERY_STAGES))
    parser.add_argument('--run-directory', required=True, type=Path)
    if inspecting:
        for stage in DELIVERY_STAGES:
            parser.add_argument(f'--{stage}-receipt', help=f'Default: delivery/<name>-{stage}.json')
    else:
        parser.add_argument('--receipt', required=True)
    parser.add_argument('--transaction-manifest', required=True, type=Path)
    parser.add_argument('--name', required=True)
    parser.add_argument('--preset', action='append', help='Repeat to select presets; default: all enabled skill providers')
    parser.add_argument('--cwd', required=True, type=Path)
    parser.add_argument('--model-invocable', required=True, choices=('yes', 'no'))
    parser.add_argument('--user-invocable', required=True, choices=('yes', 'no'))
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument('--agents', help='Exact comma-separated agent IDs, including dsh')
    selection.add_argument('--like', help='Already adopted Magpie skill whose host selection to reuse')
    args = parser.parse_args(sys.argv[2:] if inspecting else None)
    if inspecting:
        try:
            result = delivery_status(args, Magpie())
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, subprocess.SubprocessError) as error:
            result = dict(ok=False, status='review-required', next_phase=None, individual_commit=None,
                          commit_source='unknown', reason=str(error) if isinstance(error, DeliveryError) else 'invalid-evidence')
        output = dict(schema_version=1, receipt_kind='shared-skill-status', **result)
        sys.stdout.buffer.write(json.dumps(output, ensure_ascii=True).encode('ascii') + b'\n')
        return 0 if result['ok'] else 1
    output = {'schema_version': 1, 'receipt_kind': 'shared-skill-delivery', 'ok': False, 'phase': args.mode,
              'magpie_write_audit_status': 'not-observed'}

    def perform():
        magpie = Magpie()
        if args.mode != 'verify':
            output['magpie_write_audits'] = magpie.write_audits
        skill = GuardedSkill(args.name, args.transaction_manifest, args.preset, args.cwd,
                             args.model_invocable == 'yes', args.user_invocable == 'yes')
        require(args.mode == 'verify' or skill.new_install, 'new-guarded-install-required')
        agents = enabled_agents(args, magpie)
        output.update(delivery_binding(skill, agents))
        output.update(advance(args.mode, skill, agents, magpie, probe_dsh))

    return record_operation(args.run_directory, args.receipt, output, perform)


if __name__ == '__main__':
    raise SystemExit(main())
