import hashlib
import hmac
import json
import os
import time
import unittest

import ads


class AdsTests(unittest.TestCase):
    def setUp(self):
        os.environ["AUTH_SECRET"] = "a-test-secret-123456"

    def test_keywords_are_folded_and_limited(self):
        self.assertEqual(ads.clean_keywords("Condomínio, IMÓVEIS;  apto "), ["condominio", "imoveis", "apto"])
        with self.assertRaises(ads.AdsError):
            ads.clean_keywords([f"k{i}x" for i in range(11)])

    def test_password_and_token(self):
        h = ads.hash_password("senha-forte")
        self.assertTrue(ads.check_password("senha-forte", h))
        self.assertFalse(ads.check_password("outra", h))
        self.assertEqual(ads.read_token("Bearer " + ads.make_token(7)), 7)
        with self.assertRaises(ads.AdsError):
            ads.read_token("Bearer 7.9999999999.bad")

    def test_query_phrases(self):
        self.assertIn("camisa de", ads._query_phrases("Camisa de time"))
        self.assertIn("palmeiras", ads._query_phrases("PALMEIRAS hoje"))

    def test_webhook_signature(self):
        body = json.dumps({"type": "x"}).encode()
        t = str(int(time.time()))
        sig = hmac.new(b"whsec", f"{t}.".encode() + body, hashlib.sha256).hexdigest()
        self.assertEqual(ads.verify_webhook(body, f"t={t},v1={sig}", "whsec")["type"], "x")
        with self.assertRaises(ads.AdsError):
            ads.verify_webhook(body, f"t={t},v1=00", "whsec")


if __name__ == "__main__":
    unittest.main()
