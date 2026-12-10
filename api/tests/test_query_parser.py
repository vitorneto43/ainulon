import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from query_parser import normalize_host, parse_date, parse_query  # noqa: E402


class ParseQueryTest(unittest.TestCase):
    def test_plain_text(self):
        q = parse_query("receita de bolo")
        self.assertEqual(q.text, "receita de bolo")
        self.assertEqual(q.positive_text, "receita de bolo")
        self.assertFalse(q.has_filters)

    def test_phrase_and_exclusion(self):
        q = parse_query('"bolo de cenoura" -chocolate -"sem gluten"')
        self.assertEqual(q.text, '"bolo de cenoura" -chocolate -"sem gluten"')
        self.assertEqual(q.positive_text, "bolo de cenoura")

    def test_or_is_kept_for_postgres_but_not_for_title_boost(self):
        q = parse_query("python OR java")
        self.assertEqual(q.text, "python OR java")
        self.assertEqual(q.positive_text, "python java")

    def test_site_operators(self):
        q = parse_query("python site:https://www.Python.org/docs -site:pinterest.com")
        self.assertEqual(q.sites, ["python.org"])
        self.assertEqual(q.exclude_sites, ["pinterest.com"])
        self.assertEqual(q.text, "python")

    def test_title_url_lang_tld(self):
        q = parse_query('intitle:"guia completo" inurl:blog lang:pt-BR tld:.br seo')
        self.assertEqual(q.intitle, ["guia completo"])
        self.assertEqual(q.inurl, ["blog"])
        self.assertEqual(q.langs, ["pt"])
        self.assertEqual(q.tlds, ["br"])
        self.assertEqual(q.text, "seo")

    def test_portuguese_aliases(self):
        q = parse_query("eleições idioma:pt depois:2024 antes:2024-06 titulo:resultado")
        self.assertEqual(q.langs, ["pt"])
        self.assertEqual(q.after, date(2024, 1, 1))
        self.assertEqual(q.before, date(2024, 6, 30))
        self.assertEqual(q.intitle, ["resultado"])

    def test_negative_title_and_url(self):
        q = parse_query("notícias -intitle:patrocinado -inurl:ads")
        self.assertEqual(q.exclude_intitle, ["patrocinado"])
        self.assertEqual(q.exclude_inurl, ["ads"])

    def test_unknown_operator_becomes_text(self):
        q = parse_query("horário 10:30 c++:")
        self.assertIn("10:30", q.text)
        self.assertIn("c++:", q.text)
        self.assertEqual(q.sites, [])

    def test_invalid_values_warn(self):
        q = parse_query("x site:http:// lang:portugues after:ontem tld:1")
        self.assertEqual(q.sites, [])
        self.assertEqual(len(q.warnings), 4)

    def test_only_filters(self):
        q = parse_query("site:exemplo.com.br")
        self.assertFalse(q.has_text)
        self.assertTrue(q.has_filters)

    def test_unclosed_quote(self):
        q = parse_query('"frase sem fim')
        self.assertEqual(q.text, '"frase sem fim"')

    def test_lone_symbols_do_not_count_as_text(self):
        q = parse_query("- + site:a.com")
        self.assertFalse(q.has_text)

    def test_filter_value_limit(self):
        q = parse_query(" ".join(f"site:s{i}.com" for i in range(30)))
        self.assertEqual(len(q.sites), 10)


class HelpersTest(unittest.TestCase):
    def test_normalize_host(self):
        self.assertEqual(normalize_host("HTTPS://WWW.Exemplo.com.br:443/a?b"), "exemplo.com.br")
        self.assertIsNone(normalize_host("exa mple.com"))
        self.assertIsNone(normalize_host("-bad-.com"))

    def test_parse_date(self):
        self.assertEqual(parse_date("2025"), date(2025, 1, 1))
        self.assertEqual(parse_date("2025", end=True), date(2025, 12, 31))
        self.assertEqual(parse_date("2024-02", end=True), date(2024, 2, 29))
        self.assertEqual(parse_date("2025-12", end=True), date(2025, 12, 31))
        self.assertEqual(parse_date("05/03/2025"), date(2025, 3, 5))
        self.assertIsNone(parse_date("2025-13-01"))
        self.assertIsNone(parse_date("ontem"))


if __name__ == "__main__":
    unittest.main()
