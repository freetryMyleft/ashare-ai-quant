import json
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch
from dashboard import server, vibe_bridge as vb


class VibeTests(unittest.TestCase):
    def test_presets(self):
        desk = vb.catalog()['teams']
        self.assertEqual(len({t['key'] for t in desk}),30)
        self.assertTrue(all(t['members'] for t in desk))

    def test_no_partial_bar(self):
        rows = [{'date_ms':int(datetime(2025,1,i,tzinfo=timezone.utc).timestamp()*1000),
                 'volume':100,'close_price':i} for i in range(1,24)]
        self.assertEqual(vb.facts(dict(history=rows),datetime(2025,1,23,10))['close'],22)
        self.assertIsNone(vb.facts(dict(history=rows[:10]),datetime(2025,1,23,16)))

    def test_research_partial(self):
        cli = Mock(return_value={'item':[dict(stock_name='测试',hold_ratio=3,private=1)]})
        r = vb.research('159327.SZ',True,cli,Mock(side_effect=RuntimeError),False)
        self.assertTrue(r['errors'])
        self.assertNotIn('private',r['events'][0])
        self.assertEqual(cli.call_args.args[0][:2],['fund','holdings'])

    def test_bad_inputs(self):
        for args in ({'thscode':['--help']},{'seq':['1 --help']}):
            with self.assertRaises(ValueError):
                server.handle_vibe(args,False)
        with self.assertRaises(ValueError):
            vb.action({'kind':'order'},None,None,None)

    def test_no_personal_data_in_prompt(self):
        data = dict(asof='2026-01-02',momentum=1,drawdown=-1,deviation=0)
        text = '公开日线信息有限'
        ai = Mock()
        ai._run_neon_prompt.return_value=dict(views=[text]*3,bull=text,bear=text,risk=text)
        ai._sanitize_text.side_effect=lambda x:x
        with patch.dict('os.environ',{'RISK_NEON_CLI':'1'}),patch.object(vb,'facts',return_value=data):
            result = vb.action(dict(kind='committee',team='investment_committee',code='600519.SH',
                                    secret='private record'),Mock(),ai,server._infer_ashare_code)
        prompt = ai._run_neon_prompt.call_args.args[0]
        self.assertNotIn('600519',prompt)
        self.assertNotIn('private record',prompt)
        self.assertEqual(len(result['lines']),6)

    def test_committee_neon_failures_do_not_expose_cli_details(self):
        payload = dict(kind='committee', team='investment_committee', code='518850.SH')
        ai = Mock()
        for failure, kind, label in [
            (TimeoutError, vb.ReviewUnavailable, '超时'),
            (RuntimeError, vb.ReviewUnavailable, '调用失败'),
            (FileNotFoundError, vb.ReviewUnavailable, '调用失败'),
            (ValueError, vb.ReviewUnavailable, '评审格式'),
        ]:
            with self.subTest(failure=failure), patch.dict('os.environ', {'RISK_NEON_CLI':'1'}), \
                    patch.object(vb, 'facts', return_value={'momentum':2.92}):
                ai._run_neon_prompt.side_effect = failure('private detail')
                with self.assertRaisesRegex(kind, label) as raised:
                    vb.action(payload, Mock(), ai, server._infer_ashare_code)
                self.assertNotIn('private detail', str(raised.exception))

    def test_volume_baseline_and_committee_scope(self):
        rows = [dict(date_ms=int(datetime(2025,1,i,tzinfo=timezone.utc).timestamp()*1000),
                     volume=200 if i == 21 else 100, close_price=i) for i in range(1,22)]
        stock = Mock(return_value=dict(history=rows[::-1], valuation={'name':'private name'}))
        ai = Mock()
        ai._sanitize_text.side_effect = lambda text: text
        ai._run_neon_prompt.return_value = dict(views=['多空辩论：最新成交量增加','风险需要独立复核','主席裁决: 先观察收盘变化'],
                                                bull='动量维持在正值',bear='市场波动仍较大',risk='观察下一次收盘')
        with patch.dict('os.environ',{'RISK_NEON_CLI':'1'}):
            result = vb.action(dict(kind='committee',team='investment_committee',code='159327.SZ'),
                               stock,ai,server._infer_ashare_code,server.is_etf_code)
        f = result['facts']
        self.assertEqual(len(f['path']),20)
        self.assertEqual(f['path'][0],[2,1])
        self.assertEqual(f['path'][-1],[21,2])
        self.assertEqual(f['ma20'],11.5)
        self.assertEqual(f['ma20_delta'],1)
        self.assertEqual(f['change5'],31.25)
        self.assertEqual(result['lines'][0],'最新成交量增加')
        self.assertEqual(result['lines'][2],'先观察收盘变化')
        prompt = ai._run_neon_prompt.call_args.args[0]
        self.assertIn('"场内基金"',prompt)
        self.assertNotIn('159327',prompt)
        self.assertNotIn('private name',prompt)
