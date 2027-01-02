"""Batch Planner: capacity by date, trainers, waiting students and the Create Batch link."""
from datetime import date, datetime, timedelta
import uuid

import pymysql
import pytest
from werkzeug.datastructures import MultiDict

from db import MySQLConnectionWrapper
from services.batch_planner import (
    Calendar, batch_form_values, build_planner, forecast, parse_minutes, peak_computers,
)
from services.batch_schedule import IST
from services.batch_syllabus_progress import batch_syllabus_progress
from mysql_fixture import mysql_server
from test_batch_planner_progress import PLANNER_SCHEMA, SCHEMA, database, initialize, planner_app

TODAY = date(2027, 1, 4)  # a Monday


def day(offset):
    return (TODAY + timedelta(days=offset)).isoformat()


def add_batch(conn, ident, start, end, first, last, seats=0, *, branch=1, trainer=None, course=None, status='active'):
    conn.execute('''INSERT INTO batches (id,branch_id,course_id,batch_name,start_time,end_time,start_date,end_date,status,trainer_id)
                    VALUES (?,?,?,?,?,?,?,?,?,?)''',
                 (ident, branch, course, f'Batch {ident}', start, end, first, last, status, trainer))
    for n in range(seats):
        conn.execute("INSERT INTO student_batches (id,batch_id,status,uses_own_laptop,student_id) VALUES (?,?,'active',0,?)",
                     (ident * 1000 + n, ident, ident * 1000 + n))


@pytest.fixture
def conn(tmp_path):
    import sqlite3
    conn = sqlite3.connect(tmp_path / 'plan.db')
    conn.row_factory = sqlite3.Row
    create(conn)
    yield conn
    conn.close()


def create(conn):
    tables = [line for line in (SCHEMA + PLANNER_SCHEMA).split(';')
              if line.strip().startswith(('CREATE', 'ALTER'))]
    initialize(conn, ';'.join(tables))
    conn.execute("INSERT INTO branches VALUES (1,7,'Own',1,20,'09:00','18:00'),(2,7,'Second',1,20,'09:00','18:00'),(3,8,'Foreign',1,20,'09:00','18:00')")
    conn.execute("INSERT INTO courses (id,institute_id,course_name,duration_hours) VALUES (1,7,'Tally',45),(2,7,'Excel',NULL),(3,8,'Foreign course',45)")
    conn.execute("INSERT INTO users VALUES (1,7,'Asha','staff',1),(2,7,'Ravi','staff',1),(3,7,'Front desk','staff',1),(4,8,'Foreign trainer','staff',1)")


def plan(conn, visible=(1, 2), **args):
    branch = conn.execute('SELECT * FROM branches WHERE id = 1').fetchone()
    return build_planner(conn, 7, branch, set(visible), MultiDict(args), TODAY, batch_syllabus_progress)


def slot(result, start):
    return next(s for s in result['suggested_slots'] if s['start'] == start)


def test_back_to_back_batches_do_not_add_up(conn):
    add_batch(conn, 1, '10:00', '11:00', day(-9), day(90), 12)
    add_batch(conn, 2, '11:00', '12:00', day(-9), day(90), 12)
    found = slot(plan(conn, seats=8, hold=0), '10:00')
    assert found['computers_free'] == 8 and found['fits']


def test_slot_is_free_after_the_running_batch_ends(conn):
    add_batch(conn, 1, '10:00', '12:00', day(-30), day(2), 20)
    now = slot(plan(conn, seats=10, start_date=day(1)), '10:00')
    assert not now['fits'] and now['short_by'] == 10 and now['earliest'] == day(3)
    assert slot(plan(conn, seats=10, start_date=day(3)), '10:00')['fits']


def test_future_batch_blocks_only_when_the_dates_meet(conn):
    add_batch(conn, 1, '10:00', '12:00', day(9), day(60), 20)
    assert not slot(plan(conn, seats=1, start_date=day(1)), '10:00')['fits']
    assert slot(plan(conn, seats=1, start_date=day(1), end_date=day(8)), '10:00')['fits']
    assert slot(plan(conn, seats=20, start_date=day(61)), '10:00')['fits']


def test_planned_batch_keeps_computers_before_anyone_enrols(conn):
    add_batch(conn, 1, '10:00', '12:00', day(5), day(60), 0)
    assert slot(plan(conn, hold=15), '10:00')['computers_free'] == 5
    assert slot(plan(conn, hold=0), '10:00')['computers_free'] == 20
    # Without running batches to learn from, 10 are kept.
    assert plan(conn)['future_batches'][0]['computers_held'] == 10


