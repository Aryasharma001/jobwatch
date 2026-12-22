# LinkedIn Easy Apply (opt-in)

Off by default. When on, jobwatch opens only the LinkedIn job links you add, in its own browser window where you signed in
yourself; it does not read search results. Code: `src/jobwatch/apply/linkedin.py` (one page) and `src/jobwatch/linkedinlane.py`
(the lane). Tests: `tests/apply/test_linkedin.py` and `tests/web/test_linkedin_lane.py`, against the scripted fake page in
`tests/apply/linkedin_fakes.py`.

**Nothing here has been run against the real LinkedIn site.** Every selector and every piece of page wording below is UNVERIFIED:
it was taken from public open-source projects or assumed, and the tests check jobwatch's logic against a fake page built from
the same assumptions. The first real runs must be watched by the person, in Review mode.

## Settings (Settings, LinkedIn)

| Setting | Default | Meaning |
|---|---|---|
| `linkedin_apply` | 0 (off) | Off: LinkedIn stays alert only, exactly as before (links are explained, never fetched or opened). On: pasted LinkedIn job links are stored and applied to in the LinkedIn lane. |
| `linkedin_max_per_day` | 15 (0-50) | LinkedIn applications per day (filled, submitted or maybe submitted). The global daily cap counts them too. 0 holds every LinkedIn job until it is raised (the hold says so). |
| `linkedin_paused_until` | 0 | Set by jobwatch for 6 hours after LinkedIn shows any security check. |

The section shows this warning: LinkedIn's terms restrict automation, so LinkedIn may limit the account. **Sign in to LinkedIn**
opens jobwatch's LinkedIn window on LinkedIn's sign-in page (`https://www.linkedin.com/login`); the person signs in there
and nothing on that page is automated. It is refused while LinkedIn applying is off, while a LinkedIn job's window is open, and while an abandoned run (below) is
still alive (not while jobs only wait, during a security-check pause, the daily cap or the gap between applications); no job
starts while the sign-in window is open, a job whose gap ends then waits for it. Switching LinkedIn applying off records every
waiting LinkedIn job as SKIPPED ("LinkedIn applying is off") at once. The
window uses its own profile, `<JOBWATCH_HOME>/linkedin-browser` (`paths.linkedin_profile_dir`), because browsers since Chrome 136
do not let automation drive the everyday profile. jobwatch never types a password, never reads cookies, tokens or credentials,
and never reads a mailbox.

## What happens

1. **Links.** Add leads takes `https://www.linkedin.com/jobs/view/<id>/` (with or without a title slug, any `*.linkedin.com`
   host) and LinkedIn job pages carrying `currentJobId=<id>`. Stored as `https://www.linkedin.com/jobs/view/<id>/`, source
   `linkedin`; title and company come from the slug (`<title>-at-<company>-<id>`), else "LinkedIn job <id>" and no company.
   Refused in plain words: search and list pages, profiles, feed, messages, company pages, `lnkd.in` short links, http, other
   ports, user names in the address, look-alike hosts (`linkedin.com.evil.example`), backslashes and control characters. Nothing
   is fetched when a link is added. Pasted search-result text (Discover) does not take LinkedIn links.
2. **Lane.** One thread, one window, one job at a time, first come first served (`LinkedInLane.submit(priority=True)` puts a
   job first). The unattended and assist lanes of the apply queue hand LinkedIn jobs to it (`ApplyWorker._do`) and never wait
   for it. As in the apply queue, Submit is pressed only for a job sent with `auto_submit` (jobwatch's own Auto-mode jobs; a job
   jobwatch sends in Review mode, or one you start yourself without it, is filled and waits), and the fit and company rules
   below apply only to jobs jobwatch queued itself (`origin="auto"`). Each job runs in its own thread under the apply queue's
   time limit (`apply_job_timeout_s`); while a filled form only waits for the person the limit becomes the wait
   (`HUMAN_WAIT_S`) plus a minute. A job that does not end within 30 s of being told to stop is abandoned: it is recorded as
   ERROR (a job whose Submit was clicked keeps UNCONFIRMED), and as long as its thread is still alive no LinkedIn window opens
   at all, including the sign-in window, and that job cannot be queued again (shown as the hold reason), since the hung
   browser may still own the profile. The hold ends when that thread ends (restarting jobwatch ends it). What the abandoned
   run reports later is ignored, except a late Submit click, which is still recorded as UNCONFIRMED. A job whose latest row is
   SUBMITTED or UNCONFIRMED is never queued again in this lane. Switching LinkedIn applying off stops a running job before
   Submit; stopping jobwatch, or cancelling the job waiting out the gap, ends the gap at once (the next job waits out the rest);
   the caps are checked again after the gap, before the window opens. A job cancelled, marked not interested or switched off
   while its run ends is not handed to an employer's form.
