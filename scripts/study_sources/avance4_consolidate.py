"""Create traceable, redacted datasets from the Fase 04 acquisition checkpoints."""

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import quote

from .avance3_acquire import RemoteError, get_json
from .avance3_pipeline import file_sha256, write_csv, write_json
from .avance4_collect import bounded_map, candidates, local_name, quota, read_json, read_screen
from .avance4_session import LEGACY_TRANSITIONS, analyze_zip, utc_timestamp


KEY = ('repository', 'workflow_id', 'run_id', 'run_attempt')
RUN = KEY + (
    'workflow_path', 'ghawh_id', 'created_at', 'updated_at', 'event', 'head_sha', 'conclusion', 'sample_batch',
    'run_url', 'artifact_id', 'expires_at', 'acquired_at_utc', 'artifact_state', 'artifact_sha256',
    'published_digest_verified', 'artifact_bytes', 'profile', 'trace_member', 'trace_sha256',
    'native_member', 'native_sha256', 'session_state', 'native_state', 'native_correspondence',
    'quality_flags', 'failure_boundary', 'failure_causes', 'classification_source', 'failure_timing',
    'failure_runtime_line', 'first_invocation_utc', 'failed_job_id', 'failed_step_number', 'failed_step_started_at',
    'outcome_group', 'pair_basis',
    'observed_calls', 'observed_pairs', 'parallel_batches', 'zero_verified_screen', 'rq1_screen',
    'orderable_pairs_screen', 'rq2_candidate', 'matched_rq2_screen', 'matched_rq2_order_screen', 'configuration_blob_sha',
    'adjudication_status',
)
EVENT = KEY + ('artifact_id', 'profile', 'trace_member', 'trace_sha256', 'invocation_id',
               'request_line', 'line', 'segment', 'record_order', 'tool', 'category',
               'batch_size', 'complete_line', 'invocation_outcome', 'rq1_screen', 'matched_rq2_screen')
PAIR = KEY + ('artifact_id', 'profile', 'trace_member', 'trace_sha256', 'segment',
              'from_id', 'to_id', 'from_line', 'to_line', 'from_tool', 'to_tool',
              'from_category', 'to_category', 'pair_basis', 'rq1_order_screen', 'rq2_order_screen')
SELECTION = KEY + ('workflow_path', 'conclusion', 'created_at', 'sample_batch', 'acquisition', 'reason',
                   'rq1_screen', 'rq2_candidate', 'matched_rq2_screen', 'rq2_reason')
WORKFLOW = ('repository', 'ghawh_id', 'repository_state', 'workflow_id', 'workflow_path',
            'catalog_engine', 'catalog_lock_sha', 'catalog_state', 'workflow_state',
            'api_total_count', 'listed_count', 'acquired')
COVERAGE = ('repository', 'workflow_id', 'workflow_path', 'listed', 'acquired', 'success',
            'failure', 'other', 'agent_archives', 'structured_corresponding',
            'rq1_screen', 'rq1_success', 'rq1_failure', 'rq1_with_pairs',
            'failure_pre', 'failure_post', 'success_verified_zero', 'success_zero_unconfirmed',
            'missing_incomplete', 'observed_invocations', 'observed_pairs', 'rq2_matched_success', 'rq2_matched_failure')
SAFE_SHA = re.compile(r'[a-f0-9]{40}')
SETUP_STEP = re.compile(
    r'(?:^|\\b)(?:install github copilot cli|validate workflow|validate configuration|checkout repository|'
    r'set up job|setup agent environment|configure agent|compile agentic workflow|validate dispatch inputs)(?:$|\\b)', re.I
)


def key_for(run):
    return {'repository': run['repository'], 'workflow_id': run['workflow_id'],
            'run_id': run['id'], 'run_attempt': run['run_attempt']}


def workflow_key(run):
    return run['repository'], run['workflow_id']


