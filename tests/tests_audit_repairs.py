"""Regression gate for the 2026-10-28 runtime audit; no network or live orders."""
import json
import sys
import tempfile
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from intraday_guard import IntradayGuard
from intraday_rules import Signal, wood_rule, livermore_swing_rule
from broker.paper import PaperBroker
from run_intraday import IntradayTrader


class AuditRepairs(unittest.TestCase):
    def test_dashboard_summary_keeps_fills_decisions_and_latest_accounts(self):
        from dashboard.build_data import _load_run_recs, read_alerts
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'runs.jsonl'
            common = {'experiment_id': 'v:x', 'broker': 'paper', 'status': 'ok', 'session': '2026-10-27'}
            rows = [{**common, 'ts': f'2026-10-27T10:{i:02}:00', 'account': {'equity': 100+i}} for i in range(10)]
            rows += [{**common, 'ts': '2026-10-27T11:00:00', 'orders': [{'status': 'FILLED'}]},
                     {**common, 'ts': '2026-10-27T11:01:00', 'selection': {'why': 'signal'}},
                     {**common, 'ts': '2026-10-27T11:02:00', 'account': {'equity': None}}]
            path.write_text(''.join(json.dumps(r)+'\n' for r in rows))
            before = path.read_bytes()
            result = _load_run_recs(log_dir=td)
            self.assertEqual(len(result), 4)
            self.assertEqual(result[0]['account']['equity'], 109)
            self.assertTrue(result[1]['orders']); self.assertTrue(result[2]['selection'])
            with patch('paths.LOG_DIR', Path(td)), patch('dashboard.build_data._authoritative_broker', return_value='paper'):
                self.assertTrue(read_alerts())
            self.assertEqual(path.read_bytes(), before)
            with path.open('a') as stream:
                stream.write(json.dumps({**common, 'ts':'2026-10-27T12:00:00', 'account':{'equity':120}})+'\n')
            self.assertEqual(_load_run_recs(log_dir=td)[-1]['account']['equity'], 120)

    def test_new_fleet_waiting_for_valuation_does_not_show_legacy_local_account(self):
        from dashboard import build_data as bd
        with tempfile.TemporaryDirectory() as td, \
                patch.object(bd, '_persona_homes', return_value=[('chartist', td)]), \
                patch.object(bd, 'read_persona', return_value=None), \
                patch.object(bd, 'load_ohlcv', return_value={}), \
                patch.object(bd, '_load_ohlcv', return_value=None), \
                patch.object(bd, 'read_engine_state', return_value=bd.sim_portfolio([], {})) as legacy:
            result = bd.build(offline=True, sim=True)
            self.assertEqual(result['paper']['personas'], [])
            self.assertNotIn('local', {r['name'] for r in result['paper']['roster']})
            legacy.assert_not_called()

    def test_paper_and_legacy_accounts_never_claim_live_account_performance(self):
        from dashboard.build_data import account_source_label
        legacy={'source':'broker:paper','kind':'paper','session':'2026-09-04'}
        self.assertIn('현재 성과 아님', account_source_label(legacy))
        self.assertIn('2026-09-04', account_source_label(legacy))
        self.assertEqual(account_source_label({**legacy,'experiment_id':'v:x'}), '모의 계좌')
        self.assertEqual(account_source_label({'source':'broker:toss','kind':'toss'}), '실 계좌 · toss')
        self.assertEqual(account_source_label({'source':'simulated'}), '시뮬레이션')

    def test_archive_cannot_replace_newer_live_summary(self):
        from dashboard.build_data import _load_run_recs
        with tempfile.TemporaryDirectory() as td:
            common = {'broker':'paper','status':'ok','session':'2026-10-27'}
            for filename, hour, equity in [('runs.jsonl',15,110),('runs.archive.jsonl',14,100)]:
                (Path(td)/filename).write_text(json.dumps({**common,'ts':f'2026-10-27T{hour}:00:00','account':{'equity':equity}})+'\n')
            rows = _load_run_recs(include_archive=True, log_dir=td)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['account']['equity'], 110)

    def test_real_intraday_personas_manifest_uses_intraday_execution_gate(self):
        from experiment import ensure_manifest
        from paper_workflow import config_for
        from paper_comparison import compare
        from tests_performance_integrity import mark
        import personas
        with tempfile.TemporaryDirectory() as td:
            items=[]
            for name in ('livermore', 'livermore_ctl'):
                cfg, meta=config_for(name)
                manifest=ensure_manifest(Path(td)/name,name,cfg,meta['watchlist'],100000,meta)
                self.assertFalse(manifest['daily_run'])
                exp=manifest['experiment_id']
                items.append({'name':name,'experiment_id':exp,'experiment':manifest,
                              'valuation_quality':{'independent':True},
                              '_marks':{s:mark(s,100000,exp) for s in ['2026-10-26','2026-10-27']},
                              'execution_quality':{'intraday_sessions':['2026-10-27'],'daily_sessions':[],
                                                   'degraded_sessions':[],'latest_error':False}})
            result=compare(items)
            self.assertTrue(result['groups'][0]['eligible'],result)
            for name in ('wood','oneil','buffett','oneil_daily'):
                cfg,meta=config_for(name)
                self.assertTrue(ensure_manifest(Path(td)/name,name,cfg,['X'],100000,meta)['daily_run'])

    # GitHub CI 러너엔 A엔진(engine.funda, 형제 디렉토리)이 없어 live_select_canslim_rdcf import 자체가 실패 —
    # tests_canslim 과 같은 사유로 USTRADE_CI=1 이면 이 검사만 skip(로컬·VM 게이트는 그대로 실행).
    @unittest.skipIf(os.environ.get("USTRADE_CI"), "A engine absent on CI runner")
    def test_nonfinite_valuation_input_is_diagnosed_not_serialized(self):
        from live_select_canslim_rdcf import _valuation_penalty
        for bad in (float('nan'), float('inf'), -float('inf')):
            for i in range(3):
                args = [1_000_000, 50_000, .05]
                args[i] = bad
                self.assertEqual(_valuation_penalty(*args), (0.0, None))
                json.dumps(_valuation_penalty(*args), allow_nan=False)

    def test_swing_restore_survives_real_locked_first_bar(self):
        with tempfile.TemporaryDirectory() as td:
            book, state, lock = [str(Path(td) / n) for n in ('book.json', 'rule.json', 'run.lock')]
            px = [100.0]
            q = lambda _: px[0]
            b = PaperBroker(cash=100000, price_fn=q, state_file=book)
            t = IntradayTrader('s', b, q, livermore_swing_rule, ['X'],
                              book_lock=lock, rule_state_file=state)
            t._execute('X', Signal('BUY', amount=10000))
            t.ctx['X']['state'].update(hw=130, adds=2)
            t._save_rule_state()
            px[0] = 115
            b2 = PaperBroker(cash=100000, price_fn=q, state_file=book)
            t2 = IntradayTrader('s', b2, q, livermore_swing_rule, ['X'],
                               book_lock=lock, rule_state_file=state, regime_on=False)
            self.assertEqual(t2.ctx['X']['state']['adds'], 2)
            t2.sample(0); t2.sample(61)
            self.assertFalse(b2.get_positions(), 'restored 130 high must exit at 115')

    def test_total_drawdown_survives_days_and_restart(self):
        with tempfile.TemporaryDirectory() as td:
            sf = str(Path(td) / 'guard.json')
            eq = 1000
            for day in range(1, 8):
                g = IntradayGuard({}, state_file=sf, today=f'2026-10-{day:02}')
                g.seed_day_start(eq)
                eq *= .96
                g.mark_equity(eq)
            buy = Signal('BUY', amount=1)
            self.assertFalse(g.allow('s', 'X', buy, None, SimpleNamespace(equity=eq, cash=eq)))
            restored = IntradayGuard({}, state_file=sf, today='2026-10-08')
            self.assertTrue(restored.halted)
            self.assertFalse(restored.allow('s', 'X', buy, None, SimpleNamespace(equity=1000, cash=1000)))
            self.assertTrue(restored.allow('s', 'X', Signal('SELL_ALL', protective=True),
                                           None, SimpleNamespace(equity=eq, cash=eq)))

    def test_corruption_and_write_failure_block_new_risk(self):
        with tempfile.TemporaryDirectory() as td:
            sf = Path(td) / 'guard.json'
            sf.write_text('{"date":"2026-10-01","halted":true,"day_start_equity":"broken"}')
            before = sf.read_bytes()
            g = IntradayGuard({}, state_file=sf, today='2026-10-02')
            self.assertFalse(g.allow('s', 'X', Signal('BUY', amount=1), None,
                                     SimpleNamespace(equity=1000, cash=1000)))
            self.assertEqual(sf.read_bytes(), before, 'preserve damaged evidence')
            sf.unlink()
            sf.with_suffix('.halt').unlink()
            g = IntradayGuard({}, state_file=sf, today='2026-10-02')
            self.assertFalse(g.halted)
            with patch('paths.atomic_replace', return_value=False):
                g.seed_day_start(1000)
                self.assertFalse(g.allow('s', 'X', Signal('BUY', amount=1), None,
                                         SimpleNamespace(equity=1000, cash=1000)))
            self.assertTrue(IntradayGuard({}, state_file=sf, today='2026-10-03').halted)

    def test_wood_restart_has_entry_price_protection_without_warmup(self):
        bar = SimpleNamespace(close=80., high=80., low=80., open=80., n=1)
        pos = SimpleNamespace(avg_price=100., qty=10.)
        for count in (1, 19, 20):
            signals = wood_rule([bar] * count, pos, 1000,
                                {'cfg': {'stop_pct': .05}, 'state': {}, 'regime_on': False})
            self.assertTrue(signals and signals[0].action == 'SELL_ALL' and signals[0].protective)

    def test_execution_error_disqualifies_valid_valuations(self):
        from paper_comparison import compare, load_execution
        from tests_performance_integrity import mark
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'runs.jsonl'
            path.write_text(json.dumps({'experiment_id': 'v:x', 'session': '2026-10-27',
                                        'status': 'error', 'reason': 'nan'}) + '\n')
            evidence = load_execution(td, 'v:x')
            self.assertTrue(evidence['latest_error'])
            items = [{'name': n, 'experiment_id': 'v:x', 'execution_quality': evidence,
                      '_marks': {s: mark(s, 100, 'v:x') for s in ['2026-10-26', '2026-10-27']},
                      'experiment': {'comparison_group': 'ab'}} for n in ['a', 'b']]
            result = compare(items)
            self.assertFalse(result['groups'][0]['eligible'])
            self.assertEqual(result['rows'][0]['missing_execution_sessions'], ['2026-10-27'])

    def test_dashboard_cold_and_forced_requests_never_wait_for_network(self):
        from dashboard import server
        with patch.dict(server._cache, {'t': 0, 'data': None}, clear=True), \
                patch.object(server.threading, 'Thread') as thread, \
                patch.object(server.build_data, 'build', return_value={'meta': {}}) as build:
            first = server.get_dashboard()
            build.assert_called_once_with(offline=True)
            self.assertTrue(first['meta']['refresh_pending'])
            server.get_dashboard(force=True)
            self.assertEqual(build.call_count, 1)
            self.assertTrue(thread.called)

    def test_local_dashboard_uses_shared_runtime_cache(self):
        import pandas as pd
        from dashboard import build_data
        import paths
        with tempfile.TemporaryDirectory() as td, patch.object(paths, 'DATA_CACHE', Path(td)), \
                patch.object(build_data, 'CACHE', str(Path(td) / 'empty')):
            frame = pd.DataFrame({'Close': [100.] * 80}, index=pd.date_range('2026-01-01', periods=80))
            frame.to_csv(Path(td) / 'XYZ_2026-01-01.csv')
            self.assertEqual(len(build_data._load_ohlcv('XYZ', allow_net=False)), 80)

    def test_daily_cannot_reverse_intraday_execution_same_session(self):
        import paper_workflow as wf
        import pandas as pd
        from live_engine import RunConfig
        from datetime import datetime, timezone
        from experiment import runtime_home
        class Market:
            def quote(self, *a, **k):
                raise AssertionError('daily execution must not reach price/order path')
            def actions(self, *a):
                return []
        clock = [datetime(2026, 9, 9, 10, tzinfo=timezone.utc)]
        cfg = RunConfig(strategy='momentum', universe='AAA', top_n=3)
        meta = {'intraday': True, 'daily_run': True, 'cash': 1000}
        prices = pd.DataFrame({'AAA': [100.] * 260}, index=pd.bdate_range(end='2026-09-08', periods=260))
        with tempfile.TemporaryDirectory() as td, \
                patch.object(wf, 'config_for', return_value=(cfg, meta)), \
                patch('live_engine.select_targets', return_value=({'AAA': .3}, {'final': ['AAA']}, {})), \
                patch('live_engine._run_once_locked') as execution:
            kw = dict(home=td, persona='wood', market=Market(), now_fn=lambda: clock[0], prices_fn=lambda *a: prices)
            self.assertEqual(wf.run(**kw)['status'], 'queued')
            home = runtime_home(td)
            before = (home/'state/paper_book_wood.json').read_bytes()
            (home/'logs/intraday.jsonl').write_text(json.dumps({'ts': '2026-09-09T13:32:00',
                                                              'action': 'SELL_ALL', 'qty': 1})+'\n')
            clock[0] = datetime(2026, 9, 9, 13, 35, tzinfo=timezone.utc)
            result = wf.run(execute_only=True, **kw)
            self.assertTrue(result.get('daily_superseded'), result)
            execution.assert_not_called()
            self.assertEqual((home/'state/paper_book_wood.json').read_bytes(), before)
            self.assertFalse(wf.intraday_owns_session(home, '2026-09-10'))
            # A persistent stop from yesterday also blocks the real daily workflow today.
            (home/'logs/intraday.jsonl').unlink()
            (home/'state/intraday_guard_wood.json').write_text(json.dumps({
                'date': '2026-09-08', 'halted': True, 'halt_kind': 'total_drawdown',
                'hwm': 1200, 'last_equity': 950}))
            pending_path = home/'state/pending_decision.json'
            pending = json.loads(pending_path.read_text()); pending['status'] = 'pending'
            pending_path.write_text(json.dumps(pending))
            self.assertTrue(wf.run(execute_only=True, **kw).get('daily_superseded'))
            execution.assert_not_called()
            self.assertEqual((home/'state/paper_book_wood.json').read_bytes(), before)


def main():
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(AuditRepairs))
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    sys.exit(main())
