import unittest

from language import audit


EN = b"Time Limit: 2 sec\n\nInput\n\nFormat:\n\nA B\n\nOutput\n\nSample Input 1\n1 2\n\nSample Output 1\n3\n"
RU = ("Time Limit: 2 sec\n\nВходные данные\n\nФормат.\n\nA B\n\nВыходные данные\n\n"
      "Пример ввода 1\n1 2\n\nПример вывода 1\n3\n").encode()


class LanguageFixtureTest(unittest.TestCase):
    def test_translation(self):
        self.assertEqual(audit(EN, RU)["sample_pairs"], 1)

    def test_reject_changed_bytes(self):
        for old, new in [(b"1 2", b"1  2"), (b"A B", b"B A"), (b"2 sec", b"3 sec")]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                audit(EN, RU.replace(old, new))


if __name__ == "__main__":
    unittest.main()