def fallback_failure(acq):
    for job in acq['jobs'].get('rows', []):
        for step in job['steps']:
            if step['conclusion'] == 'failure' and SETUP_STEP.search(step['name']):
                reason = 'configuration' if re.search(r'validate|configur|compile', step['name'], re.I) else 'infrastructure'
                agent_step = any(re.search(r'execute.*(?:agent|copilot)|run (?:github )?copilot|run agent', s['name'], re.I)
                                 and s['conclusion'] != 'skipped' for s in job['steps'])
                if not agent_step:
                    return reason, 'jobs_setup_failure_agent_activity_unverified'
    return 'unknown', 'insufficient'


def later_failed_step(acquisition, metadata):
    first = utc_timestamp(metadata.get('first_invocation_utc'))
    failed_jobs = [job for job in acquisition['jobs'].get('rows', []) if job['conclusion'] == 'failure']
    if not first or not failed_jobs:
        return None
    pending = [(job, [step for step in job['steps'] if step['conclusion'] == 'failure']) for job in failed_jobs]
    if any(not steps for _, steps in pending):
        return None
    steps = [(utc_timestamp(step['started_at']), job, step) for job, failed in pending for step in failed]
    if any(time is None or time <= first for time, _, _ in steps):
        return None
    _, job, step = min(steps, key=lambda item: (item[0], item[1]['id'], item[2]['number']))
    return job, step


def inspect(run, raw):
    folder = raw / local_name(run)
    checkpoint = folder / 'acquisition.json'
    if not checkpoint.exists():
        return None
    acq = read_json(checkpoint)
    key = key_for(run)
    if any(acq[k] != key[k] for k in ('repository', 'run_id', 'run_attempt')):
        raise ValueError('Acquisition checkpoint key mismatch.')
    artifact = acq['agent_artifact']
    artifact_id = acq.get('artifact_id')
    asset = next((r for r in acq.get('inventory', {}).get('rows', []) if r.get('id') == artifact_id), {})
    if artifact['state'] == 'saved':
        path = folder / 'agent.zip'
        if file_sha256(path) != artifact['sha256']:
            raise ValueError('Original ZIP does not agree with its acquisition checksum.')
        metadata = analyze_zip(path, run['conclusion'], tuple(key.values()))
    else:
        metadata = {}
    events, pairs = metadata.pop('events', []), metadata.pop('pairs', [])
    failure_source = ''
    if run['conclusion'] == 'failure':
        downstream = later_failed_step(acq, metadata) if metadata.get('failure_boundary') != 'post' else None
        if downstream:
            job, step = downstream
            cause = metadata.get('failure_causes', 'unknown')
            label = 'safe_outputs_postprocess' if re.search(r'safe.output', step['name'], re.I) else 'downstream_step'
            metadata.update(failure_boundary='post', failure_timing='runner_step_after_tool',
                            failed_job_id=job['id'], failed_step_number=step['number'],
                            failed_step_started_at=step['started_at'],
                            failure_causes=label if cause == 'unknown' else f'{cause}|{label}')
            failure_source = 'structured_agent_session+github_actions_jobs'
        elif metadata.get('failure_causes') not in (None, 'unknown') or metadata.get('failure_boundary') in ('pre', 'post'):
            failure_source = 'legacy_harness_log' if metadata.get('pair_basis') == LEGACY_TRANSITIONS else 'structured_agent_session'
        else:
            cause, failure_source = fallback_failure(acq)
            metadata['failure_causes'] = cause
    count = metadata.get('observed_calls')
    screen = bool(metadata.get('rq1_screen') and artifact.get('published_digest_verified'))
    zero = bool(screen and metadata.get('zero_verified_screen'))
    phase = metadata.get('failure_boundary', 'unknown' if run['conclusion'] == 'failure' else 'na')
    if run['conclusion'] not in ('success', 'failure'):
        group = 'other_technical_conclusion'
    elif run['conclusion'] == 'success' and zero:
        group = 'success_zero_verified_screen'
    elif run['conclusion'] == 'success' and screen:
        group = 'success_analyzable_screen'
    elif run['conclusion'] == 'failure' and phase in ('pre', 'post'):
        group = f'failure_{phase}_instrumental'
    elif run['conclusion'] == 'success' and count == 0:
        group = 'success_no_captured_calls_coverage_unknown'
    else:
        group = 'missing_or_incomplete_evidence'
    result = {**key, **{name: run[name] for name in ('ghawh_id', 'created_at', 'updated_at', 'event', 'head_sha', 'conclusion')},
              'workflow_path': run['path'], 'run_url': f"https://github.com/{key['repository']}/actions/runs/{key['run_id']}/attempts/{key['run_attempt']}",
              'artifact_id': artifact_id, 'expires_at': asset.get('expires_at'), 'acquired_at_utc': acq['acquired_at_utc'],
              'artifact_state': artifact['state'], 'artifact_sha256': artifact.get('sha256'),
              'published_digest_verified': artifact.get('published_digest_verified'),
              'artifact_bytes': artifact.get('size_in_bytes'), 'classification_source': failure_source,
              'outcome_group': group, 'rq2_candidate': screen and bool(count) and (
                  run['conclusion'] == 'success' or (run['conclusion'] == 'failure' and phase == 'post')),
              'adjudication_status': 'pending_independent_review', **metadata}
    result.update(rq1_screen=screen, failure_boundary=phase, zero_verified_screen=zero,
                  orderable_pairs_screen=bool(screen and pairs and metadata.get('pair_basis') != LEGACY_TRANSITIONS),
                  configuration_blob_sha='', matched_rq2_screen=False, matched_rq2_order_screen=False)
    return result, events, pairs


