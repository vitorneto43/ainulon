import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import sites  # noqa: E402


class CleanDomainTest(unittest.TestCase):
    def test_normalizes(self):
        self.assertEqual(sites.clean_domain("https://www.Exemplo.com.br/loja"), "exemplo.com.br")
        self.assertEqual(sites.clean_domain("blog.site.io"), "blog.site.io")

    def test_rejects(self):
        for value in ["127.0.0.1", "localhost", "intranet.local", "exemplo", "", "a b.com"]:
            with self.assertRaises(sites.SiteError, msg=value):
                sites.clean_domain(value)


class HelpersTest(unittest.TestCase):
    def test_covers_subdomains_only(self):
        self.assertTrue(sites.covers("python.org", "python.org"))
        self.assertTrue(sites.covers("python.org", "docs.python.org"))
        self.assertFalse(sites.covers("python.org", "evilpython.org"))

    def test_sitemap_must_be_same_site(self):
        self.assertEqual(
            sites.clean_sitemap("https://www.loja.com.br/sitemap.xml", "loja.com.br"),
            "https://www.loja.com.br/sitemap.xml",
        )
        with self.assertRaises(sites.SiteError):
            sites.clean_sitemap("https://outro.com/sitemap.xml", "loja.com.br")
        self.assertIsNone(sites.clean_sitemap("", "loja.com.br"))

    def test_meta_tag_any_attribute_order(self):
        token = "abc123"
        self.assertTrue(sites.page_has_meta(f'<meta content="{token}" name="ainulon-site-verification">', token))
        self.assertTrue(sites.page_has_meta(f"<META NAME='ainulon-site-verification' CONTENT='{token}'/>", token))
        self.assertFalse(sites.page_has_meta(f'<meta name="description" content="{token}">', token))
        self.assertFalse(sites.page_has_meta('<meta name="ainulon-site-verification" content="outro">', token))

    def test_private_hosts_are_not_fetched(self):
        self.assertIsNone(sites.fetch_text("http://localhost/", "localhost"))
        self.assertIsNone(sites.fetch_text("https://outro.com/", "loja.com.br"))

    def test_instructions(self):
        info = sites.instructions("loja.com.br", "tok")
        self.assertIn('content="tok"', info["meta_tag"])
        self.assertEqual(info["file_url"], "https://loja.com.br/ainulon-verification.txt")

    def test_token_is_random(self):
        self.assertNotEqual(sites.new_token(), sites.new_token())
        self.assertEqual(len(sites.new_token()), 32)


if __name__ == "__main__":
    unittest.main()
