# Jobwatch Helper (browser extension)

A Manifest V3 extension for Google Chrome and Microsoft Edge (version 120 or later). It takes application jobs from the Jobwatch app running on this computer, fills the employer's form in a tab, and stops for anything that needs you. The same folder loads unchanged in both browsers. Firefox is not supported.

## Load it

**Chrome:** open `chrome://extensions`, turn on **Developer mode**, click **Load unpacked**, choose this `extension` folder.

**Edge:** open `edge://extensions`, turn on **Developer mode**, click **Load unpacked**, choose this `extension` folder.

Pin the toolbar icon so the popup is one click away.

### Keep the extension id stable (optional)

An unpacked extension gets an id derived from its folder path, so moving the folder changes the id. To pin it, add a `key` to `manifest.json` that you generate yourself (none ships with the package):

```sh
openssl genrsa 2048 | openssl pkcs8 -topk8 -nocrypt -out jobwatch-helper.pem
openssl rsa -in jobwatch-helper.pem -pubout -outform DER | openssl base64 -A
```

Put the printed value in `manifest.json` as `"key": "<value>"`, keep the `.pem` file private and out of the repository, and reload the extension. The id shown on the extensions page then stays the same on every machine that uses that key.

## Pair it

1. Start Jobwatch so it listens on `http://127.0.0.1:8765`.
2. In Jobwatch, open the browser helper settings and create a pairing code.
3. Click the toolbar icon, type the code, click **Pair**. The popup shows *Waiting for the next job*.

### What pairing does

Once paired, and while **Routing** is on in Jobwatch (Settings, Browser extension, on by default), the jobs Jobwatch applies to by itself go to this extension instead of the browser it starts on the computer. You do not have to press **Send to extension** for them; that button still works for any job you want to hand over yourself. In Review mode the extension fills the form and stops (it never submits); in Auto mode it submits only when Jobwatch allows it and every check passes, as described below. A job the helper set aside for a site access click and runs again after you click **Allow** is filled and left in Needs you for you to submit.

