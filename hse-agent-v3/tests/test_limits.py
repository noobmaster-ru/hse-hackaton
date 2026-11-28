import unittest

from harness.runtime.limits import limit


class StatementLimits(unittest.TestCase):
    def test_labelled_limits_and_combined_metadata(self):
        for text in ('Лимиты первого этапа: 0,5 секунды CPU, 256 МиБ памяти.',
                     'Лимиты: 500 мс CPU, 0,25 ГиБ памяти.',
                     'Limits: 500 ms CPU, 256 MiB memory.',
                     '**Ограничение времени:** 0,5 с\n**Ограничение памяти:** 256 МБ',
                     'Time limit: 500 ms\nTime limit: 0.5 seconds\nMemory limit: 256 MB'):
            self.assertEqual(limit(text, 'cpu')['effective'], .5)
            self.assertEqual(limit(text, 'memory')['effective'], 268435456)

    def test_missing_invalid_and_conflicting_limits_fail_closed(self):
        for text, kind in [('Time limit: 1 s\nTime limit: 500 ms', 'cpu'), ('За 2 минуты', 'cpu'),
                           ('Размер входа 1 Мб', 'memory'), ('Time limit: 0 seconds', 'cpu'),
                           ('Лимиты: -1 с CPU', 'cpu')]:
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, kind):
                limit(text, kind)
