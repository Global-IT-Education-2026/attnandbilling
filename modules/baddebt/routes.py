from services import finance_ledger as ledger
from contextlib import closing
import sqlite3
import pymysql
from flask import Blueprint, abort, render_template, request, session, redirect, url_for, flash, jsonify
from datetime import datetime
from db import get_conn, log_activity
from config import Config
from modules.core.utils import login_required, admin_required
from services.tenant_context import get_current_institute_id
from services.document_numbers import allocate_document_number, derive_writeoff_prefix
from services.staff_feature_access import staff_feature_access

baddebt_bp = Blueprint("baddebt", __name__)
writeoff_admin = staff_feature_access(lambda: get_conn(), lambda: get_current_institute_id(), admin_only=True)


def _begin_write_transaction(cur):
    if getattr(Config, "DB_TYPE", "sqlite") == "mysql":
        cur.execute("START TRANSACTION")
    else:
        cur.execute("BEGIN IMMEDIATE")


def _for_update_clause():
    return " FOR UPDATE" if getattr(Config, "DB_TYPE", "sqlite") == "mysql" else ""


def _allocate_installment_coverage(amounts_due, receipt_total, writeoff_total):
    """Allocate receipts first, then write-offs, across installments in order."""
    remaining_receipts = float(receipt_total or 0)
    remaining_writeoffs = float(writeoff_total or 0)
    allocations = []

    for raw_amount_due in amounts_due:
        amount_due = float(raw_amount_due or 0)
        receipt_applied = min(max(remaining_receipts, 0), amount_due)
        remaining_receipts -= receipt_applied
        uncovered = amount_due - receipt_applied
        writeoff_applied = min(max(remaining_writeoffs, 0), uncovered)
        remaining_writeoffs -= writeoff_applied
        allocations.append((receipt_applied, writeoff_applied))

    return allocations


def _sync_invoice_installments(cur, invoice_id, institute_id, now):
    """Rebuild installment coverage from tenant-owned receipts and write-offs."""
    if ledger.available(cur.connection):
        return ledger.sync_installments(cur.connection, institute_id, invoice_id)

    cur.execute("""
        SELECT i.id,
               COALESCE((
                   SELECT SUM(r.amount_received)
                   FROM receipts r
                   WHERE r.invoice_id = i.id
                     AND r.institute_id = i.institute_id
               ), 0) AS receipt_total,
               COALESCE((
                   SELECT SUM(bw.amount_written_off)
                   FROM bad_debt_writeoffs bw
                   WHERE bw.invoice_id = i.id
                     AND bw.institute_id = i.institute_id
               ), 0) AS writeoff_total
        FROM invoices i
        WHERE i.id = ? AND i.institute_id = ?
    """, (invoice_id, institute_id))
    invoice = cur.fetchone()
    if not invoice:
        return

    receipt_total = float(invoice["receipt_total"] or 0)
    writeoff_total = float(invoice["writeoff_total"] or 0)
    cur.execute("""
        SELECT ip.id, ip.amount_due, ip.remarks
        FROM installment_plans ip
        JOIN invoices i ON i.id = ip.invoice_id
        WHERE ip.invoice_id = ? AND i.institute_id = ?
        ORDER BY ip.installment_no ASC, ip.id ASC
    """, (invoice_id, institute_id))

    installments = cur.fetchall()
    allocations = _allocate_installment_coverage(
        [installment["amount_due"] for installment in installments],
        receipt_total,
        writeoff_total,
    )

    for installment, allocation in zip(installments, allocations):
        amount_due = float(installment["amount_due"] or 0)
        receipt_applied, writeoff_applied = allocation
        covered = round(receipt_applied + writeoff_applied, 2)

        if covered >= round(amount_due, 2):
            status = "paid"
        elif covered > 0:
            status = "partially_paid"
        else:
            status = "pending"

        if writeoff_applied > 0 and receipt_applied > 0:
            remarks = (
                f"Receipt payment {receipt_applied:.2f}; "
                f"written off {writeoff_applied:.2f}"
            )
        elif writeoff_applied > 0:
            remarks = f"Written off {writeoff_applied:.2f}"
        elif receipt_applied >= amount_due and amount_due > 0:
            remarks = "Fully paid"
        elif receipt_applied > 0:
            remarks = f"Partial payment of {receipt_applied:.2f}"
        else:
            remarks = None

        cur.execute("""
            UPDATE installment_plans
            SET amount_paid = ?, status = ?, remarks = ?, updated_at = ?
            WHERE id = ?
              AND EXISTS (
                  SELECT 1
                  FROM invoices i
                  WHERE i.id = installment_plans.invoice_id
                    AND i.institute_id = ?
              )
        """, (covered, status, ledger.preserve_installment_note(installment["remarks"], remarks),
               now, installment["id"], institute_id))



