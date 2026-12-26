"""Bounded daily-update navigation, worktree evidence, proxy facts and runtime recipes."""
import argparse
import collections
import csv
import datetime
import hashlib
import importlib.util
import io
import ipaddress
import json
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tomllib
import urllib.parse

BASE = pathlib.Path(__file__).resolve().parent
ROOT = BASE.parents[1]
_spec = importlib.util.spec_from_file_location('preflight_runtime', BASE / 'runtime-health.py')
runtime = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runtime)


def proxy_config(value):
    if not value:
        return dict(status='missing')
    try:
        uri = urllib.parse.urlsplit(value.strip())
        if uri.username or uri.password or uri.scheme not in {'http', 'https', 'socks5', 'socks5h'} or uri.path not in {'', '/'} or uri.query or uri.fragment:
            raise ValueError('invalid-proxy')
        host = uri.hostname
        if host != 'localhost' and not ipaddress.ip_address(host).is_loopback:
            raise ValueError('non-loopback-proxy')
        return dict(status='valid', scheme=uri.scheme, port=uri.port or (443 if uri.scheme == 'https' else 80))
    except (ValueError, TypeError):
        return dict(status='invalid')


def _is_local_listener_address(address):
    addr = ipaddress.ip_address(address)
    return addr.is_loopback or addr.is_unspecified


def proxy_summary(rows, git_proxy, user_proxy):
    git, user = proxy_config(git_proxy), proxy_config(user_proxy)
    listeners = []
    seen = set()
    for row in rows:
        try:
            if row['state'].lower() not in {'listen', 'listening'} or not _is_local_listener_address(row['address']):
                continue
            key = (row['address'], int(row['port']), int(row['pid']))
            if key in seen:
                continue
            seen.add(key)
            # Process is a process name only; never return executable paths or command lines.
            listeners.append(dict(address=key[0], port=key[1], pid=key[2], process=row.get('process', 'unknown')))
        except (ValueError, KeyError, TypeError):
            continue
    configured = git.get('port') if git == user and git.get('status') == 'valid' else None
    candidate_ports = {row['port'] for row in listeners if re.fullmatch(r'(?:verge-)?mihomo|clash(?:-meta)?', row['process'], re.I)}
    if configured in candidate_ports:
        selected = configured
    elif len(candidate_ports) == 1:
        selected = next(iter(candidate_ports))
    elif not candidate_ports and configured is not None and any(row['port'] == configured for row in listeners):
        selected = configured
    else:
        selected = None
    prioritized = sorted(
        listeners,
        key=lambda row: 0 if selected is not None and row['port'] == selected else (1 if configured is not None and row['port'] == configured else 2),
    )
    consistent = selected is not None and git == user and git.get('port') == selected
    scheme = git.get('scheme') if git.get('port') == selected else user.get('scheme') if user.get('port') == selected else 'http'
    return dict(ok=selected is not None, status='resolved' if selected is not None else 'ambiguous-or-unavailable',
                proxy=f'{scheme}://127.0.0.1:{selected}' if selected is not None else None,
                git=git, user_https=user, three_faces_consistent=consistent,
                listener_count=len(listeners), listeners=prioritized[:16], omitted_count=max(0, len(listeners)-16))


def live_proxy():
    command = r'''$ErrorActionPreference='Stop';$PSNativeCommandUseErrorActionPreference=$false;
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$rows=@(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object {$_.LocalAddress -in @('127.0.0.1','::1','0.0.0.0','::')} | ForEach-Object {
 $name='unknown';try{$name=(Get-Process -Id $_.OwningProcess -ErrorAction Stop).ProcessName}catch{}
 [pscustomobject]@{state='Listen';address=$_.LocalAddress;port=$_.LocalPort;pid=$_.OwningProcess;process=$name}
})
$git=& git config --global --get http.proxy;$code=$LASTEXITCODE
if($code -notin @(0,1)){throw 'Git proxy query failed'}
[pscustomobject]@{listeners=$rows;git=([string]$git);user=[Environment]::GetEnvironmentVariable('HTTPS_PROXY','User')} | ConvertTo-Json -Depth 5 -Compress'''
    pwsh = shutil.which('pwsh')
    if not pwsh:
        return dict(ok=False, status='unknown', reason='powershell-unavailable')
    child = runtime.run_hidden([pwsh, '-NoProfile', '-NonInteractive', '-Command', command], timeout=60)
    if child['status'] != 'exited' or child['exit_code'] != 0:
        return dict(ok=False, status='unknown', reason='proxy-observation-unavailable')
    data = json.loads(child['stdout'])
    return proxy_summary(data['listeners'], data.get('git'), data.get('user'))


