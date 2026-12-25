"""Institute business exports; never a database-wide dump."""
from datetime import datetime
from io import BytesIO

from flask import Blueprint, current_app, flash, redirect, render_template, send_file, url_for
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from werkzeug.exceptions import HTTPException

from db import get_conn
from modules.core.utils import login_required, admin_required
from services.tenant_context import get_current_institute_id
from services.data_exports import (EXPORT_COLUMNS, audit_export, export_identity,
                                   load_table_export, require_export_admin, safe_cell)

import_export_bp = Blueprint('import_export', __name__)


def get_all_tables_data(current_inst=None, *, conn=None):
    export_identity(current_inst)
    own_connection = conn is None
    conn = conn or get_conn()
    try:
        require_export_admin(conn, current_inst)
        return {name:load_table_export(conn, name, current_inst) for name in EXPORT_COLUMNS}
    finally:
        if own_connection:
            conn.close()


def create_excel_workbook(tables_data):
    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, info in tables_data.items():
        sheet = workbook.create_sheet(title=name)
        sheet.append(info['columns'])
        for cell in sheet[1]:
            cell.font = Font(bold=True, color='FFFFFF')
            cell.fill = PatternFill('solid', fgColor='4472C4')
        for row in info['data']:
            sheet.append([safe_cell(row.get(column)) for column in info['columns']])
        sheet.freeze_panes = 'A2'
        for cell in sheet[1]:
            sheet.column_dimensions[cell.column_letter].width = min(max(len(cell.value)+2, 18), 50)
    return workbook


@import_export_bp.route('/')
@login_required
@admin_required
def import_export_dashboard():
    return render_template('import_export/dashboard.html')


@import_export_bp.route('/export/all-tables', methods=['GET'])
def export_all_tables():
    institute_id, actor_id = export_identity(get_current_institute_id())
    conn = get_conn()
    try:
        tables_data = get_all_tables_data(institute_id, conn=conn)
        workbook = create_excel_workbook(tables_data)
        excel_file = BytesIO()
        workbook.save(excel_file)
        excel_file.seek(0)
        audit_export(conn, institute_id, actor_id, tables_data, 'xlsx')
        conn.commit()
        response = send_file(excel_file,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            as_attachment=True, download_name='Institute_Export_'+datetime.now().strftime('%Y%m%d_%H%M%S')+'.xlsx')
        response.headers['Cache-Control'] = 'private, no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response
    except HTTPException:
        raise
    except Exception:
        conn.rollback()
        current_app.logger.exception('Institute Excel export failed')
        flash('The export could not be created. Please contact your administrator.', 'danger')
        return redirect(url_for('import_export.import_export_dashboard'))
    finally:
        conn.close()