def _writeoff_reversals(conn, institute_id, writeoff_id=None):
    scope = ' AND a.writeoff_id=?' if writeoff_id is not None else ''
    params = (institute_id,) if writeoff_id is None else (institute_id, writeoff_id)
    return {row['writeoff_id']: dict(row) for row in conn.execute(f'''
        SELECT a.id, a.writeoff_id, a.amount_paise, a.effective_date, a.recorded_at,
               a.reason, a.created_by, u.full_name AS actor_name
        FROM finance_adjustments a
        JOIN bad_debt_writeoffs w ON w.id=a.writeoff_id AND w.institute_id=a.institute_id
                                 AND w.invoice_id=a.invoice_id
        LEFT JOIN users u ON u.id=a.created_by AND u.institute_id=a.institute_id
        WHERE a.institute_id=? AND a.kind='writeoff_reversal'{scope}
    ''', params).fetchall()}


@baddebt_bp.route("/")
@login_required
@admin_required
@writeoff_admin
def dashboard():
    """Display all bad debt write-offs"""
    conn = get_conn()
    cur = conn.cursor()
    current_inst = get_current_institute_id()

    # Get all write-offs with related invoice and student details
    cur.execute("""
        SELECT
            bw.id,
            bw.reference_no,
            bw.invoice_id,
            bw.amount_written_off,
            bw.paid_amount,
            bw.reason,
            bw.student_status_at_writeoff,
            bw.writeoff_date,
            bw.notes,
            i.invoice_no,
            i.status AS invoice_status,
            i.total_amount,
            s.full_name AS student_name,
            s.student_code,
            s.status AS student_status,
            u.full_name AS authorized_by,
            bw.created_at
        FROM bad_debt_writeoffs bw
        JOIN invoices i ON bw.invoice_id = i.id
        JOIN students s ON i.student_id = s.id
        LEFT JOIN users u ON bw.authorized_by = u.id AND u.institute_id = bw.institute_id
        WHERE bw.institute_id = ?
          AND i.institute_id = ?
          AND s.institute_id = ?
        ORDER BY bw.writeoff_date DESC
    """, (current_inst, current_inst, current_inst))
    write_offs = [dict(row) for row in cur.fetchall()]
    can_reverse = ledger.available(conn)
    reversals = _writeoff_reversals(conn, current_inst) if can_reverse else {}
    for row in write_offs:
        row['reversal'] = reversals.get(row['id'])
    active = [row for row in write_offs if not row['reversal']]
    total_written_off = sum(ledger.paise(row['amount_written_off']) for row in active) / 100
    count = len(write_offs)

    conn.close()

    return render_template(
        "baddebt/dashboard.html",
        write_offs=write_offs,
        total_written_off=total_written_off,
        count=count,
        active_count=len(active),
        can_reverse=can_reverse,
    )