def verify_proxy():
    """Reobserve once on a transient failure. Preserve both outcomes without raw output."""
    attempts = []
    pwsh = shutil.which('pwsh')
    for _ in range(2):
        observed = live_proxy()
        attempt = dict(status=observed['status'], consistent=observed.get('three_faces_consistent'),
                       listener_count=observed.get('listener_count'), exit_code=None, http_code=None)
        attempts.append(attempt)
        if not pwsh or not observed['ok']:
            continue
        endpoint = observed['proxy']
        if proxy_config(endpoint)['status'] != 'valid':
            attempt['status'] = 'invalid-endpoint'
            break
        probe = runtime.run_hidden([str(pathlib.Path(pwsh).resolve()), '-NoProfile', '-NonInteractive',
                                    '-File', 'D:/Codex/.codex/scripts/Test-LoopbackProxy.ps1',
                                    '-Proxy', endpoint], timeout=30)
        attempt.update(status=probe['status'], exit_code=probe['exit_code'])
        if probe['status'] != 'exited':
            continue
        try:
            result = json.loads(probe['stdout'].lstrip('\ufeff'))
        except ValueError:
            result = None
        if not isinstance(result, dict):
            attempt['status'] = 'invalid-probe-result'
            continue
        code = result.get('httpCode')
        attempt.update(status='unavailable', http_code=code if type(code) is int else None)
        if (probe['exit_code'] == 0 and type(result.get('exitCode')) is int and result['exitCode'] == 0
                and result.get('status') == 'available' and attempt['http_code'] == 204):
            attempt['status'] = 'available'
            return dict(ok=True, status='available', proxy=endpoint, httpCode=204, attempts=attempts,
                        three_faces_consistent=attempt['consistent'], omitted_count=0)
    return dict(ok=False, status='unavailable', proxy=None, attempts=attempts, omitted_count=0)


def module_summary(identity):
    manifest = json.loads((ROOT / 'modules/manifest.json').read_text(encoding='utf-8'))
    rows = [row for row in manifest['modules'] if row['id'] == identity]
    if len(rows) != 1:
        raise ValueError('unknown-module')
    module = rows[0]
    tests = {profile: {kind: len(files) for kind, files in selection.items()} for profile, selection in module.get('tests', {}).items()}
    return dict(ok=True, module=identity, context=module['context'], interfaces=module['interfaces'],
                depends_on=module.get('dependsOn', []), tests=tests, omitted_count=0)


def runtime_recipe(component, expected):
    mapping = {'npm': ('node', ['npm','npx']), 'npx': ('node', ['npx']),
               'node': ('node', ['node']), 'python': ('python', ['python','python3','py']),
               'git': ('git', ['git']), 'pwsh': ('pwsh', ['pwsh'])}
    owner, aliases = mapping[component]
    return [str(BASE / 'runtime-health.py'), 'shells', '--runtime', owner, '--expected-version', expected, '--aliases', *aliases]


KNOWN_AGY_SIDECAR = 'codex-ecosystem-update'
RETIRED_DSH_SCHEDULE = 'schedule-2a8292b0-5876-4d7c-a20a-080f98e18eab'
PAUSED_DSH_SCHEDULE = 'schedule-63f5fa9a-784b-4d62-8254-8f6ee9e4c770'
SUPPORTED_DSH_SCHEDULE_VERSIONS = (2, 3)
CANONICAL_PROMPT_PATH = 'D:/agents/projects/统一环境/docs/automation/daily-update-prompt.md'
KNOWN_CURSOR_TASK = 'Cursor Daily Codex Ecosystem Update'
DAILY_UPDATE_SCOPE_RE = re.compile(
    r'daily-update-prompt\.md|daily-codex-ecosystem-update|隔天更新|更新 Codex 生态组件|更新全部\s*Skills\s*及相关组件', re.I)


