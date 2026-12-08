import os
import unittest
from unittest import mock

from ai_dev import texts


class TextsTest(unittest.TestCase):
    def test_russian_is_the_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RATCHET_LANGUAGE", None)
            self.assertEqual("ru", texts.language())
            self.assertEqual("Замечаний в отчётах этого раунда: 2.", texts.text("round.findings", count=2))
            self.assertEqual("ошибка авторизации", texts.reason("auth"))

    def test_english_when_asked(self):
        with mock.patch.dict(os.environ, {"RATCHET_LANGUAGE": " EN "}):
            self.assertEqual("en", texts.language())
            self.assertEqual("Findings in this round's reports: 2.", texts.text("round.findings", count=2))
            self.assertEqual(
                "Review, round 1 · anthropic-fable: a → b. Reason: auth",
                texts.text("route.switch", n=1, slot="anthropic-fable", source="a", target="b", reason="auth"))
            self.assertEqual("authorization failed", texts.reason("auth"))

    def test_an_unknown_language_falls_back_to_russian(self):
        with mock.patch.dict(os.environ, {"RATCHET_LANGUAGE": "de"}):
            self.assertEqual("ru", texts.language())

    def test_both_languages_have_the_same_texts_and_placeholders(self):
        import string
        self.assertEqual(set(texts.TEXTS["ru"]), set(texts.TEXTS["en"]))
        self.assertEqual(set(texts.REASONS["ru"]), set(texts.REASONS["en"]))
        fields = lambda value: {name for _, name, _, _ in string.Formatter().parse(value) if name}
        for key, value in texts.TEXTS["ru"].items():
            self.assertEqual(fields(value), fields(texts.TEXTS["en"][key]), key)


if __name__ == "__main__":
    unittest.main()
