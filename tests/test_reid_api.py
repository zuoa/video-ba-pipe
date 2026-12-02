import hashlib
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import peewee as pw
import pytest
from flask import Flask

from app.core.database_models import (
    Algorithm,
    ReIdModelArtifact,
    ReIdModelBundle,
    ReIdModelImportJob,
    User,
    VideoSource,
    Workflow,
)
from app.core.algorithm_test_execution import (
    AlgorithmTestInputError,
    execute_algorithm_test_job,
)
from app.web.api import reid
from app.web.api.auth import generate_token


@pytest.fixture()
def reid_api(monkeypatch, tmp_path):
    database = pw.SqliteDatabase(tmp_path / 'reid-api.db', pragmas={'foreign_keys': 1})
    models = [User, VideoSource, Algorithm, Workflow, ReIdModelBundle, ReIdModelArtifact, ReIdModelImportJob]
    originals = {model: model._meta.database for model in models}
    database.bind(models, bind_refs=False, bind_backrefs=False)
    database.create_tables(models)
    monkeypatch.setattr(reid, 'db', database)
    monkeypatch.setattr(reid, 'REID_MODEL_PATH', str(tmp_path / 'reid-models'))
    user = User.create(
        username='reid-admin', password_hash='unused', role='admin', enabled=True,
        created_at=datetime.now(),
    )
    app = Flask(__name__)
    app.register_blueprint(reid.reid_bp)
    client = app.test_client()
    headers = {'Authorization': f'Bearer {generate_token(user.id, user.username, user.role)}'}
    try:
        yield client, headers
    finally:
        database.drop_tables(models)
        database.close()
        for model, original in originals.items():
            model._meta.set_database(original)


def _create_bundle(client, headers):
    response = client.post('/api/reid/model-bundles', headers=headers, json={
        'name': 'portable-osnet', 'version': 'v1',
        'contract_id': 'osnet-x0.25-512-v1', 'embedding_dimension': 512,
        'input_size': '256x128', 'default_similarity_threshold': 0.76,
        'commercial_use_allowed': True,
    })
    assert response.status_code == 201
    return response.get_json()['bundle']


def test_bundle_api_requires_auth_and_creates_contract(reid_api):
    client, headers = reid_api
    assert client.get('/api/reid/model-bundles').status_code == 401
    bundle = _create_bundle(client, headers)
    assert bundle['target_type'] == 'person'
    assert bundle['distance_metric'] == 'cosine'
    assert bundle['default_similarity_threshold'] == 0.76


def test_bundle_allows_zero_similarity_threshold(reid_api):
    client, headers = reid_api
    response = client.post('/api/reid/model-bundles', headers=headers, json={
        'name': 'zero-threshold', 'contract_id': 'zero-threshold-v1',
        'default_similarity_threshold': 0,
    })
    assert response.status_code == 201
    assert response.get_json()['bundle']['default_similarity_threshold'] == 0


def test_bundle_generates_internal_contract_when_not_supplied(reid_api):
    client, headers = reid_api
    first = client.post('/api/reid/model-bundles', headers=headers, json={'name': 'entrance-v1'})
    second = client.post('/api/reid/model-bundles', headers=headers, json={'name': 'entrance-v2'})
    assert first.status_code == second.status_code == 201
    first_contract = first.get_json()['bundle']['contract_id']
    second_contract = second.get_json()['bundle']['contract_id']
    assert first_contract.startswith('reid-')
    assert first_contract != second_contract


def test_upload_artifact_hashes_and_publishes_atomically(reid_api):
    client, headers = reid_api
    bundle = _create_bundle(client, headers)
    payload = b'fake-onnx-model'
    digest = hashlib.sha256(payload).hexdigest()
    response = client.post(
        f"/api/reid/model-bundles/{bundle['id']}/artifacts",
        headers=headers,
        data={
            'runtime': 'onnxruntime-cuda', 'architecture': 'amd64',
            'device': 'cuda', 'sha256': digest,
            'file': (io.BytesIO(payload), 'osnet.onnx'),
        },
        content_type='multipart/form-data',
    )
    assert response.status_code == 201
    artifact = response.get_json()['bundle']['artifacts'][0]
    assert artifact['runtime'] == 'onnxruntime'
    assert artifact['device'] == 'cuda'
    assert artifact['artifact_sha256'] == digest


