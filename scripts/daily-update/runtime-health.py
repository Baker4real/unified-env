"""Managed, hidden pre/post-update probes. Does not install any runtime."""
import argparse
import datetime
import json
import ntpath
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import time

ALIASES = {'python': ('python', 'python3', 'py'), 'node': ('node', 'npm', 'npx'),
           'git': ('git',), 'pwsh': ('pwsh',)}
PROJECT = pathlib.Path(__file__).resolve().parents[2]
MAGPIE_VERSION = r'\.'.join([r'(?:0|[1-9][0-9]{0,9})'] * 3)
MAGPIE_ASSET = 'magpie-windows-amd64.exe'
MAGPIE_CHECK = re.compile(
    rf'\u2713 magpie (?P<current>{MAGPIE_VERSION}) is up to date on the (?P<channel>daily|every) '
    rf'channel \((?P=channel) is (?P<target>{MAGPIE_VERSION})\)')
MAGPIE_CHECK_EVERY_LATEST = re.compile(rf'\u2713 magpie (?P<current>{MAGPIE_VERSION}) is the latest')


def fresh_environment():
    """Use current machine/user PATH, not the long-lived agent's inherited PATH."""
    env = os.environ.copy()
    if os.name == 'nt':
        import winreg
        values = []
        for hive, key in ((winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'),
                          (winreg.HKEY_CURRENT_USER, 'Environment')):
            with winreg.OpenKey(hive, key) as handle:
                try:
                    values.append(os.path.expandvars(winreg.QueryValueEx(handle, 'Path')[0]))
                except FileNotFoundError:
                    pass
        if not values:
            raise ValueError('live-path-unavailable')
        env['PATH'] = os.pathsep.join(values)
    return env


def run_hidden(argv, timeout=30, env=None, cwd=None):
    """Own only this synchronous child; do not discover or stop unrelated processes."""
    try:
        result = subprocess.run(argv, cwd=cwd or PROJECT, env=env, capture_output=True,
                                text=True, encoding='utf-8', errors='replace', timeout=timeout,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        return {'status': 'exited', 'exit_code': result.returncode,
                'stdout': result.stdout, 'stderr': result.stderr}
    except subprocess.TimeoutExpired:
        return {'status': 'timeout', 'exit_code': None, 'stdout': '', 'stderr': ''}
    except OSError:
        return {'status': 'launch-failed', 'exit_code': None, 'stdout': '', 'stderr': ''}


def shell_command(shell, executable, alias):
    if alias not in {name for names in ALIASES.values() for name in names}:
        raise ValueError('unsupported-runtime-alias')
    if shell == 'cmd':
        return [ntpath.normpath(executable), '/d', '/c', f'{alias} --version']
    if shell == 'powershell':
        return [executable, '-NoLogo', '-NoProfile', '-NonInteractive', '-Command',
                f"$ErrorActionPreference='Stop'; {alias} --version; exit $LASTEXITCODE"]
    if shell == 'bash':
        return [executable, '--noprofile', '--norc', '-c', f'{alias} --version']
    raise ValueError('unsupported-shell')


def observed_version(alias, output):
    patterns = {
        'python': r'Python (\d+\.\d+\.\d+)', 'python3': r'Python (\d+\.\d+\.\d+)',
        'py': r'Python (\d+\.\d+\.\d+)', 'node': r'v(\d+\.\d+\.\d+)',
        'npm': r'(\d+\.\d+\.\d+)', 'npx': r'(\d+\.\d+\.\d+)',
        'git': r'git version (\d+\.\d+\.\d+(?:\.windows\.\d+)?)',
        'pwsh': r'PowerShell (\d+\.\d+\.\d+)',
    }
    match = re.fullmatch(patterns[alias], output.strip())
    return match[1] if match else None


def normalize_expected_version(alias, expected):
    if alias == 'node' and isinstance(expected, str) and re.fullmatch(r'v\d+\.\d+\.\d+', expected):
        return expected[1:]
    return expected


def version_matches(alias, output, expected):
    return observed_version(alias, output) == normalize_expected_version(alias, expected)


def parse_evidence_json(text):
    def unique_object(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError('duplicate-evidence-field')
        return value

    def reject_constant(_):
        raise ValueError('non-json-constant')

    try:
        return json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant)
    except RecursionError as error:
        raise ValueError('evidence-too-deep') from error


def read_magpie_evidence(path):
    if (not path.is_absolute() or '..' in path.parts
            or os.name == 'nt' and (path.drive.upper() != 'D:' or ':' in str(path)[2:])):
        raise ValueError('invalid-evidence-path')
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        kind = stat.S_ISREG if part == path else stat.S_ISDIR
        if not kind(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError('nonordinary-evidence-path')
    with path.open('rb') as stream:
        raw = stream.read(65_537)
    if len(raw) > 65_536:
        raise ValueError('evidence-too-large')
    value = parse_evidence_json(raw.decode('utf-8-sig'))
    if not isinstance(value, dict):
        raise ValueError('expected-evidence-object')
    return value


def check_magpie(evidence):
    """Compare one offline observation with its own official release, never today's latest."""
    result = {'schema_version': 1, 'ok': False, 'status': 'unknown'}
    if not isinstance(evidence, dict):
        return result
    exits = (evidence.get('update_exit'), evidence.get('check_exit'))
    if any(type(code) is int and code != 0 for code in exits):
        return result | {'status': 'failed'}
    if any(type(code) is not int for code in exits):
        return result

    try:
        channel, official = evidence['channel'], evidence['official']
        if channel not in ('daily', 'every') or official['channel'] != channel:
            return result
        target = official['version']
        if not re.fullmatch(MAGPIE_VERSION, target):
            return result
        result.update(channel=channel, target_version=target)
        check = MAGPIE_CHECK.fullmatch(evidence['check'])
        if check:
            if check['channel'] != channel:
                return result
            result['recheck_target_version'] = check['target']
            if check['target'] != target or check['current'] != target:
                return result
        else:
            latest_match = MAGPIE_CHECK_EVERY_LATEST.fullmatch(evidence['check']) if channel == 'every' else None
            if not latest_match:
                return result
            result['recheck_target_version'] = latest_match['current']
            if latest_match['current'] != target:
                return result

        timestamp = evidence['checked_at']
        if not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,7})?(?:Z|[+-]\d\d:[0-5]\d)', timestamp):
            return result
        datetime.datetime.fromisoformat(timestamp)
        if not all(re.fullmatch('magpie ' + MAGPIE_VERSION, evidence[k]) for k in ('old_version', 'version')):
            return result
        if not re.fullmatch(MAGPIE_VERSION, evidence['running_version']):
            return result
        asset = official['assets'][MAGPIE_ASSET]
        for record in (asset, evidence):
            if (type(record['size']) is not int or record['size'] <= 0
                    or not re.fullmatch('[0-9a-fA-F]{64}', record['sha256'])):
                return result
    except (KeyError, TypeError, ValueError):
        return result

    def parts(version):
        return tuple(map(int, version.split('.')))

    before = parts(evidence['old_version'].removeprefix('magpie '))
    running, expected = parts(evidence['running_version']), parts(target)
    if evidence['version'] != 'magpie ' + target:
        result['status'] = 'target-not-reached'
    elif evidence['size'] != asset['size'] or evidence['sha256'].lower() != asset['sha256'].lower():
        result['status'] = 'asset-mismatch'
    elif before > expected or running > expected:
        return result
    elif running < expected:
        result['status'] = 'pending-restart'
    elif before == expected:
        result['status'] = 'up-to-date'
    else:
        result['status'] = 'updated'
    result['ok'] = result['status'] in ('up-to-date', 'updated')
    return result


MCP_QUERIES = {'serena': 'find_file', 'codegraph': 'codegraph_explore'}
MCP_ERRORS = (
    'launch-failed', 'timeout', 'initialize-failed', 'list-failed', 'query-failed',
    'codegraph-magpie-failed', 'codegraph-command-mismatch', 'codegraph-args-mismatch',
    'codegraph-telemetry-mismatch', 'codegraph-daemon-mismatch', 'codegraph-env-mismatch',
    'codegraph-pin-invalid', 'codegraph-package-mismatch', 'codegraph-cli-failed',
    'codegraph-cli-mismatch', 'codegraph-server-mismatch',
)


def validate_mcp_rows(rows, *, query=False):
    if not isinstance(rows, list) or len(rows) != 2 or any(not isinstance(r, dict) for r in rows):
        return {'ok': False, 'reason': 'protocol-result-count'}
    if any(not isinstance(r.get('name'), str) for r in rows) or {r['name'] for r in rows} != MCP_QUERIES.keys():
        return {'ok': False, 'reason': 'protocol-server-identity'}
    result = {'ok': True, 'servers': []}
    for row in rows:
        if 'error' in row or row.get('ok', True) is not True:
            reason = row.get('error')
            if reason not in MCP_ERRORS:
                reason = 'protocol-result-failed'
            return {'ok': False, 'reason': reason, 'server': row['name']}
        initialize, listed = row.get('initialize'), row.get('toolsList')
        if not isinstance(initialize, dict) or not isinstance(listed, dict):
            return {'ok': False, 'reason': 'protocol-result-missing'}
        info = initialize.get('serverInfo')
        if (not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', str(initialize.get('protocol', '')))
                or not isinstance(info, dict)
                or not all(isinstance(info.get(key), str) and info[key].strip() for key in ('name', 'version'))
                or info['name'].lower() != row['name']):
            return {'ok': False, 'reason': 'initialize-result-incomplete'}
        count = listed.get('count')
        if initialize.get('ok') is not True or listed.get('ok') is not True or type(count) is not int or count <= 0:
            return {'ok': False, 'reason': 'protocol-result-failed'}
        server = {'name': row['name'], 'tools': count}
        if query:
            hit = row.get('query')
            if (not isinstance(hit, dict) or hit.get('ok') is not True
                    or 'error' in hit or hit.get('method') != MCP_QUERIES[row['name']]):
                return {'ok': False, 'reason': 'query-failed', 'server': row['name']}
            server['query'] = hit['method']
            if row['name'] == 'codegraph':
                facts = row.get('runtime')
                if not isinstance(facts, dict) or facts.get('magpie_ok') is not True:
                    return {'ok': False, 'reason': 'codegraph-evidence-missing', 'server': 'codegraph'}
                pin = facts.get('pinned_version')
                if (not isinstance(pin, str) or not re.fullmatch(MAGPIE_VERSION, pin)
                        or pin != facts.get('package_version') or pin != facts.get('cli_version')
                        or pin != info['version']):
                    return {'ok': False, 'reason': 'codegraph-version-mismatch', 'server': 'codegraph'}
                result['codegraph'] = {'ok': True, 'magpie_ok': True, 'expected_version': pin,
                                       'pinned_version': pin, 'package_version': facts['package_version'],
                                       'cli_version': facts['cli_version'], 'server_version': info['version']}
        result['servers'].append(server)
    return result


def read_mcp_result(path, started_ns, *, query=False):
    try:
        if path.stat().st_mtime_ns < started_ns:
            return {'ok': False, 'reason': 'stale-result'}
        # The Node child writes two JSONL records, not a single JSON document.
        rows = [parse_evidence_json(line) for line in path.read_text(encoding='utf-8-sig').splitlines() if line.strip()]
        return validate_mcp_rows(rows, query=query)
    except (OSError, ValueError):
        return {'ok': False, 'reason': 'missing-or-invalid-result'}


def check_shells(runtime, expected, aliases=None):
    env = fresh_environment()
    aliases = aliases if aliases is not None else (('node',) if runtime == 'node' else ALIASES[runtime])
    if not aliases or any(alias not in ALIASES[runtime] for alias in aliases):
        raise ValueError('alias-outside-runtime')
    # npm's own version is independent of Node's version: callers must probe it separately.
    if runtime == 'node' and any(alias in ('npm', 'npx') for alias in aliases) and 'node' in aliases:
        raise ValueError('node-and-npm-require-separate-expected-versions')
    if runtime == 'node' and tuple(aliases) == ('node',):
        expected = normalize_expected_version('node', expected)
    git = shutil.which('git', path=env['PATH'])
    bash = pathlib.Path(git).resolve().parent.parent / 'bin/bash.exe' if git else None
    shells = {'powershell': shutil.which('pwsh', path=env['PATH']),
              'cmd': os.environ.get('COMSPEC', r'C:\Windows\System32\cmd.exe'),
              'bash': str(bash) if bash and bash.is_file() else None}
    records = []
    for name, executable in shells.items():
        for alias in aliases:
            if not executable:
                records.append({'shell': name, 'alias': alias, 'ok': False, 'status': 'shell-unavailable'})
                continue
            child = run_hidden(shell_command(name, executable, alias), env=env)
            records.append({'shell': name, 'alias': alias, 'status': child['status'],
                            'exit_code': child['exit_code'], 'observed_version': observed_version(alias, child['stdout']),
                            'ok': child['exit_code'] == 0 and version_matches(alias, child['stdout'], expected)})
    return {'schema_version': 1, 'runtime': runtime, 'expected_version': expected,
            'ok': all(r['ok'] for r in records), 'checks': records,
            'phase': 'read-only-shell-validation', 'observed_at': datetime.datetime.now().astimezone().isoformat()}


def check_mcp(out_dir, *, query=False, expected_codegraph_version=None):
    if expected_codegraph_version is not None and (not query or not re.fullmatch(MAGPIE_VERSION, expected_codegraph_version)):
        raise ValueError('invalid-codegraph-target')
    out_dir.mkdir(parents=True, exist_ok=True)
    result_file = out_dir / 'mcp-smoke-result.json'
    health_file = out_dir / 'mcp-health.json'
    if result_file.exists() or health_file.exists():
        raise ValueError('use-new-mcp-evidence-directory')
    env = fresh_environment()
    node = shutil.which('node', path=env['PATH'])
    if not node:
        raise ValueError('node-unavailable')
    started = time.time_ns()
    argv = [node, str(pathlib.Path(__file__).with_name('mcp-smoke.cjs')), str(out_dir)]
    if query:
        argv.append('--query')
    child = run_hidden(argv, timeout=220, env=env)
    protocol = read_mcp_result(result_file, started, query=query)
    codegraph = protocol.pop('codegraph', {'ok': False})
    if protocol['ok'] and expected_codegraph_version is not None:
        codegraph['expected_version'] = expected_codegraph_version
        if codegraph['pinned_version'] != expected_codegraph_version:
            codegraph['ok'] = False
            protocol.update(ok=False, reason='codegraph-target-mismatch', server='codegraph')
    result = {'schema_version': 1, 'ok': child['status'] == 'exited' and child['exit_code'] == 0 and protocol['ok'],
              'process_status': child['status'], 'exit_code': child['exit_code'], 'protocol': protocol}
    if query:
        result['query_ok'] = result['ok']
        result['codegraph'] = codegraph
    with health_file.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, indent=2)
        stream.write('\n')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='mode', required=True)
    shells = commands.add_parser('shells', help='Run before mutation at current version, then after at target version')
    shells.add_argument('--runtime', choices=ALIASES, required=True)
    shells.add_argument('--expected-version', required=True)
    shells.add_argument('--aliases', nargs='+')
    shells.add_argument('--output', type=pathlib.Path)
    mcp = commands.add_parser('mcp', help='Require a fresh managed MCP smoke result, not only exit 0')
    mcp.add_argument('--out-dir', type=pathlib.Path, required=True)
    mcp.add_argument('--query', action='store_true', help='Also require Serena file and CodeGraph symbol hits in this repository')
    mcp.add_argument('--expected-codegraph-version', help='With --query, also require this exact X.Y.Z release')
    magpie = commands.add_parser('magpie', help='Validate a Magpie channel observation offline')
    magpie.add_argument('--evidence', type=pathlib.Path, required=True)
    args = parser.parse_args()
    try:
        if args.mode == 'shells':
            result = check_shells(args.runtime, args.expected_version, args.aliases)
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
        elif args.mode == 'magpie':
            result = check_magpie(read_magpie_evidence(args.evidence))
        else:
            result = check_mcp(args.out_dir, query=args.query, expected_codegraph_version=args.expected_codegraph_version)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result['ok'] else 1
    except (ValueError, OSError) as error:
        print(json.dumps({'ok': False, 'status': 'invalid-input', 'error_type': type(error).__name__}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
