"""Identify Copilot workflow candidates in a pinned local GHAW-H Parquet snapshot."""

import argparse
import hashlib
import json
import re
from pathlib import Path

from .avance3_pipeline import valid_repository, write_json


REVISION = '9ccc840bd7e96fd90db3a16548d5482c2833c47d'
SEED = 'ghaw-avance4-20261129-v1'
LOCK_PATH = re.compile(r'^\.github/workflows/[A-Za-z0-9_.-]+\.lock\.ya?ml$', re.I)
TEST_PATH = re.compile(r'(?:^|[._-])(tests?|smoke|demos?|examples?|sandbox|evals?|benchmark|fixtures?|testbed)(?:[._-]|$)', re.I)
QUERY = """
select r.repository_id, lower(r.repo_full_name), l.path, l.content, l.file_sha
from repositories r
join snapshots s using (repository_id)
join versions v using (source_markdown_file_snapshot_id)
join locks l using (source_markdown_file_version_id)
where l.path is not null
qualify row_number() over (
    partition by r.repository_id, l.path
    order by v.committed_at desc nulls last, v.source_markdown_file_version_id desc
) = 1
"""


def rank(*parts):
    return hashlib.sha256('|'.join((SEED, *map(str, parts))).encode('utf-8')).hexdigest()


def engine(content):
    marker = re.search(r'(?m)^# gh-aw-metadata:\s*(\{[^\r\n]*\})\s*$', content or '')
    if marker:
        try:
            value = json.loads(marker.group(1)).get('agent_id', '')
        except (ValueError, AttributeError):
            return ''
        return value if isinstance(value, str) and value.isascii() and value.isalnum() else ''
    return ''


def catalog(source):
    import duckdb

    connection = duckdb.connect()
    tables = {'repositories': 'repository', 'snapshots': 'source_markdown_file_snapshot',
              'versions': 'source_markdown_file_version', 'locks': 'lock_file_snapshot'}
    for alias, name in tables.items():
        connection.read_parquet(str(source / (name + '.parquet'))).create_view(alias)
    grouped = {}
    for repo_id, repo, path, contents, commit in connection.execute(QUERY).fetchall():
        if not valid_repository(repo) or not LOCK_PATH.fullmatch(path):
            continue
        repository = grouped.setdefault(repo, {'repository': repo, 'ghawh_id': str(repo_id), 'paths': []})
        profile = engine(contents)
        state = 'candidate' if profile == 'copilot' else 'catalog_engine_other_or_unknown'
        if TEST_PATH.search(Path(path).name):
            state = 'excluded_test_path'
        repository['paths'].append({'path': path, 'catalog_lock_sha': commit, 'catalog_engine': profile,
                                    'catalog_state': state})
    connection.close()
    repos = sorted(grouped.values(), key=lambda r: (r['repository'] != 'apache/cloudstack',
                   -sum(p['catalog_state'] == 'candidate' for p in r['paths']), rank(r['repository'])))
    for repo in repos:
        repo['paths'].sort(key=lambda p: rank(repo['repository'], p['path']))
    return {'revision': REVISION, 'seed': SEED, 'repositories': repos}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    options = parser.parse_args()
    write_json(options.output, catalog(options.source))
