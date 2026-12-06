"""Regression tests for dates that must not create false recovery or deadlines."""
import csv
import io
from datetime import date, timedelta

from test_workflow import DATA, claim, client, load_sample, login


def csv_upload(client, kind, fields, row):
    content = io.StringIO(newline='')
    writer = csv.DictWriter(content, fieldnames=fields)
    writer.writeheader()
    writer.writerow(row)
    response = client.post(f'/api/import/{kind}', files={'file': (f'{kind}.csv', content.getvalue(), 'text/csv')})
    assert response.status_code == 200, response.text
    return response.json()


def test_future_dated_payment_does_not_count_as_received(client):
    login(client)
    load_sample(client)
    row = claim(client, 'H08', '3550469')
    dashboard_before = client.get('/api/dashboard').json()['total_recovered']
    assert row['paid_amount'] == 0
    payment = {'account_id': 'H08', 'claim_number': '3550469',
               'payment_date': (date.today() + timedelta(days=30)).isoformat(),
               'amount': str(row['expected_amount']), 'reference': 'FUTURE-001'}
    report = csv_upload(client, 'payments', list(payment), payment)
    assert report['added'] == 1
    refreshed = claim(client, 'H08', '3550469')
    assert refreshed['paid_amount'] == 0
    assert refreshed['status'] != 'Paid'
    assert client.post(f"/api/claims/{row['id']}/status", json={'status': 'Paid'}).status_code == 422
    assert client.get('/api/dashboard').json()['total_recovered'] == dashboard_before


def test_receipt_before_denial_does_not_create_appeal_deadline(client):
    login(client)
    load_sample(client)
    with (DATA / 'claims.csv').open(newline='') as source:
        reader = csv.DictReader(source)
        fields = reader.fieldnames
        original = next(r for r in reader if r['account_id'] == 'H02' and r['claim_number'].strip() == '3298254')
    changed = {**original, 'created_at': '2030-01-01T00:00', 'denial_date': '2026-09-03',
               'denial_received_date': '2026-09-02'}
    report = csv_upload(client, 'claims', fields, changed)
    assert report['updated'] == 1
    assert report['warnings']
    refreshed = claim(client, 'H02', '3298254')
    assert refreshed['appeal_deadline'] is None
    assert refreshed['days_to_deadline'] is None


def test_ai_uses_configured_openai_compatible_endpoint_and_handles_failure(client, monkeypatch):
    import sys
    import httpx

    login(client)
    load_sample(client)
    monkeypatch.setenv('LLM_BASE_URL', 'http://model.example.test/v1/')
    monkeypatch.setenv('LLM_MODEL', 'test-model')
    monkeypatch.setenv('LLM_API_KEY', 'test-key')
    requests = []

    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {'choices': [{'message': {'content': 'Summary from test model'}}]}

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, **kwargs):
            requests.append((url, kwargs))
            return FakeResponse()

    app_module = sys.modules['app']
    monkeypatch.setattr(app_module.httpx, 'AsyncClient', FakeClient)
    response = client.post('/api/ai/dashboard')
    assert response.status_code == 200
    assert response.json()['summary'] == 'Summary from test model'
    url, kwargs = requests[0]
    assert url == 'http://model.example.test/v1/chat/completions'
    assert kwargs['headers']['Authorization'] == 'Bearer test-key'
    assert kwargs['json']['model'] == 'test-model'
    assert len(kwargs['json']['messages']) == 2

    class FailingClient(FakeClient):
        async def post(self, url, **kwargs):
            raise httpx.ConnectError('unreachable')

    monkeypatch.setattr(app_module.httpx, 'AsyncClient', FailingClient)
    assert client.post('/api/ai/dashboard').status_code == 503


def test_denial_before_service_does_not_create_appeal_deadline(client):
    login(client)
    load_sample(client)
    invalid = claim(client, 'H06', '4192503')
    assert invalid['denial_date'] < invalid['date_of_service']
    assert invalid['appeal_deadline'] is None
    assert invalid['days_to_deadline'] is None