3. **First open.** The page is read (title, company, location, description), stored, the job re-scored and re-checked: below a
   strong fit or `auto_min_score`, company rules (not interested, cooldown) or the same opening applied to elsewhere (the same company,
   suffixes dropped, and title, in any location wording) means SKIPPED; a closed posting is SKIPPED and leaves the lists; "already applied" is SKIPPED. Closed and already applied are read
   from the job's top card only, never from the description. The answers are resolved for the job as the page shows it (its
   title, company and location), not the placeholder stored from the link. When neither the link nor the page gives a company,
   a job jobwatch would submit itself is parked before Easy Apply is pressed ("could not read the company"); in Review mode
   the person decides.
4. **Signed out** (sign-in or authwall address, a password field, a "Sign in" button, or sign-in wording in the title, headings
   or alerts; never a heading that holds the job's own title): NEEDS_HUMAN "Sign in to LinkedIn in jobwatch's window (Settings, LinkedIn, Sign in to LinkedIn), then press Try
   again".
5. **Security check** (CAPTCHA, checkpoint address, security check, verification code, unusual activity, restricted account, too
   many requests), read from the address and from short (at most 120 characters) page titles, headings and alert regions
   that do not hold the job's own title (never the job description, and a job called "Security Verification Engineer" is
   not a check): NEEDS_HUMAN, the window closes and the whole lane pauses for 6 hours. Nothing is solved or
   bypassed; no stealth, no webdriver or user-agent changes, no simulated human input.
6. **Easy Apply only.** The Easy Apply and Apply buttons are looked up only in the job's top card (`job.top`), so a link to
   another job elsewhere on the page is never pressed; no top card found means no button is pressed (NEEDS_HUMAN). After
   Easy Apply is pressed the address must still be the pasted job (`/jobs/view/<id>` or `currentJobId=<id>` with exactly that
   id), else the run stops. Without an Easy Apply button, an
   external Apply is followed only when it is a link whose address
   (LinkedIn's `/redir/` unwrapped) is a form vendor jobwatch fills (`forms.APPLY_SOURCES`, https, one posting); it is never
   clicked, so a button that does not show its address is left for the person. The address is stored as the LinkedIn job's apply
   address, the posting is added as its own job and sent to the apply queue with the LinkedIn job's own origin and Submit
   choice, and the LinkedIn job is SKIPPED with a note naming it. Never when that posting already has a submitted, maybe
   submitted or filled application anywhere in its history, was applied to by hand or marked not interested, or when a job of
   the same company (Inc, Corp, Ltd, LLC and similar dropped) and title, in any location, was: then the LinkedIn job is SKIPPED
   "already applied to this opening on <board>" and the other job is left as it is. Nothing is sent either while that posting
   waits for or is filled by the browser extension, runs in an apply lane, or its latest row is still in progress (queued,
   waiting in Needs you, filled): SKIPPED with a note naming it. The posting must also look like the same job (same company
   with suffixes dropped, one title holding the other as whole words), else the LinkedIn job is NEEDS_HUMAN with the link. Any other site:
   NEEDS_HUMAN with the link.
7. **Steps** (at most 12). Each step: untick "Follow <company>", read the step's questions, answer every one with the same
   resolver as every other form (`resolver.build_plan`; legal, EEO, work authorisation, pay, consent and attestation questions
   follow its rules and are never guessed), upload the resume only when a file is asked and `resume_path` is set, read each value
   back, then press Next, Review or Submit by role and name. A question is required when the page marks it so in any way
   (required attribute, `aria-required`, a trailing `*`, "(required)" or a "- required" style marker after punctuation; a word
   that belongs to the question, as in "Is visa sponsorship required", is kept and does not make it required); a required
   field still blank after filling (a select left on "Select an option", "Choose", "Please select...", "Select..." or "--" counts as blank) stops the run
   (discard, Needs you), never Submit. Values LinkedIn prefilled in optional fields (for example from the LinkedIn profile)
   are left as they are and sent with the application; prefilled required fields are answered by the resolver like any other.
   Only a dialog that is the application (the Easy Apply class, "Apply to <this job's company>", or the Contact info or Review
   your application landmarks in it) is filled; any other dialog, even one with a Continue button and words like "apply to
   jobs faster" or "50%", is never clicked. A required
   question nobody can answer: nothing is submitted, the
   dialog is closed and LinkedIn's Discard is confirmed, the job is NEEDS_HUMAN `missing: <label>; <label> [<categories>]` and
   the questions are recorded (kind and options) for Needs you, so answering them sends the job again. A step that does not
   move on, an unknown dialog or no recognisable button: NEEDS_HUMAN, discarded. Every exit with an application started
   closes what shows and confirms Discard, except a security check (nothing more is touched there) and Review mode's wait for
   the person (below).
8. **Submit.** With `auto_submit`, Submit is pressed only when every required field was answered and filled. Success is read
   only after that click, only once the filled Easy Apply dialog's step buttons are gone (a sentence inside the still open
   form never counts), and only from a dialog, alert or toast region (`confirmation`), never from the page body or the
   description; no confirmation there means UNCONFIRMED, and any failure after the click is UNCONFIRMED (maybe sent, never
   retried). Otherwise (Review) the person presses Submit in that window: SUBMITTED only when the filled dialog has gone AND a
   confirmation shows in such a region; the dialog gone without one is UNCONFIRMED; still open when the wait ends is FILLED,
   and the window then closes without sending it (the note says jobwatch sent nothing: check My jobs on LinkedIn, then apply
   again or apply yourself). The filled form is never discarded: not when the wait ends and not when jobwatch stops while
   waiting (FILLED, "jobwatch was stopped while it waited for you"); what LinkedIn keeps of the draft is up to LinkedIn.
