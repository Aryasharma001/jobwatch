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

  // State, province and territory codes ("code:Name;..."): USPS for the United States, Canada Post, Australia, ISO 3166-2:IN for India.
  // Mirrored in src/jobwatch/apply/resume_infer.py.
  const REGIONS = [
    "AL:Alabama;AK:Alaska;AZ:Arizona;AR:Arkansas;CA:California;CO:Colorado;CT:Connecticut;DE:Delaware;FL:Florida;GA:Georgia;HI:Hawaii;ID:Idaho;IL:Illinois;IN:Indiana;IA:Iowa;KS:Kansas;KY:Kentucky;LA:Louisiana;ME:Maine;MD:Maryland;MA:Massachusetts;MI:Michigan;MN:Minnesota;MS:Mississippi;MO:Missouri;MT:Montana;NE:Nebraska;NV:Nevada;NH:New Hampshire;NJ:New Jersey;NM:New Mexico;NY:New York;NC:North Carolina;ND:North Dakota;OH:Ohio;OK:Oklahoma;OR:Oregon;PA:Pennsylvania;RI:Rhode Island;SC:South Carolina;SD:South Dakota;TN:Tennessee;TX:Texas;UT:Utah;VT:Vermont;VA:Virginia;WA:Washington;WV:West Virginia;WI:Wisconsin;WY:Wyoming;DC:District of Columbia",
    "AB:Alberta;BC:British Columbia;MB:Manitoba;NB:New Brunswick;NL:Newfoundland and Labrador;NS:Nova Scotia;NT:Northwest Territories;NU:Nunavut;ON:Ontario;PE:Prince Edward Island;QC:Quebec;SK:Saskatchewan;YT:Yukon",
    "NSW:New South Wales;VIC:Victoria;QLD:Queensland;SA:South Australia;WA:Western Australia;TAS:Tasmania;ACT:Australian Capital Territory;NT:Northern Territory",
    "AN:Andaman and Nicobar Islands;AP:Andhra Pradesh;AR:Arunachal Pradesh;AS:Assam;BR:Bihar;CH:Chandigarh;CG:Chhattisgarh;DH:Dadra and Nagar Haveli and Daman and Diu;DL:Delhi;GA:Goa;GJ:Gujarat;HR:Haryana;HP:Himachal Pradesh;JK:Jammu and Kashmir;JH:Jharkhand;KA:Karnataka;KL:Kerala;LA:Ladakh;LD:Lakshadweep;MP:Madhya Pradesh;MH:Maharashtra;MN:Manipur;ML:Meghalaya;MZ:Mizoram;NL:Nagaland;OD:Odisha;PB:Punjab;PY:Puducherry;RJ:Rajasthan;SK:Sikkim;TN:Tamil Nadu;TS:Telangana;TG:Telangana;TR:Tripura;UP:Uttar Pradesh;UK:Uttarakhand;WB:West Bengal",
  ];
  const REGION = new Map();
  for (const table of REGIONS) {
    for (const pair of table.split(";")) {
      const [code, name] = pair.split(":");
      for (const k of [plain(code), plain(name)]) REGION.set(k, [...(REGION.get(k) ?? []), plain(name)]);
    }
  }
  const regionNames = (text) => REGION.get(plain(text)) ?? [];

  // Same place: equal text, one country name group, or a state code and its name ("IL" and "Illinois").
  function samePlace(a, b) {
    const x = plain(a);
    if (!x) return false;
    if (x === plain(b)) return true;
    const g = groupOf(a);
    if (g !== undefined && g === groupOf(b)) return true;
    const other = regionNames(b);
    return regionNames(a).some((n) => other.includes(n));
  }

  ns.options = Object.freeze({ matchCandidates, matchOption, samePlace });
})((globalThis.JobwatchHelper ??= {}));