def is_antigravity_executor(sidecar_doc):
    if not isinstance(sidecar_doc, dict) or sidecar_doc.get('builtin') != 'schedule':
        return False
    args = sidecar_doc.get('args')
    if not isinstance(args, list) or len(args) < 5 or not all(isinstance(x, str) for x in args):
        return False
    if not args[0].strip() or 'agentapi' not in args[1:-2] or 'new-conversation' not in args[1:-1]:
        return False
    if '--' not in args[2:-1]:
        return False
    sep_idx = args.index('--')
    if sep_idx != len(args) - 2:
        return False
    prompt = args[-1]
    return bool(prompt.strip()) and '\n' not in prompt and '\r' not in prompt and CANONICAL_PROMPT_PATH in prompt


def antigravity_permissions_synced(sidecar_doc, own_state):
    perms = sidecar_doc.get('agent_permissions') if isinstance(sidecar_doc, dict) else None
    if not isinstance(perms, dict):
        return True, 0, 0
    def_ws = perms.get('workspace_uris')
    def_grants = perms.get('access_grants')
    if def_ws is None and def_grants is None:
        return True, 0, 0
    if def_ws is not None and (not isinstance(def_ws, list) or not all(isinstance(x, str) for x in def_ws)):
        return False, -1, 0
    if def_grants is not None and (not isinstance(def_grants, list) or not all(isinstance(x, str) for x in def_grants)):
        return False, 0, -1
    resolved = own_state.get('resolvedPermissions') if isinstance(own_state, dict) else None
    if not isinstance(resolved, dict):
        return False, len(def_ws or ()), len(def_grants or ())
    res_ws = resolved.get('workspaceUris') or []
    res_grants = resolved.get('accessGrants') or []
    if not isinstance(res_ws, list) or not isinstance(res_grants, list):
        return False, len(def_ws or ()), len(def_grants or ())
    missing_ws = sum(1 for item in (def_ws or ()) if item not in res_ws)
    missing_grants = sum(1 for item in (def_grants or ()) if item not in res_grants)
    return (missing_ws == 0 and missing_grants == 0), missing_ws, missing_grants


