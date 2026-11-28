import unittest

from harness.runtime.limits import limit


class StatementLimits(unittest.TestCase):
    def test_limits(self):
        for text in ('Лимиты первого этапа: 0,5 секунды CPU, 256 МиБ памяти.',
                     '**Ограничение времени:** 0,5 с\n**Ограничение памяти:** 256 МБ',
                     'Time limit: 500 ms\nTime limit: 0.5 seconds\nMemory limit: 256 MB'):
            self.assertEqual(limit(text, 'cpu', 1)['effective'], .5)
            self.assertEqual(limit(text, 'memory', 512)['effective'], 268435456)
        for text in ('Time limit: 1 s\nTime limit: 500 ms', 'За 2 минуты'):
            self.assertEqual(limit(text, 'cpu', 2)['source'], 'default')
        self.assertEqual(limit('Размер входа 1 Мб', 'memory', 9)['source'], 'default')
