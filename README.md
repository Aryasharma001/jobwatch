# jobwatch

A local app that finds every software job on public job boards, scores each one against your profile, alerts you (sound and
popup) when a new one fits, and fills in applications in your own browser. No account needed. Its own requests go only to public
job boards (and, only if you add a key for the optional AI answers, to the AI provider you chose); on a site you turn on under
Settings, Signed-in sites, it works in its own browser window where you signed in yourself.

## Setup

Needs Python 3.9+. Nothing to install, no build step.

```
python run.py          # Windows: py run.py
```

Works from any folder. It opens http://127.0.0.1:8765. The first time, that is **Setup**, one page in four parts:

1. **Your browser**: jobwatch checks it can fill forms here. If not, Fix first says exactly what it would install (Playwright for
   Python, about 40 MB, and its Chromium, about 150 MB, only when there is no Chrome) and installs only after you press Install.
2. **Your resume**: choose the file (PDF or Word, under 700 KB) or type its path. jobwatch reads it on this computer and fills in
   what it found below for you to check.
3. **What you look for**: the roles, 3 to 8 stack words (Auto applies only to jobs that name one), your years and where you want
   to work.
4. **What forms ask**: name, email, phone, work authorisation, sponsorship, notice period, current and expected CTC, relocation,
   start date and on-site work, each with an example of how to write it. jobwatch never guesses these.

Then four places, in the menu: **Today** (what was sent, what needs you, what is ready for your Submit, today's top matches,
Pause, Switch to Auto, the daily limit), **Matches** (every strong and stretch job, best first, with the facts it was ranked on
and one tag: Auto apply, Needs N answers or Manual; Not for me, Not this company), **Applications** (five places an application
ends: Applied with proof, Sent with no confirmation seen, Waiting for you, Manual with Open, Copy answers and I applied
(recorded, never sent again), Failed with the reason) and **Settings** (mode, daily limit and Pause first; everything else
under Advanced). Every other page (Needs you, All
jobs, Companies, Last night, Before tonight, Search, Profile & answers, the full dashboard, How it works) is listed under
Settings, Advanced, Other pages; their addresses still work.

Leave it running. It checks your watchlist every 15 minutes and sweeps the wider market every 2 hours.

To leave it running overnight, follow the checklist in [docs/OVERNIGHT.md](docs/OVERNIGHT.md).

## Optional extras

```
pip install playwright     # lets jobwatch fill application forms (uses your Chrome)
pip install truststore     # fixes HTTPS certificate errors on a work laptop
```

If certificate errors continue, `python run.py --insecure` turns off certificate checks for the read-only job feeds. Use it only as a last resort.

## Commands

| Command | What it does |
|---|---|
| `python run.py --test-alert` | Test the sound and popup |
| `python run.py --once` | One check, print a summary (add `--market` for a full sweep) |
| `python run.py --setup-cli` | Answer the setup questions in the terminal |
| `python run.py --port N --no-browser` | Change the port or skip opening the browser |
| `python run.py --new-profile` | Start over with an empty data folder (add `--keep-history` to keep your sign-ins and the jobs you applied to, `--yes` to skip the question) |

Your data is in `~/.jobwatch` (override with `JOBWATCH_HOME`).

## Start over with a new profile

Close jobwatch first, then run `python run.py --new-profile` (Windows: `py run.py --new-profile`). After you answer `y`,
everything in your data folder moves to a new folder `old-profiles/<date-time>` in it: your profile, saved answers, job list and
applications, settings, logs, screenshots, site sign-ins and AI keys. Nothing is deleted. jobwatch then starts empty with the
first-run questions, and the first scan starts once you answer them. It no longer knows which jobs were applied to before, so
use this for a different person or a really new start. To undo, stop jobwatch, delete everything in your data folder except the
`old-profiles` folder, then move everything from the `old-profiles/<date-time>` folder back into the data folder.

If it is still you, run `python run.py --new-profile --keep-history` instead. Your profile, saved answers, the job list, the
settings and the logs move the same way, but these stay: your sign-ins in jobwatch's own site windows (turn each site on again
under Settings, Signed-in sites), the screenshots, your AI keys (`ai.json`), the companies you marked not interested, and every
job jobwatch sent or may have sent, or that you marked as applied, so it never applies to one of them twice. Pair the browser
extension again if you use it. To undo, stop jobwatch, delete `jobwatch.db`, `jobwatch.db-wal` and `jobwatch.db-shm` in your
data folder, then move everything from the `old-profiles/<date-time>` folder back into the data folder.

## AI answers (optional)