def execution_gate_summary(sidecars_dir, antigravity_config_path, dsh_schedule_path,
                           codex_db_path, codex_toml_path, cursor_task_state):
    sidecars_dir = pathlib.Path(sidecars_dir)
    sc_file = sidecars_dir / KNOWN_AGY_SIDECAR / 'sidecar.json'
    sc_exists = sc_file.is_file()
    sc_sha = hashlib.sha256(sc_file.read_bytes()).hexdigest() if sc_exists else None
    sc_doc = None
    agy_executor_valid = False
    if sc_exists:
        try:
            sc_doc = json.loads(sc_file.read_text(encoding='utf-8'))
            agy_executor_valid = is_antigravity_executor(sc_doc)
        except (OSError, ValueError):
            sc_doc = None
            agy_executor_valid = False
    cfg = json.loads(pathlib.Path(antigravity_config_path).read_text(encoding='utf-8')) if pathlib.Path(antigravity_config_path).is_file() else {}
    sc_states = cfg.get('sidecars') if isinstance(cfg, dict) and isinstance(cfg.get('sidecars'), dict) else {}
    own_state = sc_states.get(KNOWN_AGY_SIDECAR) if isinstance(sc_states.get(KNOWN_AGY_SIDECAR), dict) else {}
    agy_enabled = own_state.get('enabled') if isinstance(own_state.get('enabled'), bool) else None
    agy_perms_synced, missing_ws_count, missing_grant_count = (
        antigravity_permissions_synced(sc_doc, own_state) if agy_executor_valid else (False, 0, 0)
    )
    duplicate_agy = []
    unknown_agy = []
    if sidecars_dir.is_dir():
        for child in sorted(sidecars_dir.iterdir()):
            if not child.is_dir() or child.name == KNOWN_AGY_SIDECAR:
                continue
            cand_sc = child / 'sidecar.json'
            if not cand_sc.is_file() or not DAILY_UPDATE_SCOPE_RE.search(cand_sc.read_text(encoding='utf-8')):
                continue
            state = sc_states.get(child.name)
            enabled = state.get('enabled') if isinstance(state, dict) else None
            if enabled is True:
                duplicate_agy.append(child.name)
            elif enabled is not False:
                unknown_agy.append(child.name)
    agy_ok = (sc_exists and agy_executor_valid and agy_enabled is True
              and agy_perms_synced and not duplicate_agy and not unknown_agy)

    dsh_tasks = {}
    if pathlib.Path(dsh_schedule_path).is_file():
        dsh_doc = json.loads(pathlib.Path(dsh_schedule_path).read_text(encoding='utf-8'))
        unit = dsh_doc.get('unit') if isinstance(dsh_doc, dict) else None
        if (not isinstance(unit, dict)
                or set(unit.keys()) != {'name', 'version'}
                or unit.get('name') != 'schedule'
                or type(unit.get('version')) is not int
                or unit.get('version') not in SUPPORTED_DSH_SCHEDULE_VERSIONS):
            raise ValueError('unknown schedule format')
        tables = dsh_doc.get('tables')
        if not isinstance(tables, dict) or not isinstance(tables.get('tasks'), dict):
            raise ValueError('missing schedule tasks')
        dsh_tasks = tables['tasks']
    dsh_known_deleted = RETIRED_DSH_SCHEDULE not in dsh_tasks
    paused_entry = dsh_tasks.get(PAUSED_DSH_SCHEDULE)
    paused_task_status = str(paused_entry.get('status') or 'UNKNOWN') if isinstance(paused_entry, dict) else 'ABSENT'
    dsh_same_scope_active = 0
    dsh_unknown = 0
    for tid, entry in dsh_tasks.items():
        if not isinstance(entry, dict) or not isinstance(entry.get('record'), dict):
            dsh_unknown += 1
            continue
        blob = json.dumps(entry['record'], ensure_ascii=False)
        if tid in (RETIRED_DSH_SCHEDULE, PAUSED_DSH_SCHEDULE) or DAILY_UPDATE_SCOPE_RE.search(blob):
            if entry.get('status') == 'active':
                dsh_same_scope_active += 1
            elif entry.get('status') not in ('paused', 'ended'):
                dsh_unknown += 1
    dsh_ok = dsh_known_deleted and dsh_same_scope_active == 0 and not dsh_unknown

    codex_live_status = 'ABSENT'
    codex_other_enabled = 0
    if pathlib.Path(codex_db_path).is_file():
        con = sqlite3.connect(f'file:{pathlib.Path(codex_db_path).as_posix()}?mode=ro', uri=True)
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if 'automations' in tables:
                cols = [r[1] for r in con.execute('PRAGMA table_info(automations)').fetchall()]
                id_col = 'id' if 'id' in cols else ('automation_id' if 'automation_id' in cols else cols[0])
                status_col = 'status' if 'status' in cols else None
                for row_id, row_status in con.execute(f'SELECT {id_col}, {status_col} FROM automations' if status_col else f'SELECT {id_col}, NULL FROM automations').fetchall():
                    if row_id == 'codex':
                        codex_live_status = str(row_status or 'UNKNOWN')
                    elif str(row_status or '').upper() not in {'PAUSED', 'DELETED', 'DISABLED', ''}:
                        codex_other_enabled += 1
        finally:
            con.close()
    codex_toml_status = 'ABSENT'
    if pathlib.Path(codex_toml_path).is_file():
        toml_doc = tomllib.loads(pathlib.Path(codex_toml_path).read_text(encoding='utf-8'))
        codex_toml_status = str(toml_doc.get('status', 'UNKNOWN'))
    codex_ok = codex_live_status in {'PAUSED', 'ABSENT'} and codex_toml_status in {'PAUSED', 'ABSENT'} and codex_other_enabled == 0

    norm_cursor = str(cursor_task_state or 'UNKNOWN').strip()
    windows_enabled = 0 if norm_cursor in {'Disabled', 'ABSENT'} else 1
    windows_ok = windows_enabled == 0

    overall_ok = agy_ok and dsh_ok and codex_ok and windows_ok
    return dict(
        ok=overall_ok,
        status='unique-executor' if overall_ok else 'duplicate-daily-update',
        executor='antigravity',
        antigravity=dict(sidecar_id=KNOWN_AGY_SIDECAR, sidecar_present=sc_exists,
                         executor_valid=agy_executor_valid, enabled=agy_enabled,
                         permissions_synced=agy_perms_synced,
                         missing_workspace_count=missing_ws_count,
                         missing_grant_count=missing_grant_count,
                         sidecar_sha256=sc_sha, duplicate_enabled=duplicate_agy, unknown_same_scope=unknown_agy),
        dsh=dict(task_count=len(dsh_tasks), known_task_deleted=dsh_known_deleted,
                 paused_task_id=PAUSED_DSH_SCHEDULE, paused_task_status=paused_task_status,
                 active_same_scope_count=dsh_same_scope_active, unverified_count=dsh_unknown),
        codex_desktop=dict(live_status=codex_live_status, toml_status=codex_toml_status, other_enabled=codex_other_enabled),
        windows=dict(known_task=KNOWN_CURSOR_TASK, known_state=norm_cursor, matching_enabled=windows_enabled),
        omitted_count=0,
    )