def test_upload_rejects_wrong_sha(reid_api):
    client, headers = reid_api
    bundle = _create_bundle(client, headers)
    response = client.post(
        f"/api/reid/model-bundles/{bundle['id']}/artifacts",
        headers=headers,
        data={
            'runtime': 'onnxruntime', 'sha256': '0' * 64,
            'file': (io.BytesIO(b'wrong'), 'osnet.onnx'),
        },
        content_type='multipart/form-data',
    )
    assert response.status_code == 400
    assert ReIdModelArtifact.select().count() == 0


def test_huggingface_import_requires_pinned_revision_and_sha(reid_api):
    client, headers = reid_api
    bundle = _create_bundle(client, headers)
    response = client.post(
        f"/api/reid/model-bundles/{bundle['id']}/imports",
        headers=headers,
        json={
            'type': 'huggingface', 'repo_id': 'org/repo',
            'filename': 'model.onnx', 'revision': 'main',
            'sha256': 'a' * 64, 'runtime': 'onnxruntime',
        },
    )
    assert response.status_code == 400
    assert '固定 revision' in response.get_json()['error']


def test_catalog_import_persists_expanded_platform_contract(
    reid_api, monkeypatch,
):
    client, headers = reid_api
    bundle = _create_bundle(client, headers)
    monkeypatch.setattr(reid, '_ensure_import_worker', lambda _job_id: None)
    monkeypatch.setattr(reid, '_load_catalog', lambda: [{
        'id': 'osnet-cpu', 'repo_id': 'org/repo', 'filename': 'osnet.pt',
        'revision': 'deadbeef', 'sha256': 'a' * 64,
        'runtime': 'torchscript', 'architecture': 'amd64', 'device': 'cpu',
        'metadata': {'fixed_batch': True, 'batch_size': 1},
    }])

    response = client.post(
        f"/api/reid/model-bundles/{bundle['id']}/imports",
        headers=headers,
        json={'type': 'catalog', 'catalog_id': 'osnet-cpu'},
    )

    assert response.status_code == 202
    source = ReIdModelImportJob.get().source
    assert source['type'] == 'huggingface'
    assert source['runtime'] == 'torchscript'
    assert source['architecture'] == 'amd64'
    assert source['device'] == 'cpu'


def test_polling_recovers_stale_running_import(reid_api, monkeypatch):
    client, headers = reid_api
    bundle = _create_bundle(client, headers)
    model_bundle = ReIdModelBundle.get_by_id(bundle['id'])
    job = ReIdModelImportJob.create(
        bundle=model_bundle, status='running', source_json='{}', progress=41,
        created_at=datetime.now() - timedelta(minutes=5),
        updated_at=datetime.now() - timedelta(minutes=5), created_by='admin',
    )
    started = []
    monkeypatch.setattr(reid, '_IMPORT_LEASE_SECONDS', 60)
    monkeypatch.setattr(reid, '_ensure_import_worker', started.append)

    response = client.get(f'/api/reid/imports/{job.id}', headers=headers)

    assert response.status_code == 200
    assert response.get_json()['job']['status'] == 'pending'
    assert started == [job.id]


def test_default_install_is_idempotent_under_concurrent_requests(reid_api, monkeypatch):
    client, headers = reid_api
    started = []
    monkeypatch.setattr(reid, '_ensure_import_worker', started.append)
    assert client.post('/api/reid/default-model/install').status_code == 401
    listed = client.get('/api/reid/model-bundles', headers=headers).get_json()
    assert listed['bundles'] == []
    assert listed['default_model']['name'] == reid.DEFAULT_REID_NAME

    def install():
        try:
            return client.application.test_client().post('/api/reid/default-model/install', headers=headers)
        finally:
            reid.close_database_connection(reid.db)

    with ThreadPoolExecutor(max_workers=4) as executor:
        responses = list(executor.map(lambda _: install(), range(4)))
    assert all(response.status_code == 202 for response in responses)
    results = [response.get_json() for response in responses]
    assert all(result['bundle']['is_default'] for result in results)
    job_id = results[0]['job']['id']
    assert {result['job']['id'] for result in results} == set(started) == {job_id}
    assert ReIdModelBundle.select().count() == ReIdModelImportJob.select().count() == 1
    assert ReIdModelImportJob.get_by_id(job_id).source['revision'] == reid.DEFAULT_REID_SOURCE['revision']


