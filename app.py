#!/usr/bin/env python3
"""
Local web app for browsing course-report JSON exports over time.

Usage:
    python app.py                         # serves http://127.0.0.1:5077 (or the next free port)
    python app.py --port 8080 --debug
    python app.py --data-dir "G:/Shared drives/Team/Reports"   # this run only

Reports live in <data folder>/CourseReports/<course>/<timestamp>.json (see report_store.py),
next to course_departments.json. The data folder is chosen on the Settings page (see
app_settings.py). Reports arrive from Gmail (see gmail_source.py), from the upload form, or by
dropping an export into CourseReports/, where it is filed automatically.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import socket
import threading
import webbrowser
from datetime import date, datetime
from pathlib import Path

from flask import Flask, Response, abort, flash, redirect, render_template, request, url_for
from markupsafe import Markup, escape

import accessibility_report as ar
import app_settings
import gmail_source
import course_history
import sheets_inventory
import report_store

app = Flask(__name__, template_folder=app_settings.BUNDLE_DIR / "templates",
            static_folder=app_settings.BUNDLE_DIR / "static")
app.config["DATA_DIR"] = app_settings.saved_data_dir()  # None until chosen on the Settings page
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # room for a full Course History spreadsheet
app.secret_key = os.urandom(16)

app.jinja_env.filters["score"] = ar.fmt_score
app.jinja_env.filters["num"] = lambda n: f"{n:,}"
app.jinja_env.filters["when"] = lambda t: f"{t:%b} {t.day}, {t.year}, {t:%I:%M %p}".replace(" 0", " ")
app.jinja_env.filters["day"] = lambda t: f"{t:%b} {t.day}, {t.year}"

SORTS = {
    "course": (lambda c: c["label"].lower(), False),
    "term": (lambda c: (c["term"]["key"] if c["term"] else (0, 0), c["name"].lower()), True),  # newest first
    "overall": (lambda c: c["s"]["overall"] if c["s"]["overall"] is not None else -1, False),
    "change": (lambda c: c["changes"]["overall"] if c["changes"] else 0, False),
    "files": (lambda c: c["s"]["processed"], True),
    "remediated": (lambda c: c["s"]["remediated"] / c["s"]["processed"] if c["s"]["processed"] else 0, False),
    "severe": (lambda c: c["s"]["severities"][0]["total"], True),
    "updated": (lambda c: c["snap"].taken, True),
    "instructor": (lambda c: (c["instructor_sort"] or "~", c["label"].lower()), False),  # unknown last
    "dept": (lambda c: (c["dept"] or "~", c["course"].lower()), False),  # unassigned last
}

# Departments until changed on the Departments page (saved as departments.json in the data folder).
DEFAULT_DEPARTMENTS = {
    "CEE": "Civil & Environmental Engineering",
    "CS": "Computer Science",
    "ECE": "Electrical & Computer Engineering",
    "ETM": "Engineering & Technology Management",
    "MME": "Mechanical & Materials Engineering",
}
DEPARTMENT_LIST_NAME = "departments.json"
DEPT_CODE_RE = re.compile(r"[A-Z]{2,6}")
RESERVED_DEPT_CODES = {"OTHER", "NONE"}  # the "Other" compilation folder and the "No department" choice

# Terms in calendar order. The academic year starts in Fall: Fall 2026 – Summer 2027 is 2026–27.
SEASONS = {"Winter": 0, "Spring": 1, "Summer": 2, "Fall": 3}
SEASON_ABBR = {"Winter": "W", "Spring": "Sp", "Summer": "Su", "Fall": "F"}
TERM_RE = re.compile(r"^(?P<name>.*?)\s+(?P<season>Winter|Spring|Summer|Fall)\s+(?P<year>\d{4})$", re.IGNORECASE)


def split_term(course: str) -> tuple[str, dict | None]:
    """'Power Systems I 001 Fall 2026' -> ('Power Systems I 001', {'label': 'F26', 'long': 'Fall 2026', ...})."""
    m = TERM_RE.match(course)
    if not m:
        return course, None
    season, year = m["season"].title(), int(m["year"])
    start = year if season == "Fall" else year - 1
    return m["name"], {"label": f"{SEASON_ABBR[season]}{year % 100:02d}", "long": f"{season} {year}", "key": (year, SEASONS[season]), "season": season, "year": year,
                       "ay": f"{start}–{(start + 1) % 100:02d}", "ay_start": start}


def current_ay_start(today: date | None = None) -> int:
    """The year the current academic year began: Fall through Summer, turning over on September 1."""
    today = today or date.today()
    return today.year if today.month >= 9 else today.year - 1


def term_groups(rows: list[dict]) -> list[dict]:
    """Terms present in rows, grouped by academic year, newest first: [{'ay': '2026–27', 'terms': ['2026 Fall']}]."""
    terms = sorted({(r["term"]["key"], r["term"]["label"], r["term"]["ay"]) for r in rows if r["term"]}, reverse=True)
    groups: dict[str, list[str]] = {}
    for _, label, ay in terms:
        groups.setdefault(ay, []).append(label)
    return [{"ay": ay, "terms": labels} for ay, labels in groups.items()]


# --------------------------------------------------------------------------- data

def data_dir() -> Path | None:
    d = app.config["DATA_DIR"]
    return Path(d) if d else None


def reports_dir() -> Path:
    return data_dir() / app_settings.REPORTS_NAME


COMPILATIONS_DIR = "Department Instructional Digital Resource Reports"


def compilations_dir(dept: str) -> Path:
    """Where compilation reports for a department (or "Other") are saved, in the shared data folder."""
    return data_dir() / COMPILATIONS_DIR / f"Course Accessibility Compilation Reports - {dept}"


def department_names() -> dict[str, str]:
    """{short name: full name}, alphabetical by short name."""
    try:
        names = json.loads((data_dir() / DEPARTMENT_LIST_NAME).read_text(encoding="utf-8"))
        if not isinstance(names, dict):  # an empty list is kept: every department was removed
            raise ValueError
    except (OSError, ValueError):
        names = DEFAULT_DEPARTMENTS
    return dict(sorted(names.items()))


def save_department_names(names: dict[str, str]) -> None:
    (data_dir() / DEPARTMENT_LIST_NAME).write_text(json.dumps(dict(sorted(names.items())), indent=2) + "\n",
                                                   encoding="utf-8")


def dept_codes() -> list[str]:
    return list(department_names())


def departments_file() -> Path:
    return data_dir() / app_settings.DEPARTMENTS_NAME


def load_departments() -> dict[str, str]:
    """{course name: department code}."""
    try:
        return json.loads(departments_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_departments(mapping: dict[str, str]) -> None:
    departments_file().write_text(json.dumps(dict(sorted(mapping.items())), indent=2) + "\n", encoding="utf-8")


def load_snapshot(snap: report_store.Snapshot) -> dict:
    data = ar.load(snap.path)
    return {"snap": snap, "data": data, "s": ar.summarize(data)}


def changes(s: dict, prev: dict | None) -> dict | None:
    """Metric differences between two summaries (s minus prev)."""
    if prev is None:
        return None

    def diff(a, b):
        return None if a is None or b is None else a - b

    return {
        "overall": diff(s["overall"], prev["overall"]),
        "processed": s["processed"] - prev["processed"],
        "remediated": s["remediated"] - prev["remediated"],
        **{sev["name"].lower(): sev["total"] - p["total"] for sev, p in zip(s["severities"], prev["severities"])},
    }


def load_course(course: str) -> list[dict]:
    """Every snapshot of a course, oldest first, or 404."""
    snaps = report_store.snapshots(reports_dir(), course)
    if not snaps:
        abort(404)
    return [load_snapshot(snap) for snap in snaps]


def load_all() -> tuple[list[dict], list[tuple[str, str]]]:
    root = reports_dir()
    report_store.file_loose(root)
    rows, errors = [], [(p.name, "couldn't be read as a course-report export") for p in root.glob("*.json")]
    departments = load_departments()
    history = course_history.load(data_dir())
    subjects = course_history.load_subjects(data_dir())
    codes = dept_codes()
    for course, snaps in report_store.courses(root).items():
        try:
            latest = load_snapshot(snaps[-1])
            prev = load_snapshot(snaps[-2]) if len(snaps) > 1 else None
        except (OSError, ValueError, KeyError, TypeError) as e:
            errors.append((course, str(e)))
            continue
        name, term = split_term(course)
        # Course number, instructor and department come from the Course History report when the
        # course is in it; otherwise the department is whatever was chosen in the Dept. column.
        info = (course_history.lookup(history, name, term["season"], term["year"], subjects, codes)
                if term else None)
        instructors = info["instructors"] if info else []
        rows.append({"course": course, "name": name, "term": term, "info": info,
                     "label": info["code"] if info else name,  # "EE 347" once matched
                     "instructors": ", ".join(f"{i['first'][:1]}. {i['last']}" if i["first"] else i["last"]
                                              for i in instructors),  # "R. Bass"
                     "instructor_sort": ", ".join(f"{i['last']} {i['first']}".lower() for i in instructors),
                     "snap": latest["snap"], "s": latest["s"], "count": len(snaps),
                     "dept": (info and info["dept"]) or departments.get(course, ""),
                     "dept_from_history": bool(info and info["dept"]),
                     "prev_snap": prev["snap"] if prev else None,
                     "changes": changes(latest["s"], prev["s"] if prev else None)})

    # Two sections of one course in the same term would share a label: add the section, "EE 347-001".
    seen: dict[tuple, int] = {}
    for r in rows:
        if r["info"]:
            key = (r["label"], r["term"]["label"])
            seen[key] = seen.get(key, 0) + 1
    for r in rows:
        if r["info"] and seen[(r["label"], r["term"]["label"])] > 1:
            r["label"] = f"{r['label']}-{r['info']['sec']}"
    return rows, errors


# --------------------------------------------------------------------------- charts

def short_month(label: str) -> str:
    """'October 2026' -> 'Oct ’26'."""
    parts = label.split()
    return f"{parts[0][:3]} ’{parts[1][-2:]}" if len(parts) == 2 else label


def trend_headline(s: dict) -> str:
    months, overall = s["months"], s["series"].get("Overall", [])
    if not overall:
        return "No scores recorded yet"
    first, last = overall[0], overall[-1]
    if len(months) == 1:
        return f"Overall score {last:.1f}, {months[-1]['Date']}"
    direction = "rose" if last > first else "slipped" if last < first else "held"
    return f"Overall score {direction} from {first:.1f} to {last:.1f}, {months[0]['Date']} to {months[-1]['Date']}"


def line_chart_svg(uid: str, axis_labels: list[str], point_labels: list[str], series: dict[str, list],
                   title: str, desc: str) -> Markup:
    """Score lines (0–100) with "Overall" highlighted. The page's data table is the text alternative."""
    n = len(axis_labels)
    if not n or not series:
        return Markup("")

    width, height = 760, 320
    left, right, top, bottom = 40, 150, 14, 34
    plot_w, plot_h = width - left - right, height - top - bottom

    def x(i: int) -> float:
        return left + (plot_w * i / (n - 1) if n > 1 else plot_w / 2)

    def y(v: float) -> float:
        return top + plot_h * (1 - v / 100)

    out = [f'<svg class="trend" viewBox="0 0 {width} {height}" role="img" '
           f'aria-labelledby="{uid}-title {uid}-desc">',
           f'<title id="{uid}-title">{escape(title)}</title>',
           f'<desc id="{uid}-desc">{escape(desc)}</desc>']

    for tick in (0, 25, 50, 75, 100):
        out.append(f'<line class="grid" x1="{left}" x2="{left + plot_w}" y1="{y(tick):.1f}" y2="{y(tick):.1f}"/>')
        out.append(f'<text class="axis" x="{left - 8}" y="{y(tick):.1f}" text-anchor="end" '
                   f'dominant-baseline="middle">{tick}</text>')
    step = math.ceil(n / 8)  # keep axis labels from colliding
    for i, text in enumerate(axis_labels):
        if i % step == 0 or i == n - 1:
            out.append(f'<text class="axis" x="{x(i):.1f}" y="{height - 10}" text-anchor="middle">'
                       f'{escape(text)}</text>')

    end_labels = []
    # Draw Overall last so it sits on top.
    for name, values in sorted(series.items(), key=lambda kv: kv[0] == "Overall"):
        pts = [(i, v) for i, v in enumerate(values) if v is not None]
        if not pts:
            continue
        cls = "overall" if name == "Overall" else "other"
        if len(pts) > 1:
            coords = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in pts)
            out.append(f'<polyline class="line {cls}" points="{coords}"/>')
        for i, v in pts:
            out.append(f'<circle class="dot {cls}" cx="{x(i):.1f}" cy="{y(v):.1f}" r="{5 if cls == "overall" else 3.5}">'
                       f'<title>{escape(name)}, {escape(point_labels[i])}: {v:.1f}</title></circle>')
        last_i, last_v = pts[-1]
        end_labels.append((y(last_v), x(last_i), name, last_v, cls))

    # End-of-line labels, nudged apart so they don't collide.
    end_labels.sort()
    min_gap, prev = 15, None
    for ly, lx, name, v, cls in end_labels:
        ty = ly if prev is None else max(ly, prev + min_gap)
        if abs(ty - ly) > 2:
            out.append(f'<line class="leader" x1="{lx + 6:.1f}" y1="{ly:.1f}" x2="{lx + 14:.1f}" y2="{ty:.1f}"/>')
        out.append(f'<text class="end-label {cls}" x="{lx + 16:.1f}" y="{ty:.1f}" dominant-baseline="middle">'
                   f'{escape(name)} {v:.1f}</text>')
        prev = ty

    out.append("</svg>")
    return Markup("".join(out))


