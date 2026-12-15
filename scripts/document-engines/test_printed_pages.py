import unittest

from hangul.printed_pages import verified_text


class TestPrintedText(unittest.TestCase):
    def test_url_line_joins_and_ligatures_need_independent_agreement(self):
        self.assertEqual(
            verified_text(
                "solar\x02system/how-to-find office", "solar- system/how-to-ﬁnd oﬃce"
            ),
            "solar-system/how-to-findoffice",
        )

    def test_no_folding_of_numbers_missing_text_or_unconfirmed_hyphens(self):
        for first, second in [
            ("", ""),
            ("1", "①"),
            ("1", "１"),
            ("80%미", "80%미만"),
            ("solar\x02system", "solar system"),
            ("1.5", "1.6"),
            ("�", "�"),
        ]:
            with self.subTest(first=first), self.assertRaises(ValueError):
                verified_text(first, second)
