# AI answers (optional)

Application forms ask questions jobwatch cannot answer from your profile alone: custom questions, technologies in unusual
wordings, levels, short answers and essays. With AI answers on, your own data still answers first, and your AI model
answers every other question that is not sensitive, from your facts, your own texts, your resume and your LinkedIn profile.
Its answers are used right away, without asking you, so jobs go out instead of waiting in Needs you. Without a key
everything works as before.

Settings, AI answers (`/settings/ai`) holds the switch, up to two keys and today's use of each.

## What is sent, and what never is

- **Your own data always answers first, with no request.** Technology questions ("Do you have experience with X?", "Years
  of experience with X", "Which of the following technologies have you used?") get Yes, a number of years or X among the
  choices when X is in your "Years with each skill" (Profile, "What I can tell jobwatch once") with more than 0 years, or
  when you answered the same question yourself before (a saved answer, including a resume suggestion you accepted in
  Settings). Your About me, Why I am looking and Projects texts from Facts about me answer the plainly worded questions
  they fit, word for word. With About me empty, "Tell us about yourself" gets one plain sentence built from what you stated:
  "Backend Engineer with 4 years of experience, most recently at Acme Corp. I work with Python, Go and Kubernetes."
- **Your AI model answers every other question that is not sensitive**: custom questions, technology questions in any
  wording, levels, choices, short answers and essays. It answers from what jobwatch sends it, and nothing else:
  - the questions (their words, the kind of field and the choices), with the job's title and company for a question only
    one job asks (never the job description);
  - your facts: current title and employer, other employers, total years, years with each skill, education and the
    languages you speak, each only when it is a plain name;
  - your About me, Why I am looking and Projects texts;
  - the text of your resume and of your LinkedIn profile. LinkedIn: on your LinkedIn profile page use More, Save to PDF,
    then choose that file under Profile, resume, "LinkedIn profile (PDF, optional)". jobwatch never fetches LinkedIn
    itself; it reads the file on this computer, and that text is only ever given to your model, never used for
    jobwatch's own answers.
  Before anything is sent, your name, e-mail, phone, street address, postcode, links and handles are removed, and every
  line of a personal section (personal details, declaration, references, hobbies) or about your birth date or age,
  gender, marital status, family, religion or caste, health, nationality, visas or immigration, pay or CTC, identity
  numbers, military service, time off or a place you live is left out whole. The summary, experience, skills, projects,
  education and certifications go first, within about 6 KB.
- **Every answer is checked before it is used**, else the question waits for you: a choice must be one of the question's
  own options (by id), a multi-select only listed ones; every answer must quote words of what was sent; a Yes, a level or
  years about a technology need a quote naming it, and a No, none or 0 only when that technology appears nowhere in your
  resume, LinkedIn profile, facts or answers (checked by jobwatch, not by the model); numbers in a short answer or essay
  must appear in what was sent, and a company named in an essay must be the asking company or in what was sent; essays fit
  the field and are at most 150 words; no contact details, and nothing of the sensitive families below.
- **Never sent and never answered by a model**: questions about work authorisation, visas or sponsorship, citizenship or
  where you live, pay (salary, CTC, rates, bonuses, in any currency or wording, in the question or its choices),
  demographics (gender, race, religion, caste, disability, veteran status, age and age bands, pregnancy, marital status),
  criminal or background matters, identity numbers, consents, declarations, attestations and signatures, relationships
  with the employer (worked here, know anyone, referrals), contact details and file uploads. These are answered only from
  your own facts in your profile, or they wait for you. Text in a question that tries to give the model instructions
  changes nothing: what comes back is checked like any answer.

A model's answer is used like an answer you saved: one a question group shares goes into your answers bank with an AI
marker and serves every job that asks it; one only a single job asks is saved for that job alone. Every use is logged in the
job's application log as coming from "your AI model", with the quote it rests on. Each question group is asked once for
your profile: when your facts, texts, resume or LinkedIn profile change, the answers are made again, and an answer made for
an earlier version is never used.

Requests stay inside the free limits (OpenRouter's free tier allows 50 requests a day and 20 a minute): up to 10 questions
go in one request, at most 3 of them essays; a question is asked only when its answer would let a job go out (a job with a
sensitive open question would wait anyway, so none of its questions are asked); the question groups blocking the most jobs
in Needs you go first; when a key reaches its limit jobwatch stops for the day. When a lane plans a form (the apply queue,
the LinkedIn and signed-in site lanes, the browser extension) and a key is ready, the form's missing non-sensitive questions
are answered in one request right then and used in that same run; with no key ready the job waits as before.

Your key stays in `ai.json` in your data folder. It is never logged, never shown in a page (only its last four characters),
never in the diagnostics text and never in the tracker file. jobwatch sends it only to its own provider, over https (or to a
model on this computer). The file is plain text: on macOS and Linux jobwatch makes it readable by your user only; on Windows
that setting has no effect, so it is as private as your Windows user folder (anyone who can sign in as you, or an
administrator, can read it).

## Get a free key

Limits below were checked on 2026-12-29. Providers change them often; their own pages have today's numbers. jobwatch keeps to
a daily limit you set for each key (by default 80% of the provider's free daily requests) and to the provider's per-minute
limits. Daily counts start again at 00:00 UTC (05:30 in India).

One key per provider. The second key is another provider, used when the first one is at a limit. Never make extra accounts or
keys at one provider to get around its limits: Groq and OpenRouter treat that as abuse.

### Groq (recommended)

1. Open https://console.groq.com/keys and sign up. The Free plan needs no card.
2. Press Create API Key and copy the key (Groq shows it once).
3. In jobwatch: Settings, AI answers, Key 1. Provider: Groq. Paste the key, press Save key 1, then Test this key.

- Free limits per model: 10 requests a minute, 100 a day, 8,000 tokens a minute, 200,000 tokens a day (about 50 of jobwatch's
  requests a day). https://console.groq.com/docs/rate-limits
- Default model `openai/gpt-oss-120b`; `openai/gpt-oss-20b` and `qwen/qwen3.8-27b` (a preview Groq may remove) also work.
- Groq's terms say it does not train on what you send. It keeps nothing by default and may keep a log for up to 30 days only
  to fix errors or look into abuse; you can turn on Zero Data Retention in its Data Controls settings.
  https://console.groq.com/docs/your-data

### Cloudflare Workers AI

1. Follow https://developers.cloudflare.com/workers-ai/get-started/rest-api/ : in the Cloudflare dashboard
   (https://dash.cloudflare.com/?to=/:account/ai/workers-ai) open Workers AI and press Create a Workers AI API Token.
2. Copy the token and your Account ID.
3. In jobwatch: Provider: Cloudflare Workers AI. Paste the token as the key and the Account ID, then Save and Test.

- Free: 10,000 Neurons a day, which is about 30 of jobwatch's requests a day on the default model
  `@cf/meta/llama-3.3-70b-instruct-fp8-fast` (our estimate from its prices); 300 requests a minute.
  https://developers.cloudflare.com/workers-ai/platform/pricing/
- Cloudflare's terms say it does not train on what you send and does not keep it once it has answered.
  https://developers.cloudflare.com/workers-ai/platform/privacy/

### OpenRouter (free models only)

1. Create an account and an API key: https://openrouter.ai/docs/quickstart
2. Before you use it, open your OpenRouter privacy settings and switch off the setting that lets free model providers train
   on your prompts (https://openrouter.ai/docs/guides/privacy/provider-logging). Some free models may then not be offered.
3. In jobwatch: Provider: OpenRouter. Paste the key, Save, then Load models to see the free models your key can use.

- Free models: 20 requests a minute and 50 a day (1,000 a day after a one-time purchase of 10 credits). Failed requests count
  too. https://openrouter.ai/docs/api/reference/limits
- jobwatch offers only models whose name ends in `:free`, and `openrouter/free` (the default, checked on 2026-12-30),
  which picks a free model that can answer in JSON for each request. Load models marks the models that take JSON output.
  Free models think before they answer, so jobwatch allows them room for that; free models cost no money. jobwatch sends
  no header that names the app or you (OpenRouter makes a public app page from X-Title / HTTP-Referer).

### A model on this computer

Nothing leaves the computer. Start Ollama (address `http://127.0.0.1:11434/v1`) or LM Studio's local server (address
`http://127.0.0.1:1234/v1`) with a model loaded. In jobwatch choose A model on this computer, type the address, Save, press
Load models, choose a model, Save again and Test. jobwatch never downloads a model; which one you load is up to you. Every
answer goes through the same checks.

### Another provider

Any provider with an OpenAI-compatible address ending in `/v1` (for example with a paid key). Choose Another provider, type its
https address, your key and the model name, and set a daily limit: jobwatch does not know that provider's limits. What
jobwatch sends goes to that address, so use a provider whose terms you have read.

## Why some free tiers are not built in

- Google Gemini (free tier): its terms say free-tier content is used to improve Google's products, human reviewers may read it,
  and "Do not submit sensitive, confidential, or personal information to the Unpaid Services". A resume is personal.
  https://aistudio.google.com/docs/terms
- Cohere (trial keys): its terms forbid personal use, and trial data may be used to improve its products.
  https://cohere.com/terms-of-use
- NVIDIA API Catalog (trial): its trial terms forbid uploading personal information and any use beyond testing.
  https://assets.ngc.nvidia.com/products/api-catalog/legal/NVIDIA%20API%20Trial%20Terms%20of%20Service.pdf
- Cerebras: no lasting free tier (a card and a one-time credit that ends after 30 days).
  https://inference-docs.cerebras.ai/support/rate-limits
- Mistral: its Free mode includes no API use. https://docs.mistral.ai/deployment/laplateforme/tier/
- Hugging Face Inference Providers: no free monthly credits for free users.
  https://huggingface.co/docs/inference-providers/pricing
- GitHub Models: retired on 2026-07-30. https://docs.github.com/en/github-models
- SambaNova: its plans page asks for a payment method and credits. https://cloud.sambanova.ai/plans

## Add, change or remove a key

- Add: Settings, AI answers, Key 1 (or Key 2), choose the provider, paste the key, Save, then Test this key. The test sends one
  tiny request and says in one sentence whether the key works and, if not, what to do.
- Change: paste a new key (an empty key field keeps the saved one), or choose another model or daily limit, and Save.
- Remove: Remove key 1 (or 2). The other key then becomes key 1. The key still works at the provider until you delete it there.
- Switch AI answers off: AI answers, Off, Save. Nothing is sent to any model while it is off.

When a provider refuses a key (HTTP 401 or 403) or no longer offers the model (404), jobwatch stops using that key and says so
on the AI answers page and in Recent events, until you save it again. A key with no credits left (HTTP 402, or a provider's
"quota" or "credits" message) is stopped the same way. When it reaches a daily limit, jobwatch uses the other key until the
limit starts again. A provider that does not answer is tried again later, each time a little later.

When no saved key can answer, jobwatch keeps working without a model: it answers only from your own facts, and questions it
cannot answer wait for you in Needs you. The dashboard, Needs you and AI answers then say "Your AI key ran out (...). Add
another key in Settings, AI answers.", and one alert says so once. The notice goes away as soon as a key can answer again.
The AI answers page shows each key's requests and tokens today.

`python run.py --new-profile` moves `ai.json` into the backup with everything else (a new session has no keys);
`python run.py --new-profile --keep-history` keeps it in place: your keys stay, today's counts start again.

## See and remove AI answers

Every answer jobwatch worked out shows in the job's application log with where it came from: "your skill years and answers"
for a technology answer from your own data, "your title, years, employer and skill years" for the plain "tell us about
yourself" sentence, and "your AI model" with the quote for a model's answer. Settings, AI answers, See and remove AI answers
lists every AI answer with its question, the quote, when it was made and how many jobs used it: remove one, or remove all of
them. A removed answer is no longer used, and its question waits for you.