def trend_svg(s: dict, uid: str = "") -> Markup:
    labels = [m["Date"] for m in s["months"]]
    return line_chart_svg(f"{uid}trend", [short_month(m) for m in labels], labels, s["series"], trend_headline(s),
                          "Cumulative accessibility score by format, 0 to 100, from this report. "
                          "The same data is in the table that follows the chart.")


def history_series(reports: list[dict]) -> dict[str, list]:
    """{"Overall": [...], format: [...]} — each report's overall score and latest per-format scores."""
    series: dict[str, list] = {"Overall": [r["s"]["overall"] for r in reports]}
    for i, r in enumerate(reports):
        latest = r["s"]["months"][-1] if r["s"]["months"] else {}
        for name, value in latest.items():
            if name in ("Date", "Overall") or value is None:
                continue
            series.setdefault(name, [None] * len(reports))[i] = value
    return series


def history_svg(reports: list[dict], series: dict[str, list], uid: str = "") -> Markup:
    first, last = series["Overall"][0], series["Overall"][-1]
    title = (f"Overall score went from {ar.fmt_score(first)} to {ar.fmt_score(last)} across "
             f"{len(reports)} reports")
    taken = [r["snap"].taken for r in reports]
    return line_chart_svg(f"{uid}history", [f"{t:%b} {t.day}" for t in taken], [f"{t:%b} {t.day}, {t.year}" for t in taken],
                          series, title, "Overall and per-format score, 0 to 100, in each report received. "
                          "The same data is in the table that follows the chart.")


