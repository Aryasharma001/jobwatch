(function (ns) {
  "use strict";
  const CHALLENGE_SRC = /recaptcha|hcaptcha|challenges\.cloudflare\.com|turnstile|arkoselabs|funcaptcha|captcha/i;
  const INVISIBLE_SRC = /[?&]size=invisible\b/i;
  const MIN_WIDTH = 150;
  const MIN_HEIGHT = 50;

  const CAPTCHA_TEXT = [
    /verify (?:that )?you(?:'re| are) (?:a )?human/i,
    /are you a robot/i,
    /unusual traffic/i,
    /i(?:'|’)?m not a robot/i,
    /complete the security check/i,
    /press (?:and|&) hold/i,
    /checking (?:if the site connection is secure|your browser)/i,
    /please complete the re-?captcha and (?:re-?submit|submit)/i, // Greenhouse: its invisible reCAPTCHA turned the Submit down
  ];

  const CODE_TEXT = [
    /enter the (?:\w+ )?(?:security |verification |confirmation |one[- ]time |6[- ]digit )?code (?:that )?(?:we |we've |we have )?sent/i,
    /check your (?:email|inbox|phone) for (?:a |the |your )?(?:\w+ )?code/i,
    /we(?:'ve| have)? (?:just )?sent (?:you )?(?:a|an) (?:[\w-]+ )?(?:code|one[- ]time password)/i,
    /enter the code from (?:your )?(?:email|text|sms)/i,
    // Greenhouse's emailed step: "A verification code was sent to {email}. ...
    // enter the 8-character code to confirm you're a human."
    /\b(?:verification|security) code (?:was|has been) (?:just )?sent to\b/i,
    /\benter the \d+[- ](?:character|digit) code\b/i,
  ];

  const CONFIRM_TEXT = [
    /application (?:has been |was )?(?:successfully )?(?:submitted|received|sent)/i,
    /thank(?:s| you) for (?:applying|your application|your interest[^.]{0,40}application)/i,
    /we(?:'ve| have) received your application/i,
    /your application (?:has been |was )?(?:successfully )?(?:submitted|received|sent)/i,
  ];

  const CONFIRM_PATH = /(?:^|[/_-])(?:thank[-_]?you|thanks|confirmation|confirmed|submitted|success|applied|application[-_]complete)(?:[/_.?#-]|$)/i;

  function isChallengeFrame({ src = "", visible = false, width = 0, height = 0 } = {}) {
    if (!visible || !CHALLENGE_SRC.test(src) || INVISIBLE_SRC.test(src)) return false;
    return width >= MIN_WIDTH && height >= MIN_HEIGHT;
  }

  function captchaText(text) {
    return CAPTCHA_TEXT.some((re) => re.test(text ?? ""));
  }

  function codeGateText(text) {
    return CODE_TEXT.some((re) => re.test(text ?? ""));
  }

  function detectChallenge({ frames = [], text = "" } = {}) {
    const frame = frames.find(isChallengeFrame);
    const captcha = Boolean(frame) || captchaText(text);
    const codeGate = codeGateText(text);
    let note = "";
    if (frame) note = "A visible CAPTCHA challenge is on the page.";
    else if (captcha) note = "The page asks to verify you are human.";
    if (codeGate) note = `${note ? `${note} ` : ""}The page asks for a code sent to you.`;
    return { captcha, codeGate, hit: captcha || codeGate, note };
  }

  function confirmationText(text) {
    return CONFIRM_TEXT.some((re) => re.test(text ?? ""));
  }

  // The page's own confirmation wording, from a little before the first match, for the application log.
  function confirmationSnippet(text, max = 300) {
    const flat = String(text ?? "").replace(/\s+/g, " ");
    for (const re of CONFIRM_TEXT) {
      const m = re.exec(flat);
      if (m) return flat.slice(Math.max(0, m.index - 40)).trim().slice(0, max);
    }
    return "";
  }

  function isConfirmation({ beforeUrl = "", url = "", beforeText = "", text = "" } = {}) {
    if (url && url !== beforeUrl) {
      try {
        const { pathname, search, hash } = new URL(url);
        if (CONFIRM_PATH.test(pathname) || CONFIRM_PATH.test(search) || CONFIRM_PATH.test(hash)) return true;
      } catch {
        return false;
      }
    }
    return confirmationText(text) && !confirmationText(beforeText);
  }

  ns.captcha = Object.freeze({ isChallengeFrame, captchaText, codeGateText, detectChallenge, confirmationText, confirmationSnippet, isConfirmation });
})((globalThis.JobwatchHelper ??= {}));
