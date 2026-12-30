# jobwatch extension (for Chrome and Edge)

A Manifest V3 extension for Google Chrome and Microsoft Edge (version 120 or later). When you press **Assisted apply** on a job in the jobwatch app on this computer, it opens that job's application in a new tab right next to jobwatch, in the same window, and types your details in. You check the form and press Submit yourself: the extension never presses Submit. You can have several such tabs open at once, one per job. The same folder loads unchanged in both browsers. Firefox is not supported.

## Load it

**Chrome:** open `chrome://extensions`, turn on **Developer mode**, click **Load unpacked**, choose this `extension` folder.

**Edge:** open `edge://extensions`, turn on **Developer mode**, click **Load unpacked**, choose this `extension` folder.

Then reload any jobwatch tab that was already open, so the extension can see it. Pin the toolbar icon so the popup is one click away.

### Keep the extension id stable (optional)

An unpacked extension gets an id derived from its folder path, so moving the folder changes the id. To pin it, add a `key` to `manifest.json` that you generate yourself (none ships with the package):

```sh
openssl genrsa 2048 | openssl pkcs8 -topk8 -nocrypt -out jobwatch-helper.pem
openssl rsa -in jobwatch-helper.pem -pubout -outform DER | openssl base64 -A
```

Put the printed value in `manifest.json` as `"key": "<value>"`, keep the `.pem` file private and out of the repository, and reload the extension. The id shown on the extensions page then stays the same on every machine that uses that key.

## Connect it

1. Start jobwatch so it listens on `http://127.0.0.1:8765`.
2. In jobwatch, open **Settings** and press **Connect**. With the extension loaded, that one click connects it.
3. If it does not, jobwatch shows a connection code instead: click the toolbar icon, type the code, click **Connect**. The popup then says *Ready*.

The token jobwatch returns is kept in `chrome.storage.local` and only the service worker reads it. At start the worker sets that area to `TRUSTED_CONTEXTS` (`chrome.storage.local.setAccessLevel`, Chrome 102+), so content scripts cannot read it. **Disconnect** in the popup forgets it; a 401 from jobwatch forgets it too.

## What it does

* **On jobwatch's own pages** (`http://127.0.0.1:8765` and `http://localhost:8765`, nowhere else) a small script marks the page with `data-jobwatch-ext` (the extension's version) and `data-jobwatch-ext-paired` (`1` or `0`), so jobwatch knows the extension is there. It accepts two requests from that page, and only when that very page posts them from its own origin in exactly this shape:
  * `{jw: "assist", job_id}`: open that job. The answer is `{jw: "assist-result", job_id, ok, reason, opened}`.
  * `{jw: "pair", code}`: connect with the code jobwatch just made. The answer is `{jw: "pair-result", ok, reason}`.
* **Assisted apply.** The service worker asks jobwatch for the job (`GET /api/ext/job?id=<id>`), then opens its application page (or the posting) with `chrome.tabs.create({url, windowId, index, openerTabId, active: true})`: in the jobwatch tab's window, right after it, opened from it and shown at once. It remembers which job that tab is for in `chrome.storage.session`, so a restarted service worker still knows every tab's job. At most 10 tabs are tracked at once; the 11th request is turned down with a plain reason until you finish or close one. Pressing Assisted apply again for a job that is already open switches to its tab.
* **Site access.** The vendors' application pages (Ashby, Greenhouse, Lever, Recruitee and Workable) are allowed when you load the extension. A job on any other site still opens in its tab, and jobwatch's page says *Opened in a new tab. To fill it, click the jobwatch icon in the toolbar and press Allow for <site>.* Click **Allow** (that one site) or **Allow all job sites** in the popup or the side panel, and the waiting tab is filled at once.
* **Filling.** In the bound tab it reads the form fields (labels, hints, options, whether they are required) and asks jobwatch
  what to put in each one. jobwatch decides every answer, including anything sensitive such as equal opportunity questions,
  consent and work authorisation, and never guesses one it does not know. The extension types values the way a person would
  (real input, change and blur events), attaches your resume when jobwatch says so, then reads every field back. A field whose
  value did not stick is reported as not filled. On a posting page without a form it presses the page's one Apply control once,
  so the form shows: only a link to that posting's own apply page or a plain button outside every form, never a control that
  could send a form (a submit button, or a one-click Apply form); an Apply link to another site or a new tab, a log-in wall and
  a closed posting are reported to you instead. On a form with several steps it fills the step on show; when you press Next and
  a new page of the form loads, it fills that page too.
