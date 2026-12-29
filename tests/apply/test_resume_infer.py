from __future__ import annotations

import io
import os
import random
import shutil
import tempfile
import time
import unittest
import zipfile
import zlib
from datetime import date
from pathlib import Path
from unittest import mock

from jobwatch.apply import resolver, resume_infer as ri
from jobwatch.apply.answers import default_answers
from jobwatch.apply.forms import Question

FIX = Path(__file__).parent / "fixtures" / "resume"
NOW = date(2025, 6, 15)


def _no_network(*_a, **_k):
    raise AssertionError("network access attempted")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="jobwatch-resume-"))
        for target in ("socket.socket.connect", "socket.create_connection", "socket.getaddrinfo"):
            p = mock.patch(target, _no_network)
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, name: str, data: bytes) -> Path:
        p = self.tmp / name
        p.write_bytes(data)
        return p

    def facts(self, text: str = None):
        if text is None:
            text = (FIX / "resume.txt").read_text(encoding="utf-8")
        return ri.extract_facts(text, now=NOW)


# ------------------------------------------------------------------------------------------------------------------ builders
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _para(text: str) -> str:
    return f"<w:p><w:r><w:t xml:space=\"preserve\">{text}</w:t></w:r></w:p>"


def make_docx(body: str, rels: str = "", header: str = "", footer: str = "") -> bytes:
    doc = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{W_NS}" xmlns:r="{R_NS}">'
           f"<w:body>{body}</w:body></w:document>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", doc)
        z.writestr("word/_rels/document.xml.rels",
                   '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   f"{rels}</Relationships>")
        if header:
            z.writestr("word/header1.xml", f'<w:hdr xmlns:w="{W_NS}">{header}</w:hdr>')
        if footer:
            z.writestr("word/footer1.xml", f'<w:ftr xmlns:w="{W_NS}">{footer}</w:ftr>')
    return buf.getvalue()


def _pdf_str(s: str) -> bytes:
    return b"(" + s.encode("cp1252").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"


def make_pdf(content: bytes, compress: bool = False, fonts: bytes = b"/F1 4 0 R", extra=()) -> bytes:
    stream = zlib.compress(content) if compress else content
    filt = b"/Filter /FlateDecode " if compress else b""
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << " + fonts + b" >> >> /Contents 5 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Length %d %s>>\nstream\n" % (len(stream), filt) + stream + b"\nendstream"]
    objs.extend(extra)
    out = bytearray(b"%PDF-1.4\n")
    for n, body in enumerate(objs, 1):
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    out += b"trailer\n<< /Root 1 0 R >>\n%%EOF\n"
    return bytes(out)


def pdf_lines(lines) -> bytes:
    return b"BT /F1 11 Tf 14 TL 72 760 Td " + b" ".join(_pdf_str(ln) + b" Tj T*" for ln in lines) + b" ET"


# ------------------------------------------------------------------------------------------------------------- extraction
class ReadTextTests(Base):
    def test_txt_fixture(self):
        t = ri.read_resume_text(FIX / "resume.txt")
        self.assertIn("Senior Software Engineer, Acme Corp", t)
        self.assertIn("Mar 2018 – Dec 2021", t)

    def test_markdown_links_keep_targets(self):
        p = self.write("cv.md", b"# Test User\n\n[My portfolio](https://testuser.example.dev) and some more resume words here.\n")
        t = ri.read_resume_text(p)
        self.assertIn("My portfolio https://testuser.example.dev", t)

    def test_rtf_strips_control_words(self):
        t = ri.read_resume_text(FIX / "resume.rtf")
        self.assertIn("Café ordering APIs", t)
        self.assertIn("Mumbai, India • test@example.com", t)
        self.assertIn("Feb 2019 – Present", t)
        self.assertIn("https://github.com/testuser", t)       # HYPERLINK field target kept
        for junk in ("Helvetica", "Sample Writer", "\\par", "red0", "fs22"):
            self.assertNotIn(junk, t)
        f = self.facts(t)
        self.assertEqual(f.links["github"].value, "https://github.com/testuser")
        self.assertEqual(f.education[0].level, "master")

    def test_docx_paragraphs_tables_headers_and_hyperlinks(self):
        body = (_para("SUMMARY") + _para("Engineer with 5 years of experience.") + _para("EXPERIENCE") +
                "<w:tbl><w:tr><w:tc>" + _para("Software Engineer") + "</w:tc><w:tc>" + _para("Acme Corp") + "</w:tc><w:tc>" +
                _para("Jan 2020 - Present") + "</w:tc></w:tr></w:tbl>" +
                '<w:p><w:hyperlink r:id="rId9"><w:r><w:t>My LinkedIn</w:t></w:r></w:hyperlink></w:p>' +
                "<w:p><w:r><w:t>Python</w:t></w:r><w:r><w:tab/><w:t>Docker</w:t></w:r></w:p>")
        rels = ('<Relationship Id="rId9" Type="hyperlink" Target="https://www.linkedin.com/in/test-user" TargetMode="External"/>'
                '<Relationship Id="rId2" Type="styles" Target="styles.xml"/>')
        p = self.write("cv.docx", make_docx(body, rels, header=_para("Test User | test@example.com")))
        t = ri.read_resume_text(p)
        self.assertIn("Software Engineer | Acme Corp | Jan 2020 - Present", t)
        self.assertIn("Python Docker", t)
        self.assertIn("https://www.linkedin.com/in/test-user", t)
        self.assertIn("test@example.com", t)
        self.assertNotIn("styles.xml", t)
        f = self.facts(t)
        self.assertEqual(f.links["linkedin"].value, "https://www.linkedin.com/in/test-user")
        self.assertEqual((f.roles[0].title, f.roles[0].company, f.roles[0].start, f.roles[0].end),
                         ("Software Engineer", "Acme Corp", "2020-01", None))

    def test_pdf_uncompressed_operators(self):
        content = (b"BT /F1 11 Tf 72 760 Td (Test User) Tj ET\n"
                   b"BT /F1 11 Tf 72 740 Td [(Acme) -300 (Corp) 20 (oration)] TJ ET\n"
                   b"BT /F1 11 Tf 14 TL 72 720 Td <53656e696f7220456e67696e656572> Tj (Python \\(6 years\\)) ' "
                   b"(Caf\\351 menu) ' ET")
        t = ri.read_resume_text(self.write("cv.pdf", make_pdf(content)))
        self.assertEqual(t.splitlines(), ["Test User", "Acme Corporation", "Senior Engineer", "Python (6 years)", "Café menu"])

    def test_pdf_flate_resume(self):
        lines = (FIX / "resume.txt").read_text(encoding="utf-8").splitlines()
        t = ri.read_resume_text(self.write("cv.pdf", make_pdf(pdf_lines(lines), compress=True)))
        self.assertIn("Senior Software Engineer, Acme Corp", t)
        self.assertIn("Mar 2018 – Dec 2021", t)
        self.assertEqual(self.facts(t).years_experience.value, self.facts().years_experience.value)

    def test_pdf_tounicode_two_byte_font(self):
        cmap = (b"/CIDInit /ProcSet findresource begin begincmap 1 begincodespacerange <0000> <FFFF> endcodespacerange "
                b"2 beginbfchar <0001> <0041> <0002> <0063> endbfchar 1 beginbfrange <0010> <0012> <006D> endbfrange endcmap end")
        cz = zlib.compress(cmap)
        font = b"<< /Type /Font /Subtype /Type0 /BaseFont /Sample /Encoding /Identity-H /ToUnicode 7 0 R >>"
        tounicode = b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(cz) + cz + b"\nendstream"
        text = b"<0001000200020010> Tj"  # A c c m
        content = b"BT /F2 11 Tf 72 760 Td " + text + b" /F1 11 Tf ( and plenty of ordinary resume words) Tj ET"
        t = ri.read_resume_text(self.write("cv.pdf", make_pdf(content, fonts=b"/F1 4 0 R /F2 6 0 R", extra=(font, tounicode))))
        self.assertTrue(t.startswith("Accm"), t)

    def test_pdf_cid_font_without_tounicode_gives_empty(self):
        content = b"BT /F1 11 Tf 72 760 Td " + b" ".join(b"<00%02x00%02x00%02x> Tj T*" % (i, i + 1, i + 2) for i in range(3, 90)) + b" ET"
        self.assertEqual(ri.read_resume_text(self.write("cv.pdf", make_pdf(content))), "")

    def _fast_empty(self, path, **kw):
        t0 = time.monotonic()
        self.assertEqual(ri.read_resume_text(path, **kw), "")
        self.assertLess(time.monotonic() - t0, 3.0)

    def test_garbage_inputs_return_empty_quickly(self):
        rnd = random.Random(7)
        junk = bytes(rnd.getrandbits(8) for _ in range(200_000))
        for name in ("a.pdf", "a.docx", "a.rtf", "a.txt", "a.bin"):
            self._fast_empty(self.write(name, junk))
        self._fast_empty(self.write("trunc.pdf", make_pdf(pdf_lines(["Test User", "Acme Corp"]), compress=True)[:150]))
        self._fast_empty(self.write("objs.pdf", b"%PDF-1.4\n" + b"1 0 obj << /Type /Page /Contents 1 0 R >> stream\n" * 60_000))
        self._fast_empty(self.write("legacy.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"Test User resume words " * 50))
        self._fast_empty(self.write("empty.txt", b""))

    def test_flate_bomb_pdf_is_capped(self):
        bomb = zlib.compress(b"BT (A) Tj ET " + b" " * 80_000_000, 9)
        head = b"%PDF-1.4\n1 0 obj\n<< /Type /Page /Contents 2 0 R >>\nendobj\n2 0 obj\n"
        p = self.write("bomb.pdf", head + b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(bomb) + bomb + b"\nendstream\nendobj\n")
        self.assertLess(p.stat().st_size, 200_000)
        self._fast_empty(p)

    def test_zip_bomb_docx_is_capped(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("word/document.xml", b"<w:document>" + b" " * 40_000_000 + b"</w:document>")
        p = self.write("bomb.docx", buf.getvalue())
        self.assertLess(p.stat().st_size, 200_000)
        self._fast_empty(p)

    def test_docx_entity_expansion_rejected(self):
        body = '<!DOCTYPE x [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]>'
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("word/document.xml", f'<?xml version="1.0"?>{body}<w:document xmlns:w="{W_NS}"><w:body>'
                                            f"{_para('&b;&b;&b; resume words for Test User')}</w:body></w:document>")
        self._fast_empty(self.write("ent.docx", buf.getvalue()))

    def test_utf16_docx_entity_bomb_rejected(self):
        body = '<!DOCTYPE x [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;"><!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;">]>'
        doc = (f'<?xml version="1.0" encoding="UTF-16"?>{body}<w:document xmlns:w="{W_NS}"><w:body>'
               f"{_para('&c;&c;&c; resume words for Test User, Backend Engineer')}</w:body></w:document>")
        for enc in ("utf-16", "utf-16-le", "utf-16-be"):
            raw = doc.encode(enc)
            self.assertNotIn(b"<!DOCTYPE", raw)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("word/document.xml", (b"\xff\xfe" if enc == "utf-16-le" else b"\xfe\xff" if enc == "utf-16-be" else b"") + raw)
            with self.subTest(enc=enc):
                self._fast_empty(self.write(f"ent16-{enc}.docx", buf.getvalue()))

    def test_xml_parts_refuse_any_doctype_but_parse_plain_xml(self):
        self.assertIsNone(ri._xml('<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE r><r>x</r>'.encode("utf-16")))
        self.assertIsNone(ri._xml(b'<!DOCTYPE r SYSTEM "file:///etc/hosts"><r/>'))
        self.assertEqual(ri._xml('<?xml version="1.0" encoding="UTF-16"?><r>x</r>'.encode("utf-16")).text, "x")
        self.assertEqual(ri._xml(b"<r><s>y</s></r>").find("s").text, "y")

    def test_non_regular_files_and_size_cap(self):
        self._fast_empty(self.tmp)
        self._fast_empty(self.tmp / "missing.txt")
        self._fast_empty(FIX / "resume.txt", max_bytes=100)
        if hasattr(os, "mkfifo"):
            fifo = self.tmp / "pipe.txt"
            os.mkfifo(fifo)
            self._fast_empty(fifo)                  # a FIFO would block forever if it were opened


# --------------------------------------------------------------------------------------------------------------------- facts
class FactsTests(Base):
    def test_contacts_and_links(self):
        f = self.facts()
        self.assertEqual([e.value for e in f.emails], ["test@example.com"])
        self.assertEqual([p.value for p in f.phones], ["+91 98765 43210"])
        self.assertEqual(f.links["linkedin"].value, "https://www.linkedin.com/in/test-user")
        self.assertEqual(f.links["github"].value, "https://github.com/testuser")
        self.assertEqual(f.links["website"].value, "https://testuser.example.dev")
        self.assertEqual(f.name.value, "Test User")
        for fact in [*f.emails, *f.links.values()]:
            self.assertLessEqual(len(fact.evidence), 80)
            self.assertTrue(0 <= fact.confidence <= 1)

    def test_company_urls_in_experience_are_not_the_website(self):
        f = self.facts("Test User\ntest@example.com\n\nEXPERIENCE\nEngineer, Acme Corp (https://acme.example.com) 2019 - 2021\n")
        self.assertNotIn("website", f.links)
        f = self.facts("Test User\n\nEXPERIENCE\nEngineer at Acme Corp 2019 - 2021\n\nPortfolio: testuser.example.dev\n")
        self.assertEqual(f.links["website"].value, "https://testuser.example.dev")

    def test_location(self):
        f = self.facts()
        self.assertEqual((f.city.value, f.country.value), ("Bengaluru", "India"))
        self.assertLess(f.city.confidence, ri.FILL_CONFIDENCE)       # header guess: confirm once
        f = self.facts("Test User\nLocation: London\n\nEXPERIENCE\nEngineer, Acme Corp, Berlin  2019 - 2021\n")
        self.assertEqual((f.city.value, f.country.value), ("London", "United Kingdom"))

    def test_roles_and_total_years_merge_overlaps_and_skip_internships(self):
        f = self.facts()
        got = [(r.title, r.company, r.start, r.end) for r in f.roles]
        self.assertEqual(got, [("Senior Software Engineer", "Acme Corp", "2021-01", None),
                               ("Software Engineer", "Example Labs", "2018-03", "2021-12"),
                               ("Software Engineering Intern", "Sample Systems", "2017-06", "2017-08")])
        # Mar 2018 .. Jun 2025 (Present = now) with the 2021 overlap counted once = 88 months; intern months excluded
        self.assertAlmostEqual(f.years_experience.value, 88 / 12, places=2)
        self.assertEqual(f.years_experience.confidence, 0.95)      # agrees with "6+ years of experience"

    def test_date_formats_present_and_year_only(self):
        text = ("EXPERIENCE\nStaff Engineer - Acme Corp - Jan 2019 - Present\n- things\n"
                "Engineer | Example Labs | Jun 2020 to Dec 2021\n"
                "Developer, Sample Systems, 2015-2018\n\nEDUCATION\nB.Tech, Acme University, 2011 - 2015\n")
        f = self.facts(text)
        # Jan 2019..Jun 2025 = 78 months (the 2020-21 role lies inside it), 2015-2018 = 36 months
        self.assertAlmostEqual(f.years_experience.value, 114 / 12, places=2)
        self.assertEqual(f.years_experience.confidence, 0.75)      # year-only range: suggestion, not a fill
        self.assertEqual(f.roles[0].months, 78)
        f2 = ri.extract_facts(text, now=date(2026, 6, 15))
        self.assertAlmostEqual(f2.years_experience.value, 126 / 12, places=2)

    def test_explicit_statement_disagreeing_with_dates_is_low_confidence(self):
        f = self.facts("SUMMARY\n12 years of experience in software.\n\nEXPERIENCE\nEngineer, Acme Corp, Mar 2021 - Present\n")
        self.assertEqual(f.years_experience.confidence, 0.6)
        self.assertLess(f.years_experience.value, 12)
        f = self.facts("Engineer with 3 years of experience with Python.\n")
        self.assertIsNone(f.years_experience)                       # skill-specific, not total

    def test_skill_aliases(self):
        f = self.facts()
        for canon in ("kubernetes", "javascript", "go", "postgresql", "python", "java", "aws", "docker", "terraform", "mysql",
                      "redis", "kafka", "spring", "react", "typescript", "git"):
            self.assertIn(canon, f.skills, canon)
        f = self.facts("SKILLS\nC++, C#, Node.js, sklearn, R, C\n\nWe react to incidents quickly and stay at the helm of R&D in Go-to market.\n")
        self.assertTrue({"c++", "c#", "node.js", "scikit-learn", "r", "c"} <= set(f.skills))
        self.assertNotIn("react", f.skills)
        self.assertNotIn("helm", f.skills)
        self.assertNotIn("go", f.skills)

    def test_per_skill_years(self):
        f = self.facts()
        self.assertEqual((f.skills["python"].years, f.skills["python"].years_confidence), (6.0, 0.9))
        self.assertEqual(f.skills["java"].years, 4.0)
        self.assertEqual((f.skills["go"].years, f.skills["go"].years_confidence), (4.5, 0.8))    # tied to the dated Acme role
        self.assertAlmostEqual(f.skills["mysql"].years, 46 / 12, places=2)
        self.assertIsNone(f.skills["docker"].years)
        f = self.facts("SUMMARY\nI have 5 years of experience with Django and a love of tea.\nRust: 2 yrs\n")
        self.assertEqual(f.skills["django"].years, 5.0)
        self.assertEqual(f.skills["rust"].years, 2.0)

    def test_education_variants(self):
        e = self.facts().education[0]
        self.assertEqual((e.degree, e.level, e.field, e.institution, e.graduation_year),
                         ("Bachelor of Technology", "bachelor", "Computer Science", "Acme University", 2018))
        self.assertGreaterEqual(e.confidence, ri.FILL_CONFIDENCE)
        f = self.facts("EDUCATION\nAcme University\nM.S. Computer Science, 2020\nSample College\nB.Tech (Electronics), 2018\n")
        got = [(x.level, x.field, x.institution, x.graduation_year) for x in f.education]
        self.assertEqual(got, [("master", "Computer Science", "Acme University", 2020),
                               ("bachelor", "Electronics", "Sample College", 2018)])
        f = self.facts("EDUCATION\nMaster of Science in Data Science, Acme University, Expected 2027\n")
        self.assertEqual(f.education[0].graduation_year, 2027)
        self.assertLess(f.education[0].confidence, ri.FILL_CONFIDENCE)

    def test_certifications(self):
        self.assertEqual([c.value for c in self.facts().certifications], ["AWS Certified Solutions Architect – Associate (2022)"])

    def test_empty_text(self):
        f = ri.extract_facts("", now=NOW)
        self.assertEqual((f.roles, f.skills, f.years_experience), ([], {}, None))


# ------------------------------------------------------------------------------------------------------------------ location
def place(f):
    return tuple(getattr(f, k).value if getattr(f, k) else None for k in ("city", "region", "postal_code", "country"))


class LocationTests(Base):
    def test_us_header_with_state_code_and_zip_beats_the_employer_town(self):
        f = self.facts("Test User\nSeattle, WA 98101 | test@example.com | +1 206 555 0100\n\nEXPERIENCE\n"
                       "Senior Engineer, Acme Corp, Austin, TX   Jan 2020 - Present\n- Built services.\n")
        self.assertEqual(place(f), ("Seattle", "Washington", "98101", "United States"))
        self.assertEqual((f.city.confidence, f.region.confidence, f.country.confidence), (0.75, 0.75, 0.7))   # country inferred
        self.assertIn("Seattle, WA 98101", f.city.evidence)
        for k in ("city", "region", "postal_code", "country"):
            self.assertLess(getattr(f, k).confidence, ri.FILL_CONFIDENCE, k)
        f = self.facts("Test User\nSeattle, WA | test@example.com\n\nEXPERIENCE\nAcme Corp\nLocation: Austin, TX\n"
                       "Software Engineer\nDenver, CO\n")
        self.assertEqual((place(f), f.city.confidence), (("Seattle", "Washington", None, "United States"), 0.75))
        f = self.facts("Test User\nSeattle, WA | test@example.com\nSoftware Engineer, Acme Corp, Austin, TX   Jan 2020 - Present\n")
        self.assertEqual((place(f), f.city.confidence), (("Seattle", "Washington", None, "United States"), 0.75))  # no headings

    def test_city_state_country_and_separators(self):
        f = self.facts("Test User\ntest@example.com\nSpringfield, Illinois, United States\n")
        self.assertEqual(place(f), ("Springfield", "Illinois", None, "United States"))
        self.assertEqual(f.country.confidence, 0.75)                  # stated outright, so not lowered as an inference
        f = self.facts("Test User • Austin, TX • test@example.com\n")
        self.assertEqual(place(f), ("Austin", "Texas", None, "United States"))
        f = self.facts("Test User\n📍 Denver, CO 80202 ✉ test@example.com\n")
        self.assertEqual(place(f), ("Denver", "Colorado", "80202", "United States"))

    def test_indian_address_with_pin(self):
        f = self.facts("Test User\nFlat 3, Example Residency, Koramangala, Bengaluru 560034, Karnataka, India\n+91 98765 43210\n")
        self.assertEqual(place(f), ("Bengaluru", "Karnataka", "560034", "India"))
        f = self.facts("Test User\nPune, MH - 411 001 | test@example.com\n")
        self.assertEqual(place(f), ("Pune", "Maharashtra", "411 001", "India"))
        self.assertEqual(self.facts("Test User\nHyderabad, TS 500081\n").region.value, "Telangana")

    def test_uk_postcode_names_the_country_and_a_street_line_is_skipped(self):
        f = self.facts("Test User\n221B Example Street\nLondon NW1 6XE\ntest@example.com\n")
        self.assertEqual(place(f), ("London", None, "NW1 6XE", "United Kingdom"))
        self.assertEqual(f.country.confidence, 0.75)                  # the postcode format is unambiguous

    def test_canadian_province_and_postal_code(self):
        f = self.facts("Test User\nToronto, ON M5V 2T6 | test@example.com\n")
        self.assertEqual(place(f), ("Toronto", "Ontario", "M5V 2T6", "Canada"))
        f = self.facts("Test User\nLondon, ON\n")
        self.assertEqual(place(f), ("London", "Ontario", None, "Canada"))       # the province beats the city table

    def test_abbreviations_are_normalised_only_when_verified(self):
        self.assertEqual(place(self.facts("Test User\nPerth WA 6000\n")), ("Perth", "Western Australia", "6000", "Australia"))
        self.assertEqual(place(self.facts("Test User\nToronto, ON, CA\n")), ("Toronto", "Ontario", None, "Canada"))
        self.assertEqual(place(self.facts("Test User\nBerlin, DE, Germany\n")), ("Berlin", None, None, "Germany"))
        f = self.facts("Test User\nMunich, Bavaria, Germany\n")
        self.assertEqual(place(f), ("Munich", "Bavaria", None, "Germany"))
        self.assertEqual(f.region.confidence, 0.65)                   # kept as written, not from a table
        f = self.facts("Test User\nAtlanta, Georgia\n")
        self.assertEqual(place(f), ("Atlanta", "Georgia", None, None))          # also a country: never read as one

    def test_labelled_lines_and_phrases(self):
        f = self.facts("Test User\nSoftware Engineer\n\nSUMMARY\nBackend engineer based in Pune, India with 6 years of experience.\n")
        self.assertEqual(place(f), ("Pune", None, None, "India"))
        self.assertEqual(f.city.confidence, 0.8)
        f = self.facts("Test User\nPermanent address: Jaipur, Rajasthan\nCurrent address: 12 Example Road, Pune, Maharashtra\n")
        self.assertEqual(place(f), ("Pune", "Maharashtra", None, "India"))
        f = self.facts("Test User\nOpen to relocation to Berlin | Currently in Kochi, Kerala\n")
        self.assertEqual(place(f), ("Kochi", "Kerala", None, "India"))
        f = self.facts("Test User\nLocation: Springfield\n")
        self.assertEqual(place(f), ("Springfield", None, None, None))

    def test_conflicting_places(self):
        self.assertEqual(place(self.facts("Test User\nPune, India | Seattle, WA\n")), (None, None, None, None))
        self.assertEqual(place(self.facts("Test User\nSpringfield, IL\ntest@example.com | Springfield, MO\n")),
                         (None, None, None, None))
        f = self.facts("Test User\nSeattle, WA | test@example.com\n\nSUMMARY\nCurrent location: Pune, India\n")
        self.assertEqual(place(f), ("Pune", None, None, "India"))
        self.assertEqual((f.city.confidence, f.country.confidence), (0.6, 0.6))  # flagged: the header says otherwise

    def test_no_location_anywhere(self):
        text = ("Test User, MA\n+44 20 7946 0000 | test@example.com\n\nSKILLS\nPython, Go, MS\n\n"
                "EXPERIENCE\nEngineer, Acme Corp   2019 - 2021\n")
        f = self.facts(text)
        self.assertEqual(place(f), (None, None, None, None))           # never from a phone prefix, a name or a skill list
        keys = {s.key for s in ri.suggest_answers(f, default_answers())}
        self.assertFalse(keys & {"city", "region", "postal_code", "country"})

    def test_a_place_only_in_an_entry_is_a_low_confidence_suggestion(self):
        f = self.facts("Test User\ntest@example.com\n\nEXPERIENCE\nSoftware Engineer, Acme Corp, Austin, TX   Jan 2020 - Present\n")
        self.assertEqual(place(f), ("Austin", "Texas", None, "United States"))
        self.assertEqual((f.city.confidence, f.country.confidence), (0.4, 0.35))
        sug = {s.key: s for s in ri.suggest_answers(f, default_answers())}
        self.assertTrue(sug["city"].needs_confirmation)
        self.assertEqual(sug["city"].confidence, 0.4)
        f = self.facts("Test User\nSenior Engineer at Acme Corp, Austin, TX\n")
        self.assertEqual(f.city.confidence, 0.4)                       # a title at a company is an entry, even in the header
        two = self.facts("Test User\ntest@example.com\n\nEXPERIENCE\nEngineer, Acme Corp, Austin, TX   2019 - 2021\n"
                         "Engineer, Acme Corp, Denver, CO   2016 - 2019\n\nEDUCATION\nB.Tech, Acme University, Pune 2012 - 2016\n")
        self.assertEqual(place(two), (None, None, None, None))

    def test_footer_and_contact_section(self):
        f = self.facts("Test User\n\nEXPERIENCE\nEngineer, Acme Corp, Austin, TX   2019 - Present\n\nSKILLS\nPython\n\n"
                       "Denver, CO 80202\n")
        self.assertEqual(place(f), ("Denver", "Colorado", "80202", "United States"))
        self.assertEqual(f.city.confidence, 0.7)
        f = self.facts("Test User\n\nEXPERIENCE\nEngineer, Acme Corp, Austin, TX   2019 - Present\n\nCONTACT\nDenver, CO\n"
                       "test@example.com\n")
        self.assertEqual(place(f)[:2], ("Denver", "Colorado"))

    def test_docx_header_and_footer_are_read_in_page_order(self):
        body = (_para("Test User") + _para("EXPERIENCE") + _para("Engineer, Acme Corp, Austin, TX   Jan 2020 - Present") +
                _para("SKILLS") + _para("Python, Docker"))
        t = ri.read_resume_text(self.write("h.docx", make_docx(body, header=_para("Test User | Denver, CO 80202 | test@example.com"))))
        self.assertTrue(t.startswith("Test User | Denver, CO 80202"), t)
        self.assertEqual(place(self.facts(t)), ("Denver", "Colorado", "80202", "United States"))
        t = ri.read_resume_text(self.write("f.docx", make_docx(body, footer=_para("Denver, CO 80202 · test@example.com"))))
        self.assertTrue(t.endswith("Denver, CO 80202 · test@example.com"), t)
        f = self.facts(t)
        self.assertEqual((place(f), f.city.confidence), (("Denver", "Colorado", "80202", "United States"), 0.7))

    def test_pdf_lines_including_a_name_run_into_the_town(self):
        lines = ["Test User", "Seattle, WA 98101 test@example.com", "", "EXPERIENCE",
                 "Engineer, Acme Corp, Austin, TX   Jan 2020 - Present"]
        t = ri.read_resume_text(self.write("cv.pdf", make_pdf(pdf_lines(lines), compress=True)))
        self.assertEqual(place(self.facts(t)), ("Seattle", "Washington", "98101", "United States"))
        content = (b"BT /F1 11 Tf 72 760 Td (Test User) Tj 200 0 Td (Seattle, WA) Tj ET\n"
                   b"BT /F1 11 Tf 72 740 Td (Backend engineer and plenty of ordinary resume words) Tj ET")
        t = ri.read_resume_text(self.write("one.pdf", make_pdf(content)))
        self.assertEqual(t.splitlines()[0], "Test User Seattle, WA")
        self.assertEqual(place(self.facts(t)), ("Seattle", "Washington", None, "United States"))


# --------------------------------------------------------------------------------------------------------------- suggestions
class SuggestTests(Base):
    def test_suggestions_for_empty_keys(self):
        sug = {s.key: s for s in ri.suggest_answers(self.facts(), default_answers())}
        self.assertEqual(sug["yoe"].value, 7)
        self.assertEqual(sug["graduation_year"].value, "2018")
        self.assertEqual(sug["university"].value, "Acme University")
        self.assertEqual(sug["degree"].value, "Bachelor of Technology in Computer Science")
        self.assertEqual(sug["current_company"].value, "Acme Corp")
        self.assertEqual(sug["current_title"].value, "Senior Software Engineer")
        self.assertEqual(sug["linkedin"].value, "https://www.linkedin.com/in/test-user")
        self.assertFalse(sug["yoe"].needs_confirmation)
        self.assertTrue(sug["city"].needs_confirmation)
        for s in sug.values():
            self.assertEqual(s.source, "resume")
            self.assertEqual(s.needs_confirmation, s.confidence < 0.85)
            self.assertLessEqual(len(s.evidence), 80)
        self.assertEqual(sug["rule:python"].value[0]["answer"], "6")
        self.assertEqual({r["kind"] for r in sug["rule:python"].value}, {"text", "select"})
        self.assertFalse(sug["rule:python"].needs_confirmation)
        self.assertTrue(sug["rule:go"].needs_confirmation)
        self.assertNotIn("rule:docker", sug)                       # no years stated or derivable
        self.assertNotIn("rule:javascript", sug)                   # 3 months: under a year is never rounded up

    def test_location_parts_wait_for_confirmation_and_respect_typed_values(self):
        loc = {"city", "region", "postal_code", "country"}
        f = self.facts("Test User\nSeattle, WA 98101 | test@example.com\n")
        a = dict(default_answers(), region="", postal_code="")
        self.assertTrue({"region", "postal_code"} <= set(ri.SUGGESTABLE_KEYS))
        sug = {s.key: s for s in ri.suggest_answers(f, a)}
        self.assertEqual({k: sug[k].value for k in loc},
                         {"city": "Seattle", "region": "Washington", "postal_code": "98101", "country": "United States"})
        self.assertTrue(all(sug[k].needs_confirmation and sug[k].source == "resume" for k in loc))
        merged = ri.apply_suggestions(a, list(sug.values()), ["region", "postal_code"])
        self.assertEqual((merged["region"], merged["postal_code"], merged["city"], merged["country"]), ("Washington", "98101", "", ""))
        agree = {s.key for s in ri.suggest_answers(f, dict(a, city="seattle", region="WA"))}
        self.assertEqual(agree & loc, {"postal_code", "country"})
        self.assertEqual({s.key for s in ri.suggest_answers(f, dict(a, country="USA"))} & loc, {"city", "region", "postal_code"})
        typed = dict(a, city="Portland")
        self.assertFalse({s.key for s in ri.suggest_answers(f, typed)} & loc)
        pending = ri.suggest_answers(f, typed)
        self.assertEqual(ri.apply_suggestions(typed, pending, [s.key for s in pending])["city"], "Portland")
        self.assertFalse({s.key for s in ri.suggest_answers(f, dict(a, region="Oregon"))} & loc)

    def test_never_overwrites_user_values(self):
        a = default_answers()
        a.update(linkedin="https://example.com/in/mine", yoe=3, university="Sample College", city="Pune")
        keys = {s.key for s in ri.suggest_answers(self.facts(), a)}
        self.assertFalse({"linkedin", "yoe", "university", "city"} & keys)
        a2 = default_answers()
        sug = ri.suggest_answers(self.facts(), a2)
        a2["city"] = "Pune"
        merged = ri.apply_suggestions(a2, sug, [s.key for s in sug])
        self.assertEqual(merged["city"], "Pune")
        self.assertEqual(merged["yoe"], 7)
        self.assertEqual(a2["yoe"], None)                          # pure: input untouched
        self.assertEqual(a2["rules"], [])

    def test_excluded_categories_never_inferred(self):
        text = ((FIX / "resume.txt").read_text(encoding="utf-8") +
                "\nOTHER\nVisa sponsorship: not required\nAuthorized to work in India: yes\nNotice period: 30 days\n"
                "Expected salary: 30 LPA\nCurrent CTC: 20 LPA\nWilling to relocate: yes\nGender: Male\nI consent to processing.\n")
        sug = ri.suggest_answers(self.facts(text), default_answers())
        for s in sug:
            self.assertTrue(s.key in ri.SUGGESTABLE_KEYS or s.key.startswith("rule:"), s.key)
            self.assertNotIn(s.key, ri.NEVER_INFERRED)
        merged = ri.apply_suggestions(default_answers(), sug + [ri.Suggestion("needs_sponsorship", False, confidence=1.0,
                                                                              needs_confirmation=False)],
                                      ["needs_sponsorship"] + [s.key for s in sug])
        for k in ri.NEVER_INFERRED:
            self.assertEqual(merged.get(k), default_answers().get(k), k)

    def test_only_accepted_keys_are_applied(self):
        sug = ri.suggest_answers(self.facts(), default_answers())
        merged = ri.apply_suggestions(default_answers(), sug, [s.key for s in sug if not s.needs_confirmation])
        self.assertEqual(merged["city"], "")
        self.assertEqual(merged["university"], "Acme University")
        self.assertEqual([r for r in merged["rules"] if r["answer"] == "4" and "golang" in r["match"]], [])

    def test_questions_limit_skill_rules_and_existing_rules_kept(self):
        qs = [Question("Years of experience with Python", True, "text"), Question("Do you have experience with Java?", True, "bool"),
              "How many years of Kafka?"]
        keys = {s.key for s in ri.suggest_answers(self.facts(), default_answers(), questions=qs) if s.key.startswith("rule:")}
        self.assertEqual(keys, {"rule:python", "rule:kafka"})
        a = default_answers()
        a["rules"] = [{"match": ri.skill_rule_regex("python"), "answer": "9", "kind": "text"}]
        self.assertNotIn("rule:python", {s.key for s in ri.suggest_answers(self.facts(), a)})

    def test_accepted_rules_drive_the_resolver(self):
        sug = ri.suggest_answers(self.facts(), default_answers())
        a = ri.apply_suggestions(default_answers(), sug, ["rule:python", "rule:python"])
        self.assertEqual(len(a["rules"]), 2)
        f = resolver.resolve(Question("Years of experience with Python*", True, "text"), a)
        self.assertEqual((f.value, f.how), ("6", "saved rule"))
        f = resolver.resolve(Question("How many years have you worked with Python?", True, "select",
                                      options=["0-2 years", "3-5 years", "6+ years"]), a)
        self.assertEqual(f.option, "6+ years")
        self.assertIsNone(resolver.resolve(Question("Do you have experience with Python?", True, "bool"), a))
        self.assertIsNone(resolver.resolve(Question("Describe your Python projects from the last few years", True, "text"), a))
        self.assertIsNone(resolver.resolve(Question("Years of experience with Java", True, "text"), a))


# ------------------------------------------------------------------------------------------------------------------ resolver
class ResolveTests(Base):
    def setUp(self):
        super().setUp()
        self.f = self.facts()

    def r(self, label, kind="text", options=None):
        return ri.resolve_from_resume(Question(label, True, kind, options=list(options or [])), self.f)

    def test_positive(self):
        f = self.r("Years of experience with Python")
        self.assertEqual(f.value, "6")
        self.assertTrue(f.how.startswith("resume:"))
        self.assertEqual(self.r("How many years of experience do you have in k8s?", "select",
                                ["Less than 1 year", "1-3 years", "4+ years"]), None)    # role-derived only: not a fill
        self.assertEqual(self.r("Do you have 5+ years of experience with Python?", "select", ["Yes", "No"]).option, "Yes")
        self.assertIsNone(self.r("Do you have 8+ years of experience with Python?", "select", ["Yes", "No"]))  # never a No
        self.assertIs(self.r("Do you have experience with Kubernetes?", "bool").value, True)
        self.assertEqual(self.r("Have you worked with Postgres?", "select", ["Yes", "No"]).option, "Yes")
        self.assertEqual(self.r("Highest level of education", "select", ["High School", "Bachelor's Degree", "Master's Degree"]).option,
                         "Bachelor's Degree")
        self.assertEqual(self.r("Graduation year").value, "2018")
        self.assertEqual(self.r("University").value, "Acme University")
        self.assertEqual(self.r("Degree").value, "Bachelor of Technology in Computer Science")
        self.assertTrue(ri.resolve_from_resume({"label": "Years of experience with Java", "kind": "text"}, self.f).how.startswith("resume:"))

    def test_negative(self):
        self.assertIsNone(self.r("Years of experience with Go"))                    # role-derived years: 0.8 < 0.85
        self.assertIsNone(self.r("How many years of Docker experience do you have?"))  # listed, but no years stated
        self.assertIsNone(self.r("Years of experience with Python and Java"))       # two skills: ambiguous
        self.assertIsNone(self.r("Years of experience with Haskell"))
        self.assertIsNone(self.r("Do you have experience with Haskell?", "bool"))    # absence is never a "No"
        self.assertIsNone(self.r("Experience with Python"))                         # neither yes/no nor a number
        self.assertIsNone(self.r("Describe your experience with Python", "textarea"))
        for label in ("Will you now or in the future require visa sponsorship?", "Are you authorized to work in India?",
                      "Expected salary (years of experience considered)", "Current CTC", "Notice period in days",
                      "Are you willing to relocate?", "Gender", "I consent to the processing of my data",
                      "Why do you want to work at Acme Corp?", "Years of experience"):
            for kind in ("text", "bool"):
                self.assertIsNone(self.r(label, kind), label)
        self.assertIsNone(ri.resolve_from_resume(Question("University", True, "text"), None))
        weak = self.facts("EDUCATION\nBachelor of Science\n")
        self.assertIsNone(ri.resolve_from_resume(Question("Highest level of education", True, "text"), weak))
        self.assertIsNone(ri.resolve_from_resume(Question("Graduation year", True, "text"), weak))


if __name__ == "__main__":
    unittest.main()
