"""Render the real gender controls and inspect the downloadable import workbook."""
from pathlib import Path
import io
import re

from jinja2 import Environment
from openpyxl import load_workbook
import pytest

from modules.leads.routes import GENDER_OPTIONS
from test_safe_data_exports import database, web


ROOT=Path(__file__).resolve().parents[1]
CHOICES=('Male','Female','Other','Prefer not to say')


@pytest.mark.parametrize('gender',CHOICES)
def test_student_edit_form_preserves_each_existing_and_new_gender_choice(gender):
    source=(ROOT/'templates/billing/student_form.html').read_text(encoding='utf-8')
    control=re.search(r'<select name="gender".*?</select>',source,re.S).group()
    html=Environment(autoescape=True).from_string(control).render(student={'gender':gender},prefill_lead=None,form_data=None)
    assert f'value="{gender}" selected' in html
    assert set(re.findall(r'<option value="([^"]+)"',html))==set(CHOICES)


def test_lead_edit_form_offers_and_preserves_prefer_not_to_say():
    source=(ROOT/'templates/leads/lead_form.html').read_text(encoding='utf-8')
    control=re.search(r'<select[^>]*name="gender".*?</select>',source,re.S).group()
    html=Environment(autoescape=True).from_string(control).render(genders=GENDER_OPTIONS,lead={'gender':'Prefer not to say'})
    assert 'value="Prefer not to say" selected' in html
    assert set(GENDER_OPTIONS)==set(CHOICES)


def test_downloaded_student_import_template_allows_the_new_gender(web):
    response=web[1].get('/reports/sample/students?file_type=xlsx')
    assert response.status_code==200
    workbook=load_workbook(io.BytesIO(response.data))
    sheet=workbook['Students Data']
    gender_validation=next(v for v in sheet.data_validations.dataValidation if 'E2:E5000' in str(v.sqref))
    assert set(value.strip() for value in gender_validation.formula1.strip('"').split(','))==set(CHOICES)