* **Heartbeat.** The 30 second ping carries what the helper is doing: `GET /api/ext/ping?phase=idle|permission|running|paused&host=<site>&job=<id>`. `host` is the plain DNS name of the job's site and `job` the job number; nothing else is sent. It also runs in the middle of a task. Jobwatch shows the state on the Applications, Needs you and Dashboard pages and in Settings.
* **Fallback.** If Jobwatch has heard nothing from the helper for 5 minutes (the browser is closed, the computer slept), its waiting jobs go back to the browser Jobwatch starts itself, or to Needs you with the note *the browser extension has not responded: open your browser* when this computer has none. A job you sent yourself stays queued. Jobwatch gives the helper 5 minutes to show up after Jobwatch itself starts.
* **A claimed job** is held for 2 minutes and renewed by every ping that names it. If the browser is closed mid task, the job is offered again after the 2 minutes.
* **Site access from install.** The application pages of the vendors Jobwatch applies to by itself (Ashby, Greenhouse, Lever, Recruitee and Workable) are allowed when you load the helper, so their jobs start without any click. The browser shows that list once, at install, or asks again after an update that adds a site.
* **What still needs a human click.** A job on any other site (an employer's own careers domain, for example) cannot start until you click **Allow** or **Allow all job sites**, in the popup or in the side panel. The helper does not wait for that click: it hands the job to Jobwatch's Needs you list with the note *Needs site access for <site>: click Allow in the helper's popup or side panel to run it again, or press Send to extension on the job* and goes on with the next job, and Jobwatch's pages name the site until it is allowed. After you click **Allow** it runs the set-aside jobs for that site again (the list survives a browser restart and keeps the newest 50); they are filled and left in Needs you for you to submit. Until the helper works on that site again, or for 24 hours, Jobwatch sends its new jobs for that site to the browser it starts itself when this computer has one; when it has none they still go to the helper, which sets them aside the same way, so the Allow click runs them too. The browser's own prompt cannot be answered by the helper or by Jobwatch.
* **Paused or stuck.** While you have **Pause** on, or the helper has waited 3 minutes for a site access click, Jobwatch sends its waiting and new jobs to the browser it starts itself (or to Needs you when this computer has none) instead of holding them for the helper.

### Site access

**Allow** (popup and side panel) asks the browser for access to that one site only, from your click only. **Allow all job sites** asks once for `https://*/*`, so no further per site prompts appear; the popup and side panel offer it from the first run, after pairing, until it is granted. It lets the helper read and fill any https page it opens for a job; it still never acts on the deny list below, never adds anything to a page and talks only to Jobwatch on `127.0.0.1:8765`. Remove it any time on the browser's extensions page under *Site access*.

The token Jobwatch returns is kept in `chrome.storage.local` and only the service worker reads it. At start the worker sets that area to `TRUSTED_CONTEXTS` (`chrome.storage.local.setAccessLevel`, Chrome 102+), so content scripts cannot read it. **Unpair** in the popup forgets it; a 401 from Jobwatch also unpairs.

## What it does

* Every 30 seconds (a `chrome.alarms` alarm) the service worker tells Jobwatch it is alive (the ping above) and asks for the next job, holding the request open for at most 20 seconds.
* For a job on a site you have not allowed yet, the popup and the side panel show **Allow** for that site. Access is requested per site, only from your click.
* It opens the job in a background tab, reads the form fields (labels, hints, options, whether they are required), and asks Jobwatch what to put in each one. Jobwatch decides every answer, including anything sensitive such as equal opportunity questions, consent and work authorisation.
* It types values the way a person would (real input, change and blur events), attaches your resume when Jobwatch says so, then reads every field back. A field whose value did not stick is reported as not filled.
* It submits only when Jobwatch allowed it, every required field is filled, every value stuck, and no CAPTCHA or emailed code is on the page. After submitting it waits for a confirmation page or message and reports whether it saw one.
* On a posting page without a form it clicks the page's one Apply button (or the link to that posting's own apply page) once and reads the page again; an Apply link to another site or a new tab, an Apply button that moves the tab to another site (never followed: the job goes to Needs you naming where it led), a sign-in wall and a closed posting are reported to you instead.
* Otherwise it stops and reports *Needs you* with the list of fields to finish. The popup and the side panel show what happened.
* Only allowlisted plain questions are learned from your typing or reused on similar wording: links, your name, current employer and title, location and time zone, notice period and start date, relocation, remote and travel preferences, how you heard about the job, languages, holding a driving licence, education, total experience, contact preference, employment type, and experience with a tool or skill (the full table is in docs/AUTOFILL.md). The whole question must be one of these: a question that also asks something else ("Your age and current city", "Are you willing to relocate, and are you married?"), has words of its own, or asks for a licence, passport or ID number is never learned or reused. Experience questions count only when they name a known tool or skill ("Have you used Kubernetes?", never "Have you used cocaine?"). Every other answer is remembered only when you save it yourself on the Needs you page, and then only for that exact, whole wording (an answer saved for "Age" never fills "Expected wage"). A follow-up such as "If yes, please explain" or "Other (please specify)" is never remembered: its answer is for that one job.
* After it hands a form back to you, it notes your answers to the fields you changed yourself (only your own typing and choices, never its own writes and never a value the site or an autofill put into a field, even one you clicked into; never a password, file or hidden field). A choice you make by mouse in a custom list or button group counts when you clicked inside it and its value then differs from what it held when the form was handed back. When you press Submit it sends them to Jobwatch. A field you finished (you left it or picked a choice) is also kept as a draft and sent when you leave the page or close the tab; text you were still typing when you left is never sent. An answer to a plain question becomes a remembered answer at once (listed under Profile, Remembered answers, where you can remove it); one that would change an answer Jobwatch already remembers waits under **Learned from your answers** on the Needs you page for your approval. Questions about demographics, work authorisation, pay, consent, legal history, pending charges, attestations and signatures (including typing your name to sign), health conditions, public officials, military service, union membership, conflicts of interest, garden leave, security clearance, the employer, essays, self-ratings and identity numbers are never learned, and a learned answer is reused only for the same question in the same or equivalent words. Each tab handed back keeps its own slot (the newest 10) for 30 minutes, so a second hand-off never takes over the first one's.
* **Send this results page to Jobwatch** (popup): after you click it on a search results page, it reads the title, link and snippet of the results you can see on that page, shows you the count, and sends them only when you click **Send**. It never runs on its own and never opens further pages of results.

## What it never does