@baddebt_bp.route("/create", methods=["GET", "POST"])
@login_required
@admin_required
def create():
    """Create a new bad debt write-off"""
    current_inst = get_current_institute_id(default=1)
    if request.method == "POST":
        invoice_id = request.form.get("invoice_id", "").strip()
        amount_written_off = request.form.get("amount_written_off", "").strip()
        reason = request.form.get("reason", "").strip()
        student_status = request.form.get("student_status", "").strip()
        notes = request.form.get("notes", "").strip()

        # Validation
        if not invoice_id or not amount_written_off or not reason:
            flash("Please fill in all required fields", "error")
            return redirect(url_for("baddebt.create"))

        try:
            amount_written_off = float(amount_written_off)
        except ValueError:
            flash("Invalid amount entered", "error")
            return redirect(url_for("baddebt.create"))

        if amount_written_off <= 0:
            flash("Amount must be greater than 0", "error")
            return redirect(url_for("baddebt.create"))

        conn = get_conn()
        cur = conn.cursor()

        # Get invoice details
        cur.execute("""
            SELECT
                i.id,
                i.invoice_no,
                i.total_amount,
                i.student_id,
                i.branch_id,
                s.student_code,
                s.status AS student_status,
                (SELECT IFNULL(SUM(amount_received), 0)
                 FROM receipts
                 WHERE invoice_id = i.id AND institute_id = ?) AS paid_amount
            FROM invoices i
            JOIN students s ON i.student_id = s.id
            WHERE i.id = ?
              AND i.institute_id = ?
              AND s.institute_id = ?
        """, (current_inst, invoice_id, current_inst, current_inst))
        invoice = cur.fetchone()

        if not invoice:
            flash("Invoice not found", "error")
            conn.close()
            return redirect(url_for("baddebt.create"))

        invoice_id = invoice["id"]
        paid_amount = float(invoice["paid_amount"] or 0)
        total_amount = float(invoice["total_amount"] or 0)
        balance = ledger.totals(conn,current_inst,invoice_id)['outstanding']/100 if ledger.available(conn) else total_amount-paid_amount

        if amount_written_off > balance:
            flash(f"Write-off amount (₹{amount_written_off}) cannot exceed balance (₹{balance})", "error")
            conn.close()
            return redirect(url_for("baddebt.create"))

        # Close the initial connection to avoid locking issues
        conn.close()

        try:
            conn = get_conn()
            cur = conn.cursor()

            try:
                now = datetime.now().isoformat(timespec="seconds")
                user_id = session.get("user_id")
                branch_id = invoice["branch_id"]

                # Start explicit transaction
                _begin_write_transaction(cur)

                # Re-read and lock the tenant-owned invoice inside the write
                # transaction so concurrent receipts/write-offs cannot make
                # the previously calculated balance stale.
                cur.execute("""
                    SELECT
                        i.id,
                        i.invoice_no,
                        i.total_amount,
                        i.student_id,
                        i.branch_id,
                        s.student_code,
                        s.status AS student_status,
                        (SELECT IFNULL(SUM(r.amount_received), 0)
                         FROM receipts r
                         WHERE r.invoice_id = i.id
                           AND r.institute_id = ?) AS paid_amount,
                        (SELECT IFNULL(SUM(bw.amount_written_off), 0)
                         FROM bad_debt_writeoffs bw
                         WHERE bw.invoice_id = i.id
                           AND bw.institute_id = ?) AS written_off_amount
                    FROM invoices i
                    JOIN students s ON s.id = i.student_id
                    WHERE i.id = ?
                      AND i.institute_id = ?
                      AND s.institute_id = ?
                """ + _for_update_clause(), (
                    current_inst,
                    current_inst,
                    invoice_id,
                    current_inst,
                    current_inst,
                ))
                invoice = cur.fetchone()
                if not invoice:
                    raise ValueError("Invoice not found for this institute.")

                branch_id = invoice["branch_id"]
                paid_amount = float(invoice["paid_amount"] or 0)
                written_off_amount = float(invoice["written_off_amount"] or 0)
                total_amount = float(invoice["total_amount"] or 0)
                balance = total_amount - paid_amount - written_off_amount
                if ledger.available(conn):
                    current = ledger.totals(conn,current_inst,invoice_id)
                    if current['invoice']['status']=='cancelled':
                        raise ValueError('Cannot write off a cancelled invoice.')
                    balance = current['outstanding']/100
                    ledger.snapshot_invoice(conn,current_inst,invoice_id)

                if amount_written_off > balance:
                    raise ValueError(
                        f"Write-off amount (₹{amount_written_off:.2f}) cannot "
                        f"exceed balance (₹{balance:.2f})."
                    )

                cur.execute("""
                    SELECT invoice_prefix
                    FROM institute_settings
                    WHERE institute_id = ?
                """, (current_inst,))
                institute_settings = cur.fetchone()
                invoice_prefix = (
                    institute_settings["invoice_prefix"]
                    if institute_settings and institute_settings["invoice_prefix"]
                    else "INV"
                )
                writeoff_reference = allocate_document_number(
                    cur,
                    current_inst,
                    "writeoff",
                    derive_writeoff_prefix(invoice_prefix),
                )

                # Insert write-off record
                cur.execute("""
                    INSERT INTO bad_debt_writeoffs (
                        institute_id,
                        reference_no,
                        invoice_id,
                        amount_written_off,
                        paid_amount,
                        reason,
                        student_status_at_writeoff,
                        authorized_by,
                        writeoff_date,
                        notes,
                        created_at,
                        updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    current_inst,
                    writeoff_reference,
                    invoice_id,
                    amount_written_off,
                    paid_amount,
                    reason,
                    student_status or invoice["student_status"],
                    user_id,
                    datetime.now().date().isoformat(),
                    notes,
                    now,
                    now
                ))

                write_off_id = cur.lastrowid

                # Update invoice status
                if round(balance - amount_written_off, 2) <= 0:
                    new_status = "write_off"
                else:
                    new_status = "partially_written_off"

                cur.execute("""
                    UPDATE invoices
                    SET status = ?, updated_at = ?
                    WHERE id = ? AND institute_id = ?
                """, (new_status, now, invoice_id, current_inst))

                # Recalculate installment coverage from receipts plus all active
                # write-offs. This preserves any balance after a partial write-off.
                _sync_invoice_installments(cur, invoice_id, current_inst, now)

                # Commit transaction
                conn.commit()
                conn.close()

                # Log activity after transaction is committed
                log_activity(
                    user_id,
                    branch_id,
                    "create",
                    "Bad Debt Write-off",
                    write_off_id,
                    f"Created write-off of ₹{amount_written_off} for Invoice {invoice['invoice_no']} - Reason: {reason}"
                )

                flash(f"Bad debt write-off of ₹{amount_written_off} created successfully", "success")
                return redirect(url_for("baddebt.dashboard"))

            except Exception as e:
                conn.rollback()
                conn.close()
                raise

        except Exception as e:
            flash(f"Error creating write-off: {str(e)}", "error")
            return redirect(url_for("baddebt.create"))

    # GET request - show form
    conn = get_conn()
    cur = conn.cursor()
    # The form and API use the same collectible balance as posting.
    cur.execute(f"""
        SELECT i.id,i.invoice_no,i.total_amount,i.branch_id,s.full_name student_name,
            s.student_code,s.status student_status,
            COALESCE((SELECT SUM(r.amount_received) FROM receipts r WHERE r.invoice_id=i.id AND r.institute_id=i.institute_id),0) paid_amount,
            {ledger.outstanding_sql(conn)} balance_amount
        FROM invoices i JOIN students s ON s.id=i.student_id AND s.institute_id=i.institute_id
        WHERE i.institute_id=? AND {ledger.collectible_sql(conn)} ORDER BY i.invoice_no DESC
    """,(current_inst,))
    invoices=cur.fetchall()
    selected=request.args.get('invoice_id',type=int)
    pre_selected_invoice=next((r for r in invoices if r['id']==selected),None)

    conn.close()

    return render_template("baddebt/create.html", invoices=invoices, pre_selected_invoice=pre_selected_invoice)


@baddebt_bp.route("/view/<int:writeoff_id>")
@login_required
@admin_required
@writeoff_admin
def view(writeoff_id):
    """View details of a bad debt write-off"""
    conn = get_conn()
    cur = conn.cursor()
    current_inst = get_current_institute_id()

    cur.execute("""
        SELECT
            bw.id,
            bw.reference_no,
            bw.invoice_id,
            bw.amount_written_off,
            bw.paid_amount,
            bw.reason,
            bw.student_status_at_writeoff,
            bw.writeoff_date,
            bw.notes,
            i.invoice_no,
            i.status AS invoice_status,
            i.total_amount,
            i.invoice_date,
            s.full_name AS student_name,
            s.student_code,
            s.phone,
            s.status AS student_status,
            u.full_name AS authorized_by,
            u.id AS authorized_by_id,
            bw.created_at,
            b.branch_name
        FROM bad_debt_writeoffs bw
        JOIN invoices i ON bw.invoice_id = i.id
        JOIN students s ON i.student_id = s.id
        LEFT JOIN users u ON bw.authorized_by = u.id AND u.institute_id = bw.institute_id
        LEFT JOIN branches b ON i.branch_id = b.id AND b.institute_id = bw.institute_id
        WHERE bw.id = ?
          AND bw.institute_id = ?
          AND i.institute_id = ?
          AND s.institute_id = ?
    """, (writeoff_id, current_inst, current_inst, current_inst))
    write_off = cur.fetchone()

    if not write_off:
        flash("Write-off record not found", "error")
        conn.close()
        return redirect(url_for("baddebt.dashboard"))

    # Show only the exact historical noncash entry associated with this write-off.
    cur.execute(f"""
        SELECT
            e.expense_date, e.amount, e.reference_no, e.notes
        FROM expenses e
        JOIN bad_debt_writeoffs w ON {ledger.writeoff_expense_match_sql()}
        WHERE w.id = ? AND w.institute_id = ?
        ORDER BY e.id
    """, (writeoff_id, current_inst))
    expenses = cur.fetchall()
    can_reverse = ledger.available(conn)
    reversal = _writeoff_reversals(conn, current_inst, writeoff_id).get(writeoff_id) if can_reverse else None
    balance = ledger.totals(conn, current_inst, write_off['invoice_id']) if can_reverse else None

    conn.close()

    return render_template(
        "baddebt/view.html",
        write_off=write_off,
        expenses=expenses,
        can_reverse=can_reverse,
        reversal=reversal,
        balance=balance,
        today=ledger.now()[:10],
    )


@baddebt_bp.route("/api/get-invoice/<int:invoice_id>")
@login_required
@admin_required
def get_invoice_details(invoice_id):
    """API endpoint to get invoice details for form"""
    conn = get_conn()
    cur = conn.cursor()
    current_inst = get_current_institute_id(default=1)

    cur.execute("""
        SELECT
            i.id,
            i.invoice_no,
            i.total_amount,
            s.full_name AS student_name,
            s.student_code,
            s.status AS student_status,
            (SELECT IFNULL(SUM(amount_received), 0)
             FROM receipts
             WHERE invoice_id = i.id AND institute_id = ?) AS paid_amount
        FROM invoices i
        JOIN students s ON i.student_id = s.id
        WHERE i.id = ?
          AND i.institute_id = ?
          AND s.institute_id = ?
    """, (current_inst, invoice_id, current_inst, current_inst))
    invoice = cur.fetchone()

    accurate=ledger.totals(conn,current_inst,invoice_id) if invoice and ledger.available(conn) else None
    conn.close()

    if not invoice:
        return jsonify({"error": "Invoice not found"}), 404

    paid_amount = float(invoice["paid_amount"] or 0)
    balance = accurate['outstanding']/100 if accurate else max(0,float(invoice['total_amount'] or 0)-paid_amount)

    return jsonify({
        "invoice_no": invoice["invoice_no"],
        "student_name": invoice["student_name"],
        "student_code": invoice["student_code"],
        "student_status": invoice["student_status"],
        "total_amount": float(invoice["total_amount"] or 0),
        "paid_amount": paid_amount,
        "balance": balance
    })


@baddebt_bp.route("/delete/<int:writeoff_id>", methods=["POST"])
@login_required
@admin_required
@writeoff_admin
def delete(writeoff_id):
    """Record a full reversal and retain the original write-off."""
    current_inst = get_current_institute_id()
    detail_url = url_for('baddebt.view', writeoff_id=writeoff_id)
    with closing(get_conn()) as conn:
        if not ledger.available(conn):
            flash('Apply the accuracy migration before reversing write-offs.', 'warning')
            return redirect(detail_url)
        try:
            ledger.begin(conn)
            row = conn.execute('''SELECT w.invoice_id, w.amount_written_off FROM bad_debt_writeoffs w
                JOIN invoices i ON i.id=w.invoice_id AND i.institute_id=w.institute_id
                JOIN students s ON s.id=i.student_id AND s.institute_id=i.institute_id
                WHERE w.id=? AND w.institute_id=?''', (writeoff_id, current_inst)).fetchone()
            if not row:
                abort(404)
            day = request.form.get('effective_date', '').strip()
            if not day:
                raise ValueError('An effective date is required.')
            ledger.adjust(conn, current_inst, session['user_id'], row['invoice_id'],
                          'writeoff_reversal', row['amount_written_off'], day,
                          request.form.get('reason', '').strip(), writeoff_id=writeoff_id,
                          request_key=f'writeoff-reversal-{writeoff_id}')
            conn.commit()
            flash('Write-off reversed. The original record is retained for audit.', 'success')
        except ValueError as exc:
            conn.rollback()
            flash(str(exc), 'danger')
        except (sqlite3.IntegrityError, pymysql.IntegrityError):
            conn.rollback()
            flash('Reversal could not be saved. Review the recorded adjustments.', 'warning')
    return redirect(detail_url)