# --------------------------------------------------------------------------- routes: reports

def sorted_courses() -> tuple[list[dict], list[tuple[str, str]], str, bool]:
    """All courses in the order the request's sort/dir ask for, as on the All courses page."""
    courses, errors = load_all()
    sort = request.args.get("sort", "overall")
    key, reverse = SORTS.get(sort, SORTS["overall"])
    if request.args.get("dir") == "desc":
        reverse = True
    elif request.args.get("dir") == "asc":
        reverse = False
    courses.sort(key=key, reverse=reverse)
    return courses, errors, sort, reverse


@app.get("/")
def index():
    courses, errors, sort, reverse = sorted_courses()
    return render_template("index.html", courses=courses, errors=errors, sort=sort,
                           direction="desc" if reverse else "asc", reports_dir=reports_dir(), departments=dept_codes(),
                           term_groups=term_groups(courses), any_without_term=any(not c["term"] for c in courses),
                           mail=gmail_source.status(), settings=gmail_source.load_settings())


@app.post("/departments")
def departments():
    """Save course → department choices. Fields are named "dept::<course>"; an empty value clears it."""
    known = set(report_store.courses(reports_dir()))
    mapping = load_departments()
    for key, value in request.form.items():
        if not key.startswith("dept::"):
            continue
        course = key.removeprefix("dept::")
        if course not in known or (value and value not in dept_codes()):
            abort(400)
        if value:
            mapping[course] = value
        else:
            mapping.pop(course, None)
    save_departments(mapping)
    if request.headers.get("X-Requested-With") == "fetch":
        return "", 204
    flash("Departments saved.", "ok")
    return redirect(url_for("index", sort=request.args.get("sort"), dir=request.args.get("dir")))