With AI answers on, jobwatch answers the questions forms ask that your own data does not, so fewer jobs wait in Needs you.
Your own data always answers first: your years with each skill (Profile, "What I can tell jobwatch once"), your saved
answers, and your About me, Why I am looking and Projects texts from Facts about me; "tell us about yourself" without an
About me gets a plain sentence built from your title, years, employer and skill years. Every other question that is not
sensitive (custom questions, technology questions in any wording, choices, short answers and essays) is answered by your AI
model, with a free key from Groq, Cloudflare Workers AI or OpenRouter (or a model on this computer through Ollama or LM
Studio), and its answers are used right away, in the same run, without asking you. The model gets the questions, the job's
title and company, your facts and own texts, and the text of your resume and of your LinkedIn profile (an optional PDF you
save from LinkedIn, under Profile, resume), with your name, contact details and private lines removed. jobwatch checks
every answer before it is used: a choice among the options, a quote from what was sent, no No about a technology your texts
name, no number or company your texts do not hold. Questions about work authorisation, visas, citizenship or where you
live, pay, demographics, criminal matters, identity numbers, consents, an employer you know, contact details and file
uploads are never sent: they wait for you. Add a key under Settings,
AI answers. How to get a free key, what is sent, the limits and how to remove AI answers:
[docs/AI_ANSWERS.md](docs/AI_ANSWERS.md).

## How applying works

- **A new profile starts in Review.** Switch to Auto is on Today, and Auto is refused until Setup is complete (it says what is
  missing). Pause (Today or Settings) stops applying at once; jobwatch keeps finding jobs, and Resume carries on.
- **Off:** alerts only.
- **Review:** it fills the form and stops. You read it and click Submit. On a signed-in site (below), LinkedIn included, it fills the first page only and presses nothing on the form, not even Next (on LinkedIn it presses only the Easy Apply button that opens the form); that site's window then stays open for 15 minutes for you to finish the form and press Submit there (its next job waits meanwhile), and a Submit the site confirms is recorded as submitted by you (unless that window went to another job of the site first).
- **Auto:** it also submits, but only when every required question is answered.
- **Which jobs to apply to automatically** (Profile): strong fits only, strong and stretch fits, or every software job that passes your location, level and role filters, best fit first. A job that breaks those filters is never applied to by itself; you can still apply to it yourself. An optional limit also skips postings older than the number of days you choose.
- Unanswered questions go to **Applications, Waiting for you** ("Answer 1, unlock N": the questions that unlock the most jobs
  first) and to **Needs you**. You answer once and it remembers. The count on Applications in the menu is the same number.
- **Your resume** (Profile) is read on this computer only. What jobwatch reads there is a suggestion you confirm under
  Settings, Resume suggestions; nothing from it fills a form by itself unless you tick "Use answers from my resume without
  asking me" there (off by default: a resume can be misread, for example a skill you only want to learn).
- **Facts about me** (Profile): the answers jobwatch never guesses, given once and used on every form where the form's wording
  fits: work authorisation (yes or no, the countries where you may work or would need sponsorship, your status country by
  country), pay (current and expected CTC written as 18 LPA or 1800000, expected pay in other currencies, the lowest yearly pay
  you accept), notice period (60 days, 8 weeks or 2 months; kept in days, and a form asking in weeks or months gets a whole
  number only), start date, relocation, on-site work, being over 18, whether you worked for an employer, and consent boxes. Left
  empty, that question waits for you on Needs you. Work authorisation, pay, age, employer, consent and demographic answers are
  never sent to an AI model; demographic questions only ever get "decline to self-identify".
- **Clear checks** (top of Needs you, and the Needs you card on the dashboard): one button opens the jobs that wait for you (a
  CAPTCHA, an emailed or SMS code, a box only you may tick, a question only you can answer) one after another in jobwatch's
  window, with every answer it knows filled in and the rest left for you. You do the check and press Submit on the site;
  jobwatch records the result and opens the next one. Skip closes a form without sending it, Stop opens nothing more. jobwatch
  never solves a check and never presses anything for you; a job whose Submit was already clicked opens only if you tick Apply
  again anyway, and if the form already went out when you skip or close it, it is recorded as sent without a confirmation, never
  tried again. On LinkedIn and signed-in sites a question is still answered on the job's card first.
  Greenhouse sometimes emails a security code before it takes an application: jobwatch records that as not sent,
  Clear checks opens the job again, presses Submit once so Greenhouse emails you a fresh code, and you type it
  and press Submit application. During the hours you are usually awake (Settings, Pacing) an application jobwatch
  sends by itself that hits the code step opens in a visible window (once per job and day), presses Submit for you
  and stays open for 15 minutes with a loud alert, one such window at a time. jobwatch never reads your mail or types
  the code.