def live_execution_gate():
    home = pathlib.Path(os.environ.get('USERPROFILE') or pathlib.Path.home())
    dsh_home = pathlib.Path(os.environ.get('DSH_HOME') or (home / '.dsh'))
    codex_home = pathlib.Path(os.environ.get('CODEX_HOME') or 'D:/Codex/.codex')
    schtasks = shutil.which('schtasks', path=os.environ.get('PATH'))
    cursor_state = 'UNKNOWN'
    if schtasks:
        child = subprocess.run([schtasks, '/query', '/tn', KNOWN_CURSOR_TASK, '/fo', 'CSV', '/nh'],
                               capture_output=True, text=True, errors='replace', timeout=30)
        if child.returncode == 0 and child.stdout.strip():
            rows = list(csv.reader(io.StringIO(child.stdout.strip())))
            if rows and len(rows[0]) >= 3:
                cursor_state = rows[0][2].strip()
        elif 'cannot find' in (child.stderr or '').lower() or '找不到' in (child.stderr or ''):
            cursor_state = 'ABSENT'
    return execution_gate_summary(
        sidecars_dir=home / '.gemini/config/sidecars',
        antigravity_config_path=home / '.gemini/config/config.json',
        dsh_schedule_path=dsh_home / 'storages/schedule.json',
        codex_db_path=codex_home / 'sqlite/codex.db',
        codex_toml_path=codex_home / 'automations/codex/automation.toml',
        cursor_task_state=cursor_state,
    )


def worktree_summary(repo, run_directory, started_at):
    evidence_spec = importlib.util.spec_from_file_location('daily_evidence', BASE / 'evidence_io.py')
    evidence_module = importlib.util.module_from_spec(evidence_spec)
    evidence_spec.loader.exec_module(evidence_module)
    evidence = evidence_module.RunEvidence(run_directory)
    # PowerShell opens a redirection target before this process starts. Avoid
    # leaving half of the create-only pair when the summary already exists.
    if any(evidence.output_path(name).exists() for name in
           ('skills-worktree.json', 'skills-worktree.porcelain.z')):
        raise FileExistsError('worktree-output-exists')
    started = datetime.datetime.fromisoformat(started_at)
    if started.tzinfo is None:
        raise ValueError('need-time-offset')

    def git(*args):
        return subprocess.check_output(['git', '--no-optional-locks', '-C', str(repo), *args],
                                       stderr=subprocess.PIPE, timeout=30)

    reported_root = git('rev-parse', '--show-toplevel').decode('utf-8').rstrip('\r\n')
    if not pathlib.Path(repo).is_absolute() or pathlib.Path(reported_root).resolve() != pathlib.Path(repo).resolve():
        raise ValueError('expected-repository-root')
    head, timestamp = git('log', '-1', '--format=%H%n%cI').decode('ascii').splitlines()
    age = started - datetime.datetime.fromisoformat(timestamp)
    if git('rev-parse', 'HEAD').decode('ascii').strip() != head:
        raise ValueError('head-drift')
    raw = git('status', '--porcelain=v1', '-z', '--untracked-files=all')
    if git('rev-parse', 'HEAD').decode('ascii').strip() != head:
        raise ValueError('head-drift')
    records = raw.decode('utf-8').split('\0')
    if records.pop() != '':
        raise ValueError('truncated-porcelain')
    counts = collections.Counter()
    sample = []
    paths = iter(records)
    for record in paths:
        status, path = record[:2], record[3:]
        if record[2:3] != ' ' or not path or not re.fullmatch(r'[ MADRCUT?]{2}', status):
            raise ValueError('invalid-porcelain')
        row = dict(status=status, path=path)
        if 'R' in status or 'C' in status:
            original = next(paths, '')
            if not original:
                raise ValueError('truncated-rename')
            row['from'] = original
        counts[status] += 1
        if len(sample) < 8:
            sample.append(row)
    total = sum(counts.values())
    target = evidence.output_path('skills-worktree.porcelain.z')
    with target.open('xb') as stream:
        stream.write(raw)
    return dict(ok=True, head=head, last_commit_at=timestamp, started_at=started_at,
                latest_commit_age_seconds=int(age.total_seconds()), dirty=bool(total),
                dirty_age_gate_failed=bool(total and age > datetime.timedelta(days=1)),
                counts=dict(counts), total=total, sample=sample, omitted_count=total - len(sample),
                status_evidence=target.name, status_sha256=hashlib.sha256(raw).hexdigest())


