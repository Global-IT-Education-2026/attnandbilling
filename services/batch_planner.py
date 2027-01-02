"""Plan the next batch: free computers and trainers by date and time, and who is waiting.

Read only. Every query is limited to one institute, and the callers check the branch.
"""
from collections import defaultdict
from datetime import date, datetime, timedelta
from math import ceil

DEFAULT_SEATS = 10
DEFAULT_SESSIONS = 30  # working days, when neither an end date nor course hours are known
SLOT_STEP = 30
MIN_DAYS_FOR_FORECAST = 5
SOON = {'immediately', 'within 1 week'}


def parse_day(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def parse_minutes(value):
    try:
        hours, minutes = str(value).strip().split(':')[:2]
        total = int(hours) * 60 + int(minutes)
    except ValueError:
        return None
    return total if 0 <= total < 24 * 60 else None


def clock(minutes):
    return f'{minutes // 60:02d}:{minutes % 60:02d}'


def clock_label(minutes):
    hours, mins = divmod(minutes, 60)
    return f"{hours % 12 or 12}:{mins:02d} {'pm' if hours >= 12 else 'am'}"


def day_label(day):
    return day.strftime('%d-%m-%Y') if day else None


def duration_label(minutes):
    hours, mins = divmod(minutes, 60)
    return ' '.join(part for part in (f'{hours}h' if hours else '', f'{mins}m' if mins else '') if part)


class Calendar:
    """The institute's working days (Monday is 0) and holidays."""

    def __init__(self, working_days=range(6), holidays=()):
        self.working_days = set(working_days) or set(range(6))
        self.holidays = set(holidays)

    def is_open(self, day):
        return day.weekday() in self.working_days and day not in self.holidays

    def next_open(self, day):
        for _ in range(366):
            if self.is_open(day):
                return day
            day += timedelta(days=1)
        return day

    def last_session(self, start, sessions):
        """Return the day of session number `sessions` when session 1 is on or after `start`."""
        day = self.next_open(start)
        for _ in range(sessions - 1):
            day = self.next_open(day + timedelta(days=1))
        return day

    def count(self, start, end):
        return sum(self.is_open(start + timedelta(days=n)) for n in range((end - start).days + 1))


def load_calendar(conn, institute_id, today):
    row = conn.execute('SELECT working_days FROM tenant_attendance_calendar_settings WHERE institute_id = ?',
                       (institute_id,)).fetchone()
    days = {int(d) for d in str(row['working_days'] if row else '').split(',')
            if d.strip().isdigit() and int(d) <= 6}
    rows = conn.execute('''SELECT holiday_date FROM tenant_attendance_holidays
                           WHERE institute_id = ? AND holiday_date >= ?''',
                        (institute_id, (today - timedelta(days=730)).isoformat())).fetchall()
    return Calendar(days or range(6), {parse_day(r['holiday_date']) for r in rows} - {None})


def load_batches(conn, institute_id, today):
    """Return every active batch of the institute with parsed dates and times."""
    rows = conn.execute('''
        SELECT b.id, b.batch_name, b.branch_id, b.course_id, b.trainer_id, b.status,
               b.start_time, b.end_time, b.start_date, b.end_date,
               br.branch_name, c.course_name, u.full_name AS trainer_name,
               (SELECT COUNT(*) FROM student_batches sb
                WHERE sb.batch_id = b.id AND sb.status = 'active') AS student_count,
               (SELECT COUNT(*) FROM student_batches sb
                WHERE sb.batch_id = b.id AND sb.status = 'active'
                  AND COALESCE(sb.uses_own_laptop, 0) = 0) AS computer_count
        FROM batches b
        JOIN branches br ON br.id = b.branch_id AND br.institute_id = ?
        LEFT JOIN courses c ON c.id = b.course_id AND c.institute_id = br.institute_id
        LEFT JOIN users u ON u.id = b.trainer_id AND u.institute_id = br.institute_id
        WHERE b.status = 'active'
        ORDER BY b.start_time, b.batch_name
    ''', (institute_id,)).fetchall()
    batches = []
    for row in rows:
        b = dict(row)
        b['first_day'], b['last_day'] = parse_day(b['start_date']), parse_day(b['end_date'])
        start, end = parse_minutes(b['start_time']), parse_minutes(b['end_time'])
        b['timed'] = start is not None and end is not None and end > start
        b['from_min'], b['to_min'] = (start, end) if b['timed'] else (None, None)
        b['time_label'] = f'{clock_label(start)} – {clock_label(end)}' if b['timed'] else 'Time not set'
        b['duration_str'] = duration_label(end - start) if b['timed'] else '—'
        b['ended'] = bool(b['last_day'] and b['last_day'] < today)
        b['planned'] = bool(b['first_day'] and b['first_day'] > today)
        b['start_date_display'], b['end_date_display'] = day_label(b['first_day']), day_label(b['last_day'])
        b['days_remaining'] = (b['last_day'] - today).days if b['last_day'] else None
        b['days_until_start'] = (b['first_day'] - today).days if b['planned'] else None
        b['computers_held'] = b['computer_count']
        batches.append(b)
    return batches


def overlaps(batch, first, last, start, end):
    """True when the batch runs on some day of first..last at some minute of start..end."""
    return (batch['timed'] and batch['from_min'] < end and start < batch['to_min']
            and (batch['first_day'] is None or batch['first_day'] <= last)
            and (batch['last_day'] is None or batch['last_day'] >= first))


def peak_computers(batches, first, last, start, end):
    """Return the most computers in use at any one moment of the period."""
    busy = [b for b in batches if overlaps(b, first, last, start, end)]
    days = {first} | {b['first_day'] for b in busy if b['first_day'] and b['first_day'] > first}
    times = {start} | {b['from_min'] for b in busy if b['from_min'] > start}
    return max((sum(b['computers_held'] for b in busy if overlaps(b, day, day, minute, minute + 1))
                for day in days for minute in times), default=0)


def earliest_start(batches, calendar, computers, seats, first, sessions, start, end):
    """Return the first working day when `seats` computers are free for the whole course, or None."""
    ends = {b['last_day'] + timedelta(days=1) for b in batches
            if b['timed'] and b['from_min'] < end and start < b['to_min']
            and b['last_day'] and b['last_day'] >= first}
    for day in sorted({calendar.next_open(d) for d in ends | {first}}):
        last = calendar.last_session(day, sessions)
        if computers - peak_computers(batches, day, last, start, end) >= seats:
            return day
    return None


def plan_slots(batches, branch_batches, trainers, calendar, computers, plan, slot_starts):
    """Check each start time for the planned dates, duration and seats."""
    slots = []
    for start in slot_starts:
        end = start + plan['duration']
        free = max(0, computers - peak_computers(branch_batches, plan['first'], plan['last'], start, end))
        busy = {b['trainer_id'] for b in batches if overlaps(b, plan['first'], plan['last'], start, end)}
        fits = free >= plan['seats']
        later = None if fits else earliest_start(
            branch_batches, calendar, computers, plan['seats'], plan['first'], plan['sessions'], start, end)
        slots.append({
            'start': clock(start), 'end': clock(end), 'label': f'{clock_label(start)} – {clock_label(end)}',
            'computers_free': free, 'fits': fits, 'short_by': max(0, plan['seats'] - free),
            'free_trainers': [t['full_name'] for t in trainers if t['id'] not in busy],
            'earliest': later.isoformat() if later else None, 'earliest_display': day_label(later),
        })
    return slots


def load_trainers(conn, institute_id):
    """Return active staff who have been given at least one batch. Other staff are not trainers here."""
    return [dict(r) for r in conn.execute('''
        SELECT u.id, u.full_name FROM users u
        WHERE u.institute_id = ? AND u.role = 'staff' AND u.is_active = 1
          AND EXISTS (SELECT 1 FROM batches b JOIN branches br ON br.id = b.branch_id
                      WHERE b.trainer_id = u.id AND br.institute_id = u.institute_id)
        ORDER BY u.full_name''', (institute_id,)).fetchall()]


def trainer_clashes(batches, branch_id, today):
    """Return pairs of batches that need the same trainer at the same time, touching this branch."""
    live = [b for b in batches if b['trainer_id'] and b['trainer_name'] and b['timed'] and not b['ended']]
    clashes = []
    for index, one in enumerate(live):
        for two in live[index + 1:]:
            if one['trainer_id'] != two['trainer_id'] or branch_id not in (one['branch_id'], two['branch_id']):
                continue
            first = max(one['first_day'] or today, two['first_day'] or today, today)
            last = min(one['last_day'] or date.max, two['last_day'] or date.max)
            if first <= last and one['from_min'] < two['to_min'] and two['from_min'] < one['to_min']:
                clashes.append({'trainer': one['trainer_name'], 'batches': [one, two],
                                'from_display': day_label(first)})
    return clashes


def forecast(batch, calendar, today):
    """Estimate the finish day from the topics taught so far. Returns a status and its text."""
    progress, first = batch['syllabus_progress'], batch['first_day']
    total, done = progress['total_topics'], progress['completed_topics']
    if not total or not first or first > today:
        return {'status': 'unknown', 'label': '—'}
    if done >= total:
        return {'status': 'done', 'label': 'Syllabus complete'}
    taught_days = calendar.count(first, today)
    if taught_days < MIN_DAYS_FOR_FORECAST:
        return {'status': 'unknown', 'label': 'Too early to say'}
    if not done:
        return {'status': 'unmarked', 'label': 'No topics marked as taught'}
    sessions = ceil((total - done) * taught_days / done)
    if sessions > 730:
        return {'status': 'late', 'label': 'More than 2 years at this pace'}
    finish = calendar.last_session(today + timedelta(days=1), sessions)
    late = bool(batch['last_day'] and finish > batch['last_day'])
    return {'status': 'late' if late else 'on_time', 'label': day_label(finish)}


def waiting_by_course(conn, institute_id, branch_id):
    """Group students without a running batch, and open leads, by course."""
    courses = [dict(r) for r in conn.execute(
        'SELECT id, course_name, duration_hours FROM courses WHERE institute_id = ? AND is_active = 1',
        (institute_id,)).fetchall()]
    by_name = {c['course_name'].strip().lower(): c['id'] for c in courses}
    students = conn.execute('''
        SELECT DISTINCT s.id, s.full_name, c.id AS course_id, c.course_name,
               CASE WHEN EXISTS (SELECT 1 FROM student_batches old WHERE old.student_id = s.id)
                    THEN 1 ELSE 0 END AS had_batch
        FROM students s
        LEFT JOIN invoices i ON i.student_id = s.id AND i.institute_id = s.institute_id
             AND i.status NOT IN ('cancelled', 'write_off')
        LEFT JOIN invoice_items ii ON ii.invoice_id = i.id
        LEFT JOIN courses c ON c.id = ii.course_id AND c.institute_id = s.institute_id
        WHERE s.institute_id = ? AND s.branch_id = ? AND s.status = 'active'
          AND NOT EXISTS (SELECT 1 FROM student_batches sb JOIN batches b ON b.id = sb.batch_id
                          WHERE sb.student_id = s.id AND sb.status = 'active' AND b.status = 'active')
          AND (c.id IS NULL OR NOT EXISTS (
                SELECT 1 FROM student_batches sb JOIN batches b ON b.id = sb.batch_id
                WHERE sb.student_id = s.id AND sb.status = 'completed' AND b.course_id = c.id))
        ORDER BY s.full_name''', (institute_id, branch_id)).fetchall()
    leads = conn.execute('''
        SELECT TRIM(COALESCE(interested_courses, '')) AS course_name,
               LOWER(TRIM(COALESCE(start_timeframe, ''))) AS timeframe, COUNT(*) AS total
        FROM leads
        WHERE institute_id = ? AND branch_id = ? AND status = 'active' AND COALESCE(is_deleted, 0) = 0
        GROUP BY TRIM(COALESCE(interested_courses, '')), LOWER(TRIM(COALESCE(start_timeframe, '')))
        ''', (institute_id, branch_id)).fetchall()
    no_branch = conn.execute('''SELECT COUNT(*) AS total FROM leads WHERE institute_id = ? AND branch_id IS NULL
                                AND status = 'active' AND COALESCE(is_deleted, 0) = 0''',
                             (institute_id,)).fetchone()['total']

    def blank():
        return {'course_id': None, 'course_name': 'No course recorded', 'new_students': [],
                'between_students': [], 'leads_soon': 0, 'leads_month': 0, 'leads_later': 0}
    groups = defaultdict(blank)
    # A student with one billed course must not also appear under "No course recorded",
    # which happens when an invoice has a line without a course.
    with_course = {r['id'] for r in students if r['course_id']}
    for r in students:
        if not r['course_id'] and r['id'] in with_course:
            continue
        group = groups[r['course_id'] or '']
        if r['course_id']:
            group.update(course_id=r['course_id'], course_name=r['course_name'])
        group['between_students' if r['had_batch'] else 'new_students'].append(
            {'id': r['id'], 'name': r['full_name']})
    for r in leads:
        course_id = by_name.get(r['course_name'].lower())
        group = groups[course_id or r['course_name'].lower()]
        if r['course_name']:
            group.update(course_id=course_id, course_name=r['course_name'])
        kind = ('leads_soon' if r['timeframe'] in SOON
                else 'leads_month' if r['timeframe'] == 'within 1 month' else 'leads_later')
        group[kind] += r['total']
    rows = list(groups.values())
    active_ids = set(by_name.values())
    for row in rows:
        row['can_plan'] = row['course_id'] in active_ids
        row['seats'] = len(row['new_students']) + row['leads_soon']
    rows.sort(key=lambda r: (not r['can_plan'], -r['seats'], -len(r['between_students']),
                             -r['leads_month'], r['course_name'].lower()))
    return {'courses': sorted(courses, key=lambda c: c['course_name'].lower()), 'rows': rows,
            'leads_without_branch': no_branch}


def read_plan(args, courses, calendar, today, usual_seats):
    """Turn the form values into a plan. Wrong values are replaced, and the reason is listed."""
    notes = []
    course = next((c for c in courses if c['id'] == args.get('course_id', type=int)), None)
    duration = args.get('batch_duration_mins', 120, type=int)
    duration = duration if 30 <= duration <= 480 else 120
    seats = args.get('seats', usual_seats, type=int)
    seats = seats if 1 <= seats <= 500 else usual_seats
    tomorrow = calendar.next_open(today + timedelta(days=1))
    first = parse_day(args.get('start_date')) or tomorrow
    if first < today:
        notes.append('The start date was in the past, so the next working day is used.')
        first = tomorrow
    elif not calendar.is_open(first):
        first = calendar.next_open(first)
        notes.append(f'That start date is a holiday, so {day_label(first)} is used.')
    last = parse_day(args.get('end_date'))
    if last and last < first:
        notes.append('The end date was before the start date, so it is calculated again.')
        last = None
    if last and (last - first).days > 1095:
        notes.append('The end date was more than 3 years away, so it is calculated again.')
        last = None
    hours = course['duration_hours'] if course else None
    if last:
        sessions, basis = max(1, calendar.count(first, last)), 'your end date'
    elif hours:
        sessions = min(ceil(hours * 60 / duration), 900)
        basis = f'{hours} course hours, {duration_label(duration)} a day'
    else:
        sessions, basis = DEFAULT_SESSIONS, f'{DEFAULT_SESSIONS} working days, because no course hours are known'
    end_given = bool(last)
    last = last or calendar.last_session(first, sessions)
    return {'course': course, 'duration': duration, 'duration_label': duration_label(duration), 'seats': seats,
            'first': first, 'last': last, 'sessions': sessions, 'basis': basis, 'end_given': end_given,
            'first_display': day_label(first), 'last_display': day_label(last), 'notes': notes}


def read_start_times(args, opening, closing, plan):
    """Return the start times to check, and a message when the chosen time cannot be used."""
    chosen = args.get('start_time', '').strip()
    grid = []
    if opening is not None and closing is not None:
        grid = list(range(opening, closing - plan['duration'] + 1, SLOT_STEP))
    if not chosen:
        return grid, None
    start = parse_minutes(chosen)
    if start is None or start + plan['duration'] >= 24 * 60:
        return grid, 'That start time cannot be used. All start times are shown instead.'
    if (opening is not None and start < opening) or (closing is not None and start + plan['duration'] > closing):
        return grid, 'That time is outside the branch hours. All start times are shown instead.'
    return [start], None


def build_planner(conn, institute_id, branch, visible_branch_ids, args, today, syllabus_progress):
    """Collect everything the Batch Planner page shows for one branch."""
    computers = branch['no_of_computers'] or 0
    calendar = load_calendar(conn, institute_id, today)
    batches = load_batches(conn, institute_id, today)
    here = [b for b in batches if b['branch_id'] == branch['id']]
    progress = syllabus_progress(conn, institute_id, [b['id'] for b in here])
    for b in here:
        b['syllabus_progress'] = progress[b['id']]
    for b in batches:  # never show the name of a batch in a branch that this user cannot open
        b['can_open'] = b['branch_id'] in visible_branch_ids
    running = [b for b in here if not b['ended'] and not b['planned']]
    future = sorted((b for b in here if b['planned'] and not b['ended']), key=lambda b: b['first_day'])

    sizes = [b['computer_count'] for b in running if b['computer_count']]
    usual = ceil(sum(sizes) / len(sizes)) if sizes else DEFAULT_SEATS
    hold = args.get('hold', usual, type=int)
    hold = hold if 0 <= hold <= 500 else usual
    for b in future:
        b['computers_held'] = max(b['computer_count'], hold)

    live = running + future
    for b in running:
        b['concurrent_computers'] = (peak_computers(live, today, today, b['from_min'], b['to_min'])
                                     if b['timed'] else None)
        b['computers_free'] = max(0, computers - b['concurrent_computers']) if b['timed'] else None
        b['forecast'] = forecast(b, calendar, today)

    demand = waiting_by_course(conn, institute_id, branch['id'])
    starts = defaultdict(list)
    for b in future:
        starts[b['course_id']].append(b)
    for row in demand['rows']:
        row['next_batch'] = starts[row['course_id']][0] if row['course_id'] and starts[row['course_id']] else None

    plan = read_plan(args, demand['courses'], calendar, today, usual)
    opening, closing = parse_minutes(branch['opening_time']), parse_minutes(branch['closing_time'])
    times, time_error = read_start_times(args, opening, closing, plan)
    trainers = load_trainers(conn, institute_id)
    slots = plan_slots([b for b in batches if not b['ended']], live, trainers, calendar,
                       computers, plan, times) if computers else []
    return {
        'existing_batches': running,
        'future_batches': future,
        'capacity_info': {
            'no_of_computers': computers,
            'peak_used': peak_computers(live, today, today, 0, 24 * 60),
        },
        'plan': plan, 'hold': hold, 'suggested_slots': slots, 'time_error': time_error,
        'hours_label': (f'{clock_label(opening)} – {clock_label(closing)}'
                        if opening is not None and closing is not None else None),
        'has_trainers': bool(trainers), 'demand': demand,
        'clashes': trainer_clashes(batches, branch['id'], today),
        'late_batches': [b for b in running if b['forecast']['status'] in ('late', 'unmarked')],
        'ended_batches': [b for b in here if b['ended']],
        'untimed_batches': [b for b in live if not b['timed']],
        'endless_batches': [b for b in live if not b['last_day']],
    }


def batch_form_values(args, branch_ids, course_ids):
    """Read the planner's Create Batch link. Anything that is not valid is left blank."""
    branch_id, course_id = args.get('branch_id', type=int), args.get('course_id', type=int)
    days = {k: parse_day(args.get(k)) for k in ('start_date', 'end_date')}
    times = {k: parse_minutes(args.get(k)) for k in ('start_time', 'end_time')}
    values = {
        'batch_name': '', 'trainer_id': None,
        'branch_id': branch_id if branch_id in branch_ids else None,
        'course_id': course_id if course_id in course_ids else None,
        **{k: v.isoformat() if v else '' for k, v in days.items()},
        **{k: clock(v) if v is not None else '' for k, v in times.items()},
    }
    return values if any(values.values()) else None
