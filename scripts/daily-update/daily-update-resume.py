"""Bind a run index, then reuse the daily-update receipt validation contract for bounded recovery."""
import argparse
import hashlib
import importlib.util
import json
import pathlib
import re
import shutil
import sys
import urllib.parse

BASE = pathlib.Path(__file__).resolve().parent
_loader = importlib.util.spec_from_file_location('daily_step', BASE / 'daily-update-step.py')
step = importlib.util.module_from_spec(_loader)
_loader.loader.exec_module(step)
READER = BASE / 'Read-DailyUpdateEvidence.ps1'
SAFE_REASON = re.compile(r'^[a-z0-9]+(?:-[a-z0-9]+)*(?::[a-z0-9]+(?:-[a-z0-9]+)*)?$')

PROCESSED_STATUSES = frozenset({
    'complete', 'completed', 'processed', 'updated', 'updated-verified',
    'pass', 'passed', 'ok', 'unchanged', 'latest',
})
UNFINISHED_STATUSES = frozenset({'pending', 'in_progress', 'running'})
BLOCKED_STATUSES = frozenset({'blocked', 'deferred', 'manual-review'})
KNOWN_STATUSES = PROCESSED_STATUSES | UNFINISHED_STATUSES | BLOCKED_STATUSES | frozenset({'failed', 'skipped'})
IGNORED_UNIT_CLOCKS = frozenset({'last_observed_at', 'observed_at', 'updated_at', 'checked_at'})
UNIT_ID_RE = re.compile(r'^[\w ._/-]+$', re.UNICODE)
BAD_REF_RE = re.compile(r'(^|[/\\])\.\.([/\\]|$)|[\x00-\x1f:@?]')

SENSITIVE_NAME = (
    r'(?:set-cookie|cookie|authorization|proxy-authorization|x-api-key|x-auth-token|x-csrf-token|x-xsrf-token|'
    r'(?:access|refresh|id|auth|session)[_-]?token|token|(?:client[_-]?)?secret|password|passwd|pwd|'
    r'api[_-]?key|private[_-]?key|credentials?|session[_-]?id)'
)
SENSITIVE_ASSIGNMENT_CORE = r'(?<![\w?&#;%=-])' + SENSITIVE_NAME + r'(?:\\*["\'])?\s*[:=]\s*'
SENSITIVE_ASSIGNMENT_RE = re.compile(SENSITIVE_ASSIGNMENT_CORE, re.IGNORECASE)
SENSITIVE_ASSIGNMENT_END_RE = re.compile(SENSITIVE_ASSIGNMENT_CORE + r'$', re.IGNORECASE)
SENSITIVE_LINE_SUB_RE = re.compile(r'(' + SENSITIVE_ASSIGNMENT_CORE + r')[^\r\n]*(?:\r?\n[ \t]+[^\r\n]*)*', re.IGNORECASE)
SENSITIVE_QUERY_NAME_RE = re.compile(
    r'(?i)^(?:' + SENSITIVE_NAME + r'|key|code|sig|signature|(?:x-amz|x-goog)-(?:credential|signature|security-token))$'
)
URL_RE = re.compile(r'(?i)\b[a-z][a-z0-9+.-]*:(?:\\?/){2}[^\s<>"\']+')
URL_USERINFO_RE = re.compile(r'(?i)([a-z][a-z0-9+.-]*://)[^/?#]*@')
URL_QUERY_PARAM_RE = re.compile(r'([?&#;])([^?&#;=]+)=([^&#;]*)')
CONTINUATION_RE = re.compile(r'^(?:[ \t]+|(?:\[[^\]\r\n]+\][ \t]*)+[ \t]{2,})')
FENCE_OPEN_RE = re.compile(r'^ {0,3}(?P<fence>`{3,}|~{3,})(?P<info>.*)$')
ATX_HEADING_RE = re.compile(r'^ {0,3}(?P<marks>#{1,6})(?:[ \t]+(?P<heading>.*))?$')


class ProjectionTooSmall(ValueError):
    """A verified receipt does not fit even after omitting optional fields."""


