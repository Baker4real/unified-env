"""Read-only checks before submitting one staged skill update to the guarded installer."""
import argparse
import json
from pathlib import Path
import re
import runpy
import sys


STAGED = Path('D:/Codex/.codex/scripts/Test-StagedSkillCandidate.py')
CLOSURE = Path('D:/agents/skills-manager/skills/skill-install-guard/scripts/skill_resource_closure.py')
LEGACY = Path('D:/Codex/.codex/skills')


def staged_findings(staged, candidate, name, active_root):
    result = staged['evaluate_candidate'](candidate, name, active_root, fix_eol=False)
    problems = result['problems']
    if (not isinstance(problems, list) or result['ok'] is not (not problems)
            or result['skill'] != name or not all(isinstance(p, str) for p in problems)):
        raise ValueError('invalid staged check result')
    for issue in problems:
        if issue.startswith('EOL drift'):
            yield dict(code='eol-drift', fix='恢复与 active 文件一致的行尾，重新核对审阅副本。')
        elif issue.startswith('stale-host-copy-regression'):
            yield dict(code='stale-host-copy', fix='从 active 源重建候选，不要从滞后的宿主副本回填。')
        elif 'temporary path' in issue:
            yield dict(code='temporary-source', fix='将 SOURCE.md 中的临时来源换成持久来源。')
        elif 'manual block' in issue:
            yield dict(code='manual-source-record', fix='保留 active 历史，本次 SOURCE.md 记录由 wrapper 追加。')
        else:
            yield dict(code='staged-candidate', fix='用 Test-StagedSkillCandidate.py 核对该技能并修复候选。')


def references(closure, skill, active_root):
    # The scanner handles Markdown, code spans and bundled resources. Bare
    # ./idea.md, sibling paths and forward-slash drive paths can be invisible
    # to it. Only supplement these explicit forms, not arbitrary prose files.
    roots = '|'.join(re.escape(p.as_posix()) for p in (active_root, LEGACY))
    explicit = re.compile(rf'''(?<![\w./-])(?:{roots}|\.\.|\.)/[^\s`'"()\[\]|,;#?，。；、）]+''', re.I)
    fenced = False
    for number, line in enumerate(skill.read_text(encoding='utf-8-sig').splitlines(), 1):
        if closure['is_fence_marker'](line):
            fenced = not fenced
            continue
        if fenced or closure['is_example_line'](line):
            continue
        refs = dict.fromkeys(Path(ref.value) for ref in closure['references_from_line'](line, number))
        for token in explicit.findall(line.replace('\\', '/')):
            token = token.rstrip('.:>')
            if closure['has_placeholder'](token):
                continue
            path = Path(token)
            if path.is_absolute() or token.startswith('../') or path == Path('idea.md'):
                refs[path] = None
        for path in refs:
            yield number, path


def resource_findings(closure, candidate, active_root, base):
    for line, path in references(closure, candidate / 'SKILL.md', active_root):
        # A sibling SKILL.md routes to an installed skill. Its resources still
        # cannot be resolved through a sibling in the wrapper's staging tree.
        if (len(path.parts) == 3 and path.parts[0] == '..' and path.name == 'SKILL.md'
                and base.SAFE_SKILL_NAME.fullmatch(path.parts[1])):
            path = active_root / path.parts[1] / 'SKILL.md'
        if path.is_relative_to(LEGACY) and LEGACY.samefile(active_root):
            path = active_root / path.relative_to(LEGACY)
        if '..' in path.parts:
            yield dict(code='relative-owner-reference', line=line,
                       fix='单技能暂存无法解析兄弟目录；先分发 owner，再使用 active 根下指南的绝对路径。')
            continue
        if path.is_absolute() and not path.is_relative_to(active_root):
            yield dict(code='outside-active', line=line, fix='核对跨技能引用，使用 active 根内的持久绝对路径。')
            continue
        target = candidate / path
        base.ensure_no_reparse_ancestors(target, label='reference')
        if target.is_file() or (not target.suffix and target.is_dir()):
            continue
        if path.is_absolute():
            ref = path.relative_to(active_root).as_posix()
            code, fix = 'owner-not-ready', '先安装并分发 owner，确认指南存在后再更新 caller。'
        elif path == Path('idea.md'):
            ref = './idea.md'
            code, fix = 'project-root-required', '项目产物写成 <project-root>/idea.md，避免被当作技能资源。'
        else:
            ref = path.as_posix()
            code, fix = 'missing-resource', '在候选中补齐资源或修正引用；项目产物用 <project-root>/ 标注。'
        yield dict(code=code, line=line, reference=ref if len(ref.encode()) <= 256 else '<long-path>', fix=fix)


