"""AI answers (/settings/ai, docs/AI_ANSWERS.md): the on/off switch, two key forms (provider, key, Cloudflare account id, address,
model, daily limit) with Test, Load models and Remove, today's use of each key, and the built-in providers with their free
limits, what happens to what you send, and their official key pages. Also the card on /settings (#ai) that links here.

Forms (routes/ai.py, every one a POST with CSRF): /settings/ai/switch (field ai_on 1|0), /settings/ai/key/<1|2>/save (provider,
key, account_id, base_url, model, daily_cap, on + on_form), /test, /models, /remove. The key field is a password input that is
always empty: a saved key is shown masked only. No hooks beyond form[data-enhance] on the one-button forms.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

from ..ui.components import (Column, Row, button, check, csrf, empty, external_link, field, form_actions, hidden, ledger,
                             link_button, meta_list, notice, options, page_head, post_form, section, stamp)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl
from ..ui.shell import document

TITLE = "AI answers"
HREF = "/settings/ai"
ANCHOR = "ai"
NEVER_SENT = ("Questions about work authorisation, visa, pay, citizenship or where you live, age, demographics, health, criminal "
              "matters, identity numbers, consent or an employer you know are never sent: they wait for you. For the other "
              "questions your AI model gets the question, the job's title and company, your facts and own texts from Facts "
              "about me, and the text of your resume and LinkedIn profile. Your name, email, phone and address are removed, "
              "and lines about your birth date, family, religion, health, nationality, visas or pay are left out.")
WHAT = ("Your own data answers first: your years with each skill, your saved answers and your texts in Facts about me; "
        "\"tell us about yourself\" without an About me text gets a plain sentence built from your title, years, employer and "
        "skill years. Every other question that is not sensitive, custom questions, choices and essays included, is answered "
        "by your AI model, with a free key from a provider you choose, and the answer is used right away. jobwatch checks "
        "each answer first: a choice must be one of the options, every answer must quote the texts sent, a No about a "
        "technology only when your texts never name it, no number or company your texts do not hold, essays of at most 150 "
        "words, no contact details. Each question is answered once, remembered for every job that asks it and listed on the "
        "AI answers page, where you can remove it.")
CARD = ("Optional: with a free key you get yourself, your AI model answers what your own data does not, from your facts, "
        "resume and LinkedIn profile without your contact details; sensitive questions are never sent.")
NOT_BUILT_IN = ("Some free tiers are not offered here: their terms say people may read or train on personal text, forbid "
                "personal use, or there is no lasting free tier. docs/AI_ANSWERS.md explains each.")
ONE_PER_PROVIDER = ("Used when key 1 is at a limit. Choose a different provider: jobwatch never uses two keys or accounts of one "
                    "provider to get around its limits.")
STATE_STAMP = {"ready": ("Ready", "ok"), "cooling": ("Waiting", "stretch"), "exhausted": ("Daily limit", "stretch"),
               "capped": ("Your limit", "stretch"), "broken": ("Problem", "signal"), "off": ("Off", "muted")}


@dataclass(frozen=True)
class ProviderRow:
    key: str
    label: str
    recommended: bool = False
    limits: str = ""                 # "10 requests a minute, 100 a day ..." (checked date in the column head)
    privacy: str = ""
    key_page: str = ""
    help_page: str = ""
    signup_note: str = ""
    default_model: str = ""


@dataclass(frozen=True)
class KeyRow:
    slot: int
    saved: bool = False
    provider: str = ""
    label: str = ""
    masked: str = ""
    model: str = ""
    account_id: str = ""
    base_url: str = ""
    daily_cap: int = 0
    on: bool = True
    requests: int = 0
    tokens: int = 0
    state: str = ""
    sentence: str = ""
    models: Tuple[str, ...] = ()      # suggestions for the model field
    json_models: Tuple[str, ...] = ()  # those that take a JSON output format
    privacy: str = ""
    key_page: str = ""


@dataclass(frozen=True)
class AIVM:
    on: bool = True
    keys: Tuple[KeyRow, ...] = (KeyRow(1), KeyRow(2))
    providers: Tuple[ProviderRow, ...] = ()
    checked: str = ""
    answers_href: str = ""            # the list of AI answers, when that page exists
    out: str = ""                     # client.out_sentence: every key ran out or stopped


def path(slot: int, action: str) -> str:
    return "%s/key/%d/%s" % (HREF, int(slot), action)


def _provider_choices(vm: AIVM) -> Sequence[Tuple[str, str]]:
    return [(p.key, p.label + (" (recommended)" if p.recommended else "")) for p in vm.providers]


def _status(k: KeyRow) -> Markup:
    word, variant = STATE_STAMP.get(k.state, ("", ""))
    return el("p", stamp(word, variant), " ", k.sentence if k.state != "ready" else None,
              " " if k.state != "ready" else None,
              "Today: %d of %d requests, %s tokens." % (k.requests, k.daily_cap, "{:,}".format(k.tokens)),
              class_="settings__net")


def _about(k: KeyRow) -> Optional[Markup]:
    if not k.privacy and not k.key_page:
        return None
    return el("p", k.privacy, " " if k.privacy and k.key_page else None,
              external_link(k.key_page, "Get a free key", kind="ghost") if k.key_page else None, class_="note")


def _form(ctx: Ctx, vm: AIVM, k: KeyRow) -> Markup:
    fid = "f-ai%d-" % k.slot
    datalist = "ai%d-models" % k.slot
    default = next((p.default_model for p in vm.providers if p.key == (k.provider or "groq")), "")
    key_hint = ("Saved key %s. Leave this empty to keep it; paste a new key to replace it." % k.masked if k.saved and k.masked
                else "Paste the key from the provider's page. It is kept in ai.json in your data folder and never shown again.")
    grid = el("div",
              field("provider", "Provider", k.provider or (vm.providers[0].key if vm.providers else ""), kind="select",
                    choices=_provider_choices(vm), id=fid + "provider"),
              field("key", "Key", "", kind="password", hint=key_hint, id=fid + "key", autocomplete="off",
                    placeholder=k.masked if k.saved else ""),
              field("model", "Model", k.model, id=fid + "model", list=datalist, autocomplete="off",
                    hint="Empty: the provider's default%s. Load models lists the ones your key can use." % (
                        " (%s)" % default if default else "")),
              field("daily_cap", "Most requests a day", str(k.daily_cap) if k.saved else "", kind="number", min="1",
                    max="10000", step="1", id=fid + "cap",
                    hint="Empty: 80% of the provider's free daily limit, so a few requests are always left."),
              field("account_id", "Cloudflare Account ID", k.account_id, id=fid + "account", autocomplete="off",
                    hint="Cloudflare only: shown on your Cloudflare dashboard next to Workers AI."),
              field("base_url", "Address", k.base_url, kind="url", id=fid + "base", autocomplete="off",
                    hint="Only for a model on this computer (Ollama http://127.0.0.1:11434/v1, LM Studio "
                         "http://127.0.0.1:1234/v1) or another provider (an https address ending in /v1)."),
              class_="settings__grid")
    labels = [(m, m + " (JSON output)" if m in k.json_models else m) for m in k.models]
    return el("form", csrf(ctx), grid, el("datalist", options(labels), id=datalist),
              check("on", "Use this key", k.on or not k.saved, id=fid + "on"), hidden("on_form", "1"),
              form_actions(button("Save key %d" % k.slot, "primary", type_="submit")),
              method="post", action=path(k.slot, "save"), class_="form settings__form")


def _key_section(ctx: Ctx, vm: AIVM, k: KeyRow) -> Markup:
    title = "Key %d" % k.slot
    lede = "Used first." if k.slot == 1 else ONE_PER_PROVIDER
    facts = meta_list([("Provider", k.label), ("Key", el("span", k.masked, class_="mono")), ("Model", el("span", k.model,
                                                                                                    class_="mono"))]) \
        if k.saved else None
    acts = el("div", post_form(ctx, path(k.slot, "test"), "Test this key", icon_name="check"),
              post_form(ctx, path(k.slot, "models"), "Load models", icon_name="refresh"),
              post_form(ctx, path(k.slot, "remove"), "Remove key %d" % k.slot, kind="ghost", icon_name="x",
                        confirm="Remove key %d? jobwatch stops using it." % k.slot),
              class_="actions") if k.saved else None
    head = (_status(k), facts, _about(k), acts) if k.saved else (
        el("p", "No key saved yet." if k.slot == 1 else "No second key saved.", class_="note"),)
    return section(title, *head, _form(ctx, vm, k), id="ai-key-%d" % k.slot, lede=lede)


def _switch(ctx: Ctx, vm: AIVM) -> Markup:
    return el("form", csrf(ctx),
              el("div", field("ai_on", "AI answers", "1" if vm.on else "0", kind="select", choices=(("1", "On"), ("0", "Off")),
                              id="f-ai-on",
                              hint="Off: nothing is sent to any model, and questions wait for you as before."),
                 class_="settings__grid"),
              form_actions(button("Save", "primary", type_="submit")),
              method="post", action=HREF + "/switch", class_="form settings__form")


def _providers(vm: AIVM) -> Markup:
    cols = (Column("Provider"), Column("Free limits (checked %s)" % vm.checked if vm.checked else "Free limits"),
            Column("What happens to what you send"), Column("How to get a key"))
    rows = [Row((join([el("strong", p.label), " " if p.recommended else None,
                       stamp("Recommended", "ok") if p.recommended else None]),
                 p.limits, p.privacy,
                 el("div", el("p", p.signup_note, class_="note"),
                    el("div", external_link(p.key_page, "Get a free key", kind="ghost") if p.key_page else None,
                       external_link(p.help_page, "Help page", kind="ghost") if p.help_page else None, class_="actions")
                    if p.key_page or p.help_page else None)))
            for p in vm.providers]
    return section("Providers", ledger(cols, rows, "Providers jobwatch can use",
                                       empty=empty("No providers are listed.", "This is a bug: please report it.")),
                   el("p", NOT_BUILT_IN, class_="note"), id="ai-providers",
                   lede="One key per provider. Limits change often: each provider's own page has today's numbers.")


def render(ctx: Ctx, vm: AIVM) -> Markup:
    head = page_head(TITLE, eyebrow="Settings", lede="Fewer questions wait for you: a model you choose answers the plain ones.",
                     actions=[link_button("/settings#" + ANCHOR, "Back to Settings", "ghost", size="sm")])
    intro = section("How it works", el("p", WHAT, class_="settings__prose"), notice(tpl("{t}", t=NEVER_SENT), "info"),
                    _switch(ctx, vm),
                    el("p", link_button(vm.answers_href, "See and remove AI answers", size="sm", icon_name="chevron-right"),
                       class_="settings__diag") if vm.answers_href else None,
                    id=ANCHOR)
    body = [out_banner(vm.out, here=True), intro] + [_key_section(ctx, vm, k) for k in vm.keys] + [_providers(vm)]
    return document(ctx, TITLE, join([head] + body), heading=False)


def out_banner(text: str, here: bool = False) -> Optional[Markup]:
    """The notice the dashboard, Needs you and this page show while every saved key ran out or stopped
    (client.out_sentence; "" shows nothing). `here`: on this page, without the link to it."""
    if not text:
        return None
    link = None if here else el("a", "Open AI answers", href=HREF)
    return notice(join([text, " " if link else None, link]), "warn")


def settings_card(ctx: Ctx) -> Markup:
    """The #ai section on /settings: what AI answers are and a link to their page (no form, no key field)."""
    return section("AI answers", el("p", CARD, class_="note"),
                   el("p", link_button(HREF, "Open AI answers", size="sm", icon_name="chevron-right"), class_="settings__diag"),
                   id=ANCHOR, lede=NEVER_SENT)
