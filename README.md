# Title II Course Status Summaries

A local web app that turns YuJa Panorama course-report exports (`.json`) into readable accessibility
summaries, tracks how each course changes from report to report, and rolls courses up by department:
compilation reports on the shared drive and each department's Resource Inventory in Google Sheets.

- [Quick start](#quick-start)
- [How it fits together](#how-it-fits-together)
- [Using the app](#using-the-app)
- [Getting reports in](#getting-reports-in)
- [Courses, subjects and departments](#courses-subjects-and-departments)
- [What the app produces](#what-the-app-produces)
- [Shared data folder](#shared-data-folder)
- [Google setup (Gmail and Sheets)](#google-setup-gmail-and-sheets)
- [Packaged app for people without Python](#packaged-app-for-people-without-python)
- [Command line](#command-line)
- [Project layout](#project-layout)

## Quick start

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python app.py            # then open the address it prints
```

| Option | Effect |
| --- | --- |
| `--port <n>` | Serve on this port. By default the first free port from 5077 is used, so a second copy gets 5078. |
| `--data-dir <folder>` | Use another data folder for this run only (see [Shared data folder](#shared-data-folder)). |
| `--debug` | Auto-reload while developing. |

The server listens on `127.0.0.1` only.

## How it fits together

1. **Reports come in** from Gmail or by hand, and each is stored unmodified under its course.
2. **Courses are identified** with the registrar's Course History report (course number, instructor,
   subject), and each subject is mapped to a department.
3. **Reports go out** per department: an HTML compilation report saved to the shared drive, and rows in
   the department's Google Sheets inventory.

## Using the app

| Page | What it's for |
| --- | --- |
| **All courses** (home) | Every course's latest report, with sorting, selection and the department reports. |
| **Course page** | One course in detail, any report received for it, and a downloadable copy. |
| **Subjects** | Upload the Course History report and map each subject to a department. |
| **Departments** | Add, rename or remove departments. |
| **Email** | Connect Gmail and check for new reports. |
| **Settings** | Choose the shared data folder. |

### All courses

- **Columns:** course number, term (F26, W27, …), instructor, overall score and its change since the
  previous report, files, remediated, severe issues, latest report date and department. Click a column
  heading to sort.
- **Dept.:** courses matched in the Course History take their department from their subject. For the
  rest, choose one here; it's saved right away.
- **Select by Department** and **Select by Academic year and Term** check the matching courses. Used
  together, they combine (for example, ECE courses in F26). Academic years run Fall through Summer.
- **Generate All Reports for All Departments:** covers every course, checked or not. It makes a
  compilation report for each department (plus Other for courses with none) and writes every
  department's inventory.
- **Generate Department Compilation Report:** makes a report of the checked courses, filed under the
  department chosen in Select by Department, or Other if none.
- **Generate Department Resource Inventory:** writes the checked courses into their departments'
  Google Sheets.
- **Upload reports:** add exports by hand (see [Getting reports in](#getting-reports-in)).

The compilation and inventory are described under [What the app produces](#what-the-app-produces).

### Course page

- **Report picker:** choose any report received for the course.
- **Contents:**
  - changes since the previous report
  - a history chart and table across all reports
  - the monthly score trend
  - where-to-start priorities
  - file types
  - severe, major and minor issue tables
- **Download report (HTML):** a single self-contained file of the report you're viewing, to email or
  share. Its styles and charts are inline, with no scripts or external links, and its history stops at
  that report. Recipients open it in any browser or print it to PDF.
- **Delete:** removes a report that was stored by mistake.

## Getting reports in

- **Gmail:** on the **Email** page, set the sender and/or subject the reports arrive with, then click
  **Check email**. Every `.json` attachment on a matching message is stored, stamped with the time the
  email arrived. Messages already processed are skipped, and the same report is never stored twice. It
  needs a one-time setup, described under [Google setup](#google-setup-gmail-and-sheets).
- **By hand:** upload exports on the home page, or drop them into `CourseReports/` in the data folder.
  They're filed into their course's history automatically.
- **From instructors:** [PanoramaInstructions.docx](PanoramaInstructions.docx) walks an instructor
  through setting up automated export of Panorama reports from their Canvas course.

### How reports are stored

```
CourseReports/
  Power Systems I 001 Fall 2026/
    2026-10-28_102842.json      ← unmodified export, named by when it was received
    2026-11-30_091500.json
```

- **Course name:** taken from the export's file name, for example
  `course-report (Power Systems I 001 Fall 2026).json`.
- **Folder names:** characters a folder name can't hold, such as `:` and `/`, become `_`. For example,
  "Finite Element Mod_anlys 001 Fall 2026".
- **Courses with no files:** YuJa sends a report whose months are all "N/A" and whose score is 0. The
  app treats it as a course with nothing to fix.

## Courses, subjects and departments

### Course History report

Upload the registrar's **Course History - S0041.xlsx** on the **Subjects** page. It fills in each
course's number (for example EE 347), its instructor (shown as R. Bass) and its subject. A new upload
replaces the last one.

A report named "Power Systems I 001 Fall 2026" matches rows with:

- the title POWER SYSTEMS I
- section 001
- term 202604. Terms are written as YYYYTT: 01 Winter, 02 Spring, 03 Summer, 04 Fall.

The matching rules:

- **Punctuation is ignored.** "Sem_ Intro Research & Training" matches SEM: INTRO RESEARCH & TRAINING.
- **Course and section in the name:** a name ending in both, like "Lab For Ece 221 ECE-221L-002", also
  matches on that subject and number.
- **Sections can be letters and digits,** like LB1, LC1 or LCT.
- **Combined course shells** list several sections, like "Statics 001_002". They match every listed
  section, with each section's instructor (EAS 211, sections 001/002).
- **Cross-listed rows are combined,** for example EE 430/530.
- **Several sections in one term:** each keeps its section number, for example ECE 221L-001.
- **Courses not in the spreadsheet** keep their report name, and their department is chosen in the
  Dept. column.

The app keeps only the columns it needs, in `course_history.json` in the data folder. The `.xlsx` itself
is git-ignored: it names instructors, and this repo is public.

### Subjects

The **Subjects** page maps each subject to a department. A subject named like a department, such as
ECE, maps to it unless set otherwise.

### Departments

The **Departments** page lists each department's short name, full name, subjects and course count. It
starts with:

| Short name | Full name |
| --- | --- |
| ECE | Electrical & Computer Engineering |
| MME | Mechanical & Materials Engineering |
| CEE | Civil & Environmental Engineering |
| CS | Computer Science |
| ETM | Engineering & Technology Management |

- **Short names** are 2 to 6 letters. A short name names the department's compilation folder and its
  inventory spreadsheet.
- **Adding** a department also needs its own inventory Google Sheet, created by hand.
- **Renaming** to a new short name moves its subjects, chosen course departments and compilation folder
  over. Rename its Google Sheet by hand.
- **Removing** a department leaves its subjects and courses with no department. Nothing on the shared
  drive is deleted.

## What the app produces

### Compilation report

The compilation is one self-contained HTML file. It holds an overview table with totals, followed by
each course's latest report. It's saved in the data folder, under:

```
Department Instructional Digital Resource Reports\
  Course Accessibility Compilation Reports - <dept>\
    course-accessibility-compilation-2026-12-03_141500.html
```

Files are named by date and time, so they never overwrite one another.

### Department Resource Inventory

Each department has a Google Sheet named **Instructional Digital Resource Inventory - &lt;dept&gt;**,
found by name on Google Drive. Courses go on its "Department Resource Inventory" tab:

- A course already listed (same Course Name and Term) is updated.
- Other courses are added below the last row, and the sheet's table is extended to cover them.
- Courses with no department are skipped.

| Column | Value |
| --- | --- |
| Course Name, Term, Instructor Name | For example EE 347, F26, R. Bass. |
| Priority Tracking | Above 90: Completed. Below 50: First: Highest. 50 to 90 splits evenly into Second, Third and Fourth. |
| Archive | TRUE for courses from an earlier academic year (Fall through Summer, turning over on September 1). Otherwise left as it is, so a box ticked by hand stays ticked. |
| Needs Review | TRUE when the score is below 80. |
| Accessibility Confirmed | TRUE when the score is 80 or more. |
| Date Confirmed | Date of the first report scoring 80 or more. |

- **Courses with no files** count as Completed and confirmed, dated by their first report with no
  files.
- **Courses with no scores yet** get a blank priority.
- **Blank values never overwrite** what's in the sheet, so dates typed in by hand stay.

## Shared data folder

The **data folder** holds everything the app shares between its users:

| In the data folder | What |
| --- | --- |
| `CourseReports/` | Stored reports |
| `Department Instructional Digital Resource Reports/` | Saved compilation reports, a folder per department |
| `course_departments.json` | Departments chosen in the Dept. column |
| `departments.json` | The department list |
| `subject_departments.json` | Subject → department |
| `course_history.json` | The needed columns of the last Course History upload |

- **Choosing it:** use the **Settings** page. The choice is saved on that computer in
  `app_settings.json`, which is git-ignored.
- **Default:** running from source with no choice saved, the project folder is used. The files above
  are git-ignored there.

To share with colleagues, point everyone's copy of the app at a synced folder: the Google shared drive
`G:\Shared drives\MCECS ADA Course Reports`, through Google Drive for desktop. Mark the folder
**Available offline** so pages load quickly. One person checks email, and everyone sees the new reports
once Drive syncs.

## Google setup (Gmail and Sheets)

Both features use one OAuth client. One-time setup:

1. In [Google Cloud Console](https://console.cloud.google.com/), enable the **Gmail API**, the **Google
   Sheets API** and the **Google Drive API**.
2. Configure the OAuth consent screen, then create an **OAuth client ID** of type **Desktop app**.
3. Save the downloaded JSON as `secrets/credentials.json`.

Each feature then signs in separately:

| Feature | Sign-in | Saved to |
| --- | --- | --- |
| Gmail import | On **Email**, click **Connect Gmail** and allow read-only access. | `secrets/token.json` |
| Resource Inventory | The first **Generate Department Resource Inventory** opens a browser tab. Allow editing your spreadsheets and seeing your Drive file names; the names are used only to find each department's sheet. | `secrets/sheets_token.json` |

To sign in again, delete the token file. The account that writes the inventory needs edit access to
the department sheets.

`secrets/` and `mail_settings.json` are git-ignored, because this repo is public.

## Packaged app for people without Python

```powershell
.\build.ps1
```

This builds `dist\Course Accessibility Reports\` and a `.zip` of it.

1. Recipients unzip it anywhere local, not inside Google Drive.
2. They double-click `Course Accessibility Reports.exe` and pick the data folder on first run.
3. A console window shows the app is running; closing it stops the app.

Windows may warn about an unsigned app the first time; choose **More info → Run anyway**. The packaged
app keeps its `app_settings.json`, and any Google sign-ins, next to the `.exe`. Rebuild and resend it
after changing the app.

## Command line

```powershell
python accessibility_report.py "CourseReports\Power Systems I 001 Fall 2026\*.json" --out-dir reports
```

This writes `<course>.md` for each export, plus a `<course>-trend.png` chart. The chart needs
matplotlib. [power-systems-i-001-fall-2026.md](power-systems-i-001-fall-2026.md) is a sample.

## Project layout

| File | Purpose |
| --- | --- |
| `app.py` | Flask app: pages, departments, compilations, inventory, SVG charts |
| `accessibility_report.py` | Parsing and analysis (`summarize()`), Markdown output, CLI |
| `report_store.py` | Timestamped snapshots per course |
| `course_history.py` | Course History (.xlsx) import, course matching, subject → department |
| `gmail_source.py` | Gmail sign-in and attachment import |
| `sheets_inventory.py` | Department Resource Inventory in Google Sheets |
| `app_settings.py` | App and data folder locations |
| `build.ps1` | Packages the app as a Windows program |
| `templates/`, `static/` | Pages and styles |
| `PanoramaInstructions.docx` | Instructor guide: automated Panorama export from Canvas |
| `power-systems-i-001-fall-2026.md` | Sample command-line report |
