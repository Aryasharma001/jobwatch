# Leaving jobwatch running overnight

A checklist for the first night, and what to read in the morning. Everything here is something jobwatch really does today; where a
point could not be tried on a real Windows laptop yet, it says so.

## Before the first night

1. **Finish your profile.** Name, email, phone, a resume file, your location and level filters. Settings shows what is still missing.
2. **Choose Auto mode.** On your profile (or the Start page), choose "Auto" for how jobwatch applies. A new profile starts with
   applying Off, and in Review mode every form waits for you to check and submit it, so in either nothing goes out while you are away
   (the Tonight card then says so). Practice runs only in Auto mode.
3. **Install Playwright.** jobwatch's own browser windows need it: run `pip install playwright` once in the Python you start jobwatch
   with. It drives the Chrome you already have, so nothing else is downloaded. Without it every job stops as "no browser could start"
   or waits for you.
4. **Check your limits.** Settings, "Limits", says in one sentence each what will actually happen:
   applications per day (the default is 10), one application per company per 7 days, the applying hours, how many applications run at
   the same time (up to 10) and how many per site. Raise the daily number to what you want; the other limits are there so job sites
   are not hit in bursts.
5. **Set applying hours.** For example 22:00 to 07:00. Outside them jobwatch only looks for jobs and alerts you. Applications you start
   yourself from a job page are never held back. A night that crosses midnight counts as one day for the daily limit.
6. **Do one Practice run.** In Settings, Pacing, switch on "Practice run" (Auto mode only). jobwatch then reads, plans, opens and fills
   every form but never clicks Submit, and marks the job as filled for practice, not sent. On a signed-in site it fills the
   first page only and presses no form control at all, not even Next, so a multi-step form is not walked in practice. In the morning check that the fields it
   filled are right, then switch Practice off. Practice fills never count against your daily limit (in Auto or Review mode) or the
   company cooldown.
7. **Answer what blocks the most jobs.** "Before tonight" lists the unanswered questions ranked by how many jobs each one would free.
   You answer once and jobwatch remembers. It never guesses legal, equal-opportunity, work-authorisation, pay or essay answers, so those
   stay with you. On the same page you can tell it your years of experience per skill ("Python: 4; AWS: 3") and your fixed pay once.
8. **Signed-in sites (optional).** Settings, "Signed-in sites", has one row per site jobwatch cannot fill by itself: LinkedIn,
   Naukri, Indeed, Glassdoor, Instahyre, Wellfound, Cutshort, and any other site where jobs wait (a Workday or iCIMS employer,
   for example). Each is alert only until you turn it on.
   * **Turning a site on.** Press "Turn on" on its row (or "Sign in and let jobwatch apply" on the notification card). Its
     terms restrict automated use, so the site may limit or close your account: you carry that risk when you turn it on. Start
     with a low daily number in its row (the default is 20 a day for a board, 15 for LinkedIn, 10 for another site).
   * **Signing in yourself.** jobwatch opens its own window for the site. Sign in there yourself (a code or a CAPTCHA on the
     sign-in page is yours to answer), then press "I'm signed in". jobwatch never types or stores your password. The window
     keeps its own browser profile in your data folder, so the sign-in is meant to last; whether a site keeps you signed in
     across nights and restarts has not been tried yet.
   * **What jobwatch does there.** Only in Auto mode and inside your applying hours, it searches the seven boards for your
     roles in that window (at most 4 runs a day per site, 6 hours apart; "Search now" on the row starts one at once) and
     applies, one job at a time per site and on at most three sites at once besides LinkedIn, to the jobs that pass your
     location, level and role filters, in every fit tier. Submit is pressed only when every required question is answered.
     Your daily limit counts these applications too. On every signed-in site, LinkedIn included, the first application by
     itself is a test (no signed-in page of any site was seen in testing): when the site does not confirm it, jobwatch from
     then on fills there and leaves the last step to you, until you turn the site on again or, on a site other than
     LinkedIn, apply to one there yourself in its window.
     In Review mode it fills the first page only and presses nothing on the form (on LinkedIn only the Easy Apply button that
     opens it). Whenever a form is left to you, the site's window stays
     open for 15 minutes for you to finish it and press Submit there; that site's next job waits meanwhile, so a night of
     forms left to you on one site goes slowly. A security check stops that site at once and pauses it for 6 hours, also when
     it shows beside a code step; nothing is solved.
     A window found signed out holds that site's jobs and asks you to sign in again; once you signed in (or a pause ended),
     the jobs it had set aside for that go back in line by themselves.
   * **Being asked.** The first time Auto mode runs, jobwatch invites you once to each of the seven boards (a notification
     each). Any other site asks once three jobs wait there; all Workday employers share one notification, and so do all
     iCIMS employers.
   * **Workday and iCIMS employers.** jobwatch never creates an account. When such a site asks you to sign in or to create an
     account, press "Sign in" on its row and create the account yourself in jobwatch's window for it.
   * **Watch the first night.** No signed-in page of any of these sites was seen in testing, so the first night on each site
     is its test. In the morning, Last night lists each site's searches, sign-ins, security checks and pauses under "What
     happened overnight"; compare jobwatch's applications with the site's own list of your applications.
