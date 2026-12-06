"""End-to-end tests for the rules that affect analysts and recovered money."""
import importlib
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
DATA = BACKEND.parent / 'data'
sys.path.insert(0, str(BACKEND))


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('DB_PATH', str(tmp_path / 'claims.sqlite'))
    monkeypatch.setenv('APP_USERNAME', 'test-analyst')
    monkeypatch.setenv('APP_PASSWORD', 'test-password')
    monkeypatch.setenv('SESSION_SECRET', 'test-secret')
    import app
    importlib.reload(app)
    with TestClient(app.app) as client:
        yield client


def login(client):
    assert client.post('/api/auth/login', json={'username': 'test-analyst', 'password': 'test-password'}).status_code == 200


def load_sample(client):
    reports = {}
    for kind in ('accounts', 'claims', 'payments', 'activities'):
        response = client.post(f'/api/import/{kind}', files={'file': (f'{kind}.csv', (DATA / f'{kind}.csv').read_bytes(), 'text/csv')})
        assert response.status_code == 200, response.text
        reports[kind] = response.json()
    return reports


def claim(client, account, number):
    claims = client.get('/api/claims').json()['claims']
    return next(c for c in claims if c['account_id'] == account and c['claim_number'].lstrip('0') == number)


def test_authentication_and_sample_import_is_repeatable(client):
    assert client.get('/api/claims').status_code == 401
    assert client.post('/api/auth/login', json={'username': 'test-analyst', 'password': 'wrong'}).status_code == 401
    login(client)
    reports = load_sample(client)
    assert len(client.get('/api/claims').json()['claims']) == 63
    assert reports['payments']['errors'], 'The H02 orphan payment must be reported'
    row = claim(client, 'H02', '1895285')
    assert row['expected_amount'] == 6588.13  # newer of the two source versions
    assert row['paid_amount'] == 900
    row = claim(client, 'H04', '7837256')
    assert row['paid_amount'] == 2780.55  # three copies of one reference
    row = claim(client, 'H06', '1930029')
    assert row['paid_amount'] == 14421.26  # same amount, two references
    first_dashboard = client.get('/api/dashboard').json()
    load_sample(client)
    assert client.get('/api/dashboard').json() == first_dashboard
    assert len(client.get('/api/claims').json()['claims']) == 63
    assert client.post('/api/auth/logout').status_code == 200
    assert client.get('/api/claims').status_code == 401


def test_deadline_money_and_final_denial_invariants(client):
    login(client)
    load_sample(client)
    missing = claim(client, 'H03', '9526367')
    assert missing['appeal_deadline'] is None
    discrepant = claim(client, 'H08', '3550469')
    assert discrepant['status'] != 'Paid'
    assert discrepant['payment_discrepancy'] is True
    assert client.post(f"/api/claims/{discrepant['id']}/status", json={'status': 'Paid'}).status_code == 422
    covered = claim(client, 'H01', '7657979')
    assert covered['status'] == 'Paid'
    denied = next(c for c in client.get('/api/claims').json()['claims'] if c['status'] == 'Denied - Final')
    url = f"/api/claims/{denied['id']}/status"
    assert client.post(url, json={'status': 'In Review'}).status_code == 422
    assert client.post(url, json={'status': 'In Review', 'reason': 'New evidence received'}).status_code == 200
    detail = client.get(f"/api/claims/{denied['id']}").json()
    assert any(h['reason'] == 'New evidence received' and h['author'] == 'test-analyst' for h in detail['status_history'])


def test_activity_corrections_preserve_original_and_editor(client):
    login(client)
    load_sample(client)
    selected = claim(client, 'H02', '1895285')
    path = f"/api/claims/{selected['id']}"
    assert client.post(path + '/activities', json={'kind': 'Call', 'note': 'Original note'}).status_code == 200
    detail = client.get(path).json()
    activity = next(a for a in detail['activities'] if a['note'] == 'Original note')
    assert client.put(f"/api/activities/{activity['id']}", json={'kind': 'Email', 'note': 'Corrected note'}).status_code == 200
    detail = client.get(path).json()
    edited = next(a for a in detail['activities'] if a['id'] == activity['id'])
    assert edited['note'] == 'Corrected note'
    assert any(r['note'] == 'Original note' and r['kind'] == 'Call' and r['author'] == 'test-analyst' for r in edited['revisions'])


def test_newer_hospital_versions_win_and_conflicts_are_visible(client):
    import csv
    import io

    login(client)
    load_sample(client)
    with (DATA / 'claims.csv').open(newline='') as source:
        reader = csv.DictReader(source)
        fields = reader.fieldnames
        original = next(r for r in reader if r['account_id'] == 'H02' and r['claim_number'].strip() == '1895285')

    def upload(row):
        stream = io.StringIO(newline='')
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerow(row)
        response = client.post('/api/import/claims', files={'file': ('claims.csv', stream.getvalue(), 'text/csv')})
        assert response.status_code == 200
        return response.json()

    newer = {**original, 'created_at': '2027-01-01T00:00', 'expected_amount': '7000.00'}
    assert upload(newer)['updated'] == 1
    assert upload(original)['skipped'] == 1
    assert claim(client, 'H02', '1895285')['expected_amount'] == 7000
    conflict = {**newer, 'expected_amount': '8000.00'}
    assert upload(conflict)['errors']
    assert claim(client, 'H02', '1895285')['expected_amount'] == 7000


def test_queue_deadlines_and_dashboard_are_based_on_recorded_payments(client):
    from datetime import date, timedelta

    login(client)
    load_sample(client)
    claims = client.get('/api/claims').json()['claims']
    known = [c for c in claims if c['status'] not in ('Paid', 'Denied - Final') and c['appeal_deadline']]
    assert known
    for row in known:
        assert row['appeal_deadline'] == (date.fromisoformat(row['denial_received_date']) + timedelta(days=180)).isoformat()
    assert known == sorted(known, key=lambda c: (c['appeal_deadline'], -c['outstanding_amount'], c['id']))
    dashboard = client.get('/api/dashboard').json()
    for dimension in ('by_month', 'by_hospital', 'by_payer'):
        assert round(sum(group['amount'] for group in dashboard[dimension]), 2) == dashboard['total_recovered']
    assert dashboard['total_recovered'] == round(sum(row['paid_amount'] for row in claims), 2)


def test_reimport_preserves_analyst_status_and_still_detects_source_conflicts(client):
    import csv
    import io

    login(client)
    load_sample(client)
    selected = claim(client, 'H02', '1895285')
    assert client.post(f"/api/claims/{selected['id']}/status", json={'status': 'In Review'}).status_code == 200
    report = client.post('/api/import/claims', files={'file': ('claims.csv', (DATA / 'claims.csv').read_bytes(), 'text/csv')}).json()
    assert not report['errors']
    assert claim(client, 'H02', '1895285')['source_status'] == 'In Review'
    with (DATA / 'claims.csv').open(newline='') as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames
        row = next(r for r in reader if r['account_id'] == 'H02' and r['claim_number'].strip() == '1895285')
    row['status'] = 'New'
    output = io.StringIO(newline='')
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    writer.writerow(row)
    report = client.post('/api/import/claims', files={'file': ('claims.csv', output.getvalue(), 'text/csv')}).json()
    assert report['errors']
    assert claim(client, 'H02', '1895285')['source_status'] == 'In Review'
