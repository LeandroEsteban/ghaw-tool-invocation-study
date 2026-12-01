"""Screen and collect a bounded Actions corpus from the pinned GHAW-H catalogue."""

import argparse
import concurrent.futures
import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from zipfile import BadZipFile

from .avance3_acquire import (
    ARTIFACT_FIELDS, MAX_ZIP_BYTES, RemoteError, artifact_matches_attempt, download_zip,
    get_json, get_pages, jobs_record, pick,
)
from .avance3_pipeline import ROOT, file_sha256, write_json
from .avance4_catalog import REVISION, SEED, rank


START = '2026-09-01T00:00:00Z'
CUTOFF = '2026-11-29T23:00:00Z'
HISTORICAL = ROOT / 'data/avance3/fuente/ids_piloto.json'
RUN_FIELDS = ('id', 'run_attempt', 'status', 'conclusion', 'event', 'path', 'head_sha',
              'created_at', 'updated_at', 'run_started_at')


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def bounded_map(function, records, workers):
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(function, records))


def quota():
    limits = get_json('/rate_limit')['resources']['core']
    if limits['remaining'] < 150:
        raise RuntimeError('GitHub core quota below 150; stop before requesting a further batch.')
    return {k: limits[k] for k in ('limit', 'remaining', 'reset')}


def check_window(start, end):
    for value in (start, end):
        stamp = datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ')
        if stamp.strftime('%Y-%m-%dT%H:%M:%SZ') != value:
            raise ValueError('Use UTC timestamps in YYYY-MM-DDTHH:MM:SSZ format.')
    if start > end:
        raise ValueError('The window end precedes its start.')
    return start, end


def available_runs(repo, workflow, window_start, window_end):
    query = urlencode({'per_page': 100, 'status': 'completed', 'created': f'{window_start}..{window_end}'})
    pages = get_json(f'/repos/{repo}/actions/workflows/{workflow}/runs?{query}', pages=True)
    returned = {}
    for page in pages:
        for row in page['workflow_runs']:
            if row.get('workflow_id') == workflow:
                returned[row['id']] = {key: row.get(key) for key in RUN_FIELDS}
    reported = pages[0]['total_count'] if pages else 0
    return list(returned.values()), reported


def screen_repository(candidate, window_start, window_end):
    repo = candidate['repository']
    row = {**candidate, 'repository_state': 'pending'}
    if not any(p['catalog_state'] == 'candidate' for p in row['paths']):
        row['repository_state'] = 'no_catalog_copilot'
        return row
    try:
        scope = get_json(f'/repos/{repo}')
        if scope.get('private') is not False or scope.get('visibility') not in (None, 'public'):
            row['repository_state'] = 'not_public'
            return row
        if str(scope.get('full_name', '')).lower() != repo or scope.get('archived'):
            row['repository_state'] = 'archived_or_renamed'
            return row
        observed = get_pages(f'/repos/{repo}/actions/workflows', 'workflows')
    except RemoteError as exc:
        if str(exc) == 'http_429':
            raise
        row['repository_state'] = str(exc)
        return row
    row['repository_state'] = 'screened'
    actions = {w['path']: w for w in observed}
    attempts = 0
    for path in row['paths']:
        if path['catalog_state'] != 'candidate':
            path['workflow_state'] = path['catalog_state']
            continue
        wf = actions.get(path['path'])
        if wf is None or wf['state'] != 'active':
            path['workflow_state'] = 'not_listed_or_inactive'
            continue
        path['workflow_id'] = wf['id']
        if attempts >= 3:
            path['workflow_state'] = 'workflow_screen_cap'
            continue
        attempts += 1
        try:
            runs, reported = available_runs(repo, wf['id'], window_start, window_end)
        except RemoteError as exc:
            if str(exc) == 'http_429':
                raise
            path['workflow_state'] = str(exc)
            continue
        path.update(workflow_state='listed' if runs else 'no_completed_in_window',
                    listed_count=len(runs), api_total_count=reported, runs=runs)
    return row


def screen(catalog, start, stop, workers, output, window_start=START, window_end=CUTOFF):
    check_window(window_start, window_end)
    remaining_before = quota()
    candidates = read_json(catalog)
    if candidates['revision'] != REVISION or candidates['seed'] != SEED:
        raise ValueError('Wrong catalogue revision or seed.')
    sample = candidates['repositories'][start:stop]
    repos = bounded_map(lambda row: screen_repository(row, window_start, window_end), sample, workers)
    boundary = {'window_start': window_start, 'window_end': window_end, 'rank_start': start, 'rank_stop': stop,
                'quota_before': remaining_before, 'quota_after': quota(), 'repositories': repos}
    write_json(output, boundary)
    for r in repos:
        summary = [(w['path'].split('/')[-1], w.get('listed_count')) for w in r['paths'] if 'listed_count' in w]
        print(r['repository'], r['repository_state'], summary, flush=True)