def matching_key(row, use_config=False):
    key = workflow_key(row) + (row['profile'], row['event'])
    return key + (row['configuration_blob_sha'],) if use_config else key


def candidate_strata(rows, use_config=False):
    grouped = defaultdict(list)
    for row in rows:
        if row['rq2_candidate'] and (not use_config or row['configuration_blob_sha']):
            grouped[matching_key(row, use_config)].append(row)
    return {key: group for key, group in grouped.items() if {r['conclusion'] for r in group} == {'success', 'failure'}}


def verify_configs(runs, raw, output):
    screened = candidate_strata([value[0] for run in runs if (value := inspect(run, raw)) is not None])
    values = sorted({(row['repository'], row['workflow_path'], row['head_sha']) for group in screened.values() for row in group})
    before = quota()
    def verify(item):
        repo, path, commit = item
        try:
            record = get_json(f'/repos/{repo}/contents/{quote(path, safe="/")}?ref={quote(commit, safe="")}')
            sha = record.get('sha', '') if isinstance(record, dict) and record.get('path') == path else ''
            return {'repository': repo, 'workflow_path': path, 'head_sha': commit,
                    'sha': sha if SAFE_SHA.fullmatch(sha) else '', 'state': 'verified' if SAFE_SHA.fullmatch(sha) else 'invalid_record'}
        except RemoteError as exc:
            if str(exc) == 'http_429':
                raise
            return {'repository': repo, 'workflow_path': path, 'head_sha': commit, 'sha': '', 'state': str(exc)}
    records = bounded_map(verify, values, 2)
    write_json(output, {'quota_before': before, 'quota_after': quota(), 'configs': records})
    print(f'{len(screened)} preliminary strata, {len(records)} configuration queries', flush=True)


def decision(run, found, planned, preliminary, matched):
    row = {**key_for(run), 'workflow_path': run['path'], 'conclusion': run['conclusion'],
           'created_at': run['created_at'], 'sample_batch': planned.get(run['id'], '')}
    if found is None:
        reason = run['candidate_reason'] or ('planned_not_acquired' if run['id'] in planned else 'not_drawn_under_cap')
        return {**row, 'acquisition': 'not_acquired', 'reason': reason,
                'rq1_screen': False, 'rq2_candidate': False, 'matched_rq2_screen': False, 'rq2_reason': 'not_acquired'}
    reason = found['artifact_state']
    if found['rq1_screen']:
        reason = 'passed_structural_coverage_screen_pending_review'
    elif reason == 'saved':
        reason = found.get('quality_flags') or (
            'failure_prior_to_activity' if found['failure_boundary'] == 'pre' else found.get('session_state') or 'coverage_not_established')
        if reason == 'readable':
            reason = 'coverage_or_published_digest_not_established'
    if found['matched_rq2_screen']:
        rq2_reason = 'matched_workflow_event_profile_lock_pending_review'
    elif not found['rq2_candidate']:
        rq2_reason = 'no_supported_activity_or_technical_outcome'
    elif matching_key(found) not in preliminary:
        rq2_reason = 'no_opposite_outcome_within_workflow_event_profile'
    elif not found['configuration_blob_sha']:
        rq2_reason = 'configuration_unverified'
    elif matching_key(found, True) not in matched:
        rq2_reason = 'no_opposite_outcome_with_same_configuration'
    return {**row, 'acquisition': 'attempted', 'reason': reason, 'rq1_screen': found['rq1_screen'],
            'rq2_candidate': found['rq2_candidate'], 'matched_rq2_screen': found['matched_rq2_screen'], 'rq2_reason': rq2_reason}


