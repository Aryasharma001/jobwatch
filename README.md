# jobwatch

A local app that searches the whole public job market for software jobs, ranks each one against your profile, alerts you (sound
and popup) when a new one fits, and helps you apply with **Assisted apply**: the application opens in a new tab next to jobwatch
in your own Chrome window, your details are typed in for you, and you check the form and click Submit yourself. jobwatch never
submits an application. No account is needed, and everything stays on your computer.

## Start

Needs Python 3.9+. Nothing to install, no build step.

```
python run.py          # Windows: py run.py
```

Works from any folder. It opens http://127.0.0.1:8765. The first time, that is **Setup**, one page in four parts:

1. **Add the jobwatch extension to Chrome (optional).** Open `chrome://extensions`, turn on **Developer mode** (top right),
   click **Load unpacked** and choose the `extension` folder inside the jobwatch folder. Then press **Connect** on the Setup
   page: one click pairs the extension with this jobwatch. (The 8-character code you type into the extension's popup, made
   under Settings, still works too.) Without the extension everything else works; Assisted apply then gives you your answers to
   paste.
2. **Your resume**: choose the file (PDF, Word, RTF or text, under 700 KB) or type its path. jobwatch reads it on this computer
   and fills in what it found below for you to check, including every skill your resume lists.
3. **What you look for**: the roles, your current title, 3 to 8 core stack words, your other skills, your years and where you
   want to work (remote too, if you like).
4. **What forms ask**: name, email, phone, work authorisation, sponsorship, notice period, current and expected CTC, relocation,
   start date and on-site work, each with an example of how to write it. jobwatch never guesses these.

Leave it running: jobwatch checks the whole market about every 15 minutes and each of your Dream companies every 5 minutes.

## The pages

The menu has five places:

