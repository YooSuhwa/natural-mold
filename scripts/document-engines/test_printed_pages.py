import unittest

from hangul.printed_pages import page_text, verified_text


class TestPrintedText(unittest.TestCase):
    def test_url_line_joins_and_ligatures_need_independent_agreement(self):
        self.assertEqual(
            verified_text("solar\x02system/how-to-find office", "solar- system/how-to-ﬁnd oﬃce"),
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


class Glyph:
    def __init__(self, text, left, bottom):
        self.text = text
        self.box = (left, bottom, left + 8, bottom + 8)

    def get_bounds(self):
        return self.box

    def extract(self):
        return self.text


class Page:
    def __init__(self, objects, reading_order):
        self.objects = objects
        self.order = [objects[i] for i in reading_order]

    def get_objects(self, filter, textpage):
        return self.objects

    def get_text_bounded(self):
        return "".join(item.text for item in self.order)

    def count_chars(self):
        return len(self.order)

    def get_text_range(self, index, count):
        return self.order[index].text

    def get_textobj(self, index):
        return self.order[index]


class TestChartPage(unittest.TestCase):
    def test_recover_individually_drawn_kpi_only_when_both_readers_agree(self):
        objects = [Glyph(ch, i * 10, 50) for i, ch in enumerate("78.3%")]
        objects.extend([Glyph("모", 0, 20), Glyph("의", 10, 20)])
        page = Page(objects, [0, 5, 6, 1, 2, 3, 4])
        self.assertEqual(page_text(page, page, "78.3% 모의"), "78.3%모의")
        for src in ["87.3% 모의", "78.3%", "78.2% 모의"]:
            with self.assertRaises(ValueError):
                page_text(page, page, src)

    def test_same_row_swaps_overlap_repeats_and_missing_characters_are_rejected(self):
        objects = [Glyph("7", 0, 50), Glyph("8", 10, 50), Glyph("명", 10, 47)]
        for order in ([1, 0, 2], [0, 2, 1], [0, 0, 2], [0, 1]):
            page = Page(objects, order)
            with self.subTest(order=order), self.assertRaises(ValueError):
                page_text(page, page, "78명")
