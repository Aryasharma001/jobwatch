(function (ns) {
  "use strict";
  const { foldText, sameText } = ns.labels;

  // Tiers, first tier with any hit decides and several hits mean no match:
  // 1 exact fold; 2 exact without punctuation, parentheses and dial codes; 3 same name group (or both decline wording); 4 whole-word containment.
  // Past tier 1 a known name only reaches its own group, decline wording only reaches decline wording, and yes/no or gender/race values never move.
  // Mirrored in src/jobwatch/apply/synonyms.py.
  const GROUPS = [
    "United States;United States of America;USA;US;U.S.;U.S.A.;The United States",
    "United States Minor Outlying Islands;U.S. Minor Outlying Islands",
    "United Kingdom;UK;U.K.;Great Britain;Britain;GB;United Kingdom of Great Britain and Northern Ireland",
    "Northern Ireland",
    "Ireland;Republic of Ireland;Ireland, Republic of",
    "South Korea;Korea, Republic of;Republic of Korea;Korea, South",
    "North Korea;Korea, Democratic People's Republic of;Democratic People's Republic of Korea;DPRK;Korea, North",
    "Korea",
    "Turkey;Türkiye;Republic of Türkiye",
    "Czechia;Czech Republic",
    "Russia;Russian Federation",
    "Iran;Iran, Islamic Republic of;Islamic Republic of Iran",
    "Syria;Syrian Arab Republic",
    "Vietnam;Viet Nam",
    "Laos;Lao People's Democratic Republic;Lao PDR",
    "Moldova;Moldova, Republic of;Republic of Moldova",
    "Tanzania;Tanzania, United Republic of;United Republic of Tanzania",
    "Bolivia;Bolivia, Plurinational State of;Plurinational State of Bolivia",
    "Venezuela;Venezuela, Bolivarian Republic of;Bolivarian Republic of Venezuela",
    "China;People's Republic of China;China, People's Republic of;PRC;Mainland China",
    "Taiwan;Taiwan, Province of China",
    "Hong Kong;Hong Kong SAR;Hong Kong, China;Hong Kong SAR, China",
    "Macao;Macau;Macao SAR;Macau SAR;Macao, China;Macao SAR, China",
    "Brunei;Brunei Darussalam",
    "Micronesia;Micronesia, Federated States of;Federated States of Micronesia",
    "Palestine;Palestine, State of;State of Palestine",
    "Netherlands;The Netherlands;Netherlands, Kingdom of the",
    "Caribbean Netherlands;Bonaire, Sint Eustatius and Saba",
    "Cape Verde;Cabo Verde",
    "Ivory Coast;Côte d'Ivoire",
    "Eswatini;Swaziland",
    "North Macedonia;Macedonia;Republic of North Macedonia;Macedonia, the former Yugoslav Republic of",
    "Myanmar;Burma",
    "Timor-Leste;East Timor",
    "Republic of the Congo;Congo, Republic of the;Republic of Congo;Congo (Brazzaville)",
    "Democratic Republic of the Congo;Congo, Democratic Republic of the;Congo, The Democratic Republic of the;Democratic Republic of Congo;DR Congo;DRC;Congo (Kinshasa)",
    "Congo",
    "Gambia;The Gambia;Gambia, The",
    "Bahamas;The Bahamas;Bahamas, The",
    "United Arab Emirates;UAE;U.A.E.",
    "Holy See;Vatican;Vatican City;Holy See (Vatican City State)",
    "Guinea",
    "Guinea-Bissau",
    "Equatorial Guinea",
    "Papua New Guinea",
    "Sudan",
    "South Sudan",
    "Samoa",
    "American Samoa",
    "Georgia",
    "South Georgia and the South Sandwich Islands",
    "Virgin Islands",
    "British Virgin Islands;Virgin Islands, British;Virgin Islands (British)",
    "U.S. Virgin Islands;US Virgin Islands;United States Virgin Islands;Virgin Islands, U.S.;Virgin Islands (U.S.)",
    "Cyprus",
    "Northern Cyprus",
  ];
  const DECLINE = /\b(?:decline|prefer not|(?:do not|don t) (?:wish|want)|rather not|choose not)\b.*\b(?:say|answer|disclose|specify|identify|state|share|respond)\b/;
  const FIXED = /^(?:yes|no)\b|\b(?:male|female|man|woman|men|women|non binary|nonbinary|gender\w*|transgender|race|races|racial|ethnic\w*|hispanic|latin[aox]\w*|white|black|asian|african american|caucasian|native|pacific islander|indigenous|veteran\w*|disabilit\w*)\b/;

  function plain(text) {
    return foldText(text).replace(/&/g, " and ").replace(/\+\s*\d[\d\s-]*/g, " ").replace(/[^\p{L}\p{N}]+/gu, " ").replace(/\bst\b/g, "saint").trim();
  }

  const bare = (text) => plain(String(text ?? "").replace(/\([^)]*\)|\[[^\]]*\]/g, " "));

  const GROUP = new Map();
  GROUPS.forEach((g, i) => { for (const name of g.split(";")) GROUP.set(plain(name), i); });
  const groupOf = (text) => GROUP.get(plain(text)) ?? GROUP.get(bare(text));
  const isDecline = (text) => DECLINE.test(plain(text));

  function eligible(want, opt) {
    const decline = isDecline(want);
    if (isDecline(opt) !== decline) return false;
    if (!decline && (FIXED.test(plain(want)) || FIXED.test(plain(opt)))) return false;
    const g = groupOf(opt);
    return g === undefined || g === groupOf(want);
  }

  const TIERS = [
    (want, opt) => sameText(opt, want),
    (want, opt) => bare(opt) !== "" && bare(opt) === bare(want) && eligible(want, opt),
    (want, opt) => eligible(want, opt) && (isDecline(want) || (groupOf(want) !== undefined && groupOf(want) === groupOf(opt))),
    (want, opt) => bare(want).length >= 3 && ` ${bare(opt)} `.includes(` ${bare(want)} `) && eligible(want, opt),
  ];

  function matchCandidates(wanted, optionTexts) {
    const want = String(wanted ?? "");
    if (!foldText(want)) return null;
    const texts = [...optionTexts].map((t) => String(t ?? ""));
    for (let i = 0; i < TIERS.length; i++) {
      const indexes = texts.flatMap((t, j) => (TIERS[i](want, t) ? [j] : []));
      if (indexes.length) return { tier: i + 1, indexes };
    }
    return null;
  }

  function matchOption(wanted, optionTexts) {
    const found = matchCandidates(wanted, optionTexts);
    return found && found.indexes.length === 1 ? { index: found.indexes[0], tier: found.tier } : null;
  }

  function samePlace(a, b) {
    const x = plain(a);
    if (!x) return false;
    if (x === plain(b)) return true;
    const g = groupOf(a);
    return g !== undefined && g === groupOf(b);
  }

  ns.options = Object.freeze({ matchCandidates, matchOption, samePlace });
})((globalThis.JobwatchHelper ??= {}));