- It never bypasses a CAPTCHA, emailed security code or login. You do that step.
- **Signed-in sites** (Settings, Signed-in sites): LinkedIn, Naukri, Indeed, Glassdoor, Instahyre, Wellfound, Cutshort and other sites without a form filler (a Workday or iCIMS employer, for example) are alert only until you turn the site on. Then jobwatch opens its own window for that site and you sign in there yourself; it never types or stores your password and never creates an account. In Auto mode, during your applying hours, it searches the seven boards for your roles (at most 4 runs a day per site, or press Search now on the site's row) and applies there to the jobs that pass your location, level and role filters, in every fit tier, one at a time, up to the site's own daily limit (20 a day for a board, 15 for LinkedIn, 10 for another site) and your daily limit. A security check pauses that site for 6 hours. On every signed-in site, LinkedIn included, its first application by itself is a test (no site's signed-in pages were seen in testing): when the site does not confirm it, jobwatch from then on fills there, keeps the window open for 15 minutes for you to finish each form, and leaves the last step to you, until you turn the site on again or, on a site other than LinkedIn, apply to one there yourself in its window. The first time Auto mode runs, jobwatch invites you once to each of the seven boards; any other site asks once jobs wait there (all Workday employers in one notification, all iCIMS employers in another). These sites' terms restrict automated use, so a site may limit your account; you carry that risk when you turn one on. See [docs/SESSIONS.md](docs/SESSIONS.md). The dashboard also gives you search links to open yourself.
- **LinkedIn Easy Apply** (Settings, LinkedIn: the same switch as LinkedIn's row under Signed-in sites) is off by default. When on, jobwatch opens the LinkedIn job links you add and, in Auto mode during your applying hours, your own LinkedIn job searches, in its own browser window where you signed in yourself, and fills Easy Apply. See [docs/LINKEDIN.md](docs/LINKEDIN.md).
- **Add leads** (Dashboard, Jobs): paste "Title at Company" lines or employer links from alert emails. jobwatch's own HTTP client never fetches LinkedIn, Indeed, Naukri or the other boards; a job link to a board you turned on under Signed-in sites is stored and opened in jobwatch's window for that site instead.
- **Applying hours** (Settings, Pacing): choose when jobwatch applies on its own, for example 22:00 to 07:00 so it works while you sleep, optionally only on some weekdays. The default is all day. Applications you start yourself from a job page are not held back, but jobs you answer in Needs you in Auto mode wait for these hours too.
- **Leaving it on overnight (Windows):** while Auto mode is applying, jobwatch keeps Windows awake and lets it sleep again when the work is done. The screen may still turn off. Closing the lid or pressing the power button still puts the laptop to sleep, so keep it plugged in with the lid open. It must also be awake when your applying hours begin. If the computer slept anyway, the event log says for how long.
- **Files over a long night:** jobwatch keeps a plain-text log in `logs/jobwatch.log` in your data folder (at most 6 files of 1 MB; no e-mail addresses, phone numbers or resume names). Screenshots of applications that went through or were filled are deleted after 3 days, and the screenshots folder is kept to about 500 MB, oldest first; screenshots of jobs that need you or were not confirmed are kept longest. Throwaway browser folders (`jobwatch-run-*` in the system temp folder) left behind are removed after an hour. `applications.csv` is rewritten at most every 5 seconds and once more when jobwatch stops.
- **Alerts:** at most 3 loud alerts (sound and popup) in 10 minutes; after that one summary every 15 minutes says how many more jobs need you. Every alert is still listed on the page, and Windows shows only one popup at a time. In Auto mode, while the applying hours you set are open, alerts make no sound and show no popup at all; they are still listed on the page.
- **Browser extension and Auto mode:** when jobwatch has its own browser (Playwright and Chrome), Auto mode applies in it, up to ten at once, even with the extension paired. The extension, which works one job at a time, gets the jobs you send it from a job page, Review mode's jobs, and Auto mode's jobs only when this computer has no browser for jobwatch.
- **Practice mode** (setting `rehearsal`, off by default): Auto mode reads, opens and fills every form as on a real night but never clicks Submit; on a signed-in site it fills the first page only and never presses Next, Continue or Submit. Each such job ends "Filled" with the note "Practice run: filled, nothing was sent", the daily limit is not used, and once you switch practice off those jobs are applied to for real. While it is on, LinkedIn jobs of Auto mode wait.
- **One copy at a time:** starting jobwatch again while it runs opens the running copy instead of starting a second one, so two copies never apply to the same jobs.
- **Vendor pause:** when five applications in a row fail on one applicant-tracking site (usually because the form changed), jobwatch pauses that site for 30 minutes, says so, and keeps going with the others. Then it tries one application to see if the site works again. A fault of jobwatch's own does not count against a site.
- Settings has pacing (pauses between applications, one application per company per cooldown) and web search options. No
  account, key or sign-up is needed for anything except the optional AI answers.

## Development

```
PYTHONPATH=src python -m unittest discover -s tests -t .   # the whole suite (set JOBWATCH_HOME to a temp dir to keep ~/.jobwatch untouched)
node --test tests/web/js                                   # client JS helpers (needs Node; the unittest suite skips them without it)
python scripts/ui_preview.py --scenario full               # the UI on dummy data: full | empty | fresh; no sweeps, no network
python scripts/ui_shots.py --out DIR                       # screenshots of every page, light and dark (needs Chrome)
```

- `PYTHONPATH=src python scripts/coverage_audit.py --seed 11 --out audit.json --save-forms forms.json` measures how many live
  Greenhouse, Ashby and Lever postings could be filled unattended and why the rest stop (read-only public reads, never a
  browser or a submit, fake profile only; `--from-forms forms.json` re-plans the saved forms offline; see docs/AUTOFILL.md).

Headless Chrome enforces a minimum window width of about 500px, so use `--widths 500` for the phone layout.
The UI design and web structure are described in `docs/UI_DESIGN.md`; module details are in `docs/CONTRACTS.md`.