def test_default_install_retries_download_then_resumes_validation_without_redownloading(
    reid_api, monkeypatch,
):
    client, headers = reid_api
    model = b'expected-onnx-payload'
    source = {**reid.DEFAULT_REID_SOURCE, 'sha256': hashlib.sha256(model).hexdigest()}
    monkeypatch.setattr(reid, 'DEFAULT_REID_SOURCE', source)
    monkeypatch.setattr(reid, 'HF_USE_MIRROR', True)
    monkeypatch.setattr(reid, 'HF_MIRROR_ENDPOINT', 'https://mirror.example')
    monkeypatch.setattr(reid, '_ensure_import_worker', lambda _: None)
    downloads = []
    checks = []

    def download(url, **kwargs):
        downloads.append(url)
        response = ReIdResponse(b'wrong' if len(downloads) == 1 else model)
        assert kwargs['stream'] is True
        return response

    def validate(payload):
        job = ReIdModelImportJob.get(ReIdModelImportJob.status == 'validating')
        assert job.progress == 95
        assert payload['bundle_id'] == job.bundle_id
        checks.append(job.artifact_id)
        if len(checks) == 1:
            return {'success': False, 'error': 'Worker unavailable'}, 503
        return {
            'success': True, 'ready': True, 'runtime': 'onnxruntime',
            'artifact_id': job.artifact_id, 'artifact_hash': source['sha256'],
        }, 200

    monkeypatch.setattr(reid.requests, 'get', download)
    monkeypatch.setattr(reid, 'submit_algorithm_test', validate)

    def install():
        response = client.post('/api/reid/default-model/install', headers=headers)
        assert response.status_code == 202
        return response.get_json()['job']['id']

    first_id = install()
    reid._run_import(first_id)
    failed = ReIdModelImportJob.get_by_id(first_id)
    assert failed.status == 'failed' and failed.artifact_id is None
    assert 'SHA-256' in failed.error_message

    second_id = install()
    reid._run_import(second_id)
    failed = ReIdModelImportJob.get_by_id(second_id)
    assert failed.status == 'failed' and failed.artifact_id == checks[0]
    assert 'Worker unavailable' in failed.error_message

    third_id = install()
    ReIdModelImportJob.update(
        status='validating', progress=95, artifact=failed.artifact_id,
        updated_at=datetime.now() - timedelta(seconds=reid._IMPORT_LEASE_SECONDS + 5),
    ).where(ReIdModelImportJob.id == third_id).execute()
    response = client.get(f'/api/reid/imports/{third_id}', headers=headers)
    assert response.get_json()['job']['status'] == 'pending'
    reid._run_import(third_id)
    completed = ReIdModelImportJob.get_by_id(third_id)
    assert completed.status == 'completed' and completed.progress == 100
    assert completed.artifact.validation_status == 'passed'
    assert completed.artifact.metadata == source['metadata']
    assert checks == [completed.artifact_id] * 2
    assert downloads == [f"https://mirror.example/{source['repo_id']}/resolve/{source['revision']}/{source['filename']}"] * 2
    ready = client.post('/api/reid/default-model/install', headers=headers)
    assert ready.status_code == 200 and ready.get_json()['job'] is None