@app.post("/course-history")
def course_history_upload():
    """Replace the stored Course History details with those from an uploaded S0041 spreadsheet."""
    f = request.files.get("history")
    if not f or not f.filename:
        flash("Choose the Course History .xlsx file to upload.", "error")
    elif not f.filename.lower().endswith(".xlsx"):
        flash(f"{f.filename} isn't an .xlsx file. Upload the Excel version of the Course History report.", "error")
    else:
        name = Path(f.filename.replace("\\", "/")).name
        try:
            records = course_history.parse_xlsx(f.stream)
        except course_history.HistoryError as e:
            flash(f"Not loaded: {name} {e}.", "error")
        else:
            course_history.save(data_dir(), records, name)
            courses, _ = load_all()
            matched = sum(1 for c in courses if c["info"])
            flash(f"Loaded {len(records):,} sections from {name}. Matched {matched} of {len(courses)} "
                  f"course{'s' if len(courses) != 1 else ''}.", "ok")
    return redirect(url_for("subjects"))


# --------------------------------------------------------------------------- routes: subjects, departments

def subject_rows(codes: list[str]) -> list[dict]:
    """Every subject in the Course History report or the saved mapping, with its section count and department."""
    history = course_history.load(data_dir())
    mapping = course_history.load_subjects(data_dir())
    counts = course_history.subject_counts(history)
    return [{"subject": s, "sections": counts.get(s, 0), "dept": course_history.department(s, mapping, codes)}
            for s in sorted(set(counts) | set(mapping))]


@app.get("/subjects")
def subjects():
    """Subject → department mapping for courses matched in the Course History report."""
    codes = dept_codes()
    history = course_history.load(data_dir())
    matched = total = 0
    if history:
        courses, _ = load_all()
        matched, total = sum(1 for c in courses if c["info"]), len(courses)
    return render_template("subjects.html", rows=subject_rows(codes), departments=codes,
                           history=history, matched=matched, total=total)


@app.get("/departments")
def departments_page():
    """The departments, each with its full name and the subjects that belong to it."""
    names = department_names()
    rows = subject_rows(list(names))
    courses, _ = load_all()
    return render_template("departments.html", departments=[
        {"code": code, "name": name, "subjects": [r["subject"] for r in rows if r["dept"] == code],
         "courses": sum(1 for c in courses if c["dept"] == code)}
        for code, name in names.items()])


def department_form_error(code: str, name: str, names: dict[str, str], current: str | None = None) -> str | None:
    """Why a short name / full name pair can't be saved, or None. `current` is the department being renamed."""
    if not DEPT_CODE_RE.fullmatch(code) or code in RESERVED_DEPT_CODES:
        return "The short name must be 2 to 6 letters, e.g. BME, and can't be “Other” or “None”."
    if code in names and code != current:
        return f"{code} is already a department ({names[code]})."
    if not name or len(name) > 100:
        return "Enter the department's full name, e.g. Biomedical Engineering."
    return None


