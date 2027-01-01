"""Read and check one course package (format 1). Nothing here writes anywhere."""
from io import BytesIO
import json
import re
import stat
import zipfile

import bleach
from bleach.css_sanitizer import CSSSanitizer

MB = 1024 * 1024
# The live server refuses a request over 32 MB, so a larger package cannot arrive.
MAX_PACKAGE_BYTES = 30 * MB
MAX_UNPACKED_BYTES = 80 * MB
MAX_STUDENT_FILE_BYTES = 25 * MB
MAX_TEXT_BYTES = 2 * MB
MAX_ENTRIES = 2000
MAX_DAYS = 400
MAX_ZIP_DEPTH = 3

OPENS = ('with_day', 'by_trainer')
TRAINER_TABS = ('show_to_class', 'my_notes', 'answers')
STUDENT_FILE_TYPES = {
    'zip', 'pdf', 'doc', 'docx', 'xls', 'xlsx', 'xlsm', 'ppt', 'pptx',
    'csv', 'txt', 'xml', 'png', 'jpg', 'jpeg',
}
# 'js' is allowed: the web courses teach JavaScript, and only an admin can import a package.
BLOCKED_INSIDE_ZIP = {
    'exe', 'msi', 'bat', 'cmd', 'com', 'scr', 'ps1', 'vbs', 'jse', 'wsf', 'hta', 'lnk', 'jar', 'dll', 'reg',
}
FORBIDDEN_WORDS = {'trainer', 'exam', 'key'}

ALLOWED_TAGS = {
    'h2', 'h3', 'h4', 'h5', 'p', 'ul', 'ol', 'li', 'table', 'caption', 'thead', 'tbody', 'tfoot',
    'tr', 'th', 'td', 'code', 'pre', 'blockquote', 'strong', 'em', 'hr', 'br', 'div',
}
_ALIGN_ONLY = CSSSanitizer(allowed_css_properties=['text-align'])
_DROP_WITH_TEXT = re.compile(r'<(script|style)\b.*?(?:</\1\s*>|\Z)', re.IGNORECASE | re.DOTALL)
_TAG_NAME = re.compile(r'<\s*([a-zA-Z][a-zA-Z0-9-]*)')


class PackageError(ValueError):
    """The package must not be imported. The message is safe to show to the admin."""


def _allow_attribute(tag, name, value):
    if name == 'class':
        return (tag, value) in {('div', 'scroll'), ('p', 'check')}
    if name == 'start':
        return tag == 'ol' and re.fullmatch(r'[0-9]{1,5}', value) is not None
    if name in ('colspan', 'rowspan'):
        return tag in ('th', 'td') and re.fullmatch(r'[0-9]{1,2}', value) is not None
    return name == 'style' and tag in ('th', 'td')


def clean_html(html):
    return bleach.clean(
        _DROP_WITH_TEXT.sub('', html), tags=ALLOWED_TAGS, attributes=_allow_attribute,
        css_sanitizer=_ALIGN_ONLY, strip=True, strip_comments=True,
    )


def has_forbidden_word(name):
    return any(word.lower() in FORBIDDEN_WORDS for word in re.split(r'[^A-Za-z0-9]+', name))


def _extension(name):
    return name.rsplit('.', 1)[-1].lower() if '.' in name else ''


def _safe_path(name):
    parts = name.rstrip('/').split('/')
    return bool(name) and '\\' not in name and ':' not in name and '\x00' not in name and not any(
        part in ('', '.', '..') for part in parts
    )


def _open_zip(data, label):
    try:
        archive = zipfile.ZipFile(BytesIO(data))
        entries = archive.infolist()
    except (zipfile.BadZipFile, ValueError, NotImplementedError) as exc:
        raise PackageError(f'{label} is not a readable zip file.') from exc
    if len(entries) > MAX_ENTRIES:
        raise PackageError(f'{label} has too many files.')
    if sum(entry.file_size for entry in entries) > MAX_UNPACKED_BYTES:
        raise PackageError(f'{label} is too large after unpacking.')
    seen = set()
    for entry in entries:
        # orig_filename still has the backslashes that zipfile replaces on Windows.
        if not _safe_path(entry.filename) or '\\' in entry.orig_filename or '\x00' in entry.orig_filename:
            raise PackageError(f'{label} has an unsafe path: {entry.orig_filename[:120]!r}.')
        if stat.S_ISLNK(entry.external_attr >> 16):
            raise PackageError(f'{label} contains a link: {entry.filename[:120]}.')
        if entry.flag_bits & 1:
            raise PackageError(f'{label} is protected with a password.')
        if entry.filename.lower() in seen:
            raise PackageError(f'{label} has the same name twice: {entry.filename[:120]}.')
        seen.add(entry.filename.lower())
    return archive


