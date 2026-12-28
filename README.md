# jobwatch

A local app that finds every software job on public job boards, scores each one against your profile, alerts you (sound and popup) when a new one fits, and fills in applications in your own browser. No account, no AI service. It only makes public requests to job boards.

## Setup

Needs Python 3.9+. Nothing to install, no build step.

```
python run.py          # Windows: py run.py
```

Works from any folder. It opens http://127.0.0.1:8765. A landing page (`/welcome`, "How it works") explains the steps; a short wizard asks about your role, experience and where you have worked; then a guided first run (`/start`) shows the first market sweep and what to do next.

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

Your data is in `~/.jobwatch` (override with `JOBWATCH_HOME`).

## How applying works

- **Off:** alerts only.
- **Review:** it fills the form and stops. You read it and click Submit.
- **Auto:** it also submits, but only when every required question is answered.
- **Which jobs to apply to automatically** (Profile): strong fits only, strong and stretch fits, or every software job that passes your location, level and role filters, best fit first. A job that breaks those filters is never applied to by itself; you can still apply to it yourself. An optional limit also skips postings older than the number of days you choose.
- Unanswered questions go to **Needs you**. You answer once and it remembers.
- It never bypasses a CAPTCHA, emailed security code or login. You do that step.
- Naukri, Indeed and similar sites are alert-only, and so is LinkedIn unless you switch on LinkedIn Easy Apply. The dashboard gives you search links to open yourself.
- **LinkedIn Easy Apply** (Settings, LinkedIn) is off by default. When on, jobwatch opens only the LinkedIn job links you add, in its own browser window where you signed in yourself; it does not read search results. LinkedIn's terms restrict automation, so LinkedIn may limit your account. See [docs/LINKEDIN.md](docs/LINKEDIN.md).
- **Add leads** (Dashboard, Jobs): paste "Title at Company" lines or employer links from alert emails. LinkedIn, Indeed and Naukri pages are never fetched; with LinkedIn Easy Apply on, a LinkedIn job link you add is opened in jobwatch's LinkedIn window instead.
- **Applying hours** (Settings, Pacing): choose when jobwatch applies on its own, for example 22:00 to 07:00 so it works while you sleep, optionally only on some weekdays. The default is all day. Applications you start yourself from a job page are not held back, but jobs you answer in Needs you in Auto mode wait for these hours too.
- **Leaving it on overnight (Windows):** while Auto mode is applying, jobwatch keeps Windows awake and lets it sleep again when the work is done. The screen may still turn off. Closing the lid or pressing the power button still puts the laptop to sleep, so keep it plugged in with the lid open. It must also be awake when your applying hours begin. If the computer slept anyway, the event log says for how long.
- **Files over a long night:** jobwatch keeps a plain-text log in `logs/jobwatch.log` in your data folder (at most 6 files of 1 MB; no e-mail addresses, phone numbers or resume names). Screenshots of applications that went through or were filled are deleted after 3 days, and the screenshots folder is kept to about 500 MB, oldest first; screenshots of jobs that need you or were not confirmed are kept longest. Throwaway browser folders (`jobwatch-run-*` in the system temp folder) left behind are removed after an hour. `applications.csv` is rewritten at most every 5 seconds and once more when jobwatch stops.
- **Alerts:** at most 3 loud alerts (sound and popup) in 10 minutes; after that one summary every 15 minutes says how many more jobs need you. Every alert is still listed on the page, and Windows shows only one popup at a time. In Auto mode, while the applying hours you set are open, alerts make no sound and show no popup at all; they are still listed on the page.
- **Browser extension and Auto mode:** when jobwatch has its own browser (Playwright and Chrome), Auto mode applies in it, up to ten at once, even with the extension paired. The extension, which works one job at a time, gets the jobs you send it from a job page, Review mode's jobs, and Auto mode's jobs only when this computer has no browser for jobwatch.
- **Practice mode** (setting `rehearsal`, off by default): Auto mode reads, opens and fills every form as on a real night but never clicks Submit. Each such job ends "Filled" with the note "Practice run: filled, nothing was sent", the daily limit is not used, and once you switch practice off those jobs are applied to for real. While it is on, LinkedIn jobs of Auto mode wait.
- **One copy at a time:** starting jobwatch again while it runs opens the running copy instead of starting a second one, so two copies never apply to the same jobs.
- **Vendor pause:** when five applications in a row fail on one applicant-tracking site (usually because the form changed), jobwatch pauses that site for 30 minutes, says so, and keeps going with the others. Then it tries one application to see if the site works again. A fault of jobwatch's own does not count against a site.
- Settings has pacing (pauses between applications, one application per company per cooldown) and web search options. No account, API key or sign-up is needed anywhere.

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