def coverage_for(rows, registry):
    data = []
    for wf in registry:
        key = workflow_key(wf)
        cohort = [r for r in rows if workflow_key(r) == key]
        if not cohort and not wf['listed_count']:
            continue
        primary = next(r for r in (wf, *cohort))
        data.append({**{field: primary[field] for field in ('repository', 'workflow_id', 'workflow_path')},
                     'listed': wf['listed_count'], 'acquired': len(cohort),
                     'success': sum(r['conclusion'] == 'success' for r in cohort),
                     'failure': sum(r['conclusion'] == 'failure' for r in cohort),
                     'other': sum(r['conclusion'] not in ('failure', 'success') for r in cohort),
                     'agent_archives': sum(r['artifact_state'] == 'saved' for r in cohort),
                     'structured_corresponding': sum(bool(r.get('native_correspondence')) for r in cohort),
                     'rq1_screen': sum(r['rq1_screen'] for r in cohort),
                     'rq1_success': sum(r['rq1_screen'] and r['conclusion'] == 'success' for r in cohort),
                     'rq1_failure': sum(r['rq1_screen'] and r['conclusion'] == 'failure' for r in cohort),
                     'rq1_with_pairs': sum(r['orderable_pairs_screen'] for r in cohort),
                     'failure_pre': sum(r['failure_boundary'] == 'pre' for r in cohort),
                     'failure_post': sum(r['failure_boundary'] == 'post' for r in cohort),
                     'success_verified_zero': sum(r['zero_verified_screen'] and r['conclusion'] == 'success' for r in cohort),
                     'success_zero_unconfirmed': sum(r['outcome_group'] == 'success_no_captured_calls_coverage_unknown' for r in cohort),
                     'missing_incomplete': sum(r['outcome_group'] == 'missing_or_incomplete_evidence' for r in cohort),
                     'observed_invocations': sum(r.get('observed_calls') or 0 for r in cohort),
                     'observed_pairs': sum(r.get('observed_pairs') or 0 for r in cohort),
                     'rq2_matched_success': sum(r['matched_rq2_screen'] and r['conclusion'] == 'success' for r in cohort),
                     'rq2_matched_failure': sum(r['matched_rq2_screen'] and r['conclusion'] == 'failure' for r in cohort)})
    return data