def screen_data(paths):
    files = [read_json(path) for path in paths]
    windows = {check_window(f['window_start'], f['window_end']) for f in files}
    if len(windows) != 1:
        raise ValueError('All screen files must belong to the same collection window.')
    repositories = [row for f in files for row in f['repositories']]
    if len({row['repository'] for row in repositories}) != len(repositories):
        raise ValueError('Screen slices overlap.')
    return next(iter(windows)), repositories


def read_screen(paths):
    return screen_data(paths)[1]


def candidates(paths):
    pilot = read_json(HISTORICAL)
    historical = set(pilot['run_ids'])
    (window_start, window_end), repositories = screen_data(paths)
    groups = {}
    for repo in repositories:
        for wf in repo['paths']:
            entries = []
            for run in wf.get('runs', []):
                reason = ''
                if not (window_start <= (run['created_at'] or '') <= window_end):
                    reason = 'outside_window'
                elif not run['updated_at'] or run['updated_at'] > window_end:
                    reason = 'not_completed_at_cutoff'
                elif run['status'] != 'completed' or not run['conclusion']:
                    reason = 'not_completed_at_cutoff'
                elif run['id'] in historical and repo['repository'] == pilot['repository']:
                    reason = 'historical_pilot_id'
                elif run['run_attempt'] != 1:
                    reason = 'rerun_attempt_binding_not_established'
                elif run['path'] != wf['path']:
                    reason = 'workflow_path_changed'
                entries.append({**run, 'repository': repo['repository'], 'workflow_id': wf['workflow_id'],
                                'ghawh_id': repo['ghawh_id'], 'candidate_reason': reason})
            if entries:
                key = repo['repository'], wf['workflow_id']
                groups[key] = sorted(entries, key=lambda r: rank(*key, r['id']))
    return groups


def choose_runs(groups, cap, limit):
    eligible = [[r for r in rows if not r['candidate_reason']][:cap] for rows in groups.values()]
    return [rows[n] for n in range(cap) for rows in eligible if len(rows) > n][:limit]


def local_name(run):
    return f"run-{run['id']}-attempt-{run['run_attempt']}"


def acquire_run(run, root):
    directory = root / local_name(run)
    directory.mkdir(exist_ok=True)
    checkpoint = directory / 'acquisition.json'
    if checkpoint.is_file():
        return read_json(checkpoint)
    repo, run_id = run['repository'], run['id']
    attempt = run['run_attempt']
    base = f'/repos/{repo}/actions'
    endpoint = f'{base}/runs/{run_id}'
    out = {'run_id': run_id, 'run_attempt': attempt, 'repository': repo,
           'acquired_at_utc': datetime.now(timezone.utc).isoformat(),
           'artifact_id': '', 'agent_artifact': {'state': 'not_checked'}, 'jobs': {'state': 'not_requested'}}
    try:
        inventory = get_pages(endpoint + '/artifacts', 'artifacts')
        out['inventory'] = {'state': 'saved', 'rows': [pick(row, ARTIFACT_FIELDS) for row in inventory]}
        agent = [r for r in inventory if r.get('name') == 'agent' and r.get('expired') is not True]
        expired = [r for r in inventory if r.get('name') == 'agent' and r.get('expired') is True]
        if not agent and expired:
            out['agent_artifact'] = {'state': 'expired'}
        elif not agent:
            out['agent_artifact'] = {'state': 'agent_artifact_absent'}
        elif len(agent) > 1:
            out['agent_artifact'] = {'state': 'ambiguous_artifact'}
        else:
            selected = agent[0]
            d = get_json(endpoint)
            out['artifact_attempt_after'] = d.get('run_attempt')
            out['artifact_id'] = selected['id']
            same_run = d.get('id') == run_id and d.get('workflow_id') == run['workflow_id']
            same_result = d.get('status') == run['status'] and d.get('conclusion') == run['conclusion']
            if not same_run or not same_result or not artifact_matches_attempt(selected, run_id, attempt, attempt, d.get('run_attempt')):
                out['agent_artifact'] = {'state': 'ambiguous_attempt'}
            elif (selected.get('size_in_bytes') or 0) > MAX_ZIP_BYTES:
                out['agent_artifact'] = {'state': 'size_limit'}
            else:
                zip_path = directory / 'agent.zip'
                if zip_path.is_file():
                    digest = file_sha256(zip_path)
                    if selected.get('digest') != 'sha256:' + digest:
                        raise ValueError('Interrupted acquisition requires inspection of the existing archive.')
                    out['agent_artifact'] = {
                        'state': 'saved', 'sha256': digest, 'file': zip_path.name,
                        'size_in_bytes': zip_path.stat().st_size, 'published_digest_verified': True,
                    }
                else:
                    out['agent_artifact'] = download_zip(f"{base}/artifacts/{selected['id']}/zip",
                                                         zip_path, selected.get('digest'))
                if out['agent_artifact']['state'] == 'http_429':
                    raise RemoteError('http_429')
    except RemoteError as exc:
        if str(exc) == 'http_429':
            raise
        out['agent_artifact'] = {'state': str(exc)}
        out.setdefault('inventory', {'state': str(exc)})
    if run['conclusion'] == 'failure':
        try:
            jobs = get_pages(f'{endpoint}/attempts/{attempt}/jobs', 'jobs')
            if any(j.get('run_id') != run_id or j.get('run_attempt', attempt) != attempt for j in jobs):
                raise RemoteError('job_attempt_mismatch')
            out['jobs'] = {'state': 'saved', 'rows': jobs_record(jobs)}
        except RemoteError as exc:
            if str(exc) == 'http_429':
                raise
            out['jobs'] = {'state': str(exc)}
    write_json(checkpoint, out)
    return out


