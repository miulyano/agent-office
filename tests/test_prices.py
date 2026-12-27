import contextlib
import io
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(__file__), '..')
sys.path[:0] = [ROOT, os.path.join(ROOT, 'scripts')]
import check_prices  # noqa: E402
import server  # noqa: E402

# вымышленные модели в формате настоящих страниц
CLAUDE = """## Model pricing

| Model | Base input tokens | 5m cache writes | 1h cache writes | Cache hits and refreshes | Output tokens |
| :---- | :---- | :---- | :---- | :---- | :---- |
| Claude Nova 7.1 ([limited availability](https://example.com/7)) | $4 / MTok | $5 / MTok | $8 / MTok | $0.20 / MTok<sup>2</sup> | $20 / MTok |
| Claude Mini 7 (for prompts up to 100,000 tokens) | $0.10 / MTok | $0.125 / MTok | $0.20 / MTok | $0.01 / MTok | $0.50 / MTok |
| Claude Mini 7 (for prompts over 100,000 tokens) | $0.50 / MTok | $0.625 / MTok | $1 / MTok | $0.05 / MTok | $2.50 / MTok |

### Fast mode pricing

| Model | Input | Output |
| ----- | ----- | ----- |
| Claude Nova 7.1 | $8 USD / MTok | $40 USD / MTok |

### Batch processing

| Model | Batch input | Batch output |
| :---- | :---- | :---- |
| Claude Nova 7.1 | $2 / MTok | $10 / MTok |
"""
HEAD = """| Model | Short context input | Short context output | Short context cached input | Short context 30m write | Short context 12h write | Long context input | Long context output | Long context cached input | Long context 30m write | Long context 12h write |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
"""
OPENAI = """# Pricing

For models and service tiers with **Long** rates, use **Short** for requests with up to 272,000 input tokens, including cached input.

### Standard pricing data

""" + HEAD + """| gpt-7-sun | $2.00 | $10.00 | $0.10 | $2.50 | $5.00 | $4.00 | $15.00 | $0.20 | $5.00 | $10.00 |
| gpt-7 (<272K context length) | $5.00 | $30.00 | $0.50 | - | - | $10.00 | $45.00 | $1.00 | - | - |

| Model | Input | Output | Cached input |
| --- | --- | --- | --- |
| gpt-7-mini | $0.75 | $4.50 | $0.075 |

### Fast pricing data

""" + HEAD + """| gpt-7-sun | $4.00 | $20.00 | $0.20 | $5.00 | $10.00 | $8.00 | $30.00 | $0.40 | $10.00 | $20.00 |
| gpt-7 (<272K context length) | $12.50 | $75.00 | $1.25 | - | - | - | - | - | - | - |

### Ultrafast pricing data

""" + HEAD + """| gpt-7-sun | $12.00 | $60.00 | $0.60 | $15.00 | $30.00 | $24.00 | $90.00 | $1.20 | $30.00 | $60.00 |

### Batch pricing data

""" + HEAD + """| gpt-7-sun | $1.00 | $5.00 | $0.05 | $1.25 | $2.50 | $2.00 | $7.50 | $0.10 | $2.50 | $5.00 |
"""
PRICES = {'claude-nova-7-1': (4.0, 20.0, 0.20), 'claude-mini-7': (0.10, 0.50, 0.01),
          'gpt-7-sun': (2.0, 10.0, 0.10), 'gpt-7': (5.0, 30.0, 0.50), 'gpt-7-mini': (0.75, 4.5, 0.075)}
LONG = {'claude-mini-7': (100_000, 5, 5), 'gpt-7-sun': (272_000, 2, 1.5), 'gpt-7': (272_000, 2, 1.5)}


