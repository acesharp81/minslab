from scripts import deploy


def test_workers_receive_only_their_runtime_settings():
    config = dict(POC10_DATABASE_URL='db', POC10_INTERNAL_SECRET='test',
                  POC10_DB_PASSWORD='test', USAGE_METER_TOKEN='meter',
                  POC10_CHEONGYAK_SERVICE_KEY='collector', POC10_DATA_DIR='/app/data')
    common = dict(POC10_DATABASE_URL='db', POC10_DATA_DIR='/app/data')
    assert deploy.worker_environment('area-worker', config) == common
    assert deploy.worker_environment('worker', config) == dict(common, POC10_CHEONGYAK_SERVICE_KEY='collector')
    assert deploy.worker_environment('ai-worker', config) == dict(common, USAGE_METER_TOKEN='meter')


def test_existing_shared_env_files_are_moved_once(tmp_path, monkeypatch):
    monkeypatch.setattr(deploy, 'ROOT', tmp_path)
    runtime = tmp_path / 'data' / 'runtime'
    runtime.mkdir(parents=True)
    for name in ('api.env', 'db.env'):
        (runtime / name).write_text('test setting')
    (runtime / 'health.json').write_text('{}')
    deploy.retire_shared_env_files()
    deploy.retire_shared_env_files()
    backup, = (tmp_path / 'backups').iterdir()
    assert backup.stat().st_mode & 0o777 == 0o700
    for name in ('api.env', 'db.env'):
        assert not (runtime / name).exists()
        assert (backup / name).read_text() == 'test setting'
    assert (runtime / 'health.json').read_text() == '{}'
