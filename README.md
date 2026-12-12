# jobwatch

A small app that runs on your own computer and takes the pain out of job hunting. It watches public job boards for new
software engineering openings, scores each one against what you told it, alerts you the moment something fits, and helps
fill in the application in your own browser. No account, no AI service, nothing leaves your machine except the public
requests it makes to job boards.

## Quick start (nothing to install)

You need Python 3.9 or newer.

```
python run.py
```

On Windows you can also use `py run.py`. It works from any folder. Your browser opens at `http://127.0.0.1:8765/`. The
first time, a short setup wizard asks about your role, experience, the kinds of jobs you want, where, and how much
jobwatch may do for you. Leave the window running; it checks on its own and alerts you.

Optional extras:

* Filling applications in a browser needs Playwright: `pip install playwright` (it uses your installed Edge or Chrome).
  Everything else works without it.
* On a work laptop where HTTPS is inspected and job boards fail with certificate errors, try `pip install truststore`
  first. As a last resort start with `python run.py --insecure` (see Safety).

Command line options: `--port N`, `--no-browser`, `--insecure`, `--once` (one check, print a summary; add `--market` for a
whole-market sweep), `--test-alert` (sound and popup test), `--setup-cli` (answer the setup questions in the terminal).
Your data lives in `~/.jobwatch` (override with the `JOBWATCH_HOME` environment variable).

## What each page does

* **Dashboard**: what jobwatch is doing right now (checking, waiting with a ticking countdown, or applying), how many
  new fitting jobs appeared today, and the alert feed. New strong matches make a sound in the browser tab (click anywhere
  once so the browser allows sound) and an operating system popup. Below are buttons that open LinkedIn, Naukri, Indeed,
  Wellfound, Cutshort and Instahyre searches built from your profile.
* **Jobs**: the whole market of software jobs, not just the ones that fit. By default you see strong and stretch fits;
  one click shows every software job. Filter by location, level, area, company, source, remote, posted date or text; sort by
  fit or newest. Each job shows why it fits (or does not) and has Open posting, Assisted apply (Greenhouse and Ashby jobs),
  Mark applied, Save and Dismiss.
* **Needs you**: applications that stopped because a required question has no answer yet. Answer inline, tick "remember
  this answer" so it is never asked again, or "skip" for a question that does not apply, then jobwatch retries.
* **Applications**: everything you applied for or started, with a CSV download.
* **Companies**: add a company by name or careers link to your personal watchlist (checked every few minutes), turn
  companies on or off, remove them, and switch the built-in market registry sweep on or off.
* **Profile & answers**: change what you are looking for, and the answers used on forms (name, contact, resume path with
  a check that the file exists, notice period, expected pay, and so on).
* **Settings**: check intervals, a test alert, the certificate switch, a network test and the recent event log.

## How checking works

* Your watchlist is checked every 15 minutes by default (a little random jitter). A slower sweep covers a registry of many
  companies plus public job feeds, every 2 hours by default.
* The first time a company is scanned, everything is stored quietly so you are not flooded. After that, each new strong
  match raises a loud alert and each new stretch match a soft one.
* Auto-apply has three modes. **Off**: alerts only. **Review**: jobwatch fills the form in your browser and stops; you read it
  and click Submit. **Auto**: jobwatch also submits, but only when every required question is answered, the site is
  supported, and your daily limit is not reached. Applications you start yourself from the Jobs page always stop for you to
  review.

## Safety model

* It never submits a form with an unanswered required question. Those jobs go to **Needs you** with a loud alert.
* It never tries to get past a CAPTCHA, an emailed security code or a login. It waits for you to do that step yourself.
* Demographic questions (gender, race, disability and similar) are answered only by choosing "decline to self-identify".
* LinkedIn, Naukri, Indeed, Wellfound, Cutshort and Instahyre are **alert only**. jobwatch never reads or logs into
  them; the dashboard just builds search links that you open yourself.
* The web page listens on `127.0.0.1` only, rejects requests with a foreign Host or Origin, and every change needs a
  per-run security token. Your answers and personal details are never written to the log. Your resume file is only checked
  for existence by the page; it is read only by the browser when you apply.
* `--insecure` / the Settings switch turns off HTTPS certificate checks for the read-only public job feeds. That removes
  protection against tampering on your network, so leave it off unless you need it.

## Windows notes

* Run with `python run.py` or `py run.py` from any folder. Alerts use beeps plus an always-on-top popup for strong matches.
* If a file path has quotes (Explorer's "Copy as path"), paste it as is; jobwatch strips the quotes.
* Certificate errors on a work laptop: `pip install truststore`, or Windows' own `curl.exe` is used automatically as a
  fallback.

## Development

Tests use only the standard library:

```
PYTHONPATH=src python -m unittest discover -s tests/web -t . -v
```

`docs/CONTRACTS.md` describes the modules and what each one owns.