def bounded_json(result, budget):
    if not 512 <= budget <= 6000:
        raise ValueError('budget-outside-512-6000')
    def encode():
        return json.dumps(result, ensure_ascii=False, separators=(',', ':'))
    text = encode()
    for key in ('listeners', 'interfaces', 'sample'):
        while len(text.encode('utf-8')) + 1 > budget and result.get(key):
            result[key].pop()
            result['omitted_count'] = result.get('omitted_count', 0) + 1
            text = encode()
    if len(text.encode('utf-8')) + 1 > budget:
        return json.dumps(dict(ok=False, status='budget-too-small', omitted_count=1))
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--max-bytes', type=int, default=6000)
    modes = parser.add_subparsers(dest='mode', required=True)
    modes.add_parser('proxy').add_argument('--verify', action='store_true',
                                           help='Also require a managed HTTP 204 probe, with one fresh retry.')
    modes.add_parser('execution-gate')
    worktree = modes.add_parser('worktree', description=(
        'Creates skills-worktree.json and skills-worktree.porcelain.z. '
        'Do not redirect stdout to either file.'))
    worktree.add_argument('--repo', required=True, type=pathlib.Path)
    worktree.add_argument('--run-directory', required=True, type=pathlib.Path)
    worktree.add_argument('--started-at', required=True)
    module = modes.add_parser('module')
    module.add_argument('--id', required=True)
    recipe = modes.add_parser('runtime-command')
    recipe.add_argument('--component', required=True, choices=('npm','npx','node','python','git','pwsh'))
    recipe.add_argument('--expected-version', required=True)
    args = parser.parse_args()
    try:
        if args.mode == 'proxy':
            result = verify_proxy() if args.verify else live_proxy()
        elif args.mode == 'execution-gate':
            result = live_execution_gate()
        elif args.mode == 'module':
            result = module_summary(args.id)
        elif args.mode == 'worktree':
            result = worktree_summary(args.repo, args.run_directory, args.started_at)
        else:
            result = dict(ok=True, argv=runtime_recipe(args.component, args.expected_version))
        output = bounded_json(result, args.max_bytes)
        if args.mode == 'worktree':
            evidence_spec = importlib.util.spec_from_file_location('daily_evidence', BASE / 'evidence_io.py')
            evidence_module = importlib.util.module_from_spec(evidence_spec)
            evidence_spec.loader.exec_module(evidence_module)
            evidence_module.RunEvidence(args.run_directory).write_text_new('skills-worktree.json', output + '\n')
        sys.stdout.buffer.write(output.encode('utf-8') + b'\n')
        return 0 if json.loads(output)['ok'] else 1
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        if args.mode == 'worktree' and (isinstance(error, FileExistsError) or str(error) == 'evidence-already-exists'):
            sys.stdout.buffer.write(b'{"ok":false,"status":"blocked","reason":"worktree-output-exists",'
                                    b'"hint":"Do not redirect stdout to the two worktree files. Check existing evidence."}\n')
            return 1
        fixed_reason = {
            'unknown schedule format': 'unknown-schedule-format',
            'missing schedule tasks': 'missing-schedule-tasks',
        }.get(str(error), 'summary-unavailable') if args.mode == 'execution-gate' else 'summary-unavailable'
        payload = json.dumps(dict(ok=False, status='unknown', reason=fixed_reason), separators=(',', ':')).encode('utf-8')
        sys.stdout.buffer.write(payload + b'\n')
        return 1

if __name__ == '__main__':
    raise SystemExit(main())