def _canonical_hash(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _assert_evidence_path(path_value, directory=False):
    path = step.evidence_path(path_value)
    if not path.exists():
        raise ValueError('receipt-validation-failed')
    if directory != path.is_dir():
        raise ValueError('receipt-validation-failed')
    return path


def _protect_diagnostic_text(text):
    def _redact_url(match):
        url = match.group(0).replace('\\/', '/')
        url = URL_USERINFO_RE.sub(r'\1[redacted]@', url)

        def _redact_query(qmatch):
            key = urllib.parse.unquote(qmatch.group(2))
            if SENSITIVE_QUERY_NAME_RE.match(key):
                return f'{qmatch.group(1)}{qmatch.group(2)}=[redacted]'
            return qmatch.group(0)

        return URL_QUERY_PARAM_RE.sub(_redact_query, url)

    text = URL_RE.sub(_redact_url, text)
    return SENSITIVE_LINE_SUB_RE.sub(r'\1[redacted]', text)


def _limit_text(text, limit):
    text = _protect_diagnostic_text(text)
    if len(text) <= limit:
        return text
    return text[:limit] + '[value clipped]'


def _project_decision_section(root):
    result_file = root / 'RESULT.md'
    if not result_file.is_file():
        return None
    result_file = _assert_evidence_path(result_file, directory=False)
    section = '需要用户裁决'
    max_rows = 6
    max_value_chars = 350
    max_total_bytes = 2500
    source = {
        'path': str(result_file),
        'format': 'markdown',
        'status': 'read',
        'lineCount': 0,
        'matchedRows': 0,
        'invalidJsonLines': 0,
        'selectedRows': 0,
        'emittedRows': 0,
        'omittedRows': 0,
        'rows': [],
        'sectionMatches': 0,
        'sectionStartLine': 0,
        'sectionEndLine': 0,
    }
    candidates = []
    sensitive_continuation = False
    pending_sensitive_value = False
    inside_section = False
    section_level = 0
    fence_marker = ''
    fence_length = 0
    try:
        raw_text = result_file.read_bytes().decode('utf-8-sig')
    except (OSError, UnicodeDecodeError):
        raise ValueError('receipt-validation-failed:decision-section-projection-failed')

    for line in raw_text.splitlines():
        source['lineCount'] += 1
        heading = None
        if fence_length > 0:
            if re.match(r'^ {0,3}' + re.escape(fence_marker) + r'{' + str(fence_length) + r',}[ \t]*$', line):
                fence_length = 0
        else:
            fence = FENCE_OPEN_RE.match(line)
            if fence and (fence.group('fence')[0] == '~' or '`' not in fence.group('info')):
                fence_marker = fence.group('fence')[0]
                fence_length = len(fence.group('fence'))
            else:
                heading = ATX_HEADING_RE.match(line)
        if heading:
            level = len(heading.group('marks'))
            title = re.sub(r'[ \t]+#+[ \t]*$', '', heading.group('heading') or '').strip()
            if inside_section and level <= section_level:
                inside_section = False
                source['sectionEndLine'] = source['lineCount'] - 1
            if title == section:
                source['sectionMatches'] += 1
                if source['sectionMatches'] == 1:
                    inside_section = True
                    section_level = level
                    source['sectionStartLine'] = source['lineCount']
                else:
                    inside_section = False
                    candidates.clear()
                    source['matchedRows'] = 0
                    source['sectionStartLine'] = 0
                    source['sectionEndLine'] = 0

        projected_text = line
        starts_sensitive = bool(SENSITIVE_ASSIGNMENT_RE.search(line))
        continued_sensitive = pending_sensitive_value or (sensitive_continuation and bool(CONTINUATION_RE.match(line)))
        if continued_sensitive:
            projected_text = '[redacted continuation]'
        sensitive_continuation = starts_sensitive or continued_sensitive
        pending_sensitive_value = starts_sensitive and bool(SENSITIVE_ASSIGNMENT_END_RE.search(line))

        if not inside_section:
            continue
        source['matchedRows'] += 1
        if len(candidates) >= max_rows:
            continue
        candidates.append({'line': source['lineCount'], 'text': _limit_text(projected_text, max_value_chars)})

    if inside_section:
        source['sectionEndLine'] = source['lineCount']
    if source['sectionMatches'] != 1:
        raise ValueError('receipt-validation-failed:decision-section-projection-failed')

    source['selectedRows'] = len(candidates)
    source['omittedRows'] = source['matchedRows']
    envelope = {'schemaVersion': 1, 'maxTotalBytes': max_total_bytes, 'sources': [source]}
    encoded = json.dumps(envelope, ensure_ascii=False, separators=(',', ':'))
    if len(encoded.encode('utf-8')) + 2 > max_total_bytes:
        raise ValueError('receipt-validation-failed:decision-section-projection-failed')
    for row in candidates:
        source['rows'].append(row)
        source['emittedRows'] += 1
        source['omittedRows'] -= 1
        candidate_json = json.dumps(envelope, ensure_ascii=False, separators=(',', ':'))
        if len(candidate_json.encode('utf-8')) + 2 > max_total_bytes:
            source['rows'].pop()
            source['emittedRows'] -= 1
            source['omittedRows'] += 1
    return envelope


def _read_single_receipt(directory):
    root = _assert_evidence_path(directory, directory=True)
    checkpoint_file = _assert_evidence_path(root / 'scope-checkpoint.json', directory=False)
    checkpoint_bytes = checkpoint_file.read_bytes()
    checkpoint_hash = step.digest(checkpoint_bytes)
    checkpoint = json.loads(checkpoint_bytes.decode('utf-8-sig'))
    if not isinstance(checkpoint, dict):
        raise ValueError('receipt-validation-failed')
    manifest_path = root / 'scope-manifest.json'
    legacy = not manifest_path.exists()
    if legacy:
        manifest_path = root / 'scope.json'
    manifest_file = _assert_evidence_path(manifest_path, directory=False)
    manifest_bytes = manifest_file.read_bytes()
    manifest_hash = step.digest(manifest_bytes)
    manifest = json.loads(manifest_bytes.decode('utf-8-sig'))
    if not isinstance(manifest, dict):
        raise ValueError('receipt-validation-failed')

    contract = 'raw'
    if legacy:
        if (not isinstance(manifest.get('required'), list) or not isinstance(manifest.get('owners'), dict)
                or not isinstance(checkpoint.get('contracts'), list)
                or checkpoint.get('scope_id') != manifest.get('scope_id')):
            raise ValueError('receipt-validation-failed')
        binding = {'scope_id': manifest['scope_id'], 'required': manifest['required'], 'owners': manifest['owners']}
        if checkpoint.get('scope_manifest_sha256') != _canonical_hash(binding):
            raise ValueError('receipt-validation-failed')
        input_units = checkpoint['contracts']
        contract = 'legacy-canonical-subset'
    else:
        reference = checkpoint.get('scope_manifest')
        if not isinstance(reference, str):
            raise ValueError('receipt-validation-failed')
        ref_path = pathlib.Path(reference)
        bound_path = ref_path if ref_path.is_absolute() else (root / ref_path)
        if str(bound_path.resolve()).lower() != str(manifest_file.resolve()).lower():
            raise ValueError('receipt-validation-failed')
        has_raw = 'scope_manifest_sha256' in checkpoint
        has_canonical = 'scope_manifest_canonical_sha256' in checkpoint
        if has_raw:
            if checkpoint['scope_manifest_sha256'] != manifest_hash:
                raise ValueError('receipt-validation-failed')
        elif not has_canonical:
            raise ValueError('receipt-validation-failed')
        if has_canonical:
            if checkpoint['scope_manifest_canonical_sha256'] != _canonical_hash(manifest):
                raise ValueError('receipt-validation-failed')
            contract = 'canonical'
        input_units = manifest.get('units')

    if not isinstance(input_units, list):
        raise ValueError('receipt-validation-failed')
    units = {}
    evidence_hashes = {}
    for unit in input_units:
        if not isinstance(unit, dict):
            raise ValueError('receipt-validation-failed')
        uid = unit.get('id')
        if not isinstance(uid, str) or len(uid) > 100 or not UNIT_ID_RE.match(uid) or uid in units:
            raise ValueError('receipt-validation-failed')
        status = unit.get('status')
        if status not in KNOWN_STATUSES:
            raise ValueError('receipt-validation-failed')
        raw_refs = unit.get('evidence')
        ref_iter = [raw_refs] if isinstance(raw_refs, str) else (raw_refs if isinstance(raw_refs, list) else ([] if raw_refs is None else [raw_refs]))
        refs = []
        unit_hashes = {}
        for ref in ref_iter:
            if ref is None:
                continue
            if (not isinstance(ref, str) or len(ref) > 240 or pathlib.PureWindowsPath(ref).is_absolute()
                    or BAD_REF_RE.search(ref)):
                raise ValueError('receipt-validation-failed')
            ev_path = _assert_evidence_path(root / ref, directory=False)
            if not ev_path.is_relative_to(root):
                raise ValueError('receipt-validation-failed')
            ev_key = str(ev_path)
            if ev_key not in evidence_hashes:
                evidence_hashes[ev_key] = step.digest(ev_path.read_bytes())
            unit_hashes[ref] = evidence_hashes[ev_key]
            refs.append(ref)
        comparison = {k: unit[k] for k in sorted(unit) if k not in IGNORED_UNIT_CLOCKS}
        fingerprint = _canonical_hash({'unit': comparison, 'evidence_sha256': unit_hashes})
        units[uid] = {'id': uid, 'status': status, 'evidence': refs, 'fingerprint': fingerprint}

    required_ids = manifest.get('required') if legacy else manifest.get('required_units')
    if required_ids is not None:
        optional_ids = [x for x in (manifest.get('optional_units') or []) if x is not None]
        expected_ids = list(required_ids) + optional_ids
        if len(expected_ids) != len(units) or len(set(expected_ids)) != len(units) or any(x not in units for x in expected_ids):
            raise ValueError('receipt-validation-failed')

    for ev_key, expected_digest in evidence_hashes.items():
        ev_path = _assert_evidence_path(ev_key, directory=False)
        if step.digest(ev_path.read_bytes()) != expected_digest:
            raise ValueError('receipt-validation-failed')
    if step.digest(manifest_file.read_bytes()) != manifest_hash or step.digest(checkpoint_file.read_bytes()) != checkpoint_hash:
        raise ValueError('receipt-validation-failed')

    return {
        'root': root,
        'manifest_hash': manifest_hash,
        'units': units,
        'contract': contract,
        'checkpoint': checkpoint,
        'optional_ids': set(manifest.get('optional_units') or []),
    }


def _compute_run_outcome(receipt, counts):
    totals = {'processed': 0, 'failed': 0, 'pending': 0, 'skipped': 0, 'running': 0}
    unresolved = 0
    for unit in receipt['units'].values():
        state = unit['status']
        if state in PROCESSED_STATUSES:
            totals['processed'] += 1
        elif state == 'failed':
            totals['failed'] += 1
        elif state == 'pending':
            totals['pending'] += 1
        elif state in UNFINISHED_STATUSES:
            totals['running'] += 1
        elif state == 'skipped':
            totals['skipped'] += 1
            if unit['id'] not in receipt['optional_ids']:
                unresolved += 1
        else:
            unresolved += 1
    if totals['failed'] > 0:
        scope_status = 'failed'
    elif totals['pending'] + totals['running'] + unresolved > 0:
        scope_status = 'incomplete'
    elif totals['processed'] > 0:
        scope_status = 'completed'
    else:
        scope_status = 'unknown'

    checkpoint = receipt['checkpoint']
    raw_declared = checkpoint.get('status')
    declared = raw_declared.lower() if isinstance(raw_declared, str) and raw_declared.lower() in KNOWN_STATUSES else 'unknown'
    if declared in PROCESSED_STATUSES:
        declared_outcome = 'completed'
    elif declared == 'failed':
        declared_outcome = 'failed'
    elif declared == 'unknown':
        declared_outcome = 'unknown'
    else:
        declared_outcome = 'incomplete'

    conflict = scope_status != 'unknown' and declared_outcome != 'unknown' and scope_status != declared_outcome
    checkpoint_failed = declared_outcome == 'failed'
    if 'counts' in checkpoint:
        declared_counts = checkpoint['counts']
        if not isinstance(declared_counts, dict):
            conflict = True
        else:
            for key, count in declared_counts.items():
                actual = totals[key] if key in totals else counts.get(key, 0)
                if type(count) is not int:
                    conflict = True
                    continue
                if count != actual:
                    conflict = True
                if key == 'failed' and count > 0:
                    checkpoint_failed = True
    if 'scope_total' in checkpoint:
        total = checkpoint['scope_total']
        if type(total) is not int or total != len(receipt['units']):
            conflict = True

    if checkpoint_failed or scope_status == 'failed':
        run_status = 'failed'
    elif conflict:
        run_status = 'unknown'
    elif scope_status == 'incomplete' or declared_outcome == 'incomplete':
        run_status = 'incomplete'
    elif scope_status == 'completed' and declared_outcome == 'completed':
        run_status = 'completed'
    else:
        run_status = 'unknown'
    return {'scope': scope_status, 'checkpoint': declared, 'conflict': conflict, 'overall': run_status}


def read_receipts(current, previous, budget=6000):
    if not isinstance(budget, int) or not 512 <= budget <= 6000:
        raise ValueError('receipt-validation-failed')
    cur = _read_single_receipt(current)
    prev = _read_single_receipt(previous) if previous else None
    all_changes = []
    unchanged = 0
    counts = {}
    for uid, unit in cur['units'].items():
        counts[unit['status']] = counts.get(unit['status'], 0) + 1
        old = prev['units'].get(uid) if prev else None
        if old is not None and old['fingerprint'] == unit['fingerprint']:
            unchanged += 1
            continue
        all_changes.append({'id': uid, 'status': unit['status'], 'evidence': unit['evidence']})
    removed = sum(1 for uid in prev['units'] if uid not in cur['units']) if prev else 0
    outcome = _compute_run_outcome(cur, counts)
    result = {
        'schema_version': 1,
        'ok': True,
        'read_only': True,
        'run_directory': str(cur['root']),
        'receipt_contract': cur['contract'],
        'manifest_sha256': cur['manifest_hash'],
        'unit_count': len(cur['units']),
        'run_status': outcome['overall'],
        'scope_status': outcome['scope'],
        'checkpoint_status': outcome['checkpoint'],
        'checkpoint_conflict': outcome['conflict'],
        'counts': counts,
        'unchanged_count': unchanged,
        'removed_count': removed,
        'changed_count': len(all_changes),
        'emitted_count': 0,
        'omitted_count': len(all_changes),
        'changes': [],
        'decisions': None,
        'decisions_status': 'absent',
        'decisions_omitted_rows': 0,
        'next_action': 'Inspect changed unit evidence; this projection does not grant mutation or prove live state.',
    }
    decisions = _project_decision_section(cur['root'])
    if decisions is not None:
        result['decisions_status'] = 'omitted-budget'
        result['decisions_omitted_rows'] = int(decisions['sources'][0]['matchedRows'])
        result['next_action'] = 'Read RESULT.md decision section and omitted unit evidence; receipt projection does not prove live state.'

    def _encoded_bytes(obj):
        return len(json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 2

    if _encoded_bytes(result) > budget:
        raise ValueError('receipt-validation-failed')
    if decisions is not None:
        result['decisions'] = decisions
        result['decisions_omitted_rows'] = int(decisions['sources'][0]['omittedRows'])
        clipped = any('[value clipped]' in row.get('text', '') for row in decisions['sources'][0]['rows'])
        result['decisions_status'] = 'truncated' if (result['decisions_omitted_rows'] > 0 or clipped) else 'included'
        if _encoded_bytes(result) > budget:
            result['decisions'] = None
            result['decisions_status'] = 'omitted-budget'
            result['decisions_omitted_rows'] = int(decisions['sources'][0]['matchedRows'])
    for change in all_changes:
        result['changes'].append(change)
        result['emitted_count'] += 1
        result['omitted_count'] -= 1
        if _encoded_bytes(result) > budget:
            result['changes'].pop()
            result['emitted_count'] -= 1
            result['omitted_count'] += 1
    return result


def bound_files(run):
    run = step.evidence_path(run)
    manifest = run / 'scope-manifest.json'
    if not manifest.exists():
        manifest = run / 'scope.json'
    checkpoint = run / 'scope-checkpoint.json'
    files = [manifest, checkpoint]
    if (run / 'RESULT.md').exists():
        files.append(run / 'RESULT.md')
    units = json.loads(manifest.read_text(encoding='utf-8-sig')).get('units')
    if units is None:
        units = json.loads(checkpoint.read_text(encoding='utf-8-sig'))['contracts']
    if not isinstance(units, list) or any(not isinstance(unit, dict) for unit in units):
        raise ValueError('invalid-units')
    for unit in units:
        refs = unit.get('evidence', [])
        for ref in [refs] if isinstance(refs, str) else (refs or []):
            path = step.evidence_path(run / ref)
            if not path.is_relative_to(run):
                raise ValueError('evidence-outside-run')
            files.append(path)
    bindings = {str(p): step.digest(p.read_bytes()) for p in sorted(set(files))}
    unfinished = [u['id'] for u in units if u['status'] in ('pending', 'running', 'in_progress')]
    return bindings, unfinished


def verify_bindings(bindings):
    if not isinstance(bindings, dict) or not bindings:
        raise ValueError('missing-bindings')
    for name, expected in bindings.items():
        path = step.evidence_path(name)
        if step.digest(path.read_bytes()) != expected:
            raise ValueError('index-content-drift')


def create_index(args):
    target = step.evidence_path(args.index_path)
    current = step.evidence_path(args.run_directory)
    previous = step.evidence_path(args.previous_run_directory) if args.previous_run_directory else None
    if target.suffix.lower() != '.json':
        raise ValueError('json-index-required')
    # Hash before and after the existing validator, so the index cannot bless a concurrent change.
    bindings, unfinished = bound_files(current)
    if previous:
        bindings.update(bound_files(previous)[0])
    state = None
    if args.document_state:
        state = step.evidence_path(args.document_state)
        bindings[str(state)] = step.digest(state.read_bytes())
    value = read_receipts(current, previous)
    verify_bindings(bindings)
    index = {'schema_version': 1, 'run_directory': str(current),
             'previous_run_directory': str(previous) if previous else None,
             'scope_sha256': value['manifest_sha256'], 'unfinished_units': unfinished,
             'document_state': str(state) if state else None, 'bindings': bindings}
    encoded = json.dumps(index, ensure_ascii=False, indent=2) + '\n'
    if len(encoded.encode('utf-8')) > 262144:
        raise ValueError('index-too-large')
    if target.exists() and not args.replace:
        raise ValueError('index-exists-use-replace')
    if str(target) in bindings:
        raise ValueError('index-overlaps-bound-file')
    temp = target.with_suffix('.json.new')
    with temp.open('x', encoding='utf-8') as handle:
        handle.write(encoded)
    temp.replace(target)
    return {'ok': True, 'index_path': str(target), 'unfinished_count': len(unfinished), 'scope_sha256': value['manifest_sha256']}


def verify_index(path, budget):
    """Verify the complete index and reader result before applying a caller's own policy."""
    path = step.evidence_path(path)
    with path.open('rb') as stream:
        raw = stream.read(262145)
    if len(raw) > 262144:
        raise ValueError('index-too-large')
    index = json.loads(raw.decode('utf-8-sig'))
    expected = {'schema_version','run_directory','previous_run_directory','scope_sha256','unfinished_units','document_state','bindings'}
    if (not isinstance(index, dict) or set(index) != expected
            or type(index['schema_version']) is not int or index['schema_version'] != 1
            or not isinstance(index['run_directory'], str)
            or any(index[key] is not None and not isinstance(index[key], str)
                   for key in ('previous_run_directory', 'document_state'))):
        raise ValueError('unknown-index-schema')
    current = step.evidence_path(index['run_directory'])
    previous = step.evidence_path(index['previous_run_directory']) if index['previous_run_directory'] else None
    # Bindings must cover exactly the actual receipt graph, not an unrelated valid file.
    bindings, unfinished = bound_files(current)
    if previous:
        bindings.update(bound_files(previous)[0])
    state = step.evidence_path(index['document_state']) if index['document_state'] else None
    if state:
        bindings[str(state)] = step.digest(state.read_bytes())
    if bindings != index['bindings'] or unfinished != index['unfinished_units']:
        raise ValueError('index-content-drift')
    value = read_receipts(current, previous, budget)
    verify_bindings(bindings)
    if path.read_bytes() != raw or value['manifest_sha256'] != index['scope_sha256']:
        raise ValueError('index-scope-drift')
    return index, raw, value


def resume(args):
    path = step.evidence_path(args.index_path)
    # Validate at the reader's normal budget. A fixed reservation for the index
    # used to send only 512 bytes to the reader even on a 1650-byte request.
    index, _, value = verify_index(path, 6000)
    unfinished = list(index['unfinished_units'])
    state = index['document_state']
    value['resume'] = {'index_path': str(path), 'unfinished_units': unfinished,
                       'unfinished_count': len(unfinished), 'unfinished_omitted': 0,
                       'document_state': str(state) if state else None,
                       'document_action': 'reuse-Read-SessionDocument-state' if state else 'no-recorded-document-state'}
    # Reader owns decisions and counts. Trim item lists before those higher-priority fields.
    def size():
        return len(json.dumps(value, ensure_ascii=False).encode('utf-8')) + 2
    while size() > args.max_total_bytes and value['changes']:
        value['changes'].pop()
        value['emitted_count'] -= 1
        value['omitted_count'] += 1
    # Keep decisions ahead of the detail lists. If even an empty list can't
    # fit them, disclose that omission and reuse the space for pending IDs.
    pending = value['resume']['unfinished_units']
    value['resume']['unfinished_units'] = []
    value['resume']['unfinished_omitted'] = len(pending)
    if size() > args.max_total_bytes and value['decisions'] is not None:
        value['decisions_omitted_rows'] = value['decisions']['sources'][0]['matchedRows']
        value['decisions_status'] = 'omitted-budget'
        value['decisions'] = None
    for unit in pending:
        value['resume']['unfinished_units'].append(unit)
        value['resume']['unfinished_omitted'] -= 1
        if size() > args.max_total_bytes:
            value['resume']['unfinished_units'].pop()
            value['resume']['unfinished_omitted'] += 1
            break
    if size() > args.max_total_bytes:
        raise ProjectionTooSmall
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='mode', required=True)
    create = commands.add_parser('index')
    create.add_argument('--index-path', required=True)
    create.add_argument('--run-directory', required=True)
    create.add_argument('--previous-run-directory')
    create.add_argument('--document-state')
    create.add_argument('--replace', action='store_true')
    read = commands.add_parser('resume')
    read.add_argument('--index-path', required=True)
    read.add_argument('--max-total-bytes', type=int, default=6000)
    args = parser.parse_args(argv)
    try:
        if args.mode == 'resume' and not 512 <= args.max_total_bytes <= 6000:
            raise ValueError('invalid-budget')
        result = create_index(args) if args.mode == 'index' else resume(args)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except ProjectionTooSmall:
        print(json.dumps({'ok': False, 'status': 'budget-too-small', 'retry_max_total_bytes': 6000}))
        return 2
    except (ValueError, OSError, KeyError, TypeError) as error:
        payload = {'ok': False, 'status': 'invalid-index-or-receipt', 'error_type': type(error).__name__}
        if isinstance(error, ValueError):
            code = str(error)
            if SAFE_REASON.fullmatch(code):
                payload['reason'] = code
        print(json.dumps(payload))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
