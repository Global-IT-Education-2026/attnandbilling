"""Normalize the public Postal PIN Code API for the student address form."""
import re

import requests


class PincodeLookupError(ValueError):
    """A lookup failure with a safe, actionable message for the form."""


def _text(value):
    if not isinstance(value, str):
        return ''
    value = ' '.join(value.split())
    return '' if value.casefold() in ('na', 'n/a', 'null', 'none') else value


def lookup_pincode(pincode):
    if not re.fullmatch(r'[1-9][0-9]{5}', pincode):
        raise PincodeLookupError('Enter a valid six-digit Indian PIN code.')
    try:
        response = requests.get(
            'https://api.postalpincode.in/pincode/' + pincode,
            headers={'Accept': 'application/json',
                     'User-Agent': 'GlobalIT-ERP/1.0 (Postal PIN lookup)'},
            timeout=(3, 5), allow_redirects=False,
        )
        if response.status_code != 200:
            raise PincodeLookupError('PIN lookup is unavailable. Please fill the address manually.')
        payload = response.json()
    except (requests.RequestException, ValueError) as error:
        raise PincodeLookupError('PIN lookup is unavailable. Please fill the address manually.') from error

    # The provider documents an object and also serves a one-element JSON array.
    results = payload if isinstance(payload, list) else [payload]
    offices = {}
    aliases = {
        'orissa': 'Odisha', 'pondicherry': 'Puducherry', 'tamilnadu': 'Tamil Nadu',
        'jammu & kashmir': 'Jammu and Kashmir',
        'andaman & nicobar islands': 'Andaman and Nicobar Islands',
        'dadra and nagar haveli': 'Dadra and Nagar Haveli and Daman and Diu',
        'daman and diu': 'Dadra and Nagar Haveli and Daman and Diu',
    }
    for result in results:
        if not isinstance(result, dict) or str(result.get('Status', '')).casefold() != 'success':
            continue
        rows = result.get('PostOffice')
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            returned_pin = str(row.get('Pincode') or row.get('PINCode') or pincode)
            country = _text(row.get('Country'))
            if returned_pin != pincode or (country and country.casefold() != 'india'):
                continue
            name = _text(row.get('Name'))
            city = _text(row.get('District')) or _text(row.get('Block'))
            state = _text(row.get('State'))
            state = aliases.get(state.casefold(), state)
            branch = _text(row.get('BranchType'))
            if not (name and city and state):
                continue
            key = (name.casefold(), city.casefold(), state.casefold(), branch.casefold())
            offices.setdefault(key, dict(name=name, locality=name, city=city,
                                         state=state, branch_type=branch))
    if not offices:
        raise PincodeLookupError('No post offices found for this PIN. Please check it or fill the address manually.')
    return sorted(offices.values(), key=lambda office: (
        office['name'].casefold(), office['city'].casefold(), office['branch_type'].casefold()))