* **Your turn.** When filling ends, the popup and the side panel list what it filled, what did not stick and what still needs your answer. You check the form and press Submit.
* **Recording.** When you press the form's own Submit in a tab it filled (a trusted click on a send button inside the application form, or Enter in a field, never Next, Back or a button of another form), it tells jobwatch *submitted by you*; a press while a visible required field is still empty is not counted, since the site would turn it down. When the page then shows its confirmation (by its address or its wording), it tells jobwatch *confirmed*, with that wording. If you close a tab it filled without a Submit seen, it tells jobwatch *closed*, and jobwatch asks you whether you sent it. Filling alone never counts as applied.
* **Learning.** Only allowlisted plain questions are learned from your typing or reused on similar wording: links, your name, current employer and title, location and time zone, notice period and start date, relocation, remote and travel preferences, how you heard about the job, languages, holding a driving licence, education, total experience, contact preference, employment type, and experience with a tool or skill (the full table is in docs/AUTOFILL.md). The whole question must be one of these: a question that also asks something else ("Your age and current city", "Are you willing to relocate, and are you married?"), has words of its own, or asks for a licence, passport or ID number is never learned or reused. Experience questions count only when they name a known tool or skill ("Have you used Kubernetes?", never "Have you used cocaine?"). A follow-up such as "If yes, please explain" or "Other (please specify)" is never remembered: its answer is for that one job.
* After filling, it notes your answers to the fields you changed yourself (only your own typing and choices, never its own writes and never a value the site or an autofill put into a field, even one you clicked into; never a password, file or hidden field). A choice you make by mouse in a custom list or button group counts when you clicked inside it and its value then differs from what it held after filling. When you press Submit it sends them to jobwatch. A field you finished (you left it or picked a choice) is also kept as a draft and sent when you leave the page or close the tab; text you were still typing when you left is never sent. An answer to a plain question becomes a remembered answer at once (listed under Profile, where you can remove it); one that would change an answer jobwatch already remembers waits for your approval in jobwatch. Questions about demographics, work authorisation, pay, consent, legal history, pending charges, attestations and signatures (including typing your name to sign), health conditions, public officials, military service, union membership, conflicts of interest, garden leave, security clearance, the employer, essays, self-ratings and identity numbers are never learned. Each tab keeps its own slot for 30 minutes.
* **Heartbeat.** Every 30 seconds (a `chrome.alarms` alarm) the service worker tells jobwatch it is alive: `GET /api/ext/ping?phase=idle|permission|running&host=<site>&job=<id>`. `host` is the plain DNS name of a job's site and `job` its number; nothing else is sent. It never asks jobwatch for work: a tab opens only when you press Assisted apply.
* **Send this page** (popup): after you click it on a search results page, it reads the title, link and snippet of the
  results you can see on that page, shows you the count, and sends them only when you click **Send**. It never runs on its own
  and never opens further pages of results or the results themselves. jobwatch reads the employers' pages; a result on a job
  site jobwatch never opens becomes a job built from the title shown, which you open on that site. jobwatch answers with what
  it added, for example "Added 12 jobs: 7 from careers pages, 5 found on ... (open them there)".

## What it never does

* It never presses Submit, and jobwatch never tells it to: every plan says `submit_allowed: false` and the extension ignores the field anyway.
* It never adds anything to the employer's page: no buttons, banners or overlays. Status lives in the popup and side panel.
* It never clicks in or near a CAPTCHA, never solves one, and never enters an emailed or texted code.
* It never fills hidden trap fields (honeypots), never overwrites something you typed, and never makes up an answer.
* It never reads or types into password fields; a log-in page is left to you.
* It never picks the first of several suggestions: a location it cannot narrow to one place by city, region and country (after typing "City, Region" too), or whose suggestions name another country's state, province, country or code, is left for you with the suggestions it saw. When your profile has a region, even a single suggestion is taken only when it names your region or country.
* It never fills forms on the job boards in the deny list (`src/shared/denylist.js`), on any of their subdomains or country domains; such a job still opens in its tab for you.
* It never fills a tab it did not open for a job, and never acts on any page of another site because a page asked it to: only jobwatch's own pages can ask, and only to open a job or to connect.
* It never loads code from anywhere. All logic ships in this folder; jobwatch sends data only.
* It never talks to any server other than jobwatch on `127.0.0.1:8765`, and only the service worker makes those requests.