def test_ended_untimed_and_endless_batches_are_reported(conn):
    add_batch(conn, 1, '10:00', '12:00', day(-60), day(-3), 20)
    add_batch(conn, 2, None, None, day(-5), day(30), 20)
    add_batch(conn, 3, '14:00', '16:00', day(-5), None, 20)
    result = plan(conn)
    assert slot(result, '10:00')['computers_free'] == 20
    assert [b['id'] for b in result['ended_batches']] == [1]
    assert [b['id'] for b in result['untimed_batches']] == [2]
    assert [b['id'] for b in result['endless_batches']] == [3]
    assert slot(result, '14:00')['earliest'] is None
    assert {b['id'] for b in result['existing_batches']} == {2, 3}


def test_end_date_comes_from_course_hours_working_days_and_holidays(conn):
    conn.execute('INSERT INTO tenant_attendance_holidays VALUES (7,?)', (day(2),))
    result = plan(conn, course_id=1, start_date=TODAY.isoformat(), batch_duration_mins=120)['plan']
    assert result['sessions'] == 23  # 45 hours at 2 hours a day
    # 23 working days from Monday 4 January, without Sundays and the holiday on 6 January.
    assert result['last'] == date(2027, 1, 30)


@pytest.mark.parametrize('args', [
    {'start_date': '2020-01-01'}, {'start_date': 'nonsense'}, {'end_date': '2020-01-01'},
    {'end_date': '9999-12-31'}, {'seats': '-5'}, {'batch_duration_mins': '0'}, {'course_id': '3'},
    {'hold': 'x'}, {'start_time': '25:00'}, {'start_time': '06:00'}, {'start_time': '23:00'},
])
def test_wrong_form_values_never_break_the_page(conn, args):
    result = plan(conn, **args)
    assert result['plan']['first'] > TODAY and result['plan']['last'] >= result['plan']['first']
    assert result['plan']['seats'] == 10 and result['plan']['course'] is None
    assert all('09:00' <= s['start'] and s['end'] <= '18:00' for s in result['suggested_slots'])
    assert bool(result['time_error']) == ('start_time' in args)


def test_sunday_start_moves_to_monday(conn):
    result = plan(conn, start_date='2027-01-10')['plan']
    assert result['first'] == date(2027, 1, 11) and result['notes']


def test_trainers_are_checked_across_branches(conn):
    add_batch(conn, 1, '10:00', '12:00', day(-5), day(60), 1, trainer=1)
    add_batch(conn, 2, '11:00', '13:00', day(-5), day(60), 1, branch=2, trainer=1)
    add_batch(conn, 3, '15:00', '16:00', day(-60), day(-30), 1, trainer=2, status='completed')
    result = plan(conn, visible=(1,))
    assert slot(result, '10:00')['free_trainers'] == ['Ravi']  # front desk staff are not listed
    assert slot(result, '14:00')['free_trainers'] == ['Asha', 'Ravi']
    clash = result['clashes'][0]
    assert clash['trainer'] == 'Asha'
    assert {b['id']: b['can_open'] for b in clash['batches']} == {1: True, 2: False}
    assert len(result['clashes']) == 1


def test_batches_one_after_another_are_not_a_trainer_clash(conn):
    add_batch(conn, 1, '10:00', '12:00', day(-5), day(60), trainer=1)
    add_batch(conn, 2, '12:00', '13:00', day(-5), day(60), trainer=1)
    add_batch(conn, 3, '10:00', '12:00', day(61), day(90), trainer=1)
    assert plan(conn)['clashes'] == []


def seed_waiting(conn):
    add_batch(conn, 1, '10:00', '12:00', day(-5), day(60), course=1)
    add_batch(conn, 2, '10:00', '12:00', day(-90), day(-30), course=1, status='completed')
    add_batch(conn, 3, '14:00', '16:00', day(7), day(60), course=2)
    students = [(1, 7, 1, 'New Tally', 'active'), (2, 7, 1, 'Studying now', 'active'),
                (3, 7, 1, 'Did Tally, wants Excel', 'active'), (4, 7, 1, 'Cancelled bill', 'active'),
                (5, 7, 1, 'Left', 'dropped'), (6, 7, 2, 'Other branch', 'active'), (7, 8, 3, 'Foreign', 'active')]
    for row in students:
        conn.execute('INSERT INTO students VALUES (?,?,?,?,?)', row)
    for ident, inst, student, status in [(1, 7, 1, 'paid'), (2, 7, 2, 'paid'), (3, 7, 3, 'unpaid'), (4, 7, 4, 'cancelled'),
                                         (5, 7, 5, 'paid'), (6, 7, 6, 'paid'), (7, 8, 7, 'paid')]:
        conn.execute('INSERT INTO invoices VALUES (?,?,?,?)', (ident, inst, student, status))
    for ident, invoice, course in [(1, 1, 1), (2, 2, 1), (3, 3, 1), (4, 3, 2), (5, 4, 1), (6, 5, 1), (7, 6, 1), (8, 7, 3), (9, 1, None)]:
        conn.execute('INSERT INTO invoice_items VALUES (?,?,?)', (ident, invoice, course))
    conn.execute("INSERT INTO student_batches VALUES (1,1,'active',0,2),(2,2,'completed',0,3)")
    for ident, inst, branch, course, when, status, deleted in [
        (1, 7, 1, 'tally ', 'Immediately', 'active', 0), (2, 7, 1, 'Tally', 'Within 1 Week', 'active', 0),
        (3, 7, 1, 'Tally', 'Within 1 Month', 'active', 0), (4, 7, 1, 'Tally', None, 'active', None),
        (5, 7, 1, 'Tally', 'Immediately', 'lost', 0), (6, 7, 1, 'Tally', 'Immediately', 'active', 1),
        (7, 7, 2, 'Tally', 'Immediately', 'active', 0), (8, 7, None, 'Tally', 'Immediately', 'active', 0),
        (9, 8, 3, 'Tally', 'Immediately', 'active', 0), (10, 7, 1, 'Old course', 'Exploring', 'active', 0)]:
        conn.execute('INSERT INTO leads VALUES (?,?,?,?,?,?,?)', (ident, inst, branch, course, when, status, deleted))