- **Jobs** (`/`, the home page): every job that fits your profile, best match first. Filters for **Domain**, **Role** and
  **Location** (pick several in each; each option shows how many jobs it has), a search box, **Dream companies only**, **Show
  jobs outside my filters** and **Hide applied**, sorted by **Relevance** or **Newest**. The filters live in the address, so a
  reload or a bookmark keeps them. The page says "N jobs fit your profile (of M found)" and how complete the search is: "X of Y
  companies checked, oldest check N min ago, K failed". Each row shows the title, the company (a star marks a Dream company),
  the place or remote, how long ago it was posted (and a New chip), the role and level, the years asked against yours ("asks 3+
  yrs, you have 2"), the top 3 of your skills the job names, its domain and how well it matches. Actions: **Assisted apply**,
  **Open posting**, **Not interested** (with an optional reason, and Undo) and **Save**. Keys: `j` and `k` move through the
  list, `s` saves, `d` marks not interested, `/` jumps to the search box, `?` shows every shortcut.
- **Dream companies** (`/companies`): paste a careers page link or a company name. jobwatch tells you plainly what it found:
  an applicant-tracking board with its open roles, a plain careers page whose job links it will watch, or a page that shows jobs
  only with scripts (then paste one job link from it and jobwatch finds the board behind it). Each Dream company is checked
  every 5 minutes; a new role there raises an alert and is pinned at the top of Jobs for a day, with a star.
- **Applied** (`/applications`): every job you applied to, with how it was recorded: **Submitted by you** (jobwatch saw you
  press Submit in a filled tab), **Confirmed** (the site's confirmation page was seen) or **Marked applied by you** (you pressed
  I applied). **Download CSV** saves the list (`/applied.csv`).
- **Profile** (`/profile`): what you look for, your saved answers, the skills from your resume, resume variants per kind of
  role, and the facts forms ask.
- **Settings** (`/settings`): how often jobwatch checks, alerts and sound, the extension connection, the companies you said you
  are not interested in, network and certificate checks, where your data is, and a diagnostics text to copy.

## Assisted apply

**Assisted apply** on a job row or a job page is a link to the posting.

- **With the extension connected**, the extension opens the application page in a new tab right next to the jobwatch tab, in the
  same Chrome window, and types your details in (from your saved answers and your resume). You can start several at once (up to
  10 tabs), each bound to its own job. The extension never clicks Submit: you read the form, finish anything left and press
  Submit yourself.
- **Without the extension**, the posting opens in a new tab of the same window, and the jobwatch tab shows **Copy answers** (the
  facts forms ask, ready to paste) and **I applied**. The jobwatch tab also says how to add the extension so your details are
  typed in for you.

How an application is recorded (filling a form alone never counts as applied):

| What happened | Recorded as |
|---|---|
| You pressed Submit in a tab jobwatch filled | Submitted by you |
| The site's confirmation page or message was seen | Confirmed |
| You pressed I applied (on a job, or after Copy answers) | Marked applied by you |
| You closed a filled tab without pressing Submit | Not applied. The jobwatch tab asks "Did you submit <title> at <company>? Yes / Not yet" (Yes is I applied). |

### The CSV

`/applied.csv` (Applied, Download CSV) has one row per applied job, oldest first, with these columns: `applied_at`, `company`,
`title`, `location`, `remote`, `role`, `level`, `domain`, `relevance`, `dream_company`, `source`, `posting_url`, `apply_url`,
`recorded_how` (confirmed, submit pressed or marked by you), `confirmation_text`, `posted`, `first_seen`, `outcome`, `notes`.
It is UTF-8 with a byte order mark so Excel reads it right, and a cell that starts with `=`, `+`, `-`, `@`, a tab or a line break
gets a leading apostrophe, so a job title can never run as a spreadsheet formula.

## How jobs are found

- **The market**: 22 applicant-tracking board readers (Greenhouse, Lever, Ashby, Workday, SmartRecruiters and more), 8 public
  job feeds, and a shipped registry of about 2,900 company boards, checked about every 15 minutes. Every source is a public
  endpoint that needs no login and no key; what is read from where is in [docs/SOURCES.md](docs/SOURCES.md).
- **Dream companies**: the careers pages you paste, each read every 5 minutes. A new link on a plain careers page is a new role.
- **Honest coverage**: the Jobs page says how many companies were really checked, how old the oldest check is and which ones
  failed, so a gap is visible instead of silent.
- The first check of a company stores its current jobs quietly; alerts start with the jobs that appear after that.

## How jobs are ranked

Every job that passes your hard filters (role, level, place) gets a relevance score from 0 to 100:

| Part | Points | How it scores |
|---|---|---|
| Role | 30 | your role families, related ones half, plus how close the title is to yours |
| Seniority | 20 | the title's level and the years asked against your years |
| Skills | 25 | your resume skills found in the job (your core stack words weigh more); a description not read yet counts as neutral |
| Location | 10 | your first city best, then your other cities, your country, remote when you allow it |
| Freshness | 10 | posted in the last 2 days best, falling to nothing at 30 days |
| Domain | 5 | the industries of your background |

A Dream company adds 8 points. jobwatch also ships a hand-researched list of public company signals (pay tier, engineering
reputation, rating, community view, each with its source links); your own choices always win over it: a Dream company is
boosted and a company you are not interested in is hidden. jobwatch never fetches LeetCode, Glassdoor or Reddit.

## Safety lines

- jobwatch never submits an application; you click Submit.
- It never bypasses or solves a CAPTCHA or a bot check, never logs in to a site, never creates an account and never stores a
  password for an employer's site.
- It never reads your mailbox, never ticks a legal attestation for you and never guesses legal, equal-opportunity, work
  authorisation or pay answers: those come only from the facts you gave, or wait for you.
- jobwatch's own HTTP client never fetches LinkedIn, Indeed, Naukri, Glassdoor, Instahyre, Wellfound or Cutshort. Search links
  to those boards open in your own browser.
- Requests are polite: one host gets at most one request every 0.2 seconds, and a site that answers "too many requests" is
  waited for as long as it asks (up to a limit) before jobwatch tries again.

## Optional extras

```
pip install truststore     # fixes HTTPS certificate errors on a work laptop
```

If certificate errors continue, `python run.py --insecure` turns off certificate checks for the read-only job feeds. Use it only
as a last resort.

## Commands

| Command | What it does |
|---|---|
| `python run.py --test-alert` | Test the sound and popup |
| `python run.py --once` | One check, print a summary (add `--market` for a full sweep) |
| `python run.py --setup-cli` | Answer the setup questions in the terminal |
| `python run.py --port N --no-browser` | Change the port or skip opening the page |
| `python run.py --new-profile` | Start over with an empty data folder (add `--keep-history` to keep the jobs you applied to, `--yes` to skip the question) |

Your data is in `~/.jobwatch` (override with `JOBWATCH_HOME`).

## Start over with a new profile

Close jobwatch first, then run `python run.py --new-profile` (Windows: `py run.py --new-profile`). After you answer `y`,
everything in your data folder moves to a new folder `old-profiles/<date-time>` in it: your profile, saved answers, job list,
applications, settings and logs. Nothing is deleted. jobwatch then starts empty with Setup, and the first check starts once you
save it. It no longer knows which jobs you applied to before, so use this for a different person or a really new start. To undo,
stop jobwatch, delete everything in your data folder except the `old-profiles` folder, then move everything from the
`old-profiles/<date-time>` folder back into the data folder.

If it is still you, run `python run.py --new-profile --keep-history` instead. Your profile, saved answers, the job list, the
settings and the logs move the same way, but the companies you marked not interested and every job you applied to stay, so the
Applied list keeps them. Connect the extension again afterwards. To undo, stop jobwatch, delete `jobwatch.db`, `jobwatch.db-wal`
and `jobwatch.db-shm` in your data folder, then move everything from the `old-profiles/<date-time>` folder back into the data
folder.

## Development

```
PYTHONPATH=src python -m unittest discover -s tests -t .   # the whole suite (set JOBWATCH_HOME to a temp dir to keep ~/.jobwatch untouched)
node --test tests/web/js                                   # page JavaScript helpers (needs Node; the unittest suite skips them without it)
python scripts/ui_preview.py --scenario full               # the UI on dummy data: full | empty | fresh; no checks, no network
python scripts/ui_shots.py --out DIR                       # screenshots of every page, light and dark (needs Chrome)
```

- `PYTHONPATH=src python scripts/coverage_audit.py --seed 11 --out audit.json --save-forms forms.json` measures, on live
  Greenhouse, Ashby and Lever postings, how many form fields jobwatch could fill and why the rest wait for you (read-only public
  reads, never a browser or a submit, fake profile only; `--from-forms forms.json` plans the saved forms again offline).

Headless Chrome enforces a minimum window width of about 500px, so use `--widths 500` for the phone layout.
The UI design and web structure are in [docs/UI_DESIGN.md](docs/UI_DESIGN.md), form filling in
[docs/AUTOFILL.md](docs/AUTOFILL.md), module contracts in [docs/CONTRACTS.md](docs/CONTRACTS.md).
