"""Read-only inventory of trusted local Git workspaces. No fetch or index refresh."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess


class ProbeError(Exception):
    pass


def git(root, *args, allowed=(0,)):
    env = {key: val for key, val in os.environ.items() if not key.upper().startswith('GIT_')}
    env.update(GIT_OPTIONAL_LOCKS='0', GIT_NO_LAZY_FETCH='1', GIT_TERMINAL_PROMPT='0', LC_ALL='C')
    try:
        result = subprocess.run(
            ['git', '-c', 'core.fsmonitor=false', '-c', 'core.quotePath=false', *args],
            cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=90, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProbeError(args[0]) from exc
    if result.returncode not in allowed:
        raise ProbeError(args[0])
    return result.stdout, result.returncode


def fetch_remotes(root):
    lines = git(root, 'remote', '-v')[0].decode('utf-8', 'replace').splitlines()
    entries = []
    for line in lines:
        if line.endswith(' (push)'):
            continue
        name, sep, url = line.removesuffix(' (fetch)').partition('\t')
        if not sep or not line.endswith(' (fetch)'):
            raise ProbeError('remote-format')
        # An unknown scheme or foreign host counts, but its URL never leaves the probe.
        match = re.fullmatch(r'(?i)(?:(?:https?|ssh|git)://(?:[^/@]+@)?github\.com(?::\d+)?/|(?:git@)?github\.com:)([\w.-]+/[\w.-]+)/?', url)
        entries.append([name, match[1].removesuffix('.git') if match else None])
    return entries


def snapshot(root):
    status = git(root, 'status', '--porcelain=v1', '-uall', '--no-renames', '-z')[0]
    head = git(root, 'rev-parse', '--verify', '-q', 'HEAD', allowed=(0, 1))[0].strip().decode()
    branch = git(root, 'symbolic-ref', '-q', 'HEAD', allowed=(0, 1))[0].strip().decode()
    digest = sha256(status)
    if status:
        digest.update(git(root, 'ls-files', '--stage', '-z')[0])
        for record in status.rstrip(b'\0').split(b'\0'):
            if record[1:2] in (b' ', b'D'):
                continue
            path = root / os.fsdecode(record[3:])
            if path.is_symlink():
                digest.update(os.fsencode(os.readlink(path)))
            elif path.is_file():
                content = sha256()
                with path.open('rb') as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                        content.update(chunk)
                digest.update(content.digest())
            elif not path.is_dir():
                raise ProbeError('changed-path-unavailable')
    return (head, branch, digest.hexdigest()), status


def inspect(root):
    row = dict(root=root.as_posix(), state='unknown', fetch=[])
    links = []
    try:
        marker = root / '.git'
        if marker.is_symlink() or marker.is_junction():
            raise ProbeError('linked-marker')
        if not marker.exists():
            raise ProbeError('missing-marker')
        row['marker'] = 'file' if marker.is_file() else 'dir'
        row['fetch'] = fetch_remotes(root)
        top = git(root, 'rev-parse', '--show-toplevel')[0].decode().rstrip('\r\n')
        if Path(top).resolve(strict=True) != root:
            raise ProbeError('different-root')
        common = git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir')[0]
        row['common'] = Path(common.decode().rstrip('\r\n')).resolve(strict=True).as_posix()
        listed = git(root, 'worktree', 'list', '--porcelain', '-z')[0]
        links = [Path(os.fsdecode(field[9:])) for field in listed.split(b'\0') if field.startswith(b'worktree ')]
        first = snapshot(root)
        for name, flags in [('unstaged', []), ('staged', ['--cached'])]:
            _, row[name] = git(root, 'diff', *flags, '--exit-code', '--quiet', '--no-ext-diff',
                               '--no-textconv', allowed=(0, 1))
        if first != snapshot(root) or row['fetch'] != fetch_remotes(root):
            row['state'] = 'drift'
        else:
            (row['head'], row['branch'], row['fingerprint']), status = first
            row['changes'] = status.count(b'\0')
            row['state'] = 'dirty' if status or row['staged'] or row['unstaged'] else 'clean'
    except (ProbeError, OSError, UnicodeError) as exc:
        row['error'] = str(exc) if isinstance(exc, ProbeError) else type(exc).__name__
    return row, links


def scan(roots, jobs=4):
    pending, visited, trees, issues = set(), set(), [], []

    def inaccessible(exc):
        issues.append(dict(root=str(exc.filename), error=type(exc).__name__))

    for base in roots:
        base = Path(base).absolute()
        if not base.is_dir() or '.git' in base.parts or base.is_symlink() or base.is_junction():
            issues.append(dict(root=base.as_posix(), error='invalid-root'))
            continue
        for directory, dirs, files in os.walk(base, onerror=inaccessible):
            if '.git' in dirs or '.git' in files:
                pending.add(Path(directory).resolve())
            dirs[:] = [d for d in dirs if d != '.git' and not (Path(directory) / d).is_junction()]
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        while pending:
            batch = sorted(pending)
            visited.update(batch)
            pending.clear()
            for row, links in pool.map(inspect, batch):
                if 'common' in row:
                    trees.append(row)
                else:
                    issues.append(row)
                for path in links:
                    # Some Git versions list a submodule's administrative directory.
                    if '.git' in path.parts:
                        continue
                    if not path.is_absolute() or path.is_symlink() or path.is_junction():
                        issues.append(dict(root=path.as_posix(), error='invalid-link'))
                    elif path.resolve() not in visited:
                        pending.add(path.resolve())
    counts = {s: sum(row['state'] == s for row in trees) for s in ('clean', 'dirty', 'drift', 'unknown')}
    counts.update(worktrees=len(trees), repositories=len({row['common'] for row in trees}),
                  fetch=sum(len(row['fetch']) for row in trees), issues=len(issues))
    return dict(counts=counts, trees=sorted(trees, key=lambda r: r['root']), issues=issues,
                complete=bool(trees) and not (issues or counts['unknown'] or counts['drift']))


def compare(before, after):
    old, new = ({row['root']: row for row in data['trees']} for data in (before, after))
    return dict(added=sorted(new.keys() - old.keys()), missing=sorted(old.keys() - new.keys()),
                changed=sorted(path for path in old.keys() & new.keys() if old[path] != new[path]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('roots', nargs='+', type=Path, help='Explicit trusted search roots, including registered worktrees')
    parser.add_argument('--jobs', type=int, choices=range(1, 9), default=4)
    parser.add_argument('--details', action='store_true', help='Include local paths and sanitized fetch records')
    parser.add_argument('--compare', type=Path, help='Compare with an earlier --details JSON')
    args = parser.parse_args()
    report = scan(args.roots, args.jobs)
    result = report if args.details else {k: report[k] for k in ('counts', 'complete')}
    if args.compare:
        delta = compare(json.loads(args.compare.read_text(encoding='utf-8-sig')), report)
        result['delta'] = delta if args.details else {k: len(paths) for k, paths in delta.items()}
    print(json.dumps(result, ensure_ascii=True, separators=(',', ':')))
    return 0 if report['complete'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