9. **Keep the laptop ready.**
   * Plug it in. In Windows power settings, set sleep to "Never" while plugged in and "Do nothing" when the lid closes.
   * While it is applying, jobwatch asks Windows not to sleep. That request cannot stop a closed lid or the power button, and it has
     not been tried on a real Windows laptop yet. jobwatch notes every minute that it is running, so the first night's "Last night"
     page says how long it was really running in the window ("jobwatch was running for 3 h 10 min of the 9 h window: the rest it
     was not running or the computer was asleep") and lists each sleep, also one that lasted past the end of the window.
   * jobwatch does not start by itself when you sign in to Windows. If Windows Update restarts the computer at night, the night ends
     there until you start jobwatch again; the morning report then shows the time it was not running.
   * Leave Chrome installed. jobwatch opens its own Chrome windows (hidden while it applies unattended); you can keep using your own.
   * Run one copy only. A second `python run.py` says that jobwatch is already running, shows the address, and stops.

## What jobwatch will do and not do while you sleep

* Applies by itself on Greenhouse, Ashby, Lever and Recruitee when every required answer is known, and on the sites you turned
  on under Signed-in sites (LinkedIn included), in its own window for each, where you signed in. Everything else is handed to you
  ("Fills the form, you submit") or is alert only. Settings, "Where jobwatch applies", lists each site and why.
* Stops on its own for a CAPTCHA, a login, an emailed code, an unanswered question, or a required field it could not fill. Those jobs
  wait under Needs you. It never solves a CAPTCHA or signs in.
* Pauses a site for 30 minutes after five applications in a row fail on it, says so, and goes on with the others.
* Stays quiet: during your applying hours alerts go to the in-app feed instead of sounds and popups, and a flood of stopped jobs becomes
  one summary alert.
* Reports "sent and confirmed by the site" only when jobwatch clicked Submit and the site showed a confirmation. If the form went away
  without one the result is "Sent but not confirmed"; check your email for those. A job you marked as applied yourself is counted as
  "marked as applied by you", never as confirmed by the site; an application jobwatch sent itself in a signed-in site's window
  counts as sent by jobwatch.

## In the morning

* **Last night** (Dashboard card and its own page): what was sent and confirmed, what you marked as applied, what was sent but not
  confirmed, what was filled for practice, what is waiting for you, errors by site, the jobs that could not run because no browser
  could start, how long jobwatch was running in the window, what happened to the computer (sleep, restart, a site paused, a
  stall) and on the signed-in sites (searches, sign-ins, a window found signed out, security checks, a site that was offline or
  an application stopped before Submit: nothing was sent there and it is not counted as failed). The 08:00 summary alert counts the last 24 hours the same way.
* **Needs you**: answer the top questions first; each answer frees every job that asked it. A job that waits because a site's window was signed out shows that site's Sign in button, and in Auto mode goes out by itself once you signed in; one that waits for a security check says when the site's pause ends.
* **Applications**: every application with its record; mark replies and interviews so "What gets replies" can learn from them.
* If something looks wrong: Settings, "Copy diagnostics" gives a text bundle with no answers, emails or phone numbers in it.
  The log file is `logs/jobwatch.log` inside your jobwatch data folder (`~/.jobwatch` unless you set `JOBWATCH_HOME`).

## Honest expectations

Volume alone buys little, and employers and job sites are adding checks against bulk applications. On a sample of live
India-located software postings with a complete profile, a little under a third could be filled with nothing left for a person on
the first night (33 of 108, 31%, measured 2026-12-28 after the iteration 3 safety fixes; 37 of 108 before them, where some answers
were wrong or guesses); that share grows as you answer questions. How many applications go out in a night depends on
three things you control: the daily limit, your applying hours and how many questions you have answered. With one application per
company every 7 days, a night reaches at most one application per company. The "Tonight" card on the Dashboard gives jobwatch's own
estimate, the signed-in sites' lanes included, and names the one limit that binds it; once 20 tries were measured it also says how many will likely go out by themselves
and how many will stop on a question and need you.