def _check_student_zip(data, label, depth=1):
    if depth > MAX_ZIP_DEPTH:
        raise PackageError(f'{label} has too many zip files inside each other.')
    archive = _open_zip(data, label)
    for entry in archive.infolist():
        if has_forbidden_word(entry.filename):
            raise PackageError(f'{label} contains a name that is not for students: {entry.filename[:120]}.')
        if entry.is_dir():
            continue
        extension = _extension(entry.filename)
        if extension in BLOCKED_INSIDE_ZIP:
            raise PackageError(f'{label} contains a program file: {entry.filename[:120]}.')
        if extension == 'zip':
            _check_student_zip(_read_entry(archive, entry, label), f'{label} > {entry.filename[:80]}', depth + 1)


def _read_entry(archive, entry, label):
    try:
        return archive.read(entry)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, OSError) as exc:
        raise PackageError(f'{label}: {entry.filename[:120]} is damaged.') from exc


def _text(value, label, limit=200):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise PackageError(f'{label} must be text of 1 to {limit} characters.')
    return value.strip()


class CoursePackage:
    """A fully checked package. Student files are read from the zip only when asked for."""

    def __init__(self, data):
        if len(data) > MAX_PACKAGE_BYTES:
            raise PackageError(f'The package is larger than {MAX_PACKAGE_BYTES // MB} MB.')
        self._archive = _open_zip(data, 'The package')
        self._entries = {e.filename: e for e in self._archive.infolist() if not e.is_dir()}
        self._used = {'package.json'}
        self.warnings = []
        manifest = self._json('package.json')
        if not isinstance(manifest, dict) or type(manifest.get('format')) is not int or manifest['format'] != 1:
            raise PackageError('package.json must have "format": 1.')
        self.title = _text(manifest.get('course'), 'The course name')
        days = manifest.get('days')
        if not isinstance(days, list) or not 1 <= len(days) <= MAX_DAYS:
            raise PackageError(f'package.json must have 1 to {MAX_DAYS} days.')
        self.days = [self._day(day) for day in days]
        numbers = [day['number'] for day in self.days]
        if len(set(numbers)) != len(numbers):
            raise PackageError('The same day number is used twice.')
        self.days.sort(key=lambda day: day['number'])
        reference = manifest.get('student_reference')
        self.student_reference = self._html(reference) if reference is not None else ''
        reference = manifest.get('trainer_reference')
        self.trainer_reference = self._trainer_reference(reference) if reference is not None else []
        unused = sorted(set(self._entries) - self._used)
        if unused:
            self.warnings.append(f'{len(unused)} file(s) are not named in package.json and will not be imported: '
                                 + ', '.join(unused[:5]) + ('…' if len(unused) > 5 else ''))

    def read_file(self, path):
        return _read_entry(self._archive, self._entries[path], 'The package')

    def _entry(self, path, limit, extensions):
        if not isinstance(path, str) or not _safe_path(path):
            raise PackageError(f'package.json has an unsafe path: {str(path)[:120]!r}.')
        entry = self._entries.get(path)
        if entry is None:
            raise PackageError(f'A file is missing from the package: {path[:120]}.')
        if _extension(path) not in extensions:
            raise PackageError(f'This file type is not allowed: {path[:120]}.')
        if entry.file_size > limit:
            raise PackageError(f'{path[:120]} is larger than {limit // MB} MB.')
        self._used.add(path)
        return entry

    def _read_text(self, path, extension):
        entry = self._entry(path, MAX_TEXT_BYTES, {extension})
        try:
            return _read_entry(self._archive, entry, 'The package').decode('utf-8-sig')
        except UnicodeDecodeError as exc:
            raise PackageError(f'{path[:120]} is not UTF-8 text.') from exc

    def _json(self, path):
        try:
            return json.loads(self._read_text(path, 'json'))
        except (json.JSONDecodeError, RecursionError) as exc:
            raise PackageError(f'{path[:120]} is not valid JSON.') from exc

    def _clean(self, html, label):
        removed = sorted({tag.lower() for tag in _TAG_NAME.findall(html)} - ALLOWED_TAGS)
        if removed:
            self.warnings.append(f'{label}: removed <{">, <".join(removed[:8])}>.')
        return clean_html(html)

    def _html(self, path):
        return self._clean(self._read_text(path, 'html'), path)

    def _sections(self, value, label):
        if not isinstance(value, list):
            raise PackageError(f'{label} must be a list.')
        sections = []
        for item in value:
            if not isinstance(item, dict) or not isinstance(item.get('html'), str):
                raise PackageError(f'{label} must have items with a title and html.')
            sections.append({'title': _text(item.get('title'), f'A title in {label}'),
                             'html': self._clean(item['html'], label)})
        return sections

    def _trainer(self, path, number):
        content = self._json(path)
        if not isinstance(content, dict) or set(content) - {*TRAINER_TABS, 'day', 'title'}:
            raise PackageError(f'{path[:120]} may have only day, title, {", ".join(TRAINER_TABS)}.')
        if content.get('day', number) != number:
            raise PackageError(f'{path[:120]} is for another day than Day {number}.')
        return {tab: self._sections(content.get(tab, []), f'{path} {tab}') for tab in TRAINER_TABS}

    def _trainer_reference(self, path):
        content = self._json(path)
        if isinstance(content, dict):
            if set(content) - set(TRAINER_TABS):
                raise PackageError(f'{path[:120]} may have only {", ".join(TRAINER_TABS)}.')
            content = [item for tab in TRAINER_TABS for item in self._sections(content.get(tab, []), path)]
        return self._sections(content, path)

    def _day(self, day):
        if not isinstance(day, dict) or type(day.get('day')) is not int or not 1 <= day['day'] <= 9999:
            raise PackageError('Each day needs a whole number from 1 in "day".')
        label = f'Day {day["day"]}'
        page = day.get('book_page')
        if page is not None and (type(page) is not int or not 1 <= page <= 9999):
            raise PackageError(f'{label}: "book_page" must be a page number or null.')
        files = day.get('files', [])
        if not isinstance(files, list):
            raise PackageError(f'{label}: "files" must be a list.')
        files = [self._student_file(item, label) for item in files]
        names = [item['name'].lower() for item in files]
        if len(set(names)) != len(names):
            raise PackageError(f'{label} has two files with the same name.')
        return {'number': day['day'], 'title': _text(day.get('title'), f'{label}: the title'), 'book_page': page,
                'notes': self._html(day.get('notes')), 'trainer': self._trainer(day.get('trainer'), day['day']), 'files': files}

    def _student_file(self, item, label):
        if not isinstance(item, dict):
            raise PackageError(f'{label}: a file entry is not correct.')
        name = _text(item.get('name'), f'{label}: a file name', 150)
        path = item.get('path')
        if re.search(r'[\\/:*?"<>|\x00-\x1f]', name) or name.startswith('.'):
            raise PackageError(f'{label}: this file name is not allowed: {name[:120]!r}.')
        if has_forbidden_word(name) or has_forbidden_word(str(path)):
            raise PackageError(f'{label}: this name is not for students: {name[:120]}.')
        opens, when = item.get('opens'), item.get('when')
        if opens == 'after_hour_1':  # the earlier word for a by_trainer file
            opens, when = 'by_trainer', when or 'After Hour 1'
        if opens not in OPENS:
            raise PackageError(f'{label}: "opens" must be with_day or by_trainer for {name[:120]}.')
        when = _text(when, f'{label}: "when" for {name[:120]}') if opens == 'by_trainer' else ''
        entry = self._entry(path, MAX_STUDENT_FILE_BYTES, STUDENT_FILE_TYPES)
        if _extension(name) != _extension(path):
            raise PackageError(f'{label}: the name and the path have different file types: {name[:120]}.')
        if _extension(name) == 'zip':
            _check_student_zip(self.read_file(path), name)
        return {'path': path, 'name': name, 'opens': opens, 'when': when, 'size': entry.file_size}
