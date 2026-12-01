"""Reconstruct and summarize agent tool calls declared in an attempt manifest."""

import argparse
import csv
import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path, PurePosixPath
from statistics import mean, median


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = 'avance3-attempts-v1'
PROFILE = 'copilot-stdio-v1'
MAX_TRACE_BYTES = 64 * 1024 * 1024
REPO = re.compile(r'[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+')
IDENTIFIER = re.compile(r'[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,79}')
SHA256 = re.compile(r'[a-f0-9]{64}')
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
MCP = re.compile(r'^([●✗]) ([A-Za-z0-9_.-]{1,80}) \(MCP:\s*([A-Za-z0-9_.-]{1,80})\)$')
SHELL = re.compile(r'^([●✗]) .+? \(shell\)$')
HARNESS_ATTEMPT = re.compile(r'^\[copilot-harness\]\s+attempt\s+(\d+):')
TOOL_CATEGORIES = {
    'github/mcp/search_issues': 'retrieval',
    'github/mcp/list_label': 'retrieval',
    'github/mcp/issue_read': 'retrieval',
    'github/mcp/list_issues': 'retrieval',
    'github/mcp/search_repositories': 'retrieval',
    'local/execution/shell': 'processing',
    'safeoutputs/mcp/add_labels': 'modification',
    'safeoutputs/mcp/add_comment': 'modification',
    'safeoutputs/mcp/noop': 'unclassified',
    'safeoutputs/mcp/report_incomplete': 'unclassified',
}
KEY_FIELDS = ('repository', 'workflow_id', 'run_id', 'run_attempt')
EVENT_FIELDS = KEY_FIELDS + (
    'session', 'segment', 'record_order', 'line', 'trace_path', 'sha256', 'artifact_id',
    'tool', 'category', 'marker',
)
TRACE_FIELDS = KEY_FIELDS + (
    'session', 'trace_path', 'sha256', 'artifact_id', 'profile', 'trace_status',
    'declared_coverage', 'declared_order', 'unrecognized_headers', 'observed_calls',
)
ATTEMPT_FIELDS = KEY_FIELDS + (
    'status', 'conclusion', 'stratum', 'failure_boundary', 'trace_availability',
    'opportunity', 'observed_calls', 'observed_pairs', 'calls', 'distinct_tools', 'pairs',
    'verified_zero', 'rq1_counts', 'rq1_order', 'rq2_counts', 'rq2_order',
)


def valid_repository(value):
    return isinstance(value, str) and REPO.fullmatch(value) and not {'.', '..'}.intersection(value.split('/'))


def positive_int(value):
    return type(value) is int and value > 0


def safe_path(value):
    if not isinstance(value, str) or not value:
        return False
    return all(IDENTIFIER.fullmatch(part) and part not in ('.', '..') for part in value.split('/'))


def protected_output(path):
    resolved = path.resolve()
    protected = [ROOT / 'data' / name for name in ('raw', 'processed')] + [ROOT / 'results', ROOT / '.git']
    if any(resolved.is_relative_to(directory.resolve()) for directory in protected):
        raise ValueError('El destino pertenece a una ruta protegida del Avance 2.')
    return resolved