def gather(screen_files, cap, limit, workers, root, output, recent_start=None, previous=(), compatible_from=None):
    remaining_before = quota()
    if ROOT in root.resolve().parents or root.resolve() == ROOT:
        raise ValueError('Keep original archives outside the versioned worktree.')
    root.mkdir(parents=True, exist_ok=True)
    groups = candidates(screen_files)
    if compatible_from:
        with compatible_from.open(encoding='utf-8-sig', newline='') as stream:
            compatible = {(row['repository'], int(row['workflow_id'])) for row in csv.DictReader(stream)
                          if row['rq1_screen'] == 'True'}
        groups = {key: entries for key, entries in groups.items() if key in compatible}
    excluded = {identifier for path in previous for identifier in read_json(path)['selected']}
    if recent_start:
        (window_start, window_end), _ = screen_data(screen_files)
        check_window(recent_start, window_end)
        if not window_start <= recent_start:
            raise ValueError('Recent tranche starts outside the registered study window.')
    groups = {key: [row for row in group if row['id'] not in excluded
                    and (not recent_start or row['created_at'] >= recent_start)] for key, group in groups.items()}
    selected = choose_runs(groups, cap, limit)
    results = []
    for i in range(0, len(selected), 12):
        batch = selected[i:i + 12]
        results.extend(bounded_map(lambda run: acquire_run(run, root), batch, workers))
        counts = {}
        for row in results:
            state = row['agent_artifact']['state']
            counts[state] = counts.get(state, 0) + 1
        print(f"{len(results)}/{len(selected)} {counts}", flush=True)
        if sum(r['agent_artifact']['state'] == 'http_403' for r in results[-12:]) >= 3:
            print('Stopping after repeated HTTP 403 responses', flush=True)
            break
    label = 'compatible_supplement' if compatible_from else 'recent_supplement' if recent_start else 'primary'
    record = {'screen_files': [p.name for p in screen_files], 'cap_per_workflow': cap, 'limit': limit,
              'sampling_label': label, 'recent_start': recent_start, 'prior_plans': [p.name for p in previous],
              'compatible_from': compatible_from.parent.name + '/' + compatible_from.name if compatible_from else None,
              'quota_before': remaining_before, 'quota_after': quota(),
              'selected': [r['id'] for r in selected], 'acquired': [r['run_id'] for r in results]}
    write_json(output, record)


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    run_screen = commands.add_parser('screen')
    run_screen.add_argument('--catalog', type=Path, required=True)
    run_screen.add_argument('--start', type=int, required=True)
    run_screen.add_argument('--stop', type=int, required=True)
    run_screen.add_argument('--workers', type=int, choices=(1, 2, 3), default=2)
    run_screen.add_argument('--window-start', default=START)
    run_screen.add_argument('--window-end', default=CUTOFF)
    run_screen.add_argument('--output', type=Path, required=True)
    run_gather = commands.add_parser('gather')
    run_gather.add_argument('--screen', type=Path, nargs='+', required=True)
    run_gather.add_argument('--cap', type=int, default=10)
    run_gather.add_argument('--limit', type=int, default=240)
    run_gather.add_argument('--workers', type=int, choices=(1, 2, 3), default=2)
    run_gather.add_argument('--recent-start')
    run_gather.add_argument('--exclude-plan', type=Path, nargs='+', default=[])
    run_gather.add_argument('--compatible-from', type=Path)
    run_gather.add_argument('--raw', type=Path, required=True)
    run_gather.add_argument('--output', type=Path, required=True)
    options = parser.parse_args()
    if options.action == 'screen':
        screen(options.catalog, options.start, options.stop, options.workers, options.output,
               options.window_start, options.window_end)
    else:
        gather(options.screen, options.cap, options.limit, options.workers, options.raw, options.output,
               options.recent_start, options.exclude_plan, options.compatible_from)


if __name__ == '__main__':
    cli()