def consolidate(runs, screen_files, raw, plans, configs, output):
    selected = {}
    for plan in plans:
        manifest = read_json(plan)
        for identifier in manifest['selected']:
            selected[identifier] = manifest.get('sampling_label', 'primary')
    inspections = {run['id']: value for run in runs if (not plans or run['id'] in selected)
                   and (value := inspect(run, raw)) is not None}
    rows = [item[0] for item in inspections.values()]
    versions = {(r['repository'], r['workflow_path'], r['head_sha']): r['sha']
                for r in (read_json(configs)['configs'] if configs else [])}
    for row in rows:
        row['configuration_blob_sha'] = versions.get((row['repository'], row['workflow_path'], row['head_sha']), '')
    preliminary, matched = candidate_strata(rows), candidate_strata(rows, True)
    for group in matched.values():
        has_both_orders = {r['conclusion'] for r in group if r['orderable_pairs_screen']} == {'success', 'failure'}
        for row in group:
            row['matched_rq2_screen'] = True
            row['matched_rq2_order_screen'] = has_both_orders and row['orderable_pairs_screen']
    for row in rows:
        row['sample_batch'] = selected.get(row['run_id'], '')
    decisions = [decision(run, inspections.get(run['id'], (None,))[0], selected, preliminary, matched) for run in runs]
    registry = []
    counts = Counter(workflow_key(row) for row in rows)
    for repo in read_screen(screen_files):
        for wf in repo['paths']:
            registry.append({**{f: repo[f] for f in ('repository', 'repository_state', 'ghawh_id')},
                             **{f: wf.get(f) for f in WORKFLOW if f not in repo and f not in ('workflow_path', 'acquired')},
                             'workflow_path': wf['path'], 'acquired': counts[(repo['repository'], wf.get('workflow_id'))]})
    events, pairs = [], []
    for row, ee, pp in inspections.values():
        locator = {k: row.get(k) for k in KEY + ('artifact_id', 'profile', 'trace_member', 'trace_sha256',
                                                'rq1_screen', 'matched_rq2_screen')}
        events.extend({**locator, **ev} for ev in ee)
        pairs.extend({**locator, 'segment': a['segment'], 'pair_basis': row['pair_basis'],
                      'rq1_order_screen': row['orderable_pairs_screen'], 'rq2_order_screen': row['matched_rq2_order_screen'],
                      **{f'from_{field}': a[field] for field in ('line', 'tool', 'category')},
                      **{f'to_{field}': b[field] for field in ('line', 'tool', 'category')},
                      'from_id': a['invocation_id'], 'to_id': b['invocation_id']} for a, b in pp)
    aggregates = coverage_for(rows, registry)
    output.mkdir()
    for file, fields, table in (('ejecuciones', RUN, rows), ('invocaciones', EVENT, events),
                                 ('transiciones', PAIR, pairs), ('repositorios_workflows', WORKFLOW, registry),
                                 ('inclusiones_exclusiones', SELECTION, decisions), ('cobertura_por_workflow', COVERAGE, aggregates)):
        write_csv(output / f'{file}.csv', fields, ({name: row.get(name) for name in fields} for row in table))
    report = {
        'screened_repositories': len(read_screen(screen_files)), 'listed_workflows': len(aggregates),
        'acquired_repositories': len({row['repository'] for row in rows}), 'acquired_workflows': len(counts),
        'totals': {key: sum(row[key] for row in aggregates) for key in COVERAGE[3:]},
        'artifact_states': dict(Counter(row['artifact_state'] for row in rows)),
        'groups': dict(Counter(row['outcome_group'] for row in rows)),
        'failure_causes': dict(Counter(cause for row in rows if row['conclusion'] == 'failure'
                                       for cause in (row.get('failure_causes') or 'unknown').split('|'))),
        'rq2_candidate': dict(Counter(row['conclusion'] for row in rows if row['rq2_candidate'])),
        'rq2_preliminary_strata': len(preliminary), 'rq2_matched_strata': len(matched),
        'decision_reasons': dict(Counter(row['reason'] for row in decisions)),
        'sample_batches': dict(Counter(row['sample_batch'] for row in rows)),
        'rq1_screen_invocations': sum(bool(e['rq1_screen']) for e in events),
        'rq1_screen_pairs': sum(bool(e['rq1_order_screen']) for e in pairs),
        'matched_rq2_pairs': dict(Counter(row['conclusion'] for row in rows if row['matched_rq2_order_screen'])),
        'adjudicated_researcher_rows': 0,
    }
    write_json(output / 'control_calidad.json', report)
    print(json.dumps(report, ensure_ascii=True), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('match', 'consolidate'))
    parser.add_argument('--screen', type=Path, nargs='+', required=True)
    parser.add_argument('--raw', type=Path, required=True)
    parser.add_argument('--plans', type=Path, nargs='*', default=[])
    parser.add_argument('--configs', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    inputs = [run for group in candidates(args.screen).values() for run in group]
    if len({run['id'] for run in inputs}) != len(inputs):
        raise ValueError('Duplicate run IDs across listed workflows.')
    if args.action == 'match':
        verify_configs(inputs, args.raw, args.output)
    else:
        consolidate(inputs, args.screen, args.raw, args.plans, args.configs, args.output)