9. **Pacing.** A random 60-180 s gap only after a real Submit click; the LinkedIn daily cap (every LinkedIn job with a
   filled, submitted or maybe submitted row today counts once, whatever its latest row says now) and the global daily cap hold
   jobs as QUEUED; never headless.

## Landmarks (`apply.linkedin.LOCATORS`), all UNVERIFIED

Sources, all public open-source LinkedIn Easy Apply bots on GitHub, read on 2026-12-20 (their code, not the live site):
**[A]** the "LinkedIn-Easy-Apply-Bot" project, file `linkedineasyapply.py`;
**[B]** the "Auto_job_applier_linkedIn" project, file `runAiBot.py`;
**[C]** the "EasyApplyJobsBot" project, file `linkedin.py`.
"Assumed" means no source shows it.

| Key | What jobwatch looks for | Source |
|---|---|---|
| `easy_apply` | button or link named "Easy Apply", inside the job's top card only | [B] [C] aria-label "Easy Apply"; [A] class `jobs-apply-button` |
| `external_apply` | link or button named "Apply", "Apply on ..." or "Apply to ..." (only its href is read) | [B] (it detects an external Apply by the new window a click opens; jobwatch never clicks it); wording assumed |
| `dialog` | `[role="dialog"]`, `.jobs-easy-apply-modal`, `.artdeco-modal` | [B] `jobs-easy-apply-modal`; [A] `artdeco-modal__dismiss`; role assumed |
| `easy_apply_dialog` | `.jobs-easy-apply-modal`, `.jobs-easy-apply-content` | [B]; [A] `jobs-easy-apply-content` |
| `submit` | button "Submit" or "Submit application" | [B] [C] aria-label "Submit application" |
| `review` | button "Review" or "Review your application" | [B] [C] aria-label "Review your application" |
| `next` | button "Next", "Continue" or "Continue to next step" | [B] [C] aria-label "Continue to next step" |
| `dismiss` | button "Dismiss" or "Close" | [B] `data-test-modal-close-btn`; name assumed |
| `dismiss_css` | `[data-test-modal-close-btn]`, `.artdeco-modal__dismiss` | [B]; [A] |
| `discard` | button "Discard" | [B] text "Discard" |
| `discard_css` | `[data-control-name="discard_application_confirm_btn"]` | [B]; [A] uses `artdeco-modal__confirm-dialog-btn` |
| `follow` | `#follow-company-checkbox` | [B] [C] `follow-company-checkbox` |
| `follow_label` | label "Follow ... to stay up to date" (a follow box found by its wording) | [A] XPath "to stay up to date with their page." |
| `errors` | `.artdeco-inline-feedback--error`, `.artdeco-inline-feedback__message` | [B] `artdeco-inline-feedback__message`; [A] wording "Please enter a valid answer", "File is required" |
| `password` | `input[type="password"]` (a sign-in form) | assumed |
| `sign_in` | link or button named "Sign in" (only signed-out pages show one) | assumed |
| `notice` | `h1`, `h2`, `[role="alert"]`, `[role="alertdialog"]`, dialog headings: where security checks and sign-in prompts are read, with the page title | assumed |
| `confirmation` | `[role="alertdialog"]`, `[role="alert"]`, `[role="status"]`, `[role="dialog"]`, `.artdeco-modal`, `.artdeco-toast-item`, `.artdeco-toasts`: the only places "application sent" is read | [A] `artdeco-modal`; the rest assumed |
| `question_boxes` | `[data-test-form-element]`, `.jobs-easy-apply-form-element`, `.fb-dash-form-element`, `.jobs-easy-apply-form-section__grouping` | [B] `data-test-form-element`; [A] `jobs-easy-apply-form-element`; the rest assumed |
| `question_titles` | `label`, `legend`, `.fb-form-element-label`, `[data-test-form-builder-radio-button-form-component__title]`, `.fb-dash-form-element__label` | [A] `fb-form-element-label`; [B] the radio title attribute and `label[for]`; the last assumed |
| `job` | title, company, location and description: `.job-details-jobs-unified-top-card__*`, `.jobs-unified-top-card__*`, `.top-card-layout__title`, `.topcard__*`, `#job-details`, `.jobs-description__content`, `.jobs-box__html-content`, `.description__text`, then `h1`; `top`, the top card where closed and already applied are read | [B] `jobs-box__html-content`, `jobs-company__box`; the rest assumed |