class ReIdResponse:
    def __init__(self, data):
        self.data = data
        self.headers = {'Content-Length': str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def raise_for_status(self):
        return None

    def iter_content(self, _chunk_size):
        yield self.data


def test_implicit_tracking_requires_a_validated_default_and_preserves_explicit_choice(reid_api, monkeypatch):
    from app.core import reid_inference
    from app.user_scripts.templates import object_tracker

    client, headers = reid_api
    explicit = _create_bundle(client, headers)
    assert object_tracker._init_reid_backend({})[1] == 'runtime_unavailable:default_reid_model_not_installed'
    monkeypatch.setattr(reid, '_ensure_import_worker', lambda _: None)
    default = client.post('/api/reid/default-model/install', headers=headers).get_json()['bundle']

    def upload(bundle_id):
        reply = client.post(
            f'/api/reid/model-bundles/{bundle_id}/artifacts', headers=headers,
            data={'runtime': 'onnxruntime', 'file': (io.BytesIO(b'onnx-payload'), 'osnet.onnx')},
            content_type='multipart/form-data',
        )
        assert reply.status_code == 201
        return ReIdModelArtifact.get_by_id(reply.get_json()['artifact_id'])

    upload(explicit['id'])
    artifact = upload(default['id'])
    capabilities = {'machine': 'x86_64', 'available_runtimes': ['onnxruntime']}

    def create_backend(bundle, requested, _config, *, require_validated):
        reid_inference.select_reid_artifact(bundle, requested, capabilities, require_validated=require_validated)
        return bundle.id

    monkeypatch.setattr(reid_inference, 'create_reid_backend', create_backend)
    assert object_tracker._init_reid_backend({'reid_model_bundle_id': explicit['id']})[0] == explicit['id']
    backend, error, _, _ = object_tracker._init_reid_backend({})
    assert backend is None and '尚未通过' in error
    assert object_tracker._init_reid_backend({'reid_model_bundle_id': default['id']})[0] is None

    artifact.validation_status = 'passed'
    artifact.validation_runtime = 'onnxruntime-cuda'
    artifact.save()
    assert object_tracker._init_reid_backend({})[0] is None

    artifact.validation_runtime = 'onnxruntime'
    artifact.save()
    assert object_tracker._init_reid_backend({})[:3] == (default['id'], None, default['contract_id'])
    assert object_tracker._init_reid_backend({'reid_model_bundle_id': explicit['id']})[0] == explicit['id']
    assert object_tracker._init_reid_backend({'reid_model_bundle_id': 999})[0] is None


def test_bundle_list_exposes_recent_import_status(reid_api):
    client, headers = reid_api
    bundle = _create_bundle(client, headers)
    ReIdModelImportJob.create(
        bundle=bundle['id'], status='failed', source_json='{}', progress=37,
        error_message='SHA-256 校验失败', created_at=datetime.now(),
        updated_at=datetime.now(), created_by='admin',
    )
    response = client.get('/api/reid/model-bundles', headers=headers)
    job = response.get_json()['bundles'][0]['import_jobs'][0]
    assert job['status'] == 'failed'
    assert job['progress'] == 37
    assert 'SHA-256' in job['error']


def test_deleting_bundle_removes_artifacts(reid_api):
    client, headers = reid_api
    bundle = _create_bundle(client, headers)
    response = client.delete(f"/api/reid/model-bundles/{bundle['id']}", headers=headers)
    assert response.status_code == 200
    assert ReIdModelBundle.select().count() == 0


def test_validate_routes_inference_to_worker(reid_api, monkeypatch):
    client, headers = reid_api
    bundle = _create_bundle(client, headers)
    submitted = []

    def submit(job):
        submitted.append(job)
        return {'success': True, 'ready': True, 'runtime': 'onnxruntime'}, 200

    monkeypatch.setattr(reid, 'submit_algorithm_test', submit)
    response = client.post(
        f"/api/reid/model-bundles/{bundle['id']}/validate",
        headers=headers, json={'runtime': 'onnxruntime'},
    )

    assert response.status_code == 200
    assert response.get_json()['ready'] is True
    assert submitted == [{
        'kind': 'reid_model_validate', 'bundle_id': bundle['id'],
        'runtime': 'onnxruntime',
    }]


def test_worker_validation_loads_and_closes_model(reid_api, monkeypatch):
    client, headers = reid_api
    bundle = _create_bundle(client, headers)
    closed = []

    class FakeBackend:
        startup_time_ms = 12.0

        def __init__(self, selected_bundle, runtime, config):
            assert selected_bundle.id == bundle['id']
            assert runtime == 'auto'
            assert len(config['reid_boxes']) == 1

        def infer(self, frame):
            assert frame.shape == (256, 128, 3)
            return [], [{'embedding': [0.0] * 512}], {
                'backend': 'onnxruntime', 'model_contract': bundle['contract_id'],
                'artifact_hash': 'a' * 64, 'inference_time_ms': 5.0,
            }

        def cleanup(self):
            closed.append(True)

    monkeypatch.setattr('app.core.reid_inference.ReIdWorkerBackend', FakeBackend)
    result = execute_algorithm_test_job({
        'kind': 'reid_model_validate', 'bundle_id': bundle['id'],
    })

    assert result['ready'] is True
    assert result['embedding_dimension'] == 512
    assert result['model_contract'] == bundle['contract_id']
    assert closed == [True]

    with pytest.raises(AlgorithmTestInputError, match='不存在'):
        execute_algorithm_test_job({
            'kind': 'reid_model_validate', 'bundle_id': bundle['id'] + 1,
        })


def test_runtime_uses_worker_capabilities(reid_api, monkeypatch):
    client, headers = reid_api
    bundle = _create_bundle(client, headers)
    upload = client.post(
        f"/api/reid/model-bundles/{bundle['id']}/artifacts",
        headers=headers,
        data={'runtime': 'onnxruntime', 'device': 'cpu',
              'file': (io.BytesIO(b'fake-onnx-model'), 'osnet.onnx')},
        content_type='multipart/form-data',
    )
    assert upload.status_code == 201
    monkeypatch.setattr(
        reid, 'fetch_runtime_capabilities',
        lambda: ({'success': True, 'face': {
            'machine': 'x86_64', 'available_runtimes': ['onnxruntime'],
        }}, 200),
    )
    response = client.get('/api/reid/runtime', headers=headers)
    assert response.status_code == 200
    assert response.get_json()['capabilities']['available_runtimes'] == ['onnxruntime']
    assert response.get_json()['bundles'] == [
        {'bundle_id': bundle['id'], 'runtime': 'onnxruntime'}
    ]


def test_runtime_explains_unavailable_worker(reid_api, monkeypatch):
    client, headers = reid_api
    monkeypatch.setattr(
        reid, 'fetch_runtime_capabilities',
        lambda: ({'success': False, 'error': '推理 Worker 不可用'}, 503),
    )
    response = client.get('/api/reid/runtime', headers=headers)
    assert response.status_code == 503
    assert response.get_json()['error'] == '推理 Worker 不可用'


def test_recommended_catalog_installs_only_native_artifacts_on_rockchip(reid_api, monkeypatch):
    client, headers = reid_api
    capabilities = {
        'machine': 'aarch64',
        'compatible': 'vendor,board rockchip,rk3588s',
        'is_rockchip': True,
        'available_runtimes': ['rknn', 'onnxruntime'],
        'preferred_backend': 'rknn',
    }
    monkeypatch.setattr(reid, 'fetch_runtime_capabilities', lambda: ({'face': capabilities}, 200))
    monkeypatch.setattr(reid, '_ensure_import_worker', lambda _job_id: None)

    models = client.get('/api/reid/model-catalog', headers=headers).get_json()['models']
    by_profile = {model['profile']: model['id'] for model in models}
    status = client.get('/api/reid/runtime', headers=headers).get_json()
    assert status['capabilities']['rockchip_soc'] == 'rk3588'
    for profile in ('lightweight', 'generalization'):
        match = status['catalog'][by_profile[profile]]
        assert match['runtime'] == 'rknn'
        assert match['filename'].endswith('.rknn')

    def install(profile):
        return client.post(f"/api/reid/model-catalog/{by_profile[profile]}/install", headers=headers)

    assert install('transformer').status_code == 409
    capabilities['compatible'] = 'vendor,board rockchip,rk3568'
    assert install('generalization').status_code == 409
    assert ReIdModelBundle.select().count() == 0
    capabilities['compatible'] = 'vendor,board rockchip,rk3588s'

    response = install('generalization')
    assert response.status_code == 202
    job = response.get_json()['job']
    assert install('generalization').get_json()['job']['id'] == job['id']
    assert ReIdModelImportJob.get_by_id(job['id']).source['type'] == 'bundled'

    def validate(payload):
        artifact = ReIdModelArtifact.get_by_id(payload['artifact_id'])
        assert artifact.bundle_id == payload['bundle_id']
        assert (artifact.runtime, artifact.architecture, artifact.device) == ('rknn', 'arm64', 'rk3588')
        return {
            'ready': True, 'runtime': 'rknn', 'artifact_id': artifact.id,
            'artifact_hash': artifact.artifact_sha256, 'embedding_dimension': 512,
        }, 200

    monkeypatch.setattr(reid, 'submit_algorithm_test', validate)
    reid._run_import(job['id'])
    assert ReIdModelImportJob.get_by_id(job['id']).status == 'completed'
    assert ReIdModelArtifact.get().validation_status == 'passed'
    assert install('generalization').status_code == 200

    # A failed artifact from an older image is replaced under the same bundle.
    artifact = ReIdModelArtifact.get()
    old_path = artifact.file_path
    old_bytes = b'previous RKNN artifact'
    with open(old_path, 'wb') as handle:
        handle.write(old_bytes)
    artifact.artifact_sha256 = hashlib.sha256(old_bytes).hexdigest()
    artifact.validation_status = 'failed'
    artifact.save()

    retry = install('generalization')
    assert retry.status_code == 202
    reid._run_import(retry.get_json()['job']['id'])
    updated = ReIdModelArtifact.get_by_id(artifact.id)
    assert updated.bundle_id == artifact.bundle_id
    assert updated.artifact_sha256 != artifact.artifact_sha256
    assert updated.file_path != old_path
    assert updated.validation_status == 'passed'


def test_validate_persists_artifact_status_and_artifact_crud(reid_api, monkeypatch):
    client, headers = reid_api
    bundle = _create_bundle(client, headers)
    upload = client.post(
        f"/api/reid/model-bundles/{bundle['id']}/artifacts",
        headers=headers,
        data={'runtime': 'onnxruntime', 'device': 'cpu',
              'file': (io.BytesIO(b'fake-onnx-model'), 'osnet.onnx')},
        content_type='multipart/form-data',
    )
    assert upload.status_code == 201
    artifact_id = upload.get_json()['artifact_id']

    monkeypatch.setattr(
        reid, 'submit_algorithm_test',
        lambda payload: ({
            'success': True,
            'ready': True,
            'runtime': 'onnxruntime',
            'artifact_id': artifact_id,
            'inference_time_ms': 4.2,
        }, 200),
    )
    val_resp = client.post(f"/api/reid/model-bundles/{bundle['id']}/validate", headers=headers, json={})
    assert val_resp.status_code == 200
    val_bundle = val_resp.get_json()['bundle']
    assert val_bundle['validation_status'] == 'passed'
    assert val_bundle['artifacts'][0]['validation_status'] == 'passed'
    assert val_bundle['artifacts'][0]['last_inference_ms'] == 4.2

    # Persists on subsequent GET reload.
    listed = client.get('/api/reid/model-bundles', headers=headers).get_json()['bundles'][0]
    assert listed['validation_status'] == 'passed'
    assert listed['artifacts'][0]['validation_runtime'] == 'onnxruntime'

    # Edit bundle description and toggle artifact enabled.
    patched = client.patch(
        f"/api/reid/model-bundles/{bundle['id']}",
        headers=headers,
        json={'description': '入口行人 ReID 生产包', 'default_similarity_threshold': 0.78},
    )
    assert patched.status_code == 200
    assert patched.get_json()['bundle']['description'] == '入口行人 ReID 生产包'

    toggled = client.patch(
        f"/api/reid/model-bundles/{bundle['id']}/artifacts/{artifact_id}",
        headers=headers,
        json={'enabled': False},
    )
    assert toggled.status_code == 200
    assert toggled.get_json()['artifact']['enabled'] is False

    deleted = client.delete(
        f"/api/reid/model-bundles/{bundle['id']}/artifacts/{artifact_id}",
        headers=headers,
    )
    assert deleted.status_code == 200
    assert deleted.get_json()['bundle']['artifacts'] == []


def test_delete_bundle_blocks_when_referenced_unless_forced(reid_api):
    import json

    client, headers = reid_api
    bundle = _create_bundle(client, headers)
    Algorithm.create(
        name='tracker-reid-ref',
        script_path='templates/object_tracker.py',
        script_config=json.dumps({'backend': 'botsort_reid', 'reid_model_bundle_id': bundle['id']}),
        label_name='person',
        label_color='#00ff00',
        interval_seconds=0.1,
        created_at=datetime.now(),
        updated_at=datetime.now(),
    )
    Workflow.create(
        name='wf-reid-ref',
        workflow_data=json.dumps({
            'nodes': [
                {'id': 'tracker-1', 'type': 'algorithm', 'data': {'config': {'reid_model_bundle_id': bundle['id']}}}
            ],
            'connections': [],
        }),
        created_at=datetime.now(),
        updated_at=datetime.now(),
    )
    blocked = client.delete(f"/api/reid/model-bundles/{bundle['id']}", headers=headers)
    assert blocked.status_code == 409
    body = blocked.get_json()
    assert body['reference_count'] == 2
    assert body['referenced_by']['algorithms'][0]['name'] == 'tracker-reid-ref'
    assert body['referenced_by']['workflows'][0]['name'] == 'wf-reid-ref'

    forced = client.delete(f"/api/reid/model-bundles/{bundle['id']}?force=true", headers=headers)
    assert forced.status_code == 200