def assert_waiting(conn):
    demand = plan(conn)['demand']
    rows = {r['course_name'].strip().lower(): r for r in demand['rows']}
    assert set(rows) == {'tally', 'excel', 'old course', 'no course recorded'}
    tally = rows['tally']
    assert [s['name'] for s in tally['new_students']] == ['New Tally'] and not tally['between_students']
    assert (tally['leads_soon'], tally['leads_month'], tally['leads_later'], tally['seats']) == (2, 1, 1, 3)
    assert tally['next_batch'] is None
    assert [s['name'] for s in rows['excel']['between_students']] == ['Did Tally, wants Excel']
    assert rows['excel']['next_batch']['id'] == 3
    assert [s['name'] for s in rows['no course recorded']['new_students']] == ['Cancelled bill']
    assert rows['old course']['course_id'] is None and rows['old course']['leads_later'] == 1
    assert {n for n, r in rows.items() if r['can_plan']} == {'tally', 'excel'}
    assert demand['leads_without_branch'] == 1


def test_waiting_students_and_leads_by_course(conn):
    seed_waiting(conn)
    assert_waiting(conn)


@pytest.mark.parametrize('done, last, status', [
    (10, date(2027, 1, 5), 'late'), (10, date(2027, 6, 1), 'on_time'), (0, date(2027, 6, 1), 'unmarked'),
    (20, date(2027, 1, 5), 'done'),
])
def test_finish_forecast(done, last, status):
    batch = {'first_day': date(2026, 12, 21), 'last_day': last,
             'syllabus_progress': {'total_topics': 20, 'completed_topics': done}}
    assert forecast(batch, Calendar(), TODAY)['status'] == status


def test_times_are_compared_as_numbers():
    assert parse_minutes('9:00') == parse_minutes('09:00:00') == 540
    assert parse_minutes('') is None and parse_minutes(None) is None
    assert peak_computers([], TODAY, TODAY, 0, 60) == 0


def test_create_batch_link_values_are_checked():
    args = MultiDict(dict(branch_id='1', course_id='9', start_date='2027-01-11', end_date='bad',
                          start_time='9:30', end_time='<x>'))
    values = batch_form_values(args, {1}, {2})
    assert (values['branch_id'], values['course_id']) == (1, None)
    assert (values['start_date'], values['end_date'], values['start_time'], values['end_time']) == ('2027-01-11', '', '09:30', '')
    assert batch_form_values(MultiDict(), {1}, {2}) is None


def test_page_shows_plan_and_links(database, monkeypatch):
    app, client = planner_app(database, monkeypatch, real_templates=True)
    conn = database()
    conn.execute("UPDATE branches SET opening_time='09:00', closing_time='18:00' WHERE id=7")
    conn.commit()
    conn.close()
    first = Calendar().next_open(datetime.now(IST).date() + timedelta(days=3)).isoformat()
    page = client.get(f'/attendance/batch-planner?branch_id=7&course_id=71&start_date={first}&seats=5').text
    assert 'Who is waiting' in page and 'Fits' in page
    assert f'/attendance/batch/new?branch_id=7&amp;course_id=71&amp;start_date={first}' in page
    assert 'start_time=09:00&amp;end_time=11:00' in page


def test_mysql_planner_queries(mysql_server):
    name = 'planner_plan_' + uuid.uuid4().hex
    admin = pymysql.connect(**mysql_server)
    with admin.cursor() as cursor:
        cursor.execute(f'CREATE DATABASE `{name}`')
    admin.close()
    conn = MySQLConnectionWrapper(pymysql.connect(**mysql_server, database=name))
    create(conn)
    seed_waiting(conn)
    assert_waiting(conn)
    conn.close()