def reassign_department(old: str, new: str) -> tuple[int, int]:
    """Move the subjects and courses assigned to department `old` to `new` ("" for none).

    Returns (subjects, courses) changed. Subjects that map to `old` only because they share its name
    (ECE → ECE) are given an explicit entry, so they follow a rename.
    """
    codes = dept_codes()
    mapping = course_history.load_subjects(data_dir())
    moved_subjects = 0
    for r in subject_rows(codes):
        if r["dept"] == old:
            mapping[r["subject"]] = new
            moved_subjects += 1
    if moved_subjects:
        course_history.save_subjects(data_dir(), mapping)
    by_course = load_departments()
    moved = [c for c, d in by_course.items() if d == old]
    for c in moved:
        if new:
            by_course[c] = new
        else:
            del by_course[c]
    if moved:
        save_departments(by_course)
    return moved_subjects, len(moved)


@app.post("/departments/add")
def departments_add():
    code = request.form.get("code", "").strip().upper()
    name = " ".join(request.form.get("name", "").split())
    names = department_names()
    error = department_form_error(code, name, names)
    if error:
        flash(error, "error")
    else:
        names[code] = name
        save_department_names(names)
        flash(f"Added {code} – {name}. Assign its subjects on the Subjects page. For its resource inventory, "
              f"create a Google Sheet named “{sheets_inventory.NAME.format(dept=code)}” on the shared drive.", "ok")
    return redirect(url_for("departments_page"))


@app.post("/departments/<old>/rename")
def departments_rename(old: str):
    names = department_names()
    if old not in names:
        abort(404)
    code = request.form.get("code", "").strip().upper()
    name = " ".join(request.form.get("name", "").split())
    error = department_form_error(code, name, names, current=old)
    if error:
        flash(f"{old} not renamed: {error}", "error")
        return redirect(url_for("departments_page"))
    if code == old:
        names[old] = name
        save_department_names(names)
        flash(f"Renamed {old} to {old} – {name}.", "ok")
        return redirect(url_for("departments_page"))

    # A new short name: carry its subjects, courses and compilation folder over.
    subjects_moved, courses_moved = reassign_department(old, code)
    names = {(code if k == old else k): (name if k == old else v) for k, v in names.items()}
    save_department_names(names)
    notes = [f"{subjects_moved} subject{'s' if subjects_moved != 1 else ''} and {courses_moved} course"
             f"{'s' if courses_moved != 1 else ''} with a chosen department moved over"]
    src, dst = compilations_dir(old), compilations_dir(code)
    if src.is_dir() and not dst.exists():
        try:
            src.rename(dst)
            notes.append(f"its compilation folder is now “{dst.name}”")
        except OSError as e:
            notes.append(f"its compilation folder couldn't be renamed ({e.strerror or e}); rename “{src.name}” "
                         f"to “{dst.name}” by hand")
    elif src.is_dir():
        notes.append(f"“{dst.name}” already exists, so “{src.name}” was left as it is")
    notes.append(f"rename its Google Sheet to “{sheets_inventory.NAME.format(dept=code)}” by hand")
    flash(f"Renamed {old} to {code} – {name}: " + "; ".join(notes) + ".", "ok")
    return redirect(url_for("departments_page"))


@app.post("/departments/<code>/remove")
def departments_remove(code: str):
    names = department_names()
    if code not in names:
        abort(404)
    subjects_moved, courses_moved = reassign_department(code, "")
    name = names.pop(code)
    save_department_names(names)
    flash(f"Removed {code} – {name}. {subjects_moved} subject{'s' if subjects_moved != 1 else ''} and "
          f"{courses_moved} course{'s' if courses_moved != 1 else ''} with a chosen department now have none. "
          "Any compilation folder or Google Sheet it had is left on the shared drive.", "ok")
    return redirect(url_for("departments_page"))


@app.post("/subjects")
def subjects_save():
    """Fields "subject::<code>" hold each subject's department; new_subject/new_dept add one."""
    mapping = course_history.load_subjects(data_dir())
    form = dict(request.form)
    new = form.pop("new_subject", "").strip().upper()
    if new:
        form[f"subject::{new}"] = form.get("new_dept", "")
    form.pop("new_dept", None)
    codes = dept_codes()
    for key, value in form.items():
        subject = key.removeprefix("subject::").strip().upper()
        if not key.startswith("subject::") or not re.fullmatch(r"[A-Z]{1,6}", subject) \
                or (value and value not in codes):
            abort(400)
        mapping[subject] = value  # "" records "no department", overriding a same-named one
    course_history.save_subjects(data_dir(), mapping)
    flash("Subject departments saved." + (f" Added {new}." if new else ""), "ok")
    return redirect(url_for("subjects"))


@app.post("/upload")
def upload():
    saved, rejected = [], []
    now = datetime.now()
    for f in request.files.getlist("reports"):
        if not f or not f.filename:
            continue
        try:
            data = ar.parse_export(f.read())
        except ValueError as e:
            rejected.append(f"{f.filename}: {e}")
            continue
        course = ar.course_from_filename(f.filename)
        path, created = report_store.save(reports_dir(), course, data, now)
        saved.append(path.parent.name + ("" if created else " (already stored)"))

    if saved:
        flash(f"Added {len(saved)} report{'s' if len(saved) != 1 else ''}: {', '.join(saved)}", "ok")
    for msg in rejected:
        flash(f"Not added — {msg}", "error")
    if not saved and not rejected:
        flash("Choose one or more .json exports to upload.", "error")
    return redirect(url_for("index"))


