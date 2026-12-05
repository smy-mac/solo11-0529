import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from compost_ledger import audit, model
from compost_ledger.__main__ import main
from compost_ledger.fixtures import Shift, amounts
from compost_ledger.store import Ledger, dump, load


TRUCKS = {'L1': '甲', 'L2': '乙', 'L3': '丙', 'L4': '丁'}
GROSS = {'L1': 140, 'L2': 160, 'L3': 140, 'L4': 160}
TARE = {'a': 40, 'b': 60, 'c': 40, 'd': 60}
CANDIDATES = {'L1': ['a', 'b'], 'L2': ['a'], 'L3': ['b', 'c', 'd'], 'L4': ['c', 'd']}


def loaded_tickets(candidates):
    return [dict(ticket=ticket, truck=TRUCKS[ticket], gross=GROSS[ticket], supplier='供货甲',
                 moisture='0.5', degradable='0.5', c='0.4', n='0.01',
                 position='bay-' + TRUCKS[ticket], candidates=list(held))
            for ticket, held in candidates.items()]


def batch(**over):
    data = dict(id='batch-1', witness='收料员', loaded=loaded_tickets(CANDIDATES),
                empty=[dict(ticket=ticket, tare=tare) for ticket, tare in TARE.items()])
    data.update(over)
    return data


class WeighbridgeIntakeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'ledger.sqlite'
        with Ledger(self.path) as db:
            db.init()

    def shift(self):
        self.db = Ledger(self.path)
        self.addCleanup(self.db.db.close)
        return Shift(self.db, 'wb')

    def report(self, s, label='intake', expect='accepted', **over):
        return s.do(label, 'blend intake', 1, expect, **batch(**over))

    def post(self, s, label, tickets, at=2, expect='accepted', **extra):
        return s.do(label, 'blend intake-post', at, expect, id='fact-' + label,
                    batch='batch-1', tickets=tickets, witness='收料员', **extra)

    def test_first_report_advises_without_posting(self):
        s = self.shift()
        changes = self.report(s)
        advice = changes['advice']
        self.assertEqual(advice['postable'], ['L1', 'L2'])
        self.assertEqual(advice['waiting'], [])
        self.assertEqual(len(advice['combinable']), 1)
        group = advice['combinable'][0]
        self.assertEqual(group['tickets'], ['L3', 'L4'])
        self.assertEqual(group['trucks'], ['丙', '丁'])
        self.assertEqual(group['net'], 200)
        self.assertIn('分车领用', group['gives_up'])
        self.assertIn('丙、丁', group['gives_up'])
        self.assertIn('200', advice['note'])
        self.assertIn('放弃丙、丁分车领用', advice['note'])
        # 建议本身不能过账：首报只登记磅单与建议，不形成库存
        self.assertEqual(self.db.rows('portions'), {})
        self.assertEqual(self.db.rows('feed_lots'), {})
        row = self.db.get('intake_batches', 'batch-1')
        self.assertEqual(row['net'], 400)
        self.assertEqual(row['status'], {ticket: 'pending' for ticket in CANDIDATES})
        # 两张票同重也仍是两张票
        self.assertEqual(len(row['empty']), 4)
        self.assertEqual(row['empty']['a'], row['empty']['c'])
        report = audit.audit(self.db)
        self.assertEqual(report['differences'], [])
        intake = report['intake']['batch-1']
        self.assertEqual((intake['net'], intake['entered'], intake['pending']), (400, 0, 400))
        self.assertEqual(intake['facts'], [])
        confirmed = {ticket: intake['trucks'][ticket]['confirmed_net'] for ticket in CANDIDATES}
        self.assertEqual(confirmed, {'L1': 80, 'L2': 120, 'L3': None, 'L4': None})
        # 待认净料单列：既不是耗损也不是可用库存
        self.assertEqual(report['accounting']['loss'], {'b': 0, 'i': 0, 'w': 0})
        self.assertEqual(report['accounting']['live'], {'b': 0, 'i': 0, 'w': 0})

    def test_unmatchable_batch_rejected(self):
        s = self.shift()
        # 甲乙都只可能配 a、丙丁都可能配 b/c/d：每张票都有车候选，整批仍拼不出完整配对
        selfish = {'L1': ['a'], 'L2': ['a'], 'L3': ['b', 'c', 'd'], 'L4': ['b', 'c', 'd']}
        self.report(s, expect='rejected', loaded=loaded_tickets(selfish))
        self.assertEqual(s.receipts['intake']['reasons'], ['NO_COMPLETE_MATCHING'])
        self.assertEqual(self.db.rows('intake_batches'), {})
        self.assertEqual(self.db.rows('portions'), {})  # 库存不增加
        # 最多八车
        nine_loaded = [dict(ticket=f'L{i}', truck=f'车{i}', gross=100, supplier='s',
                            moisture='0.5', degradable='0.5', c='0.4', n='0.01',
                            position='bay', candidates=[f'e{i}']) for i in range(9)]
        nine_empty = [dict(ticket=f'e{i}', tare=40) for i in range(9)]
        self.report(s, 'nine', 'rejected', loaded=nine_loaded, empty=nine_empty)
        self.assertEqual(s.receipts['nine']['reasons'], ['BATCH_SIZE'])
        # 净重须为正：候选皮重不小于毛重即拒收
        self.report(s, 'nonpositive', 'rejected', id='batch-2',
                    loaded=[dict(ticket='L1', truck='甲', gross=40, supplier='s', moisture='0.5',
                                 degradable='0.5', c='0.4', n='0.01', position='bay',
                                 candidates=['a'])],
                    empty=[dict(ticket='a', tare=40)])
        self.assertEqual(s.receipts['nonpositive']['reasons'], ['NONPOSITIVE_NET'])
        self.assertEqual(self.db.rows('intake_batches'), {})

    def test_separate_route_posts_each_truck_after_evidence(self):
        s = self.shift()
        self.report(s)
        first = self.post(s, 'L1', ['L1'])
        self.assertEqual(first['fact']['net'], 80)
        self.assertEqual(model.totals(first['portion']['parts']), amounts(20, 20, 40))
        second = self.post(s, 'L2', ['L2'])
        self.assertEqual(second['fact']['net'], 120)
        # 丙净重在完整配对间不唯一，不能独立过账
        self.post(s, 'L3-early', ['L3'], expect='rejected')
        self.assertEqual(s.receipts['L3-early']['reasons'], ['NET_UNCONFIRMED'])
        # 补证确认丙配 c
        evidence = s.do('evidence', 'blend intake-evidence', 3, id='ev-1', batch='batch-1',
                        witness='复核员', pairs=[dict(loaded='L3', empty='c')])
        self.assertEqual(evidence['batch']['candidates']['L3'], ['c'])
        self.assertEqual(evidence['batch']['candidates']['L4'], ['d'])
        third = self.post(s, 'L3', ['L3'], at=4)
        self.assertEqual(third['fact']['net'], 100)
        fourth = self.post(s, 'L4', ['L4'], at=4)
        self.assertEqual(fourth['fact']['net'], 100)
        self.assertNotEqual(third['portion']['id'], fourth['portion']['id'])
        # 凭各自来源投料
        portion = third['portion']['id']
        s.do('charge', 'blend charge', 5, id='pile', sources=[dict(id=portion, mass=50)],
             position='bay-mix', witness='入堆实称', volume='1')
        self.assertEqual(model.mass(self.db.get('portions', portion)['parts']), 50)
        report = audit.audit(self.db)
        self.assertEqual(report['differences'], [])
        intake = report['intake']['batch-1']
        self.assertEqual((intake['net'], intake['entered'], intake['pending']), (400, 400, 0))
        covers = {fact['id']: [(c['ticket'], c['net']) for c in fact['covers']]
                  for fact in intake['facts']}
        self.assertEqual(covers, {'fact-L1': [('L1', 80)], 'fact-L2': [('L2', 120)],
                                  'fact-L3': [('L3', 100)], 'fact-L4': [('L4', 100)]})

    def test_joint_source_survives_late_matching(self):
        s = self.shift()
        self.report(s)
        self.post(s, 'L1', ['L1'])
        self.post(s, 'L2', ['L2'])
        # 联合来源必须有实际合仓见证
        self.post(s, 'joint-now', ['L3', 'L4'], at=3, expect='rejected')
        self.assertEqual(s.receipts['joint-now']['reasons'], ['COMBINE_REQUIRED'])
        joint = self.post(s, 'joint', ['L3', 'L4'], at=3,
                          combine=dict(silo='silo-1', witness='合仓见证'))
        # 共同确认的净重按每套配对下各自净重求和，不是各车最低净重相加 180
        self.assertEqual(joint['fact']['net'], 200)
        self.assertEqual(joint['fact']['kind'], 'joint')
        self.assertEqual(joint['portion']['position'], 'silo-1')
        lot = joint['portion']['id']
        self.assertEqual(model.mass(self.db.get('portions', lot)['parts']), 200)
        # 从联合来源实投 70 g
        s.do('charge', 'blend charge', 4, id='pile', sources=[dict(id=lot, mass=70)],
             position='bay-mix', witness='入堆实称', volume='1')
        self.assertEqual(model.mass(self.db.get('portions', lot)['parts']), 130)
        # 补证确认丙配 c：两车各自认到 100 g，但不生成新的单车库存
        s.do('evidence', 'blend intake-evidence', 5, id='ev-1', batch='batch-1',
             witness='复核员', pairs=[dict(loaded='L3', empty='c')])
        self.post(s, 'L3', ['L3'], at=6, expect='rejected')
        self.assertEqual(s.receipts['L3']['reasons'], ['TICKET_ALREADY_POSTED'])
        self.assertEqual(model.mass(self.db.get('portions', lot)['parts']), 130)  # 联合来源仍剩 130 g
        self.assertNotIn('fact-L3', self.db.rows('intake_facts'))
        report = audit.audit(self.db)
        self.assertEqual(report['differences'], [])
        intake = report['intake']['batch-1']
        self.assertEqual((intake['net'], intake['entered'], intake['pending']), (400, 400, 0))
        # 丙丁已入库 200 g、来源余 130 g、另 70 g 已进混合批
        joint_fact = [fact for fact in intake['facts'] if fact['id'] == 'fact-joint'][0]
        self.assertEqual(joint_fact['net'], 200)
        self.assertEqual([c['ticket'] for c in joint_fact['covers']], ['L3', 'L4'])
        self.assertEqual([c['net'] for c in joint_fact['covers']], [None, None])  # 办理当时只能共同确认
        self.assertEqual(model.mass(report['state']['portions'][lot]['parts']), 130)
        self.assertEqual(model.mass(report['state']['portions']['pile']['parts']), 70)
        # 对号后两车各自可认 100 g，但当时入库依据不变
        self.assertEqual(intake['trucks']['L3']['confirmed_net'], 100)
        self.assertEqual(intake['trucks']['L4']['confirmed_net'], 100)
        before = audit.audit(self.db, as_of=s.receipts['charge']['seq'])
        earlier = before['intake']['batch-1']
        self.assertIsNone(earlier['trucks']['L3']['confirmed_net'])
        self.assertEqual([f for f in earlier['facts'] if f['id'] == 'fact-joint'][0]['net'], 200)
        self.assertEqual(before['differences'], [])

    def test_evidence_removing_last_matching_is_rejected(self):
        s = self.shift()
        self.report(s)
        self.post(s, 'L1', ['L1'])
        self.post(s, 'L2', ['L2'])
        # 丙配 b 会迫使甲配 a，乙将无票可配：最后一套完整配对被排除
        s.do('bad-evidence', 'blend intake-evidence', 3, 'rejected', id='ev-bad',
             batch='batch-1', witness='复核员', pairs=[dict(loaded='L3', empty='b')])
        self.assertEqual(s.receipts['bad-evidence']['reasons'], ['NO_COMPLETE_MATCHING'])
        row = self.db.get('intake_batches', 'batch-1')
        self.assertEqual(row['candidates'], CANDIDATES)  # 待认状态保留
        self.assertEqual(set(self.db.rows('intake_facts')), {'fact-L1', 'fact-L2'})  # 入库事实保留
        # 排除配对形式的补证逐步收窄
        s.do('exclude-b', 'blend intake-evidence', 3, id='ev-1', batch='batch-1',
             witness='复核员', excludes=[dict(loaded='L3', empty='b')])
        s.do('exclude-d', 'blend intake-evidence', 4, id='ev-2', batch='batch-1',
             witness='复核员', excludes=[dict(loaded='L3', empty='d')])
        row = self.db.get('intake_batches', 'batch-1')
        self.assertEqual(row['candidates']['L3'], ['c'])
        self.assertEqual(row['candidates']['L4'], ['c', 'd'])  # 排除只作用于指定重车票
        report = audit.audit(self.db)
        self.assertEqual(report['differences'], [])
        self.assertEqual(report['intake']['batch-1']['trucks']['L3']['confirmed_net'], 100)
        self.assertEqual(report['intake']['batch-1']['trucks']['L4']['confirmed_net'], 100)

    def test_joint_requires_same_supplier_and_composition(self):
        s = self.shift()
        mixed = loaded_tickets(CANDIDATES)
        mixed[3]['supplier'] = '供货乙'
        self.report(s, loaded=mixed)
        advice = self.db.get('intake_batches', 'batch-1')['advice']
        self.assertEqual(advice['combinable'], [])
        self.assertEqual(advice['waiting'], ['L3', 'L4'])  # 只能原地等补证
        self.assertIn('原地等待', advice['note'])
        self.post(s, 'joint', ['L3', 'L4'], expect='rejected',
                  combine=dict(silo='silo-1', witness='合仓见证'))
        self.assertEqual(s.receipts['joint']['reasons'], ['MIXED_SOURCES'])

    def test_audit_flags_duplicate_coverage_despite_balanced_totals(self):
        s = self.shift()
        self.report(s)
        self.post(s, 'L1', ['L1'])
        self.post(s, 'L2', ['L2'])
        s.do('evidence', 'blend intake-evidence', 3, id='ev-1', batch='batch-1',
             witness='复核员', pairs=[dict(loaded='L3', empty='c')])
        self.post(s, 'L3', ['L3'], at=4)
        self.post(s, 'L4', ['L4'], at=4)
        self.assertEqual(audit.audit(self.db)['differences'], [])
        # 篡改测试账簿：两笔同为 100 g 的分车入库伪造成都覆盖丙、漏掉丁，总重不变
        forged = self.db.get('intake_facts', 'fact-L4')
        forged['tickets'] = ['L3']
        forged['trucks'] = ['丙']
        forged['covers'] = [dict(ticket='L3', truck='丙', net=100)]
        self.db.db.execute('UPDATE intake_facts SET data=? WHERE id=?', (dump(forged), 'fact-L4'))
        report = audit.audit(self.db)
        tables = {d['table'] for d in report['differences']}
        self.assertIn('intake_facts', tables)  # 普通状态差异仍在
        self.assertIn('intake_coverage', tables)  # 但不只报普通状态差异
        self.assertNotIn('mass_balance', tables)  # 三分量仍平
        coverage = [d for d in report['differences'] if d['table'] == 'intake_coverage']
        duplicate = [d for d in coverage if 'duplicate' in d]
        missing = [d for d in coverage if 'missing' in d]
        self.assertEqual(duplicate[0]['duplicate'], ['L3'])
        self.assertEqual(duplicate[0]['duplicate_trucks'], ['丙'])
        self.assertEqual(missing[0]['missing'], ['L4'])
        self.assertEqual(missing[0]['missing_trucks'], ['丁'])
        # 总重碰巧正确：已入库与待认净重账面不变
        intake = report['intake']['batch-1']
        self.assertEqual((intake['entered'], intake['pending']), (400, 0))

    def test_cli_entry_and_pending_query(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        def run(*args):
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(args), 0)
            return load(output.getvalue())

        payload = dict(request_key='cli-intake', at=1, **batch())
        file = Path(directory.name) / 'intake.json'
        file.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        receipt = run('--db', str(self.path), 'blend', 'intake', '--file', str(file))
        self.assertEqual(receipt['decision'], 'accepted')
        # 待认查询：说明这次多领料会放弃哪一项分车能力
        shown = run('--db', str(self.path), 'blend', 'show', 'batch-1', '--table',
                    'intake_batches')
        advice = shown['object']['advice']
        self.assertEqual(advice['postable'], ['L1', 'L2'])
        self.assertIn('分车领用', advice['combinable'][0]['gives_up'])
        self.assertIn('放弃丙、丁分车领用', advice['note'])
        # 原有来源明确的进料照常登记
        feed = dict(request_key='plain-feed', action_id='plain-feed', at=1, id='plain-feed',
                    source='plain-scale', mass=100, moisture='0.5', degradable=1, c='0.4',
                    n='0.01', position='bay-plain', witness='进料称量')
        feed_file = Path(directory.name) / 'feed.json'
        feed_file.write_text(json.dumps(feed, ensure_ascii=False), encoding='utf-8')
        self.assertEqual(run('--db', str(self.path), 'blend', 'register', '--file',
                             str(feed_file))['decision'], 'accepted')
        report = run('--db', str(self.path), 'audit')
        self.assertEqual(report['differences'], [])
        self.assertEqual(report['intake']['batch-1']['pending'], 400)
        self.assertIn('plain-feed', report['state']['portions'])


if __name__ == '__main__':
    unittest.main()