def file_sha256(path):
    with path.open('rb') as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path, value):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def write_csv(path, fields, rows):
    with path.open('x', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def choose(value, allowed, message):
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(message)
    return value


def validate_trace(trace):
    if not isinstance(trace, dict):
        raise ValueError('Registro de traza inválido.')
    for field in ('session', 'profile'):
        if not isinstance(trace.get(field), str) or not IDENTIFIER.fullmatch(trace[field]):
            raise ValueError('Identificador de sesión o perfil inválido.')
    if not safe_path(trace.get('path')):
        raise ValueError('Ruta relativa de traza inválida.')
    if trace['profile'] == PROFILE and PurePosixPath(trace['path']).name != 'agent-stdio.log':
        raise ValueError('El perfil Copilot solo admite agent-stdio.log.')
    if not isinstance(trace.get('sha256'), str) or not SHA256.fullmatch(trace['sha256']):
        raise ValueError('Falta SHA-256 válido para la traza.')
    if trace.get('artifact_id') is not None and not positive_int(trace['artifact_id']):
        raise ValueError('Identificador de artefacto inválido.')
    choose(trace.get('coverage'), ('sufficient', 'partial', 'unknown'), 'Cobertura inválida.')
    choose(trace.get('order'), ('recorded', 'ambiguous'), 'Orden inválido.')
    breaks = trace.get('break_before', [])
    if not isinstance(breaks, list) or not all(positive_int(line) for line in breaks) or len(set(breaks)) != len(breaks):
        raise ValueError('Interrupciones de trayectoria inválidas.')


def validate_manifest(manifest):
    if not isinstance(manifest, dict) or manifest.get('schema') != SCHEMA or not isinstance(manifest.get('attempts'), list):
        raise ValueError('Esquema del manifiesto desconocido.')
    runs = set()
    paths = set()
    artifacts = set()
    for attempt in manifest['attempts']:
        if not isinstance(attempt, dict) or not valid_repository(attempt.get('repository')) or any(not positive_int(attempt.get(k)) for k in KEY_FIELDS[1:]):
            raise ValueError('Clave de ejecución o intento inválida.')
        run = (attempt['repository'].lower(), attempt['run_id'])
        if run in runs:
            raise ValueError('El manifiesto contiene más de un intento seleccionado del mismo run.')
        runs.add(run)
        for field in ('status', 'conclusion', 'stratum'):
            value = attempt.get(field)
            if value is not None and (not isinstance(value, str) or not IDENTIFIER.fullmatch(value)):
                raise ValueError('Estado, conclusión o estrato inválido.')
        if attempt.get('status') is None:
            raise ValueError('Falta el estado de ejecución.')
        choose(attempt.get('failure_boundary'), ('pre', 'post', 'unknown', 'na'), 'Etapa de fallo inválida.')
        choose(attempt.get('opportunity'), ('observed', 'blocked', 'unknown'), 'Oportunidad de invocar inválida.')
        traces = attempt.get('traces')
        if not isinstance(traces, list):
            raise ValueError('Se requiere una lista explícita de trazas.')
        sessions = set()
        hashes = set()
        for trace in traces:
            validate_trace(trace)
            session, digest, path = trace['session'].lower(), trace['sha256'], trace['path'].lower()
            artifact = trace.get('artifact_id')
            artifact_key = (attempt['repository'].lower(), artifact)
            if session in sessions or digest in hashes or path in paths or (artifact is not None and artifact_key in artifacts):
                raise ValueError('Traza duplicada según sesión, hash, ruta o artefacto.')
            sessions.add(session)
            hashes.add(digest)
            paths.add(path)
            if artifact is not None:
                artifacts.add(artifact_key)
    return manifest['attempts']


def tool_identity(provider, tool_type, name):
    raw = f'{provider.lower()}/{tool_type}/{name.lower()}'
    if raw in TOOL_CATEGORIES:
        return raw, TOOL_CATEGORIES[raw]
    return 'unknown/' + hashlib.sha256(raw.encode('utf-8')).hexdigest(), 'unclassified'


@dataclass
class ParsedTrace:
    status: str
    events: list
    unrecognized: int = 0


def parse_trace(trace, root):
    if trace['profile'] != PROFILE:
        return ParsedTrace('unsupported', [])
    path = (root / PurePosixPath(trace['path'])).resolve()
    if not path.is_relative_to(root):
        return ParsedTrace('unsafe_path', [])
    try:
        with path.open('rb') as stream:
            raw = stream.read(MAX_TRACE_BYTES + 1)
    except FileNotFoundError:
        return ParsedTrace('missing', [])
    except OSError:
        return ParsedTrace('unreadable', [])
    if len(raw) > MAX_TRACE_BYTES:
        return ParsedTrace('size_limit', [])
    if hashlib.sha256(raw).hexdigest() != trace['sha256']:
        return ParsedTrace('digest_mismatch', [])
    return parse_copilot_stdio(raw, trace.get('break_before', []))


def parse_copilot_stdio(raw, break_before=()):
    """Extract identifiable headers from already acquired Copilot stdio bytes."""
    try:
        lines = raw.decode('utf-8-sig').replace('\r\n', '\n').split('\n')
        if raw.endswith(b'\n'):
            lines.pop()
    except UnicodeDecodeError:
        return ParsedTrace('invalid_encoding', [])
    if not any(line.strip() for line in lines):
        return ParsedTrace('empty', [])

    breaks = set(break_before)
    if breaks and max(breaks) > len(lines):
        return ParsedTrace('invalid_boundary', [])
    events = []
    segment = 1
    harness_attempt = None
    unrecognized = 0
    for line_number, raw_line in enumerate(lines, 1):
        line = ANSI.sub('', raw_line)
        retry = HARNESS_ATTEMPT.match(line)
        if retry and harness_attempt is not None and retry[1] != harness_attempt:
            segment += 1
        if retry:
            harness_attempt = retry[1]
        if line_number in breaks:
            segment += 1
        header = line.partition(' · ')[0]
        mcp = MCP.fullmatch(header)
        shell = SHELL.fullmatch(header)
        if mcp:
            tool, category = tool_identity(mcp[3], 'mcp', mcp[2])
            marker = mcp[1]
        elif shell:
            tool, category = tool_identity('local', 'execution', 'shell')
            marker = shell[1]
        else:
            if line.startswith(('● ', '✗ ')):
                unrecognized += 1
                segment += 1
            continue
        events.append({
            'segment': segment, 'record_order': len(events) + 1, 'line': line_number,
            'tool': tool, 'category': category, 'marker': 'reported_rejection' if marker == '✗' else 'call',
        })
    status = 'partial' if unrecognized or not raw.endswith(b'\n') else 'readable'
    return ParsedTrace(status, events, unrecognized)


@dataclass
class ObservedAttempt:
    summary: dict
    traces: list
    events: list
    pairs: list


def reconstruct(attempt, root):
    key = {name: attempt[name] for name in KEY_FIELDS}
    key['repository'] = key['repository'].lower()
    trace_rows = []
    events = []
    pairs = []
    for trace in sorted(attempt['traces'], key=lambda item: item['session']):
        parsed = parse_trace(trace, root)
        locator = {**key, 'session': trace['session'], 'trace_path': trace['path'],
                   'sha256': trace['sha256'], 'artifact_id': trace.get('artifact_id')}
        identifiable = parsed.status in ('readable', 'partial')
        trace_rows.append({
            **locator, 'profile': trace['profile'], 'trace_status': parsed.status,
            'declared_coverage': trace['coverage'], 'declared_order': trace['order'],
            'unrecognized_headers': parsed.unrecognized,
            'observed_calls': len(parsed.events) if identifiable else None,
        })
        events.extend({**locator, **event} for event in parsed.events)
        if trace['order'] == 'recorded':
            pairs.extend((a, b) for a, b in pairwise(parsed.events) if a['segment'] == b['segment'])

    observed = any(row['observed_calls'] is not None for row in trace_rows)
    sufficient = bool(trace_rows) and all(row['trace_status'] == 'readable' and row['declared_coverage'] == 'sufficient' for row in trace_rows)
    ordered = sufficient and all(row['declared_order'] == 'recorded' for row in trace_rows)
    opportunity = 'observed' if events else attempt['opportunity']
    boundary = attempt['failure_boundary']
    conflict = (bool(events) and (boundary == 'pre' or attempt['opportunity'] == 'blocked')) or (sufficient and not events and boundary == 'post')
    r1 = sufficient and opportunity == 'observed' and attempt['status'] == 'completed' and not conflict
    conclusion = attempt.get('conclusion')
    r2 = r1 and bool(events) and bool(attempt.get('stratum')) and (conclusion == 'success' or (conclusion == 'failure' and boundary == 'post'))
    # An unbounded session may still support a diagnostic log-order pair, but never an analytical pair.
    observed_order = any(row['observed_calls'] is not None and row['declared_order'] == 'recorded' for row in trace_rows)
    summary = {
        **key, 'status': attempt['status'], 'conclusion': conclusion, 'stratum': attempt.get('stratum'),
        'failure_boundary': boundary, 'trace_availability': (
            'evidence_conflict' if conflict else 'sufficient' if sufficient else 'limited' if observed
            else 'unavailable' if trace_rows else 'absent'
        ),
        'opportunity': opportunity, 'observed_calls': len(events) if observed else None,
        'observed_pairs': len(pairs) if observed_order else None,
        'calls': len(events) if r1 else None, 'distinct_tools': len({e['tool'] for e in events}) if r1 else None,
        'pairs': len(pairs) if r1 and ordered else None,
        'verified_zero': r1 and not events, 'rq1_counts': r1, 'rq1_order': r1 and ordered,
        'rq2_counts': r2, 'rq2_order': r2 and ordered,
    }
    return ObservedAttempt(summary, trace_rows, events, pairs)


def quantile(values, probability):
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    lower = int(position)
    return ordered[lower] + (position - lower) * (ordered[min(lower + 1, len(ordered) - 1)] - ordered[lower])


def variability(values):
    if not values:
        return {'n': 0, 'median': None, 'q1': None, 'q3': None, 'iqr': None}
    q1, q3 = quantile(values, .25), quantile(values, .75)
    return {'n': len(values), 'median': median(values), 'q1': q1, 'q3': q3, 'iqr': q3-q1}


def frequency(attempts, field):
    total = Counter()
    support = Counter()
    for a in attempts:
        values = Counter(event[field] for event in a.events)
        total.update(values)
        support.update(values.keys())
    return [
        {'value': value, 'count': count, 'event_denominator': total.total(), 'share': count/total.total(),
         'run_support': support[value], 'run_denominator': len(attempts), 'prevalence': support[value]/len(attempts)}
        for value, count in sorted(total.items())
    ]


def transition_table(attempts, field):
    counts = Counter()
    support = Counter()
    outgoing = Counter()
    with_pairs = sum(bool(a.pairs) for a in attempts)
    for a in attempts:
        values = Counter((x[field], y[field]) for x, y in a.pairs)
        counts.update(values)
        support.update(values.keys())
        outgoing.update(x[field] for x, _ in a.pairs)
    return [
        {'from': x, 'to': y, 'count': count, 'pair_denominator': counts.total(), 'share': count/counts.total(),
         'source_denominator': outgoing[x], 'conditional_probability': count/outgoing[x],
         'run_support': support[x, y], 'runs_with_pairs': with_pairs, 'prevalence': support[x, y]/with_pairs}
        for (x, y), count in sorted(counts.items())
    ]


def compare_proportions(success, failure, pairwise_metric):
    # Each selected run contributes equally, including a zero for an unobserved category or pair.
    def counts_by_run(attempts):
        if pairwise_metric:
            return [Counter((a['tool'], b['tool']) for a, b in run.pairs) for run in attempts]
        return [Counter(event['category'] for event in run.events) for run in attempts]

    groups = [counts_by_run(attempts) for attempts in (success, failure)]
    values = sorted({value for group in groups for counts in group for value in counts})
    result = []
    for value in values:
        s, f = [mean(counts[value]/counts.total() for counts in group) if group else None for group in groups]
        result.append({'value': value, 'success_mean_share': s, 'failure_mean_share': f,
                       'difference_pp': (f-s)*100 if s is not None and f is not None else None})
    return result


def summarize(attempts):
    reached = [a for a in attempts if a.summary['rq1_counts']]
    ordered = [a for a in attempts if a.summary['rq1_order']]
    stratified = defaultdict(list)
    for a in attempts:
        key = a.summary
        if key['stratum']:
            stratified[key['repository'], key['workflow_id'], key['stratum']].append(a)
    comparisons = []
    for (repo, workflow, stratum), group in sorted(stratified.items()):
        s, f = [[a for a in group if a.summary['rq2_counts'] and a.summary['conclusion'] == c] for c in ('success', 'failure')]
        sp, fp = [[a for a in subset if a.summary['rq2_order'] and a.pairs] for subset in (s, f)]
        sv, fv = [variability([a.summary['calls'] for a in subset]) for subset in (s, f)]
        comparisons.append({
            'repository': repo, 'workflow_id': workflow, 'stratum': stratum,
            'counts_success': sv, 'counts_failure': fv,
            'difference_medians': fv['median']-sv['median'] if s and f else None,
            'categories': compare_proportions(s, f, False),
            'runs_with_pairs_success': len(sp), 'runs_with_pairs_failure': len(fp),
            'transition_support_success': transition_table(sp, 'tool'),
            'transition_support_failure': transition_table(fp, 'tool'),
            'transitions': compare_proportions(sp, fp, True),
        })
    return {
        'schema': 'avance3-analysis-v1', 'attempts': len(attempts),
        'diagnostic': {'observed_calls': sum(len(a.events) for a in attempts), 'recorded_pairs': sum(len(a.pairs) for a in attempts)},
        'rq1': {'runs_counts': len(reached), 'runs_order': len(ordered), 'runs_with_pairs': sum(bool(a.pairs) for a in ordered),
                'distinct_tools': len({event['tool'] for a in reached for event in a.events}),
                'calls_variability': variability([a.summary['calls'] for a in reached]),
                'distinct_tools_variability': variability([a.summary['distinct_tools'] for a in reached]),
                'frequency_tools': frequency(reached, 'tool'), 'frequency_categories': frequency(reached, 'category'),
                'tool_transitions': transition_table(ordered, 'tool'), 'category_transitions': transition_table(ordered, 'category')},
        'rq2': {'runs_counts_eligible': dict(Counter(a.summary['conclusion'] for a in attempts if a.summary['rq2_counts'])),
                'strata': comparisons},
    }


def pilot_manifest(root):
    with (root / 'data/processed/runs.csv').open(encoding='utf-8-sig', newline='') as stream:
        legacy = list(csv.DictReader(stream))
    attempts = []
    for row in legacy:
        path = f"data/raw/run-{int(row['run_id'])}/agent-stdio.log"
        trace = root / path
        failed = row['conclusion'] == 'failure'
        attempts.append({
            'repository': 'apache/cloudstack', 'workflow_id': 297795967,
            'run_id': int(row['run_id']), 'run_attempt': 1, 'status': 'completed',
            'conclusion': row['conclusion'], 'stratum': None,
            'failure_boundary': 'pre' if failed else 'na', 'opportunity': 'blocked' if failed else 'unknown',
            'traces': [{'session': 'agent', 'path': path, 'profile': PROFILE, 'sha256': file_sha256(trace),
                        'coverage': 'unknown', 'order': 'recorded'}] if trace.is_file() else [],
        })
    return {'schema': SCHEMA, 'origin': 'Preserved Stage 2 pilot; attempt 1 was verified in Phase 00', 'attempts': attempts}


def analyze(manifest, source_root, output):
    attempts = validate_manifest(manifest)
    source_root = source_root.resolve(strict=True)
    result = [reconstruct(a, source_root) for a in sorted(attempts, key=lambda a: (a['repository'].lower(), a['run_id']))]
    output = protected_output(output)
    output.mkdir()
    write_csv(output / 'events.csv', EVENT_FIELDS, (event for attempt in result for event in attempt.events))
    write_csv(output / 'traces.csv', TRACE_FIELDS, (trace for attempt in result for trace in attempt.traces))
    write_csv(output / 'attempts.csv', ATTEMPT_FIELDS, (a.summary for a in result))
    summary = summarize(result)
    write_json(output / 'analysis.json', summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    pilot = commands.add_parser('pilot-manifest')
    pilot.add_argument('--output', required=True, type=Path)
    analysis = commands.add_parser('analyze')
    analysis.add_argument('--manifest', required=True, type=Path)
    analysis.add_argument('--source-root', required=True, type=Path)
    analysis.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.action == 'pilot-manifest':
            write_json(protected_output(args.output), pilot_manifest(ROOT))
        else:
            with args.manifest.open(encoding='utf-8-sig') as stream:
                manifest = json.load(stream)
            summary = analyze(manifest, args.source_root, args.output)
            print(json.dumps(summary['diagnostic']))
    except (ValueError, OSError) as exc:
        parser.exit(1, f'Error: {exc}\n')


if __name__ == '__main__':
    main()