## Permissions

| Permission | Why |
| --- | --- |
| `http://127.0.0.1:8765/*` | Talk to the jobwatch app on this computer. The only server the extension ever sends a request to. |
| content script on `http://127.0.0.1:8765/*` and `http://localhost:8765/*` | Mark jobwatch's pages and take their Assisted apply and Connect requests. |
| `https://*.ashbyhq.com/*`, `https://*.greenhouse.io/*`, `https://*.lever.co/*`, `https://*.recruitee.com/*`, `https://*.workable.com/*` | Read and fill these vendors' application forms without a click per site. The list is the one jobwatch derives from its own site table (`sites.extension_host_patterns`); a test keeps them equal. |
| `https://*/*` (optional) | Granted one site at a time when you click **Allow**, or all at once with **Allow all job sites**, so the extension can read and fill any other site's application form in a tab it opened for a job. |
| `scripting` | Put the form filler into the job's tab (and its form iframes) after access is granted. |
| `webNavigation` | Know when the job tab or its iframes finish loading, and list frames to find embedded forms. |
| `activeTab` | Read the search results tab you are looking at, only after you click the extension's button. |
| `storage` | Keep the connection (local) and which tab holds which job (session), so a restarted service worker carries on. |
| `alarms` | Wake every 30 seconds for the heartbeat. |
| `sidePanel` | Show the detailed status panel. |

## Layout

* `src/background/` service worker: `server.js` (jobwatch client), `tasks.js` (one task per tab in `chrome.storage.session`), `injector.js` (permissions, tabs and injection), `index.js` (listeners and message routing).
* `src/bridge/` the content script declared for jobwatch's own pages (`page.js`, started by `boot.js`; it loads after `src/shared/messages.js`).
* `src/content/` and `src/shared/` form filler: classic scripts that `executeScript` injects in the order of `CONTENT_FILES` (`injector.js`). Each adds its part to one namespace in the content script's isolated world and `index.js` boots it. Nothing is web accessible, so a page cannot probe for the extension.
* `src/shared/` browser independent logic (labels, field records, deny list, CAPTCHA and confirmation detection, base64 chunks, messages, results page reading).
* `src/ui/` popup and side panel (`allow.js` holds the one place that calls `chrome.permissions.request`, from the two Allow buttons).

## Tests

From the repository root: `node --test tests/extension` (no packages needed). The Python suite runs them too through `tests/web/test_js.py`.

## Manual check

1. Load the folder in Chrome (and again in Edge). The extensions page shows no errors; **Inspect views: service worker** shows no errors in its console.
2. Open jobwatch, reload its tab, open **Settings** and press **Connect**: it connects in one click and the popup says *Ready*. Disconnect, then connect again by typing the code from Settings into the popup.
3. On a job on one of the five vendors, press **Assisted apply**: a new tab opens right after the jobwatch tab, in the same window, shown at once, and the fields fill. Nothing is added to the page and Submit is not pressed.
4. Press Assisted apply on two more jobs: three tabs, each filled with its own job. The popup lists all three with a **Show** button each.
5. In one tab press Submit yourself: jobwatch records *submitted by you*, then *confirmed* when the page confirms it. Close another tab without pressing Submit: jobwatch asks whether you sent it.
6. Press Assisted apply on a job on another https site: the tab opens and jobwatch says to press Allow. Click **Allow** in the popup and accept the browser's prompt: that tab fills.
7. Show a CAPTCHA or code step on a test page: the extension stops and does not touch it.
8. Stop the service worker from the extensions page while tabs are open, then reload one of them: it fills again for the same job.
9. On a search results page, click **Send this page**, check the count and titles, click **Send**, and confirm jobwatch shows
   the new jobs.
