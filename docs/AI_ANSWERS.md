# AI answers (optional)

Application forms ask many questions about the technologies you use: years with one, whether you have used it, which of a
list. With AI answers on, jobwatch answers those itself, only from what you stated, so fewer jobs wait for you in Needs you.
A model with your key only reads unusual question wordings. Without a key everything works as before.

Settings, AI answers (`/settings/ai`) holds the switch, up to two keys and today's use of each.

## What is sent, and what never is

Nothing about you is sent. Code decides every answer, only from what you stated; a model only reads the wording of an
unusual question.

- **Technology questions are answered by jobwatch itself, only from what you stated.** "Do you have experience with X?",
  "Years of experience with X", "Which of the following technologies have you used?" (X a technology in jobwatch's skill
  list) get Yes, a number of years, or X among the choices only when X is in your "Years with each skill" (Profile, "What I
  can tell jobwatch once") with more than 0 years, or when you answered the same question about X yourself before (a saved
  answer, including a resume suggestion you accepted in Settings). Your resume never answers these questions by itself: it
  only suggests answers you confirm. jobwatch never answers No, 0 or "none of these" itself: without your own statement the
  question waits for you (Clear checks). Years are never above your total experience + 1 and go only in a box that takes a
  number or a choice of year ranges. Level and proficiency questions, and a question about the asking company itself
  ("Have you worked in Oracle?" asked by Oracle), always stay for you.
- **An unusual "how long" wording** ("Kafka, how long" in a text box) is sent to the model alone, the question's words and
  nothing else, only to learn whether it asks for years; jobwatch then answers it from your years with each skill. Your
  name, e-mail, phone and address are removed even from that.
- **Essays are never written by a model.** Your own texts from Facts about me are used word for word, and only when the
  whole question is one of a few plain wordings: About me for "Tell us about yourself", "Describe yourself", "Introduce
  yourself", "About you"; Why I am looking for "Why are you interested in this role?", "Why do you want to work here?", "Why
  this company?" or the same with the asking company's own name; Projects for "Describe a project" and plain variants
  ("Describe a project you led", "Describe a side project"). Anything more in the question (your salary, a visa, a notice
  period, a failed project) makes it wait for you; so does a length limit ("in 3 words", "max 200 characters") your text
  does not fit, and a text naming another company than the asking one. With About me empty, "Tell us about yourself" (only
  that) gets one plain sentence built from what you stated: "Backend Engineer with 4 years of experience, most recently at
  Acme Corp. I work with Python, Go and Kubernetes." Your title and employer are used only when they are plain names (no
  placeholder such as N/A or Open To Work, no "laid off", no place, nothing about family, faith, health, status or visas),
  the technologies only from your years with each skill, most years first.

Never sent: your resume, your Facts about me and your answers, your name, e-mail, phone, address, links and ids, and any
question about work authorisation, visa or sponsorship, pay, demographics (EEO), the law (for example a criminal record),
consent and declarations, or your relationships with the employer; file uploads; single legal checkboxes. These are
answered only from your own facts in your profile, or they wait for you. Text in a question that tries to give the model
instructions changes nothing: the model can only say what shape a question has. Each question is answered once for your
profile, and the answer serves every job that asks the same thing. When your profile or resume changes, the answers are
made again, and every AI answer is checked again against your data before a form uses it.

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

`python run.py --new-profile` keeps `ai.json` in place: your keys stay, today's counts start again.

## See and remove AI answers

Every technology answer jobwatch worked out shows in the job's application log as coming from "your skill years and
answers", and the plain "tell us about yourself" sentence as coming from "your title, years, employer and skill years". Settings,
AI answers, See and
remove AI answers lists every AI answer with its question,
the quote, when it was made and how many jobs used it: remove one, or remove all of them. A removed answer is no longer used.
