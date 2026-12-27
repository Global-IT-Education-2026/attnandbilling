"""Postal provider contract and the authenticated address-lookup route."""
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import Mock

from flask import Flask, render_template_string
import pytest
import requests

from modules.billing import routes
from services import postal_pincode as postal


def office(name='Bangalore G.P.O.', **changes):
    row = dict(Name=name, District='Bangalore', State='Karnataka',
               BranchType='Head Post Office', Country='India', Pincode='560001')
    row.update(changes)
    return row


@pytest.fixture
def provider(monkeypatch):
    response = Mock(status_code=200)
    get = Mock(return_value=response)
    monkeypatch.setattr(postal.requests, 'get', get)
    return get, response


@pytest.mark.parametrize('wrapped', [True, False])
def test_post_office_choices_are_normalized_deduplicated_and_sorted(provider, wrapped):
    get, response = provider
    result = dict(Status='Success', PostOffice=[office('Museum Road'), office(), office(),
                                              office('Wrong PIN', Pincode='560002'), None])
    response.json.return_value = [result] if wrapped else result
    choices = postal.lookup_pincode('560001')
    assert [o['name'] for o in choices] == ['Bangalore G.P.O.', 'Museum Road']
    assert choices[0] == dict(name='Bangalore G.P.O.', locality='Bangalore G.P.O.',
                             city='Bangalore', state='Karnataka', branch_type='Head Post Office')
    get.assert_called_once_with('https://api.postalpincode.in/pincode/560001',
                                headers={'Accept': 'application/json',
                                         'User-Agent': 'GlobalIT-ERP/1.0 (Postal PIN lookup)'},
                                timeout=(3, 5), allow_redirects=False)


@pytest.mark.parametrize('pin', ['', '12345', '1234567', '000001', '56abcd', '５６０００１', '560001/other'])
def test_invalid_pins_never_call_provider(provider, pin):
    with pytest.raises(postal.PincodeLookupError, match='six-digit'):
        postal.lookup_pincode(pin)
    provider[0].assert_not_called()


@pytest.mark.parametrize('payload', [None, 'bad', [], [{'Status': 'Error', 'PostOffice': None}],
    [{'Status': 'Success', 'PostOffice': {}}], [{'Status': 'Success', 'PostOffice': [None, {}, {'Name': 'Only name'}]}]])
def test_empty_or_malformed_results_allow_manual_entry(provider, payload):
    provider[1].json.return_value = payload
    with pytest.raises(postal.PincodeLookupError, match='manually'):
        postal.lookup_pincode('560001')


@pytest.mark.parametrize('failure', ['timeout', 'json', 'http', 'redirect'])
def test_transport_failures_are_safe_and_actionable(provider, failure):
    get, response = provider
    if failure == 'timeout':get.side_effect = requests.Timeout('internal connection details')
    if failure == 'json':response.json.side_effect = ValueError('upstream HTML')
    if failure == 'http':response.status_code = 503
    if failure == 'redirect':response.status_code = 302
    with pytest.raises(postal.PincodeLookupError, match='fill the address manually') as error:
        postal.lookup_pincode('560001')
    assert 'internal' not in str(error.value) and 'HTML' not in str(error.value)


def test_documented_missing_pin_field_and_block_fallback(provider):
    row=office(District='NA', Block='Test Town', State='Pondicherry')
    row.pop('Pincode')
    provider[1].json.return_value = dict(Status='Success', PostOffice=[row])
    choice=postal.lookup_pincode('560001')[0]
    assert choice['city']=='Test Town' and choice['state']=='Puducherry'


@pytest.fixture
def web():
    app=Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY='pincode-test-only')
    app.register_blueprint(routes.billing_bp,url_prefix='/billing')
    app.add_url_rule('/login',endpoint='core.login',view_func=lambda:'login')
    client=app.test_client()
    return app,client


def test_route_requires_login_without_contacting_provider(web,provider):
    r=web[1].get('/billing/api/pincode-lookup?pincode=560001')
    assert r.status_code==302 and r.headers['Location'].endswith('/login')
    provider[0].assert_not_called()


def test_route_returns_choices_without_google_configuration(web,provider):
    app,client=web
    with client.session_transaction() as s:s['user_id']=7
    provider[1].json.return_value=[dict(Status='Success',PostOffice=[office(),office('Museum Road')])]
    result=client.get('/billing/api/pincode-lookup?pincode=560001').get_json()
    assert result['success'] and result['pincode']=='560001'
    assert len(result['post_offices'])==2 and result['city']=='Bangalore' and result['state']=='Karnataka'
    assert result['locality']==''  # Never guess between several offices.


def test_route_error_keeps_existing_json_contract(web,provider):
    with web[1].session_transaction() as s:s['user_id']=7
    r=web[1].get('/billing/api/pincode-lookup?pincode=abc')
    assert r.status_code==200 and r.get_json()['success'] is False
    provider[0].assert_not_called()


@pytest.mark.parametrize('editing',[True,False])
def test_address_form_exposes_choices_and_preserves_saved_or_redisplayed_fields(web,editing):
    source=(Path(__file__).resolve().parents[1]/'templates/billing/student_form.html').read_text(encoding='utf-8')
    section=source[source.index('<!-- ── Structured Address Block'):source.index('<!-- Row 4:')]
    address=dict(pincode='560001',locality='Saved locality',city='Saved town',state='Karnataka',address='Saved street')
    with web[0].test_request_context():
        html=render_template_string(section,student=address if editing else None,form_data=None if editing else address)
    assert 'id="post_office_field"' in html and 'aria-describedby="post_office_help"' in html
    assert 'data-lookup-url="/billing/api/pincode-lookup"' in html
    assert 'value="Saved locality"' in html and 'value="Saved town"' in html
    assert 'value="Karnataka" selected' in html
    assert "filename='js/pincode_lookup.js'" in source
