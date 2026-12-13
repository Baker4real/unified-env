"""Read-only inventory of selected skills. Coverage is scoped, never deletion authority."""
import argparse
import json
from ntpath import isreserved
from pathlib import Path
import re
import stat
import sys

import yaml

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'modules/skill-supply-chain/implementation'))
from install_skill_guarded_base import SAFE_SKILL_NAME, InstallError, ensure_no_reparse_ancestors
from install_skill_guarded_payload import UniqueSafeLoader
from skill_source_record import parse_current_source_record


TRANSACTION = re.compile(r'install-[0-9]{8}T[0-9]{6}-[a-f0-9]{32}')
FIELD = 'guarded_transaction_evidence'


def local(path):
    return (path.is_absolute() and len(path.parts) > 1 and not path.drive.startswith('\\')
            and '..' not in path.parts and not isreserved(path))


def scoped(path, evidence):
    return local(path) and evidence in path.parents


def text(path):
    ensure_no_reparse_ancestors(path, label='inventory')
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError('not-file')
    with path.open('rb') as stream:
        data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError('too-large')
    return '\n'.join(data.decode('utf-8-sig').splitlines())


def skill_name(folder):
    lines = text(folder / 'SKILL.md').splitlines()
    if not lines or lines[0] != '---':
        raise ValueError('frontmatter')
    end = next((i for i, line in enumerate(lines[1:], 1) if line in ('---', '...')), None)
    if not end:
        raise ValueError('frontmatter')
    fields = yaml.load('\n'.join(lines[1:end]), Loader=UniqueSafeLoader)
    if not isinstance(fields, dict) or not isinstance(fields.get('name'), str):
        raise ValueError('name')
    return fields['name']


def read_source(folder, issues):
    try:
        return text(folder / 'SOURCE.md')
    except FileNotFoundError:
        reason = 'source-missing'
    except (InstallError, OSError, ValueError):
        reason = 'source-unreadable'
    issues.append(dict(path=str(folder), reason=reason))
    return None


def transactions(source, name, evidence, issues):
    for index, part in enumerate(re.split(r'(?m)^[ \t]*---[ \t]*$', source), 1):
        record = parse_current_source_record(part)
        root = Path(record.fields.get(FIELD, ''))
        if record.fields.get('skill') != name:
            reason = 'source-mismatch'
        elif not record.values_for(FIELD):
            reason = 'missing-evidence'
        elif (not scoped(root, evidence) or not TRANSACTION.fullmatch(root.name)
              or not re.search(r'(?m)^Guarded transaction evidence:', part)
              or re.search(r'(?m)^\s*(?:```|~~~)', part)):
            reason = 'invalid-record'
        else:
            yield root
            continue
        issues.append(dict(name=name, record=index, reason=reason))


def unique_fields(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError('duplicate-key')
    return dict(pairs)


def first_install(root, name, active):
    """A missing directory is expected only for a proven initial install."""
    path = root / 'backups/active-skills' / name
    try:
        path.lstat()
        return False  # An empty or damaged backup still needs investigation.
    except FileNotFoundError:
        pass
    except OSError:
        return False
    try:
        tx = json.loads(text(root / 'manifest.json'), object_pairs_hook=unique_fields)
        if not isinstance(tx, dict) or not isinstance(tx.get('decision'), dict):
            return False
        records = tx.get('directory_records')
        if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict):
            return False
        row = records[0]
        return (tx.get('schema_version') == 1 and tx.get('status') == 'succeeded'
                and tx.get('transaction_id') == root.name.rsplit('-', 1)[1]
                and tx['decision'].get('decision') == 'install' and tx.get('targets') == [name]
                and tx.get('target_scope') == 'active' and tx.get('active_root') == str(active)
                and row.get('name') == name and row.get('active') == str(active / name)
                and row.get('backup') == str(path) and row.get('activated') is True
                and row.get('had_existing') is False and row.get('backup_moved') is False
                and 'backup_seal' in row and row['backup_seal'] is None)
    except (InstallError, OSError, ValueError, RecursionError):
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--name', action='append', required=True)
    parser.add_argument('--active-root', type=Path, default=Path('D:/agents/skills-manager/skills'))
    parser.add_argument('--evidence-root', type=Path, default=Path('D:/agents/run-evidence'))
    parser.add_argument('--transaction', type=Path, action='append', default=[],
                        help='Verified historical transaction directory; probe backups/active-skills/<name> only')
    parser.add_argument('--snapshot', type=Path, action='append', default=[],
                        help='Exact verified directory containing SKILL.md (e.g. candidate); never recursive')
    parser.add_argument('--limit', type=int, default=20, help='Rows per list (default 20); totals cover all probes')
    args = parser.parse_args()
    if args.limit < 0:
        parser.error('limit must be non-negative')
    if not local(args.active_root) or not local(args.evidence_root) or any(
            not SAFE_SKILL_NAME.fullmatch(n) or isreserved(n) for n in args.name):
        parser.error('expected absolute local roots and single-component skill names')

    matches, issues = [], []
    names = list(dict.fromkeys(args.name))
    targets, extra, recorded_roots, no_backup = {}, [], {}, []
    for kind, roots in [('snapshot', args.snapshot), ('transaction', args.transaction)]:
        for i, root in enumerate(roots, 1):
            if not scoped(root, args.evidence_root):
                issues.append(dict(kind=kind, index=i, reason='invalid-root'))
            elif kind == 'snapshot':
                targets[root] = names
            else:
                extra.append(root)
    for name in names:
        source = read_source(args.active_root / name, issues)
        recorded = list(transactions(source, name, args.evidence_root, issues)) if source is not None else []
        for root in recorded:
            recorded_roots[root / 'backups/active-skills' / name] = root
        for root in [*extra, *recorded]:
            targets[root / 'backups/active-skills' / name] = [name]

    for path, expected in targets.items():
        try:
            name = skill_name(path)
        except FileNotFoundError:
            root = recorded_roots.get(path)
            if root and path not in args.snapshot and first_install(root, expected[0], args.active_root):
                no_backup.append(dict(name=expected[0], transaction=str(root)))
                continue
            issues.append(dict(path=str(path), reason='skill-missing'))
            continue
        except (OSError, InstallError, ValueError, TypeError, RecursionError, OverflowError, yaml.YAMLError):
            issues.append(dict(path=str(path), reason='skill-unreadable'))
            continue
        if name not in expected:
            issues.append(dict(path=str(path), reason='name-mismatch'))
            continue
        source = read_source(path, issues)
        status = 'verified'
        if source is None:
            status = issues[-1]['reason']
        elif parse_current_source_record(source).fields.get('skill') != name:
            status = 'source-mismatch'
            issues.append(dict(path=str(path), reason=status))
        matches.append(dict(path=str(path), name=name, source=status))
    report = dict(complete=not issues, deletion_authorized=False, total=len(matches), issue_count=len(issues))
    for key, rows in [('matches', matches), ('issues', issues), ('no_backup', no_backup)]:
        report[key] = rows[:args.limit]
        report[key + '_omitted'] = len(rows) - len(report[key])
    print(json.dumps(report, separators=(',', ':')))
    return 2 if issues else 0


if __name__ == '__main__':
    sys.exit(main())
