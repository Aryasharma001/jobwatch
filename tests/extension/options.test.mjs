import test from "node:test";
import assert from "node:assert/strict";
import { ns } from "./_ns.mjs";

const { matchCandidates, matchOption, samePlace } = ns.options;

test("options: exact fold wins first, even when a looser tier would also fit", () => {
  assert.deepEqual(matchOption("india", ["British Indian Ocean Territory", "India"]), { index: 1, tier: 1 });
  assert.deepEqual(matchOption("Résumé*", ["resume", "Resume (PDF)"]), { index: 0, tier: 1 });
  assert.equal(matchOption("India", ["India", "india"]), null, "duplicates are ambiguous, not first-wins");
  assert.equal(matchOption("", ["India"]), null);
  assert.equal(matchOption("India", []), null);
});

test("options: punctuation, parentheses and dial codes are ignored at tier 2", () => {
  assert.deepEqual(matchOption("India", ["Indonesia (+62)", "India (+91)"]), { index: 1, tier: 2 });
  assert.deepEqual(matchOption("Canada", ["Canada (CA)", "Cameroon (CM)"]), { index: 0, tier: 2 });
  assert.deepEqual(matchOption("St. Lucia", ["Saint Lucia", "Saint Kitts & Nevis"]), { index: 0, tier: 2 });
  assert.deepEqual(matchOption("Saint Kitts and Nevis", ["Saint Lucia", "St Kitts & Nevis"]), { index: 1, tier: 2 });
  assert.deepEqual(matchOption("Iran", ["Iraq", "Iran (Islamic Republic of)"]), { index: 1, tier: 2 });
});

test("options: synonym groups map short and formal country names", () => {
  assert.deepEqual(matchOption("United States", ["United Kingdom", "United States of America", "United States Minor Outlying Islands"]), { index: 1, tier: 3 });
  assert.deepEqual(matchOption("USA", ["Canada", "United States"]), { index: 1, tier: 3 });
  assert.deepEqual(matchOption("U.S.", ["United States of America (+1)", "Uruguay"]), { index: 0, tier: 3 });
  assert.deepEqual(matchOption("UK", ["Ukraine", "United Kingdom"]), { index: 1, tier: 3 });
  assert.deepEqual(matchOption("Great Britain", ["United Kingdom", "Northern Ireland"]), { index: 0, tier: 3 });
  assert.deepEqual(matchOption("South Korea", ["Korea, Democratic People's Republic of", "Korea, Republic of"]), { index: 1, tier: 3 });
  assert.deepEqual(matchOption("North Korea", ["Korea (Republic of)", "Korea (Democratic People's Republic of)"]), { index: 1, tier: 3 });
  assert.deepEqual(matchOption("Turkey", ["Turkmenistan", "Türkiye"]), { index: 1, tier: 3 });
  assert.deepEqual(matchOption("Czechia", ["Czech Republic", "Slovakia"]), { index: 0, tier: 3 });
  assert.deepEqual(matchOption("Ivory Coast", ["Côte d'Ivoire", "Ghana"]), { index: 0, tier: 3 });
});

test("options: synonyms never cross countries", () => {
  assert.equal(matchOption("United Kingdom", ["United States", "Ukraine"]), null);
  assert.equal(matchOption("United States", ["United States Minor Outlying Islands", "U.S. Virgin Islands"]), null);
  assert.equal(matchOption("Guinea", ["Papua New Guinea", "Equatorial Guinea"]), null);
  assert.equal(matchOption("Guinea", ["Guinea-Bissau"]), null);
  assert.equal(matchOption("Sudan", ["South Sudan"]), null);
  assert.equal(matchOption("Ireland", ["Northern Ireland"]), null);
  assert.equal(matchOption("Niger", ["Nigeria"]), null);
  assert.equal(matchOption("Dominica", ["Dominican Republic"]), null);
  assert.equal(matchOption("China", ["Taiwan, Province of China", "Hong Kong SAR, China"]), null);
  assert.deepEqual(matchOption("Ireland", ["Northern Ireland", "Republic of Ireland"]), { index: 1, tier: 3 });
});

