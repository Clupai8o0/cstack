import json
import time

from _paths import ROOT, USAGE
from support import Sandbox


class UsageCache(Sandbox):
    def test_prices_and_ratios(self):
        usage = self.load(USAGE)
        sonnet, haiku = 'claude-sonnet-5-5', 'claude-haiku-5-5'
        self.assertEqual(usage.price(sonnet)[0], (2, 10, 0.10))
        self.assertEqual(usage.price(haiku)[0], (0.1, 0.5, 0.01))
        self.assertEqual(usage.price('claude-fable-5-2')[0], (8, 40, 0.20))
        transcript = self.home / '.claude/projects/example/session.jsonl'
        transcript.parent.mkdir(parents=True)

        def line(mid, model, inp, read, out, **extras):
            u = dict(input_tokens=inp, cache_read_input_tokens=read, output_tokens=out, **extras)
            return json.dumps(dict(type='assistant', timestamp=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                                   message=dict(id=mid, model=model, usage=u)))

        transcript.write_text('\n'.join([
            line('a', sonnet, 100, 0, 1),
            line('a', sonnet, 5, 80, 5, cache_creation_input_tokens=15),
            line('b', sonnet + '-20261001', 40, 60, 90, cache_creation_input_tokens=150,
                 cache_creation=dict(ephemeral_1h_input_tokens=100, ephemeral_5m_input_tokens=50)),
            line('c', haiku, 10, 90, 500),
            line('d', 'claude-fable-5-2', 7, 0, 5),
        ]))
        result = usage.scan(7)
        self.assertFalse(result['unknown'])
        self.assertEqual(result['cache_read'][sonnet], 140)
        self.assertEqual(result['cache_eligible'][sonnet], 350)
        report = '\n'.join(usage.report(result, 7))
        self.assertIn(sonnet + ' 40%', report)
        self.assertIn(haiku + ' 90%', report)
        self.assertIn('claude-fable-5-2 0%', report)

    def test_haiku_long_prompt_price(self):
        usage = self.load(USAGE)
        haiku = 'claude-haiku-5-5'
        transcript = self.home / '.claude/projects/example/session.jsonl'
        transcript.parent.mkdir(parents=True)

        def line(mid, inp):
            u = dict(input_tokens=inp, cache_read_input_tokens=0, output_tokens=0)
            return json.dumps(dict(type='assistant', timestamp=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                                   message=dict(id=mid, model=haiku, usage=u)))

        transcript.write_text(line('short', 100_000) + '\n' + line('long', 200_000))
        spend = usage.scan(7)['spend']['model:' + haiku]
        self.assertAlmostEqual(spend, 100_000 * 0.1 / 1e6 + 200_000 * 0.5 / 1e6)

    def test_statusline(self):
        def render(**payload):
            return self.python(ROOT / 'ui/statusline.py', payload=payload).stdout

        usage = dict(input_tokens=10, cache_read_input_tokens=30, cache_creation_input_tokens=20)
        self.assertIn('50% cache', render(usage=usage))
        self.assertIn('75% cache', render(prompt_cache={'cache_read_input_tokens': 30}, usage={'input_tokens': 10}))
        self.assertIn('50% cache', render(context_window={'current_usage': usage}))
        self.assertIn('100% cache', render(prompt_cache={'input_tokens': 0, 'cache_read_input_tokens': 25}))
        self.assertIn('0% cache', render(usage={'input_tokens': 8, 'cache_read_input_tokens': 0}))
        self.assertNotIn('cache', render(usage={'input_tokens': 8}))
        self.assertNotIn('cache', render(prompt_cache={'input_tokens': 0, 'cache_read_input_tokens': 0}))
        self.assertEqual(json.loads(render(layout='composer', usage=usage)).keys(),
                         {'account', 'compactions', 'compact_at'})