def report_context(course: str, at: str | None, history_through_selected: bool = False, uid: str = "") -> dict:
    """Template variables for one report of a course (the latest when `at` is None).

    With history_through_selected, history stops at the chosen report, as a downloaded
    copy of an older report shouldn't show what came after it.
    """
    reports = load_course(course)
    ids = [r["snap"].id for r in reports]
    at = at or ids[-1]
    if at not in ids:
        abort(404)
    i = ids.index(at)
    current, prev = reports[i], reports[i - 1] if i else None
    history = reports[:i + 1] if history_through_selected else reports
    s = current["s"]

    series = history_series(history) if len(history) > 1 else None
    return dict(
        course=reports[0]["snap"].course, current=current, prev=prev, s=s, snap=current["snap"],
        since=f"{app.jinja_env.filters['day'](prev['snap'].taken)} report" if prev else "",
        changes=changes(s, prev["s"] if prev else None), reports=history, all_reports=reports,
        is_latest=i == len(reports) - 1, chart=trend_svg(s, uid), headline=trend_headline(s), uid=uid,
        series_rows=sorted(s["series"].items(), key=lambda kv: kv[0] != "Overall"),
        history_chart=history_svg(history, series, uid) if series else None,
        history_rows=sorted(series.items(), key=lambda kv: kv[0] != "Overall") if series else None)


@app.get("/course/<course>")
def course(course: str):
    return render_template("report.html", standalone=False, **report_context(course, request.args.get("at")))