def report(findings):
    count = len(findings)
    shown = findings[:8]
    while True:
        data = dict(ok=not count, status='blocked' if count else 'pass', finding_count=count,
                    findings=shown, omitted_count=count - len(shown))
        output = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'
        if len(output) <= 6000:
            sys.stdout.buffer.write(output)
            return 2 if count else 0
        shown.pop()


class JsonParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(report([dict(code='invalid-arguments', fix='各传一次 --candidate 和 --active-root 目录。')]))


def check(candidate, active_root):
    # Only the repository's installer is importable, never a staged directory.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'modules/skill-supply-chain/implementation'))
    import install_skill_guarded_base as base
    import install_skill_guarded_payload as payload
    import install_skill_guarded_source_record as source

    for path in (candidate, active_root):
        if '..' in path.parts or not base.d_path(path, label='root', must_exist=True).is_dir():
            raise ValueError('invalid directory')
    if candidate.is_relative_to(active_root) or active_root.is_relative_to(candidate):
        return [dict(code='overlapping-roots', fix='将单个候选暂存在 active 根目录之外。')]
    base.ensure_tree_no_reparse(candidate, label='candidate')
    name = payload.read_skill_name(candidate / 'SKILL.md')
    active = active_root / name
    base.ensure_no_reparse_ancestors(active, label='active')
    if not base.path_exists_strict(active, label='active'):
        return [dict(code='missing-update-input',
                     fix='仅用于已有 active skill 的更新早检；首次安装直接走 install-skill-guarded.ps1 --dry-run，更新请按 SKILL.md 的 name 从 active 副本重建候选并保留 SOURCE.md。')]
    base.ensure_tree_no_reparse(active, label='active')
    record = candidate / 'SOURCE.md'
    if not (active / 'SKILL.md').is_file() or not record.is_file():
        return [dict(code='missing-update-input',
                     fix='仅用于已有 active skill 的更新早检；首次安装直接走 install-skill-guarded.ps1 --dry-run，更新请按 SKILL.md 的 name 从 active 副本重建候选并保留 SOURCE.md。')]

    # The staged checker only scans SOURCE.md if its bytes changed. The wrapper
    # checks every historical section, even when replay_overlay preserved it.
    try:
        source.validate_durable_source_record(record, durable_fields={'Local path': active, 'Active root': active_root},
                                              transient_paths=[candidate])
    except base.InstallError:
        return [dict(code='temporary-source', fix='在审阅副本中将 SOURCE.md 全部历史段的临时路径改为可核验的持久来源，保留记录。')]
    try:
        source.reject_source_control_characters(source.read_source_text(record), label='SOURCE.md')
        current = source.current_source_record(record)
        if current.fields.get('skill') != name:
            raise base.InstallError('wrong identity')
        source.validate_source_record_paths(current, label='SOURCE.md', local_path=active, active_root=active_root)
    except base.InstallError:
        return [dict(code='invalid-source', fix='检查 SOURCE.md 控制字符、末段冲突、Skill 名称和 active 路径。')]
    try:
        # An alternate active root is data, never a directory of executable checks.
        for path in (STAGED, CLOSURE):
            base.ensure_file(path, label='checker')
            if path.is_relative_to(candidate) or path.stat().st_nlink != 1:
                raise ValueError('untrusted checker')
        findings = list(staged_findings(runpy.run_path(str(STAGED)), candidate, name, active_root))
        findings.extend(resource_findings(runpy.run_path(str(CLOSURE)), candidate, active_root, base))
        return findings
    except Exception:
        return [dict(code='checker-unavailable',
                     fix='核验受管 Test-StagedSkillCandidate.py、skill_resource_closure.py 及依赖和返回格式。')]


def main():
    parser = JsonParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--candidate', required=True, action='append')
    parser.add_argument('--active-root', required=True, action='append')
    args = parser.parse_args()
    if any(len(values) != 1 or not values[0].strip() for values in (args.candidate, args.active_root)):
        parser.error('expected one candidate and active root')
    try:
        findings = check(Path(args.candidate[0]).absolute(), Path(args.active_root[0]).absolute())
    except (OSError, ValueError, RuntimeError, ImportError):
        findings = [dict(code='invalid-input', fix='检查本机 D 盘普通目录、SKILL.md 名称、编码和预检依赖；拒绝链接。')]
    return report(findings)


if __name__ == '__main__':
    raise SystemExit(main())