Form controls are read generically (inputs, selects, textareas, radio and checkbox groups by name, labels by `for`, `legend`
or the box title), in the spirit of [A] (`fb-radio`, `fb-single-line-text__input`, `fb-textarea`, `fb-dropdown__select`,
`input[name='file']`) and [B] (`fieldset[data-test-form-builder-radio-button-form-component="true"]`), so a renamed class alone
does not stop it.

## Page wording (all assumed unless a source is named)

| Pattern | Used for |
|---|---|
| `SIGNED_OUT_URL_RE`: `/login`, `/uas/login`, `/authwall`, `/signup`, `/reg/join`, `/start/join` | signed out |
| `SIGNED_OUT_RE`: "Sign in to view/see/apply", "Join now to see", "New to LinkedIn?" ... | signed out |
| `CHALLENGE_URL_RE`: `/checkpoint` | security check ([A] `/checkpoint/challenge/`) |
| `CHALLENGE_RE`: "security check" ([A]), "Let's do a quick security check", "unusual activity", "verification code", "verify your identity", restricted account, "too many requests" | security check |
| `CLOSED_RE`: "No longer accepting applications" ... | closed |
| `APPLIED_RE`: "Applied 3 days ago", "You applied on ..." | already applied |
| `SENT_RE`: "Your application was sent", "Application submitted", "You've applied" (and the generic confirmation wording of the other forms), read only in the `confirmation` regions | success. None of [A] [B] [C] checks a confirmation (they look for a "Done" button or nothing), so this is the least certain assumption: if LinkedIn words it differently the result is UNCONFIRMED. A false SUBMITTED needs this wording inside a dialog, alert or toast after the click, which the tests cannot rule out on the real site |
| `EASY_DIALOG_RE`: "Contact info", "Review your application"; or "Apply to <this job's company>" | a dialog that is the application |
| `STEP_ERROR_RE`: "Please enter a valid ...", "File is required", "This field is required" ... | a step that did not move on ([A]) |

## What only the fakes verify

The fake page answers `get_by_role`, `locator` and `evaluate` the way the code asks; it does not run the questions script
(`_QUESTIONS_JS`) or the job script (`_JOB_JS`) in a browser, so those two scripts, every selector, the dialog structure, the
order of steps, LinkedIn's Discard prompt, the external Apply redirect format (`/redir/redirect?url=`) and the confirmation
wording are untested against LinkedIn. What the tests do prove (the fake page puts the job description in the body, as
LinkedIn does, so the tests show description words never stop, close, pause or confirm anything): links are parsed and refused as described, nothing opens while
the setting is off, a sign-in page and every security check stop before anything is filled, an unanswerable question discards
and reaches Needs you with its kind and options, answers finish the job, the step limit and unknown pages stop safely, failures
after the Submit click are UNCONFIRMED, the gap follows only a real Submit, the caps hold jobs, and the lane never blocks the
apply queue's lanes or waits for them.
