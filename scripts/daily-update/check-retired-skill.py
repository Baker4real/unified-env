"""只读核对指定技能的 Magpie 登记和 Claude Desktop 同名项。"""
from importlib import import_module
import json
import os
from pathlib import Path
import re
import stat
import sys


sys.path.insert(0, str(Path(__file__).resolve().parent))
delivery = import_module('shared-skill-delivery')
require = delivery.require
MAX_JSON = 8 * 1024 * 1024


def skill_document(path):
    def reject_constant(_):
        raise ValueError('non-json-constant')

    require(not path.drive.startswith('\\\\') and not (os.name == 'nt' and os.path.isreserved(path)),
            'invalid-local-path')
    delivery.audit_parents(path, {})
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and not delivery.audit_reparse(info) and info.st_size <= MAX_JSON,
            'invalid-skill-document')
    with path.open('rb') as stream:
        require(delivery.audit_identity(os.fstat(stream.fileno()), handle=True)
                == delivery.audit_identity(info, handle=True), 'skill-document-drift')
        data = stream.read(MAX_JSON + 1)
    require(len(data) == info.st_size and delivery.audit_identity(path.lstat()) == delivery.audit_identity(info),
            'skill-document-drift')
    doc = json.loads(data.decode('utf-8-sig'), object_pairs_hook=delivery.unique_audit_keys,
                     parse_constant=reject_constant)
    require(isinstance(doc, dict) and isinstance(doc.get('skills'), list)
            and all(isinstance(row, dict) and isinstance(row.get('name'), str)
                    and re.fullmatch(r'[a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)*', row['name'])
                    for row in doc['skills']), 'invalid-skills')
    return {'skills': doc['skills']}


def desktop_bundled(root, name):
    require(root.parent.parent.name == 'skills-plugin', 'invalid-desktop-root')
    try:
        rows = skill_document(root / 'manifest.json')['skills']
    except delivery.DeliveryError as error:
        if str(error) == 'magpie-audit-unexpected-reparse':
            raise delivery.DeliveryError('desktop-path-reparse') from error
        raise
    skill_id = 'bundled:' + name
    matches = [row for row in rows if row['name'].casefold() == name or row.get('skillId') == skill_id]
    skills = root / 'skills'
    target = skills / name
    delivery.audit_parents(target, {})
    entries = list(skills.iterdir())
    magpie_old = [path.name for path in entries if path.name.casefold() == f'.{name}.magpie-old']
    require(not magpie_old, 'desktop-retired-magpie-old')
    found = [path.name for path in entries if path.name.casefold() == name]
    if not matches and not found:
        return False
    require(len(matches) == 1 and found == [name], 'desktop-inventory-mismatch')
    row = matches[0]
    require(row['name'] == name and row.get('skillId') == skill_id
            and row.get('source') == 'anthropic' and row.get('creatorType') == 'anthropic',
            'desktop-origin-unverified')
    body = target / 'SKILL.md'
    delivery.audit_parents(body, {})
    require(delivery.audit_stat(target / delivery.MAGPIE_MARKER) is None, 'desktop-managed-copy')
    info = body.lstat()
    require(stat.S_ISREG(info.st_mode) and not delivery.audit_reparse(info) and info.st_size > 0,
            'desktop-body-unverified')
    return True


def check():
    parser = delivery.AuditParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--name', required=True)
    parser.add_argument('--library', required=True, type=Path)
    parser.add_argument('--desktop', type=Path, action='append', default=[],
                        help='传入经过核实的绝对实体目录 skills-plugin/<账号>/<安装>，路径不得经过 junction，可重复')
    parser.add_argument('--before', action='store_true', help='退役前仅读取当前登记的宿主')
    args = parser.parse_args()
    name = args.name
    require(len(name) <= 64 and re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name), 'invalid-skill-name')
    entry = delivery.Magpie(args.library).entry(skill_document(args.library), name)
    if not args.before:
        require(entry is None, 'still-registered')
        require(args.desktop and len(set(args.desktop)) == len(args.desktop), 'invalid-desktop-list')
        bundled = sum(desktop_bundled(root, name) for root in args.desktop)
        return dict(ok=True, status='retired', name=name, desktop_count=len(args.desktop), bundled_count=bundled)
    require(entry is not None, 'registration-required')
    agents = entry.get('agents')
    require(isinstance(agents, list) and all(isinstance(a, str) and a in delivery.SUPPORTED_AGENTS for a in agents)
            and len(set(agents)) == len(agents), 'invalid-agents')
    return dict(ok=True, status='registered', name=name, agents=sorted(agents))


if __name__ == '__main__':
    try:
        result = check()
    except delivery.DeliveryError as error:
        result = dict(ok=False, reason=str(error))
        if result['reason'] == 'desktop-path-reparse':
            result['hint'] = 'Pass --desktop a verified absolute physical directory without junctions or other reparse points.'
    except (OSError, ValueError, RecursionError):
        result = dict(ok=False, reason='unreadable-or-invalid-evidence')
    print(json.dumps(result, separators=(',', ':')))
    sys.exit(0 if result['ok'] else 2)