class CheckPricesTest(unittest.TestCase):
    def check(self, claude=CLAUDE, openai=OPENAI, prices=None, long=None, fast=None):
        with mock.patch.multiple(server, PRICES=prices or PRICES, LONG=LONG if long is None else long, FAST={'gpt-7': 2.5} if fast is None else fast):
            return check_prices.compare(claude, openai)

    def test_same_prices_are_silent(self):
        self.assertEqual(self.check(), [])

    def test_changed_price_is_reported(self):
        for part, old in enumerate(PRICES['gpt-7-sun']):
            prices = dict(PRICES, **{'gpt-7-sun': tuple(9.0 if i == part else n for i, n in enumerate(PRICES['gpt-7-sun']))})
            found = '\n'.join(self.check(prices=prices))
            self.assertIn('gpt-7-sun', found)
            self.assertIn('$%g' % old, found)
            self.assertNotIn('claude-nova', found)

    def test_new_model_comes_with_lines_to_paste(self):
        prices = {k: v for k, v in PRICES.items() if k not in ('gpt-7', 'claude-nova-7-1')}
        found = self.check(prices=prices, long={k: v for k, v in LONG.items() if k != 'gpt-7'}, fast={})
        self.assertEqual(len(found), 2)
        self.assertIn("'claude-nova-7-1': (4.0, 20.0, 0.2),", found[0])
        self.assertNotIn('LONG', found[0])
        self.assertNotIn('FAST', found[0])  # вдвое — и так по умолчанию
        self.assertIn("'gpt-7': (5.0, 30.0, 0.5),", found[1])
        self.assertIn('(272_000, 2, 1.5)', found[1])
        self.assertIn("'gpt-7': 2.5", found[1])

    def test_pasted_lines_settle_the_check(self):
        prices = {k: v for k, v in PRICES.items() if k != 'gpt-7'}
        self.assertEqual(len(self.check(prices=prices, long={k: v for k, v in LONG.items() if k != 'gpt-7'}, fast={})), 1)
        self.assertEqual(self.check(), [])

    def test_long_prompts_and_fast_modes_are_compared_as_the_server_counts_them(self):
        self.assertIn('длинный', '\n'.join(self.check(long={k: v for k, v in LONG.items() if k != 'gpt-7-sun'})))
        self.assertIn('gpt-7-mini', '\n'.join(self.check(long=dict(LONG, **{'gpt-7-mini': (272_000, 2, 1.5)}))))  # на странице надбавки нет
        self.assertIn('100', '\n'.join(self.check(long=dict(LONG, **{'claude-mini-7': (200_000, 5, 5)}))))
        self.assertIn('300', '\n'.join(self.check(openai=OPENAI.replace('272,000', '300,000'))))
        self.assertIn('fast', '\n'.join(self.check(fast={})))
        with mock.patch.object(server, 'ULTRAFAST', 3):
            self.assertIn('ultrafast', '\n'.join(self.check()))

    def test_accepted_differences_are_silent(self):
        prices = {k: v for k, v in PRICES.items() if k != 'gpt-7-mini'}
        with mock.patch.object(check_prices, 'SKIP', {'gpt-7-mini'}):
            self.assertEqual(self.check(prices=prices), [])
        with mock.patch.object(check_prices, 'GONE', {'gpt-6'}):
            self.assertEqual(self.check(prices=dict(PRICES, **{'gpt-6': (1.0, 1.0, 1.0)})), [])
        with mock.patch.object(server, 'ULTRAFAST', 3), mock.patch.object(check_prices, 'PROMO', {('gpt-7-sun', 'ultrafast')}):
            self.assertEqual(self.check(), [])

    def test_model_gone_from_the_page_is_reported(self):
        self.assertIn('gpt-6', '\n'.join(self.check(prices=dict(PRICES, **{'gpt-6': (1.0, 1.0, 1.0)}))))

    def test_new_speed_mode_is_reported(self):
        self.assertIn('Hyperfast', '\n'.join(self.check(openai=OPENAI.replace('### Batch pricing', '### Hyperfast pricing'))))

    def test_changed_page_is_an_error_and_not_a_report(self):
        for claude, openai in (('<html></html>', OPENAI), (CLAUDE, '<html></html>'), (CLAUDE.replace('Output tokens', 'Out'), OPENAI),
                               (CLAUDE, OPENAI.replace('### Fast', '### Quick')), (CLAUDE.replace('$20 / MTok', 'contact sales'), OPENAI)):
            with self.assertRaises(ValueError):
                self.check(claude, openai)

    def run_main(self, pages):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(check_prices, 'page', side_effect=pages), mock.patch.multiple(server, PRICES=PRICES, LONG=LONG, FAST={'gpt-7': 2.5}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return check_prices.main(), out.getvalue(), err.getvalue()

    def test_exit_code_tells_a_difference_from_a_failure(self):
        self.assertEqual(self.run_main([CLAUDE, OPENAI])[0], 0)
        code, out, _ = self.run_main([CLAUDE.replace('$20 / MTok', '$25 / MTok'), OPENAI])
        self.assertEqual(code, 1)
        self.assertIn('claude-nova-7-1', out)
        for broken in ([OSError('нет сети')], ['', '']):
            code, out, err = self.run_main(broken)
            self.assertEqual((code, out), (2, ''))
            self.assertTrue(err)


if __name__ == '__main__':
    unittest.main()