def html_download(html: str, filename: str) -> Response:
    return Response(html, mimetype="text/html", headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def inline_css() -> str:
    return (Path(app.static_folder) / "style.css").read_text(encoding="utf-8")


@app.get("/course/<course>/download")
def course_download(course: str):
    ctx = report_context(course, request.args.get("at"), history_through_selected=True)
    html = render_template("report_file.html", standalone=True, css=inline_css(), generated=datetime.now(), **ctx)
    return html_download(html, f"{ar.slugify(ctx['course'])}-{ctx['snap'].taken:%Y-%m-%d}.html")


def checked_courses() -> list[dict]:
    """The courses checked on the All courses page (the request's "course" values), in table order."""
    rows, _ = load_all()
    by_name = {r["course"]: r for r in rows}
    return [by_name[name] for name in dict.fromkeys(request.args.getlist("course")) if name in by_name]


def back_to_index():
    return redirect(url_for("index", sort=request.args.get("sort"), dir=request.args.get("dir")))


@app.get("/compilation")
def compilation():
    """Save a compilation of the checked courses to the folder of the department chosen under
    "Select by Department", or "Other" when none is."""
    chosen = checked_courses()
    if not chosen:
        flash("Select at least one course for the compilation report.", "error")
    else:
        dept = request.args.get("dept", "")
        save_compilation(chosen, dept if dept in dept_codes() else "Other")
    return back_to_index()


@app.post("/generate-all")
def generate_all():
    """For every department, save a compilation of its courses and update its resource inventory; courses
    with no department go into an "Other" compilation."""
    courses, _, _, _ = sorted_courses()
    if not courses:
        flash("There are no courses to report on yet.", "error")
        return back_to_index()
    codes = dept_codes()
    for dept in codes + ["Other"]:
        group = [c for c in courses if (c["dept"] == dept if dept != "Other" else c["dept"] not in codes)]
        if group:
            save_compilation(group, dept)
    write_inventory(courses)
    return back_to_index()


def save_compilation(chosen: list[dict], dept: str) -> None:
    """Write one self-contained HTML file with the latest report of each course to the department's
    folder on the shared drive, and flash where it went."""
    sections = []
    for n, row in enumerate(chosen, 1):
        ctx = report_context(row["course"], None, uid=f"c{n}-")
        body = render_template("_report_body.html", standalone=True, h=3, show_notes=False, **ctx)
        heading = f"{row['label']}, {row['course']}" if row["info"] else row["course"]  # "EE 347, Power Systems I …"
        sections.append({"anchor": f"c{n}", "ctx": ctx, "heading": heading, "body": Markup(body)})

    totals = {
        "processed": sum(r["s"]["processed"] for r in chosen),
        "remediated": sum(r["s"]["remediated"] for r in chosen),
        "issues": [sum(r["s"]["severities"][k]["total"] for r in chosen) for k in range(3)],
    }
    totals["remediated_pct"] = ar.pct(totals["remediated"], totals["processed"])
    now = datetime.now()
    html = render_template("compilation.html", rows=chosen, sections=sections, totals=totals,
                           css=inline_css(), generated=now)

    folder = compilations_dir(dept)
    stem = f"course-accessibility-compilation-{now:%Y-%m-%d_%H%M%S}"
    path = folder / f"{stem}.html"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        n = 1
        while path.exists():  # never overwrite an earlier report
            n += 1
            path = folder / f"{stem}-{n}.html"
        path.write_text(html, encoding="utf-8")
    except OSError as e:
        flash(f"{dept}: couldn't save the compilation report to {folder}: {e.strerror or e}", "error")
    else:
        flash(f"{dept}: saved the compilation report of {len(chosen)} course{'s' if len(chosen) != 1 else ''} "
              f"to {path}", "ok")


def no_files(s: dict) -> bool:
    """A course with no files has nothing to make accessible, so the inventory counts it as Completed
    (YuJa reports its Overall score as 0, with "N/A" months)."""
    return not s["processed"] and not s["months"]


def priority(score: float | None) -> str:
    """Above 90 is done and below 50 comes first; 50–90 splits evenly into Second, Third and Fourth."""
    if score is None:
        return ""
    if score > 90:
        return "Completed"
    if score < 50:
        return "First: Highest"
    return ("Second", "Third", "Fourth")[min(int((score - 50) / (40 / 3)), 2)]


@app.get("/inventory")
def inventory():
    """Put the checked courses into each one's department inventory Google Sheet (see sheets_inventory.py)."""
    chosen = checked_courses()
    if not chosen:
        flash("Select at least one course for the Department Resource Inventory.", "error")
    else:
        write_inventory(chosen)
    return back_to_index()


def write_inventory(chosen: list[dict]) -> None:
    """Add or update the courses in their departments' inventory Google Sheets, flashing the outcome."""
    by_dept: dict[str, list[dict]] = {}
    no_dept = []
    codes = dept_codes()
    this_ay = current_ay_start()
    for c in chosen:
        if c["dept"] not in codes:
            no_dept.append(c["label"])
            continue
        history = load_course(c["course"])
        if no_files(c["s"]):
            # Completed and confirmed as of the first report with no files.
            pri, confirmed = "Completed", True
            first_confirmed = next((r["snap"].taken for r in history if no_files(r["s"])), None)
        else:
            score = c["s"]["overall"]
            pri, confirmed = priority(score), None if score is None else score >= 80
            # The first report scoring 80 or more, by when it was received.
            first_confirmed = next((r["snap"].taken for r in history if not no_files(r["s"])
                                    and r["s"]["overall"] is not None and r["s"]["overall"] >= 80), None)
        by_dept.setdefault(c["dept"], []).append({
            "course": c["label"], "term": c["term"]["label"] if c["term"] else "",
            "instructor": c["instructors"], "priority": pri,
            # Courses from an earlier academic year are archived; this year's are left as they are.
            "archive": True if c["term"] and c["term"]["ay_start"] < this_ay else None,
            "needs_review": None if confirmed is None else not confirmed, "confirmed": confirmed,
            "date": first_confirmed.date() if first_confirmed else None})

    if by_dept:
        try:
            inv = sheets_inventory.Inventory()  # the first time, opens a browser tab to sign in to Google
        except Exception as e:  # missing libraries or client file, sign-in cancelled, network
            flash(f"Couldn't connect to Google Sheets: {e}", "error")
            by_dept = {}
    for dept, records in sorted(by_dept.items()):
        name = sheets_inventory.NAME.format(dept=dept)
        try:
            updated, added = inv.update(dept, records)
        except Exception as e:  # SheetsError, or a Google API error (no access, API not enabled, ...)
            reason = getattr(e, "reason", None) or e
            flash(f"{dept}: couldn't update “{name}”: {reason}. Its {len(records)} course"
                  f"{'s were' if len(records) != 1 else ' was'} not added.", "error")
        else:
            flash(f"{dept}: {added} course{'s' if added != 1 else ''} added and {updated} updated in "
                  f"“{name}”.", "ok")
    if no_dept:
        flash(f"Skipped {len(no_dept)} course{'s' if len(no_dept) != 1 else ''} with no department: "
              + ", ".join(no_dept) + " (not added to an inventory). Choose a department in the Dept. column, "
              "then try again.", "error")


@app.post("/course/<course>/delete")
def course_delete(course: str):
    at, view = request.form.get("at", ""), request.form.get("view", "")
    snaps = {s.id: s for s in report_store.snapshots(reports_dir(), course)}
    if at not in snaps or not report_store.delete(reports_dir(), course, at):
        abort(404)
    flash(f"Deleted the report received {app.jinja_env.filters['when'](snaps[at].taken)}.", "ok")
    if len(snaps) == 1:
        return redirect(url_for("index"))
    # Stay on the report being viewed, unless that's the one just deleted.
    return redirect(url_for("course", course=course, at=view if view in snaps and view != at else None))


# --------------------------------------------------------------------------- routes: settings

@app.before_request
def require_data_dir():
    """Send every page to Settings until the data folder is chosen and reachable."""
    if request.endpoint in ("settings", "settings_save", "static"):
        return None
    d = data_dir()
    if d is None:
        flash("Choose the folder that holds the course reports to get started.", "notice")
        return redirect(url_for("settings"))
    if not d.is_dir():
        flash(f"Can't reach the data folder {d}. If it's on Google Drive, check that Google Drive for "
              "desktop is running and signed in, or choose another folder.", "error")
        return redirect(url_for("settings"))
    reports_dir().mkdir(exist_ok=True)
    return None


@app.get("/settings")
def settings():
    return render_template("settings.html", data_dir=data_dir(), reports_name=app_settings.REPORTS_NAME,
                           departments_name=app_settings.DEPARTMENTS_NAME, settings_file=app_settings.SETTINGS_FILE)


@app.post("/settings")
def settings_save():
    text = request.form.get("data_dir", "")
    if not text.strip():
        flash("Enter a folder.", "error")
        return redirect(url_for("settings"))
    path = app_settings.normalize_data_dir(text)
    if not path.is_dir():
        flash(f"Folder not found: {path}", "error")
        return redirect(url_for("settings"))
    (path / app_settings.REPORTS_NAME).mkdir(exist_ok=True)
    app_settings.save(app_settings.load() | {"data_dir": str(path)})
    app.config["DATA_DIR"] = path
    flash(f"Using reports in {path / app_settings.REPORTS_NAME}.", "ok")
    return redirect(url_for("index"))


# --------------------------------------------------------------------------- routes: email

@app.get("/email")
def email():
    settings = gmail_source.load_settings()
    return render_template("email.html", mail=gmail_source.status(), settings=settings,
                           query=gmail_source.search_query(settings),
                           client_file=gmail_source.CLIENT_FILE, token_file=gmail_source.TOKEN_FILE)


@app.post("/email/settings")
def email_settings():
    settings = gmail_source.load_settings()
    sender, subject = request.form.get("sender", "").strip(), request.form.get("subject", "").strip()
    if (sender, subject) != (settings["sender"], settings["subject"]):
        # New criteria may match messages skipped before, so look at everything again.
        settings["seen"] = []
    settings.update(sender=sender, subject=subject)
    gmail_source.save_settings(settings)
    flash("Email settings saved.", "ok")
    return redirect(url_for("email"))


@app.post("/email/connect")
def email_connect():
    try:
        address = gmail_source.connect()
        flash(f"Connected to Gmail as {address}.", "ok")
    except Exception as e:  # sign-in can fail in many library-specific ways; show them all
        flash(f"Couldn't connect to Gmail — {e}", "error")
    return redirect(url_for("email"))


@app.post("/email/disconnect")
def email_disconnect():
    gmail_source.disconnect()
    flash("Disconnected from Gmail. The saved sign-in was deleted.", "ok")
    return redirect(url_for("email"))


@app.post("/email/check")
def email_check():
    try:
        result = gmail_source.check(reports_dir())
    except gmail_source.MailError as e:
        flash(str(e), "error")
        return redirect(url_for("email"))
    except Exception as e:  # network or Google API errors
        flash(f"Couldn't check email — {e}", "error")
        return redirect(request.form.get("next") or url_for("index"))

    if result.saved:
        flash(f"Added {len(result.saved)} report{'s' if len(result.saved) != 1 else ''}: "
              + "; ".join(result.saved), "ok")
    elif not result.problems:
        flash(f"No new reports ({result.messages} new matching email{'s' if result.messages != 1 else ''}"
              + (f", {result.duplicates} already stored" if result.duplicates else "") + ").", "ok")
    for msg in result.problems:
        flash(f"Skipped — {msg}", "error")
    return redirect(request.form.get("next") or url_for("index"))


@app.errorhandler(404)
def not_found(_):
    return render_template("404.html"), 404


# --------------------------------------------------------------------------- main

DEFAULT_PORT = 5077


def port_free(port: int) -> bool:
    # Exclusive bind, so a port another app holds on Windows reads as taken.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def main() -> None:
    p = argparse.ArgumentParser(description="Serve course accessibility reports locally.")
    p.add_argument("--data-dir", type=Path,
                   help="shared data folder (CourseReports/, departments and more), for this run only "
                        "(default: the one chosen on the Settings page)")
    p.add_argument("--port", type=int, help=f"port to serve on (default: first free from {DEFAULT_PORT})")
    p.add_argument("--debug", action="store_true", help="auto-reload on code changes")
    p.add_argument("--no-browser", action="store_true", help="don't open the browser (packaged app only)")
    args = p.parse_args()

    if args.data_dir:
        app.config["DATA_DIR"] = args.data_dir

    # The debug reloader re-runs this in a child process; reuse the port the parent chose.
    port = int(os.environ.get("REPORTS_APP_PORT", 0)) or args.port
    if port is None:
        port = next((p for p in range(DEFAULT_PORT, DEFAULT_PORT + 20) if port_free(p)), None)
        if port is None:
            raise SystemExit(f"No free port in {DEFAULT_PORT}–{DEFAULT_PORT + 19}; pass --port.")
    elif "REPORTS_APP_PORT" not in os.environ and not port_free(port):
        raise SystemExit(f"Port {port} is already in use; pick another with --port.")
    os.environ["REPORTS_APP_PORT"] = str(port)

    url = f"http://127.0.0.1:{port}/"
    if app_settings.FROZEN:
        # Double-clicked .exe: say what this window is and open the app in the browser.
        print(f"Course Accessibility Reports is running at {url}\nClose this window to stop it.\n")
        if not args.no_browser:
            threading.Timer(1.0, webbrowser.open, [url]).start()

    # Bound to localhost only: this is a single-user tool, not a server.
    app.run(host="127.0.0.1", port=port, debug=args.debug)


if __name__ == "__main__":
    main()