test("options: ambiguous names give no match at any tier", () => {
  assert.equal(matchOption("Korea", ["North Korea", "South Korea"]), null);
  assert.equal(matchOption("Korea", ["South Korea"]), null);
  assert.equal(matchOption("Congo", ["Congo (Brazzaville)", "Congo (Kinshasa)"]), null);
  assert.equal(matchOption("Congo", ["Republic of the Congo", "Democratic Republic of the Congo"]), null);
  assert.equal(matchOption("Congo", ["Congo (Kinshasa)", "Gabon"]), null);
  assert.deepEqual(matchCandidates("Acme Corp", ["Acme Corp Pune", "Acme Corp Bengaluru", "Other"]), { tier: 4, indexes: [0, 1] });
  assert.equal(matchOption("Acme Corp", ["Acme Corp Pune", "Acme Corp Bengaluru"]), null);
});

test("options: whole-word containment is the last tier and needs a single candidate", () => {
  assert.deepEqual(matchOption("Bengaluru", ["Pune, India", "Bengaluru, Karnataka, India"]), { index: 1, tier: 4 });
  assert.deepEqual(matchOption("Tanzania", ["Kenya", "Tanzania, United Republic of"]), { index: 1, tier: 3 });
  assert.equal(matchOption("Indi", ["India", "Indonesia"]), null, "a fragment is not a whole word");
  assert.equal(matchOption("Go", ["Go developer"]), null, "too short to contain");
});

test("options: Remote is not working from home, and yes/no or gender/race values never move", () => {
  assert.equal(matchOption("Remote", ["Work from home", "Onsite"]), null);
  assert.equal(matchOption("Work from home", ["Remote", "Hybrid"]), null);
  assert.equal(matchOption("Yes", ["Yes, I am authorised", "No"]), null);
  assert.equal(matchOption("No", ["Yes", "No, I am not"]), null);
  assert.equal(matchOption("Male", ["Man", "Woman"]), null);
  assert.equal(matchOption("Female", ["Female (she/her)", "Male (he/him)"]), null);
  assert.equal(matchOption("Asian", ["Asian (Not Hispanic or Latino)", "White (Not Hispanic or Latino)"]), null);
  assert.deepEqual(matchOption("Male", ["Female", "Male"]), { index: 1, tier: 1 });
});

test("options: decline wording maps only within the decline family", () => {
  const gender = ["Male", "Female", "Non-binary", "I don't wish to answer"];
  assert.deepEqual(matchOption("Prefer not to say", gender), { index: 3, tier: 3 });
  assert.deepEqual(matchOption("Decline to self-identify", ["Yes", "No", "I prefer not to answer"]), { index: 2, tier: 3 });
  assert.equal(matchOption("Prefer not to say", ["Male", "Female"]), null);
  assert.equal(matchOption("Prefer not to say", ["I don't wish to answer", "Decline to self-identify"]), null, "two decline options: a human picks");
  assert.equal(matchOption("Not sure", ["I prefer not to say", "Other"]), null);
  assert.equal(matchOption("Decline", ["Accept", "Prefer not to say"]), null, "declining what is not said");
  assert.equal(matchOption("Prefer not to say", ["I do not want to receive text messages", "Yes"]), null);
  assert.equal(matchOption("Other", ["Other (prefer not to say)", "Something else"]), null);
  assert.equal(matchOption("United States", ["Decline to state", "United States of America"]).index, 1);
});

test("options: samePlace matches a state, province or territory to its code and keeps country groups", () => {
  for (const [a, b] of [["IL", "Illinois"], [" Ontario", "ON"], ["WA", "Washington"], ["WA", "Western Australia"], ["KA", "Karnataka"],
    ["Québec", "QC"], ["NSW", "New South Wales"], ["United States", "USA"], ["Springfield", "springfield"], ["IN", "India"],
    ["CA", "Canada"]]) {
    assert.equal(samePlace(a, b), true, `${a} / ${b}`);
  }
  for (const [a, b] of [["Illinois", "Indiana"], ["Indiana", "India"], ["California", "Canada"], ["Washington", "Western Australia"], ["", "IL"], ["IL", ""]]) {
    assert.equal(samePlace(a, b), false, `${a} / ${b}`);
  }
});