* It never adds anything to the employer's page: no buttons, banners or overlays. Status lives in the popup and side panel.
* It never clicks in or near a CAPTCHA, never solves one, and never enters an emailed or texted code.
* It never fills hidden trap fields (honeypots), never overwrites something you typed, and never makes up an answer.
* It never reads or types into password fields, and never sends a form that asks for a password (that would create an account). A sign-in page goes to Needs you.
* It never picks the first of several suggestions: a location it cannot narrow to one place by city, region and country (after typing "City, Region" too), or whose suggestions name another country's state, province, country or code, goes to Needs you with the suggestions it saw. When your profile has a region, even a single suggestion is taken only when it names your region or country. A location pick remembered from an earlier run on the same site is used only by Jobwatch's own browser: the extension does not use those picks and does not remember the suggestions it picks.
* It never acts on the job boards in the deny list (`src/shared/denylist.js`), on any of their subdomains or country domains.
* It never loads code from anywhere. All logic ships in this folder; Jobwatch sends data only.
* It never talks to any server other than Jobwatch on `127.0.0.1:8765`, and only the service worker makes those requests.

## Permissions

| Permission | Why |
| --- | --- |
| `http://127.0.0.1:8765/*` | Talk to the Jobwatch app on this computer. The only server the extension ever sends a request to. |
| `https://*.ashbyhq.com/*`, `https://*.greenhouse.io/*`, `https://*.lever.co/*`, `https://*.recruitee.com/*`, `https://*.workable.com/*` | Read and fill the application forms of the vendors Jobwatch applies to by itself, without a click per site. The list is the one Jobwatch derives from its own site table (`sites.extension_host_patterns`); a test keeps them equal. |
| `https://*/*` (optional) | Granted one site at a time when you click **Allow**, or all at once with **Allow all job sites**, so the helper can read and fill any other site's application form. |
| `scripting` | Inject the form helper into the job tab (and its form iframes) after access is granted. |
| `webNavigation` | Know when the job tab or its iframes finish loading, and list frames to find embedded forms. |
| `activeTab` | Read the search results tab you are looking at, only after you click the helper's button. |
| `storage` | Keep the pairing (local) and the current task state (session) so a restarted service worker resumes. |
| `alarms` | Wake every 30 seconds to ask for the next job. |
| `sidePanel` | Show the detailed status panel. |

## Layout

* `src/background/` service worker: `server.js` (Jobwatch client), `tasks.js` (task state machine in `chrome.storage.session`), `injector.js` (permissions and injection), `index.js` (listeners).
* `src/content/` and `src/shared/` form helper: classic scripts that `executeScript` injects in the order of `CONTENT_FILES` (`injector.js`). Each adds its part to one namespace in the content script's isolated world and `index.js` boots it. Nothing is web accessible, so a page cannot probe for the helper.
* `src/shared/` browser independent logic (labels, field records, deny list, CAPTCHA and confirmation detection, base64 chunks, messages, results page reading).
* `src/ui/` popup and side panel (`allow.js` holds the one place that calls `chrome.permissions.request`, from the two Allow buttons).

## Tests

From the repository root: `node --test tests/extension` (no packages needed). The Python suite runs them too through `tests/web/test_js.py`.

## Manual smoke test

1. Load the folder in Chrome (and again in Edge). The extensions page shows no errors; **Inspect views: service worker** shows no errors in its console.
2. Open the popup: it says *Not paired*. Pair with a code from Jobwatch: it says *Waiting for the next job*.
3. On the extensions page, open the helper's details: *Site access* lists the five vendor sites above as allowed without any click. After pairing, the popup and the side panel show **Allow all job sites**. Let Jobwatch route a job on one of those vendors while paired: it starts without any prompt. Then send a job whose page is on another https site (press **Send to extension**): it moves to Needs you with *Needs site access for <site>*, Jobwatch's pages name that site, and the popup and the side panel show **Allow** for it; click **Allow** and accept the browser prompt, and the helper runs the job again, fills it and leaves it in Needs you for you to submit.
4. A background tab opens. Click **Show tab** and watch fields fill. Nothing is added to the page.
5. With submit not allowed, the popup ends with *Needs you* and lists the fields to finish; the Submit button was not clicked.
6. With submit allowed and every field fillable, it submits and reports *Submitted*; on a page without a confirmation it reports *Submitted (no confirmation seen)*.
7. Show a CAPTCHA or code step on the test page: the helper stops with *Needs you* and does not touch it.
8. On a search results page, click **Send this results page to Jobwatch**, check the count and titles, click **Send**, and confirm Jobwatch shows the new leads.
9. Close the job tab mid fill: the popup reports that the tab was closed. Toggle **Pause**: no new jobs open.
10. Stop the service worker from the extensions page while a job is open, then reload the job tab: the task resumes from storage.
