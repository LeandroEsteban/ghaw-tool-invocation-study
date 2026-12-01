"""Acquire one GitHub Actions attempt and identify a Copilot stdio trace."""

import argparse
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile

from .avance3_pipeline import (
    MAX_TRACE_BYTES, PROFILE, SCHEMA, SHA256, file_sha256, positive_int,
    protected_output, valid_repository, write_json,
)


MAX_ZIP_BYTES = 64 * 1024 * 1024
RUN_FIELDS = ('id', 'workflow_id', 'run_attempt', 'status', 'conclusion', 'event', 'path',
              'head_sha', 'created_at', 'updated_at', 'run_started_at')
ARTIFACT_FIELDS = ('id', 'name', 'size_in_bytes', 'digest', 'created_at', 'expires_at', 'expired')
HTTP_STATUS = re.compile(rb'HTTP ([1-5][0-9][0-9])\b')


class RemoteError(Exception):
    pass


def run_gh(endpoint, pages=False, stream=None):
    command = ['gh', 'api', '--hostname', 'github.com', '--method', 'GET', endpoint]
    if pages:
        command += ['--paginate', '--slurp']
    env = dict(os.environ, GH_PROMPT_DISABLED='1')
    env.pop('GH_DEBUG', None)
    try:
        completed = subprocess.run(command, stdout=stream or subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=env, timeout=180, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RemoteError('gh_unavailable_or_timed_out') from exc
    if completed.returncode:
        match = HTTP_STATUS.search(completed.stderr)
        raise RemoteError(f'http_{int(match[1])}' if match else 'gh_failed')
    return completed.stdout


def get_json(endpoint, pages=False):
    try:
        return json.loads(run_gh(endpoint, pages=pages))
    except (ValueError, UnicodeError) as exc:
        raise RemoteError('invalid_api_json') from exc


def get_pages(endpoint, field):
    pages = get_json(endpoint + '?per_page=100', pages=True)
    if not isinstance(pages, list) or not all(isinstance(page, dict) and isinstance(page.get(field), list) for page in pages):
        raise RemoteError('invalid_api_pagination')
    return [item for page in pages for item in page[field]]


def pick(record, fields):
    return {field: record.get(field) for field in fields}


def jobs_record(jobs):
    return [
        {**pick(job, ('id', 'run_id', 'run_attempt', 'name', 'status', 'conclusion', 'started_at', 'completed_at')),
         'steps': [pick(step, ('name', 'number', 'status', 'conclusion', 'started_at', 'completed_at'))
                   for step in (job.get('steps') or [])]}
        for job in jobs
    ]


def download_zip(endpoint, destination, expected_digest=None):
    if expected_digest is not None:
        if not isinstance(expected_digest, str) or not expected_digest.startswith('sha256:') or not SHA256.fullmatch(expected_digest[7:]):
            return {'state': 'unsupported_published_digest'}
    temporary = destination.with_suffix('.download')
    try:
        with temporary.open('xb') as stream:
            run_gh(endpoint, stream=stream)
        if temporary.stat().st_size > MAX_ZIP_BYTES:
            return {'state': 'size_limit'}
        digest = file_sha256(temporary)
        if expected_digest and digest != expected_digest[7:]:
            return {'state': 'digest_mismatch', 'sha256': digest}
        with ZipFile(temporary) as archive:
            if not archive.infolist():
                return {'state': 'empty_archive', 'sha256': digest}
        temporary.rename(destination)
        return {'state': 'saved', 'sha256': digest, 'size_in_bytes': destination.stat().st_size,
                'published_digest_verified': expected_digest is not None, 'file': destination.name}
    except RemoteError as exc:
        return {'state': str(exc)}
    except BadZipFile:
        return {'state': 'bad_zip'}
    finally:
        temporary.unlink(missing_ok=True)


def extract_stdio(archive_path, output):
    with ZipFile(archive_path) as archive:
        candidates = [item for item in archive.infolist() if not item.is_dir()
                      and PurePosixPath(item.filename.replace('\\', '/')).name == 'agent-stdio.log']
        if len(candidates) != 1:
            return {'state': 'trace_absent' if not candidates else 'ambiguous_member'}
        item = candidates[0]
        member = PurePosixPath(item.filename)
        if member.is_absolute() or '..' in member.parts or '\\' in item.filename or ':' in item.filename:
            return {'state': 'unsafe_member'}
        if item.file_size > MAX_TRACE_BYTES:
            return {'state': 'size_limit'}
        try:
            with archive.open(item) as stream:
                raw = stream.read(MAX_TRACE_BYTES + 1)
        except (BadZipFile, RuntimeError, NotImplementedError, OSError):
            return {'state': 'unreadable_member'}
        if len(raw) > MAX_TRACE_BYTES:
            return {'state': 'size_limit'}
        destination = output / 'agent-stdio.log'
        with destination.open('xb') as stream:
            stream.write(raw)
        return {'state': 'saved', 'file': destination.name, 'member': item.filename,
                'sha256': file_sha256(destination), 'size_in_bytes': len(raw)}


def artifact_matches_attempt(artifact, run_id, attempt, latest_before, latest_after):
    nested = artifact.get('workflow_run') or {}
    if nested.get('id', run_id) != run_id:
        return False
    declared = [value for value in (artifact.get('run_attempt'), nested.get('run_attempt')) if value is not None]
    if declared:
        return all(value == attempt for value in declared)
    return latest_before == latest_after == attempt == 1


def acquire(repo, workflow, run_id, attempt, artifact_id, job_logs, output):
    if not valid_repository(repo) or not all(positive_int(value) for value in (workflow, run_id, attempt)):
        raise ValueError('Repositorio, workflow, run o intento inválido.')
    if artifact_id is not None and not positive_int(artifact_id):
        raise ValueError('Identificador de artefacto inválido.')
    repo = repo.lower()
    api = f'/repos/{repo}/actions'
    run = f'{api}/runs/{run_id}'
    endpoint = f'{run}/attempts/{attempt}'
    metadata = get_json(endpoint)
    if metadata.get('id') != run_id or metadata.get('workflow_id') != workflow or metadata.get('run_attempt') != attempt:
        raise ValueError('La respuesta de GitHub no coincide con la clave solicitada.')
    if metadata.get('status') != 'completed' or not isinstance(metadata.get('conclusion'), str):
        raise ValueError('El intento solicitado aún no tiene una conclusión técnica.')
    output = protected_output(output)
    output.mkdir()
    record = {'schema': 'avance3-acquisition-v1', 'repository': repo, 'attempt': pick(metadata, RUN_FIELDS),
              'acquired_at_utc': datetime.now(timezone.utc).isoformat()}
    traces = []
    try:
        jobs = get_pages(endpoint + '/jobs', 'jobs')
        if any(job.get('run_id') != run_id or job.get('run_attempt', attempt) != attempt for job in jobs):
            raise RemoteError('job_attempt_mismatch')
        record['jobs'] = {'state': 'saved', 'rows': jobs_record(jobs)}
    except RemoteError as exc:
        record['jobs'] = {'state': str(exc)}
    if job_logs:
        record['job_logs'] = download_zip(endpoint + '/logs', output / 'job-logs.zip')
    else:
        record['job_logs'] = {'state': 'not_requested'}

    try:
        latest_before = get_json(run).get('run_attempt')
        artifacts = get_pages(run + '/artifacts', 'artifacts')
        record['artifact_inventory'] = {'state': 'saved', 'rows': [pick(row, ARTIFACT_FIELDS) for row in artifacts]}
        matches = [row for row in artifacts if row.get('id') == artifact_id and row.get('name') == 'agent']
        latest_after = get_json(run).get('run_attempt')
        record['artifact_attempt_context'] = {'latest_before': latest_before, 'latest_after': latest_after}
        if artifact_id is None:
            record['agent_artifact'] = {'state': 'not_requested'}
        elif len(matches) != 1:
            record['agent_artifact'] = {'state': 'agent_artifact_not_found'}
        elif not artifact_matches_attempt(matches[0], run_id, attempt, latest_before, latest_after):
            record['agent_artifact'] = {'state': 'ambiguous_attempt'}
        elif matches[0].get('expired') is True:
            record['agent_artifact'] = {'state': 'expired'}
        elif isinstance(matches[0].get('size_in_bytes'), int) and matches[0]['size_in_bytes'] > MAX_ZIP_BYTES:
            record['agent_artifact'] = {'state': 'size_limit'}
        else:
            zip_path = output / 'agent.zip'
            record['agent_artifact'] = download_zip(f'{api}/artifacts/{artifact_id}/zip', zip_path, matches[0].get('digest'))
            if record['agent_artifact']['state'] == 'saved':
                identified = extract_stdio(zip_path, output)
                record['agent_stdio'] = identified
                if identified['state'] == 'saved':
                    traces.append({'session': 'agent', 'path': identified['file'], 'artifact_id': artifact_id,
                                   'sha256': identified['sha256'], 'profile': PROFILE,
                                   'coverage': 'unknown', 'order': 'ambiguous'})
    except RemoteError as exc:
        record['agent_artifact'] = {'state': str(exc)}
        record.setdefault('artifact_inventory', {'state': str(exc)})

    record['requested_artifact_id'] = artifact_id
    write_json(output / 'acquisition.json', record)
    manifest = {'schema': SCHEMA, 'attempts': [{
        'repository': repo, 'workflow_id': workflow, 'run_id': run_id, 'run_attempt': attempt,
        'status': metadata['status'], 'conclusion': metadata['conclusion'], 'stratum': None,
        'failure_boundary': 'na' if metadata['conclusion'] == 'success' else 'unknown',
        'opportunity': 'unknown', 'traces': traces,
    }]}
    write_json(output / 'manifest.json', manifest)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', required=True)
    parser.add_argument('--workflow-id', required=True, type=int)
    parser.add_argument('--run-id', required=True, type=int)
    parser.add_argument('--run-attempt', required=True, type=int)
    parser.add_argument('--artifact-id', type=int)
    parser.add_argument('--job-logs', action='store_true')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    try:
        record = acquire(args.repo, args.workflow_id, args.run_id, args.run_attempt, args.artifact_id,
                         args.job_logs, args.output)
    except (RemoteError, OSError, ValueError) as exc:
        parser.exit(1, f'Error: {exc}\n')
    print(json.dumps({key: record.get(key, {}).get('state') for key in ('jobs', 'job_logs', 'agent_artifact', 'agent_stdio')}))


if __name__ == '__main__':
    main()
