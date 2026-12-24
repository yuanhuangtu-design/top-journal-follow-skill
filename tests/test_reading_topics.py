import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
import reading_topics as rt
from paper_classification import classify, classification_fields, enrich_classifications
from feishu_sync import fill_blank_classifications, sync, paper_fields
from literature_search import build_query_from_parsed, parse_natural_query
from run_daily import merge_dedupe


class TopicTests(unittest.TestCase):
    def test_first_six_aso_papers_include_reviews_and_comment(self):
        fixtures=json.loads((ROOT/'tests/fixtures/aso_reading_examples.json').read_text('utf8'))
        self.assertEqual(len(fixtures),6)
        self.assertEqual(sum('Review' in p['publication_types'] for p in fixtures),2)
        self.assertEqual(sum('Comment' in p['publication_types'] for p in fixtures),1)
        for paper in fixtures:
            with self.subTest(pmid=paper['pmid']):
                self.assertIn(rt.ASO,classify(paper)['reading_topics'])

    def test_seven_topics_and_supplements(self):
        pairs = [
            ('Polyamine dysregulation causes resistance to antiseizure medications', rt.MOLECULAR),
            ('Prognosis of late onset epilepsy', rt.CLINICAL),
            ('Association between interictal spike rate and seizure frequency', rt.BIOMARKERS),
            ('Closed-loop brain stimulation for epilepsy', rt.MODULATION),
            ('Characterizing representations in visually responsive brain regions', rt.CIRCUITS),
            ('Engineered T cells populate the healthy brain', rt.DISEASES),
            ('Optopharmacological tools for oxytocin signaling', rt.METHODS),
            ('16th European Epilepsy Congress Abstracts', rt.ABSTRACTS),
            ('Abstract Supplement: Drug Development', rt.ABSTRACTS),
        ]
        for title, expected in pairs:
            with self.subTest(title=title):
                self.assertEqual(rt.classify_reading({'title':title})['reading_topics'][0],expected)

    def test_aso_is_cross_topic_and_not_every_rna_treatment(self):
        for title in ('Antisense oligonucleotide therapy for SCN2A-related epilepsy',
                      'Splice-switching oligonucleotides for Dravet syndrome'):
            labels=rt.classify_reading({'title':title})['reading_topics']
            self.assertIn(rt.ASO,labels)
            self.assertEqual(len(labels),2)
        for title in ('siRNA treatment for epilepsy','ASO titers in rheumatic fever',
                      'Natural antisense transcripts regulate neurons','AAV gene therapy for epilepsy'):
            self.assertNotIn(rt.ASO,rt.classify_reading({'title':title})['reading_topics'])

    def test_verified_aso_search_can_tag_a_record_without_abstract(self):
        self.assertEqual(rt.classify_reading({'title':'A new therapeutic approach','hit_groups':['ASO']})
                         ['reading_topics'],[rt.MOLECULAR,rt.ASO])

    def test_unknown_and_meeting_records(self):
        self.assertEqual(rt.classify_reading({})['reading_topics'],[rt.PENDING])
        self.assertNotIn(rt.FIELD,classification_fields({}, {rt.FIELD:4}))
        self.assertEqual(rt.classify_reading({'title':'Population trends in an unrelated field'})
                         ['reading_topics'],[rt.PENDING])
        self.assertEqual(rt.classify_reading({'title':'Epilepsy Congress Abstracts',
                         'abstract':'A gene therapy trial and EEG study.'})['reading_topics'],[rt.ABSTRACTS])

    def test_three_groups_same_pmid_one_candidate(self):
        p={'pmid':'123','title':'Antisense oligonucleotide therapy for epilepsy',
           'first_seen':'2026-12-24','authors':['Wang J']}
        papers=merge_dedupe({g:{'papers':[copy.deepcopy(p)]} for g in ('ASO','A','ER')})
        self.assertEqual(len(papers),1)
        r=enrich_classifications({'meta':{},'papers':papers})
        self.assertIn(rt.ASO,r['papers'][0]['reading_topics'])
        values=paper_fields(p,{rt.FIELD:4,'作者（Community）':1})
        self.assertIn(rt.ASO,values[rt.FIELD])
        self.assertEqual(values['作者（Community）'],'Wang J')
        self.assertNotIn(rt.FIELD,classification_fields(p,{rt.FIELD:1}))

    def test_manual_classification_is_preserved(self):
        class Client:
            base='/table'
            def request(self,*args):raise AssertionError('Keep manual fields')
        f={'PMID':'1','标题':'SCN2A antisense oligonucleotide therapy',
           rt.FIELD:['人工自定义主题'],'已读':True,'优先级':'我觉得重要'}
        self.assertEqual(fill_blank_classifications(Client(),{rt.FIELD:4},
            {'1':{'record_id':'rec1','fields':f}},[{'pmid':'1','title':f['标题']}]),{})

    def test_blank_classification_is_filled_and_verified(self):
        class Client:
            base='/table'
            def __init__(self):
                self.fields={'PMID':'1','标题':'Visual cortex during navigation','已读':True}
            def request(self,method,path,payload=None):
                if method=='PUT':
                    assert list(payload['fields'])==[rt.FIELD]
                    self.fields.update(payload['fields'])
                return {'data':{'record':{'fields':copy.deepcopy(self.fields)}}}
        c=Client()
        changed=fill_blank_classifications(c,{rt.FIELD:4},
            {'1':{'record_id':'rec1','fields':copy.deepcopy(c.fields)}},
            [{'pmid':'1','title':c.fields['标题']}])
        self.assertEqual(changed,{'1':{rt.FIELD:[rt.CIRCUITS]}})
        self.assertTrue(c.fields['已读'])

    def test_missing_required_field_stops_before_create(self):
        class Client:
            def snapshot(self):return {'PMID':1,'标题':1},{}
            def request(self,*args):raise AssertionError('No writes')
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{
                'FEISHU_REQUIRED':'true','FEISHU_READING_TOPICS_REQUIRED':'true'},clear=True):
            _,_,diag=sync({'meta':{'report_date':'2026-12-24'},'papers':[{'pmid':'1','title':'Test'}]},
                         Path(d)/'pending.json',Client)
        self.assertEqual(diag['code'],'reading_topics_field_missing_or_wrong_type')

    def test_silent_loss_fails_readback_and_keeps_pending(self):
        class Client:
            base='/table'
            def __init__(self):self.items={}
            def snapshot(self):return {'PMID':1,'标题':1,rt.FIELD:4},copy.deepcopy(self.items)
            def request(self,method,path,payload):
                for x in payload['records']:
                    f={k:v for k,v in x['fields'].items() if k!=rt.FIELD}
                    self.items[f['PMID']]={'record_id':'rec1','fields':f}
                return {'data':{}}
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{
                'FEISHU_REQUIRED':'true','FEISHU_READING_TOPICS_REQUIRED':'true'},clear=True):
            path=Path(d)/'pending.json'
            _,_,diag=sync({'meta':{'report_date':'2026-12-24'},
                          'papers':[{'pmid':'1','title':'Visual cortex'}]},path,Client)
            self.assertEqual(diag['code'],'reading_topics_readback_mismatch')
            self.assertFalse(diag['verified'])
            self.assertEqual(len(json.loads(path.read_text())['papers']),1)

    def test_aso_query_and_cas1_gate(self):
        cfg=json.loads((ROOT/'config/daily_config.json').read_text('utf8'))
        query=build_query_from_parsed(parse_natural_query(cfg['group_queries']['ASO']),cfg['journals']['ASO'])
        self.assertIn('"Oligonucleotides, Antisense"[MeSH Terms]',query)
        self.assertIn('epilep*[Title/Abstract]',query)
        self.assertIn('neurodevelopmental[Title/Abstract]',query)
        self.assertNotIn('[Journal]',query)
        self.assertEqual(cfg['group_ranking_filters']['ASO'],{'cas_version':'2025','cas_major_partition':1})
