"""Verify managed CodeGraph indexing and incremental sync in a disposable project."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


PWSH = 'D:/Dev/runtimes/PowerShell/current/pwsh.exe'
CHECKED = 'D:/Codex/.codex/scripts/Invoke-CheckedPowerShell.ps1'
LAUNCHER = Path('D:/agents/tooling/codegraph/current/bin/codegraph.ps1')
SCRATCH = Path('D:/agents/tmp')
OLD, NEW = 'amberfalcon', 'riverstonekeeper'
INVALID = '--invalid-lifecycle-option'


class Blocked(Exception):
    pass


def isolated_environment(work):
    # --yes with watching disabled can install hooks if Git discovers a parent worktree.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('GIT_', 'CODEGRAPH_', 'NODE_'))}
    home = work / 'profile'
    home.mkdir()
    env.update(dict.fromkeys(('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'XDG_CONFIG_HOME',
                              'XDG_CACHE_HOME', 'XDG_DATA_HOME', 'TEMP', 'TMP'), str(home)))
    env.update(GIT_CEILING_DIRECTORIES=str(work), CODEGRAPH_NO_DAEMON='1', CODEGRAPH_NO_WATCH='1',
               CODEGRAPH_NO_UPDATE_CHECK='1', CODEGRAPH_TELEMETRY='0', NO_COLOR='1')
    return env


def probe(work):
    project = work / '中文 项目'
    project.mkdir()
    source = project / 'sample.py'
    env = isolated_environment(work)

    def invoke(*args):
        # Only fixed arguments and the internally generated temporary path enter this command.
        command = '& ' + ' '.join(f"'{part}'" for part in (LAUNCHER, *args))
        result = subprocess.run([PWSH, '-NoLogo', '-NoProfile', '-NonInteractive', '-File', CHECKED,
                                 '-CommandText', command, '-TimeoutSeconds', '20', '-MaxOutputChars', '0'],
                                cwd=project, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=30, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if INVALID in args:
            if result.returncode != 1 or f"unknown option '{INVALID}'".encode() not in result.stderr:
                raise Blocked('invalid-option-not-rejected')
            return result.returncode
        if result.returncode:
            raise Blocked(f'{args[0]}-exit-{result.returncode}')
        if '--json' in args:
            return json.loads(result.stdout)

    def status(modified):
        flags = () if modified else ('--strict',)
        state = invoke('status', project, '--json', *flags)
        changes = state['pendingChanges']
        if (state['initialized'] is not True or Path(state['projectPath']) != project
                or Path(state['indexPath']) != project / '.codegraph'
                or any(not isinstance(state[k], str) or not state[k].strip() for k in ('backend', 'version'))
                or type(state['fileCount']) is not int or state['fileCount'] != 1
                or type(state['nodeCount']) is not int or state['nodeCount'] < 1
                or type(state['edgeCount']) is not int or state['edgeCount'] < 0
                or changes != {'added': 0, 'modified': modified, 'removed': 0}
                or any(type(count) is not int for count in changes.values())):
            raise Blocked('expected-pending-edit' if modified else 'invalid-index-status')
        return state

    def matches(name):
        rows = invoke('query', name, '--path', project, '--kind', 'function', '--json')
        if not isinstance(rows, list):
            raise Blocked('invalid-query-result')
        if not rows:
            return False
        node = rows[0]['node']
        if len(rows) != 1 or (node['name'], node['kind'], node['filePath']) != (name, 'function', source.name):
            raise Blocked('unexpected-query-result')
        return True

    source.write_text(f'def {OLD}():\n    return 1\n', encoding='utf-8')
    invoke('init', project, '--yes', '--local-only')
    initial = status(0)
    if not matches(OLD):
        raise Blocked('old-symbol-not-indexed')
    invalid_exit = invoke('status', project, INVALID)
    source.write_text(f'def {NEW}():\n    return 2\n', encoding='utf-8')
    pending = status(1)
    if not matches(OLD) or matches(NEW):
        raise Blocked('unexpected-auto-sync')

    invoke('sync', project, '--quiet')
    new_found, old_removed = matches(NEW), not matches(OLD)
    if not new_found or not old_removed:
        raise Blocked('new-symbol-missing' if not new_found else 'old-symbol-still-indexed')
    final = status(0)
    if initial['version'] != final['version']:
        raise Blocked('version-changed')
    return {'ok': True, 'version': final['version'], 'file_count': final['fileCount'],
            'node_count': final['nodeCount'], 'edge_count': final['edgeCount'], 'backend': final['backend'],
            'pending_before_sync': pending['pendingChanges']['modified'], 'invalid_option_exit': invalid_exit,
            'new_found': new_found, 'old_removed': old_removed}


def main():
    if len(sys.argv) != 1:
        print(json.dumps({'ok': False, 'reason': 'unexpected-arguments'}))
        return 2
    try:
        if not LAUNCHER.is_file():
            raise Blocked('managed-launcher-missing')
        # CodeGraph can fall back to a parent index if initialization failed.
        if (SCRATCH.resolve(strict=True) != SCRATCH
                or any((p / '.codegraph').exists() for p in (SCRATCH, *SCRATCH.parents))):
            raise Blocked('unsafe-scratch-root')
        with tempfile.TemporaryDirectory(dir=SCRATCH, prefix='codegraph-lifecycle-') as work:
            report = probe(Path(work))
    except Blocked as exc:
        report = {'ok': False, 'reason': str(exc)}
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError) as exc:
        report = {'ok': False, 'reason': type(exc).__name__}
    print(json.dumps(report, separators=(',', ':')))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
