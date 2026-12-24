from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
from app.db.read_projection_cache import ProjectionCache,projection_cache
from app.db.topic_structure_repository import TopicStructureRepository


def test_report_worker_budget_is_process_local_and_preserves_expiry():
    now = [0.0]
    worker = ProjectionCache(clock=lambda: now[0])
    worker.configure_report_worker()
    api = ProjectionCache()
    assert (api.max_bytes, api.max_entries) == (32 * 1024**2, 256)
    assert (worker.max_bytes, worker.max_entries) == (64 * 1024**2, 512)
    assert worker.ttl == api.ttl == 300
    for i in range(256):
        for kind in ('current', 'progress'):
            worker.put((kind, i), {'evidence': '비공식 원문', 'id': i})
    now[0] = 299
    assert worker.get(('current', 0))['id'] == 0
    worker.put(('current', 256), {'id': 256})
    assert worker.get(('progress', 0)) is None
    stats = worker.stats()
    assert stats == {'entries': 512, 'compressed_bytes': worker.bytes,
                     'limit_bytes': 64 * 1024**2, 'hits': 1, 'misses': 1}
    now[0] = 300
    assert worker.get(('current', 0)) is None
    assert worker.get(('current', 256)) == {'id': 256}


def test_only_continuous_meeting_worker_configures_the_scan_cache(monkeypatch):
    import pytest
    from app.ingestion import meeting_brief_worker as worker

    class StopBeforeWork(Exception):
        pass

    cache = ProjectionCache()
    monkeypatch.setattr('app.db.read_projection_cache.projection_cache', cache)
    monkeypatch.setattr(worker, 'get_settings', lambda: SimpleNamespace(database_url='unused'))
    monkeypatch.setattr(worker, 'apply_migrations', lambda url: None)
    with patch('threading.Thread.start', side_effect=StopBeforeWork) as start, \
            patch('app.ingestion.report_finalization.process_available', side_effect=StopBeforeWork):
        monkeypatch.setattr('sys.argv', ['worker', '--once'])
        with pytest.raises(StopBeforeWork):
            worker.main()
        start.assert_not_called()
        assert cache.max_bytes == 32 * 1024**2
        monkeypatch.setattr('sys.argv', ['worker'])
        with pytest.raises(StopBeforeWork):
            worker.main()
        start.assert_called_once()
        assert cache.max_bytes == 64 * 1024**2


def test_worker_cache_still_checks_new_batches_and_changed_brief_immediately():
    cache = ProjectionCache()
    cache.configure_report_worker()
    connection = Connection()
    repo = TopicStructureRepository(connection)
    item = {'brief_id': uuid4(), 'brief': {'topics': []}}
    with patch('app.db.topic_structure_repository.projection_cache', cache), \
            patch.object(repo, '_build_current', side_effect=[{'v': 1}, {'v': 2}, {'v': 3}]) as build:
        assert repo.current(item) == repo.current(item) == {'v': 1}
        connection.version = (*connection.version[:2], 2, 'new')
        assert repo.current(item) == {'v': 2}
        item['brief']['headline'] = '추가 근거'
        assert repo.current(item) == {'v': 3}
        assert build.call_count == 3


def test_returned_or_original_mutations_never_change_cached_evidence():
    cache=ProjectionCache();value={'evidence':[{'text':'original'}]};cache.put('one',value)
    value['evidence'][0]['text']='caller mutated'
    received=cache.get('one');received['evidence'][0]['text']='another caller'
    assert cache.get('one')['evidence'][0]['text']=='original'

def test_cache_expires_and_bounds_storage():
    stamp=[0];cache=ProjectionCache(max_bytes=180,max_entries=2,ttl=5,clock=lambda:stamp[0])
    cache.put(1,{'x':'1'});cache.put(2,{'x':'2'});cache.put(3,{'x':'3'})
    assert cache.get(1) is None and cache.bytes<=180 and len(cache.rows)<=2
    stamp[0]=5;assert cache.get(3) is None

class Connection:
    def __init__(self):
        self.version=(uuid4(),'updated',1,'batch-created')
        self.info=SimpleNamespace(host='test',port=5432,dbname='isolated',user='reader')
    def execute(self,*args):return self
    def fetchone(self):return self.version

def test_appended_batch_or_updated_source_invalidates_projection_immediately():
    projection_cache.clear();connection=Connection();repo=TopicStructureRepository(connection)
    item={'brief_id':uuid4(),'brief':{'topics':[]}}
    with patch.object(repo,'_build_current',side_effect=[{'source':'first'},{'source':'new batch'},{'source':'new brief'}]) as build:
        assert repo.current(item)==repo.current(item)=={'source':'first'}
        assert build.call_count==1
        connection.version=(*connection.version[:2],2,'later batch')
        assert repo.current(item)=={'source':'new batch'}
        item['brief']['headline']='changed display metadata'
        assert repo.current(item)=={'source':'new brief'}
    projection_cache.clear()

def test_retry_progress_is_not_memoized_but_completed_progress_is():
    projection_cache.clear();repo=TopicStructureRepository(Connection());item={'brief_id':uuid4(),'brief':{}}
    with patch.object(repo,'_build_progress',side_effect=[{'status':'REVIEW_REQUIRED'},{'status':'RETRY_PENDING'},{'status':'COMPLETED'}]) as build:
        assert repo.progress(item)['status']=='REVIEW_REQUIRED'
        assert repo.progress(item)['status']=='RETRY_PENDING'
        assert repo.progress(item)['status']=='COMPLETED'
        assert repo.progress(item)['status']=='COMPLETED'
        assert build.call_count==3
    projection_cache.clear()

def test_many_large_projections_do_not_thrash_the_compressed_budget():
    cache=ProjectionCache(max_bytes=20000,max_entries=128)
    for identifier in range(57):cache.put(identifier,{'source':identifier,'evidence':['same immutable excerpt']*1000})
    assert all(cache.get(identifier)['source']==identifier for identifier in range(57))
    assert cache.bytes<20000


def test_json_cache_preserves_nested_api_values_and_unicode():
    value = {'text': '국정ON', 'nested': [None, True, 12, 1.25, {'evidence': ['원문']}]}
    cache = ProjectionCache()
    cache.put('json', value)
    assert cache.get('json') == value


def test_cache_rejects_executable_python_objects():
    import pytest
    cache = ProjectionCache()
    class NotJson:
        def __reduce__(self):
            raise AssertionError('Python object serialization must not run')
    with pytest.raises(TypeError):
        cache.put('unsafe', {'payload': NotJson()})
    assert cache.get('unsafe') is None
