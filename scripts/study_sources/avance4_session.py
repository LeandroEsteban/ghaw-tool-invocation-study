"""Extract explicitly attributed Copilot calls from the structured agent artifact."""

import hashlib
import json
import re
from collections import Counter
from datetime import datetime
from itertools import pairwise
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

from .avance3_pipeline import ANSI, MAX_TRACE_BYTES, TOOL_CATEGORIES, parse_copilot_stdio

PROFILE = 'copilot-session-paired-v1'
LEGACY = 'copilot-stdio-v1'
LEGACY_TRANSITIONS = 'stdio_display_only'
PUBLIC_NATIVE = {
    'bash': ('local/execution/shell', 'processing'),
    'powershell': ('local/execution/shell', 'processing'),
    'shell': ('local/execution/shell', 'processing'),
    'grep': ('local/native/grep', 'retrieval'),
    'glob': ('local/native/glob', 'retrieval'),
    'view': ('local/native/view', 'retrieval'),
    'web_fetch': ('local/native/web_fetch', 'retrieval'),
    'edit': ('local/native/edit', 'modification'),
    'create': ('local/native/create', 'modification'),
}
LOOKUP = {
    'authentication': ('authentication', 'unauthorized', 'invalid_token', 'bad_credentials', 'invalid_api_key'),
    'quota': ('quota', 'billing', 'credit', 'usage_limit'),
    'configuration': ('configuration', 'invalid_configuration', 'configuration_error', 'missing_config', 'invalid_model'),
    'infrastructure': ('infrastructure', 'runner', 'setup', 'network_error', 'service_unavailable', 'timeout', 'gateway'),
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def utc_timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z', value):
        return None
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None


def archive_member(archive, filename):
    matches = [m for m in archive.infolist() if not m.is_dir()
               and PurePosixPath(m.filename.replace('\\', '/')).name == filename]
    if len(matches) != 1:
        return ('missing' if not matches else 'ambiguous'), '', b''
    item = matches[0]
    loc = PurePosixPath(item.filename)
    if loc.is_absolute() or '..' in loc.parts or '\\' in item.filename or ':' in item.filename:
        return 'unsafe_member', '', b''
    if not all(re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', part) for part in loc.parts):
        return 'unsafe_member', '', b''
    if item.file_size > MAX_TRACE_BYTES:
        return 'size_limit', '', b''
    try:
        with archive.open(item) as stream:
            raw = stream.read(MAX_TRACE_BYTES + 1)
        if len(raw) > MAX_TRACE_BYTES:
            return 'size_limit', '', b''
        return 'saved', item.filename, raw
    except (ValueError, OSError, BadZipFile, RuntimeError, NotImplementedError):
        return 'unreadable', item.filename, b''


def archive_records(archive, filename):
    state, member, raw = archive_member(archive, filename)
    if state != 'saved':
        return state, member, '', []
    records = []
    try:
        for line, record in enumerate(raw.decode('utf-8-sig').replace('\r\n', '\n').split('\n'), 1):
            if not record.strip():
                continue
            entry = json.loads(record)
            if not isinstance(entry, dict) or not isinstance(entry.get('type'), str) or not isinstance(entry.get('data'), dict):
                return 'invalid_envelope', member, digest(raw), []
            records.append((line, entry['type'], {**entry['data'], '__trace_timestamp': entry.get('timestamp')}))
        return ('readable' if records and raw.endswith(b'\n') else 'partial'), member, digest(raw), records
    except ValueError:
        return 'unreadable', member, digest(raw), []


def inspect_legacy(result, legacy, conclusion, key):
    archive_state, member, raw = legacy
    if archive_state != 'saved':
        result['session_state'] = f'legacy_{archive_state}'
        return result
    parsed = parse_copilot_stdio(raw)
    result.update(profile=LEGACY, session_state=parsed.status, native_state='not_applicable',
                  trace_member=member, trace_sha256=digest(raw), pair_basis=LEGACY_TRANSITIONS)
    if parsed.status not in ('readable', 'partial'):
        return result
    lines = raw.decode('utf-8-sig').replace('\r\n', '\n').split('\n')
    harness = [(n, ANSI.sub('', text)) for n, text in enumerate(lines, 1) if text.startswith('[copilot-harness]')]
    beginning = [n for n, text in harness if re.search(r'\b(?:Starting|starting)\b', text) and not re.search(r'\battempt\b|\bretry\b', text, re.I)]
    terminal = [n for n, text in harness if re.search(r'\b(?:Success on attempt|exiting with (?:exit )?code|exit code:?\s*\d+)\b', text, re.I)]
    exit_codes = [(n, int(match[1])) for n, text in harness
                  if (match := re.search(r'\bexit(?:ed)?(?: with)?(?: exit)? code[:=]?\s*(\d+)\b', text, re.I))]
    flags = []
    bounded = bool(beginning and terminal and min(beginning) < max(terminal)
                   and all(min(beginning) < e['line'] < max(terminal) for e in parsed.events))
    if not bounded:
        flags.append('legacy_bounds_not_demonstrated')
    if parsed.status == 'partial':
        flags.append('legacy_partial_or_unrecognized_headers')
    if conclusion == 'failure':
        reasons = set()
        for _, text in harness:
            if re.search(r'\b(401|authentication failed|unauthorized)\b', text, re.I):
                reasons.add('authentication')
            if re.search(r'\b(429|rate.limit)\b', text, re.I):
                reasons.add('rate_limit')
            if re.search(r'\b(quota exceeded|insufficient quota|billing limit)\b', text, re.I):
                reasons.add('quota')
        result['failure_causes'] = '|'.join(sorted(reasons)) or 'unknown'
        failed_exit = bool(exit_codes and exit_codes[-1][1] and
                           all(e['line'] < exit_codes[-1][0] for e in parsed.events))
        failure_pre = not parsed.events and bounded and failed_exit and parsed.status == 'readable' and reasons
        result['failure_boundary'] = 'post' if parsed.events and bounded and failed_exit else 'pre' if failure_pre else 'unknown'
        if result['failure_boundary'] != 'unknown':
            result['failure_runtime_line'] = exit_codes[-1][0]
            result['failure_timing'] = 'runtime_nonzero'
    result['quality_flags'] = '|'.join(flags)
    for event in parsed.events:
        invocation_id = digest(('|'.join(map(str, key)) + f"|stdio|{event['line']}").encode('utf-8'))
        item = {name: event[name] for name in ('line', 'segment', 'record_order', 'tool', 'category')}
        result['events'].append({**item, 'invocation_id': invocation_id, 'invocation_outcome':
                                 'reported_rejection' if event['marker'] == 'reported_rejection' else 'unknown'})
    result['pairs'] = [(a, b) for a, b in pairwise(result['events']) if a['segment'] == b['segment']]
    result['observed_calls'] = len(result['events'])
    result['observed_pairs'] = len(result['pairs'])
    result['rq1_screen'] = bool(result['events'] and bounded and parsed.status == 'readable')
    return result


def call_identity(data, name_field):
    provider, mcp_name = data.get('mcpServerName'), data.get('mcpToolName')
    name = data.get(name_field)
    if isinstance(provider, str) and provider and isinstance(mcp_name, str) and mcp_name:
        key = f'{provider.lower()}/mcp/{mcp_name.lower()}'
        if key in TOOL_CATEGORIES:
            return key, TOOL_CATEGORIES[key]
    elif not provider and isinstance(name, str) and name:
        if name.lower() in PUBLIC_NATIVE:
            return PUBLIC_NATIVE[name.lower()]
        key = f'local/native/{name.lower()}'
    else:
        return None
    return 'unknown/' + digest(key.encode('utf-8')), 'unclassified'


def index_records(records):
    requested, starts, completes = {}, {}, {}
    batches = []
    issue = Counter()
    segment = 1
    for line, type_name, data in records:
        if type_name == 'session.resume':
            segment += 1
        if type_name == 'assistant.message':
            requests = data.get('toolRequests') or []
            if not isinstance(requests, list):
                issue['invalid_requests'] += 1
                continue
            if requests:
                batch_ids = []
                for request in requests:
                    if not isinstance(request, dict):
                        issue['invalid_request'] += 1
                        continue
                    tool_id = request.get('toolCallId')
                    if not isinstance(tool_id, str) or not tool_id or tool_id in requested:
                        issue['invalid_or_duplicate_request_id'] += 1
                        continue
                    requested[tool_id] = (line, segment, len(requests), call_identity(request, 'name'))
                    batch_ids.append(tool_id)
                batches.append((segment, len(requests), batch_ids))
        if type_name in ('tool.execution_start', 'tool.execution_complete'):
            table = starts if type_name == 'tool.execution_start' else completes
            key = data.get('toolCallId')
            if not isinstance(key, str) or not key or key in table:
                issue['invalid_or_duplicate_execution_id'] += 1
            else:
                detail = call_identity(data, 'toolName') if table is starts else data.get('success')
                table[key] = (line, segment, detail)
    return requested, starts, completes, batches, issue


def causes(records):
    reasons = set()
    for _, kind, data in records:
        code, error = data.get('statusCode'), data.get('errorType')
        codes = data.get('errorCodes')
        labels = data.get('errorTypes')
        if kind not in ('session.error', 'session.result', 'agent.execution'):
            continue
        statuses = {str(c) for c in ([code] + (codes if isinstance(codes, list) else [])) if isinstance(c, (int, str))}
        types = [str(x).lower() for x in ([error] + (labels if isinstance(labels, list) else [])) if isinstance(x, str)]
        if '401' in statuses:
            reasons.add('authentication')
        if '429' in statuses or 'rate_limit' in types:
            reasons.add('rate_limit')
        if statuses.intersection({'502', '503', '504'}):
            reasons.add('infrastructure')
        for label, patterns in LOOKUP.items():
            if any(any(term in item for term in patterns) for item in types):
                reasons.add(label)
    return sorted(reasons) or ['unknown']


def exact_signatures(requests, starts, completes):
    return tuple({key: row[2:] if table_index else row[3:] for key, row in table.items()}
                 for table_index, table in enumerate((requests, starts, completes)))


def analyze_zip(path, conclusion, key):
    result = {'session_state': 'missing', 'native_state': '', 'profile': '', 'trace_member': '',
              'trace_sha256': '', 'native_member': '', 'native_sha256': '', 'quality_flags': '',
              'failure_boundary': 'unknown' if conclusion == 'failure' else 'na',
              'failure_causes': 'unknown' if conclusion == 'failure' else '', 'events': [], 'pairs': [],
              'observed_calls': None, 'observed_pairs': None, 'rq1_screen': False, 'zero_verified_screen': False,
              'parallel_batches': 0, 'native_correspondence': False, 'pair_basis': ''}
    with ZipFile(path) as archive:
        state, member, sha, records = archive_records(archive, 'agent-session.jsonl')
        native_state, native_member, native_sha, native = archive_records(archive, 'events.jsonl')
        legacy = archive_member(archive, 'agent-stdio.log') if state == native_state == 'missing' else None
    if legacy:
        return inspect_legacy(result, legacy, conclusion, key)
    result.update(session_state=state, native_state=native_state, trace_member=member, trace_sha256=sha,
                  native_member=native_member, native_sha256=native_sha)
    if not records:
        return result
    if conclusion == 'failure':
        result['failure_causes'] = '|'.join(causes(records))
    init = [(line, data) for line, kind, data in records if kind == 'session.init']
    if len(init) != 1 or init[0][1].get('sourceEngine') != 'copilot':
        result['session_state'] = 'unsupported_engine_or_session'
        return result
    result['profile'] = PROFILE
    result['pair_basis'] = 'sequential_singleton_batches'
    requests, starts, completions, batches, issues = index_records(records)
    native_requests, native_starts, native_completions, _, native_issues = index_records(native)
    native_begin = [data for _, kind, data in native if kind == 'session.start']
    raw_id = init[0][1].get('sessionId')
    native_match = (
        native_state == 'readable' and len(native_begin) == 1 and isinstance(raw_id, str) and bool(raw_id)
        and native_begin[0].get('sessionId') == raw_id and not native_issues
        and exact_signatures(requests, starts, completions) == exact_signatures(native_requests, native_starts, native_completions)
    )
    result['native_correspondence'] = native_match
    if not native_match:
        issues['native_not_corresponding'] += 1
    if set(requests) != set(starts) or set(starts) != set(completions):
        issues['unpaired_request_start_or_completion'] += 1
    live = {}
    for call_id, (line, segment, form) in sorted(starts.items(), key=lambda item: item[1][0]):
        request = requests.get(call_id)
        if not request or not form or request[3] != form or request[0] >= line or request[1] != segment:
            issues['unattributed_or_conflicting_start'] += 1
            continue
        completion = completions.get(call_id)
        if completion and (completion[0] <= line or completion[1] != segment or type(completion[2]) is not bool):
            issues['completion_conflict'] += 1
            completion = None
        call_key = digest(('|'.join(map(str, key)) + '|' + call_id).encode('utf-8'))
        action = {'invocation_id': call_key, 'request_line': request[0], 'line': line, 'segment': segment,
                  'record_order': len(live) + 1, 'tool': form[0], 'category': form[1], 'batch_size': request[2],
                  'complete_line': completion[0] if completion else None,
                  'invocation_outcome': 'success' if completion and completion[2] else 'failure' if completion else 'unknown'}
        live[call_id] = action
    result['events'] = list(live.values())
    result['observed_calls'] = len(live)
    invocation_times = [
        time for line, kind, d in records if kind == 'tool.execution_start' and d.get('toolCallId') in live
        and (time := utc_timestamp(d.get('__trace_timestamp'))) is not None
    ]
    if invocation_times:
        result['first_invocation_utc'] = min(invocation_times).isoformat().replace('+00:00', 'Z')
    result['parallel_batches'] = sum(size > 1 for _, size, _ in batches)
    for (segment, size, earlier), (next_segment, next_size, later) in pairwise(batches):
        if segment != next_segment or size != next_size or size != 1 or len(earlier) != 1 or len(later) != 1:
            continue
        a, b = live.get(earlier[0]), live.get(later[0])
        if a and b and a['complete_line'] and a['line'] < a['complete_line'] < b['request_line'] < b['line']:
            result['pairs'].append((a, b))
    result['observed_pairs'] = len(result['pairs'])
    shutdown = [line for line, kind, _ in records if kind == 'session.shutdown']
    terminals = [(line, d['exitCode']) for line, kind, d in records if kind == 'agent.execution'
                 and type(d.get('exitCode')) is int]
    last_action = max((line for line, _, _ in (*starts.values(), *completions.values())), default=0)
    bounded = bool(shutdown and len(terminals) == 1 and init[0][0] < max(shutdown) < terminals[0][0]
                   and last_action < max(shutdown))
    if not bounded:
        issues['session_bounds_not_demonstrated'] += 1
    responded = any(kind == 'assistant.message' and line < max(shutdown, default=0) for line, kind, _ in records)
    if conclusion == 'failure' and bounded and terminals[0][1] != 0:
        if live:
            result['failure_boundary'] = 'post'
        elif not starts and not requests and bounded and result['failure_causes'] != 'unknown' and not responded:
            result['failure_boundary'] = 'pre'
        if result['failure_boundary'] != 'unknown':
            result['failure_runtime_line'] = terminals[0][0]
            result['failure_timing'] = 'runtime_nonzero'
    result['quality_flags'] = '|'.join(sorted(issues))
    result['rq1_screen'] = state == 'readable' and not issues and bounded and responded and result['failure_boundary'] != 'pre'
    result['zero_verified_screen'] = result['rq1_screen'] and not live
    return result
