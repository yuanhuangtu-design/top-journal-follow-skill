import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import eeg_learning as ep
from paper_classification import classify, classification_fields, TOPICS_FIELD
from feishu_sync import fill_blank_classifications, paper_fields
from literature_search import build_query_from_parsed, parse_natural_query
from run_daily import merge_dedupe


class ElectricalLearningTests(unittest.TestCase):
    def test_scalp_and_video_are_separate(self):
        self.assertEqual(ep.learning_tags({'title': 'Long-term video-EEG monitoring'}), [ep.VIDEO])
        self.assertEqual(ep.learning_tags({'title': 'Non-invasive EEG with artifact rejection'}),
                         [ep.SCALP, ep.QC])
        self.assertEqual(ep.learning_tags({'title': 'Scalp and intracranial EEG',
                            'abstract': 'Comparison of 11 high-frequency oscillation detectors.'}),
                         [ep.SCALP, ep.INTRA, ep.POWER, ep.BENCH])

    def test_animal_requires_recording_and_species(self):
        for title in ('LFP power during movement in Parkinson patients', 'Rats with epilepsy',
                      'Biophysical modeling of local field potentials in rat cortex',
                      'Mouse seizures without electrophysiology', 'Patients with EEG recordings'):
            self.assertNotIn(ep.ANIMAL, ep.learning_tags({'title': title}))
        for title in ('Rat local field potentials', 'Multi-site EEG recordings from CA1 in mice',
                      'Multichannel recordings in macaques'):
            self.assertIn(ep.ANIMAL, ep.learning_tags({'title': title}))

    def test_shared_noun_in_abstract(self):
        p = {'title': 'Automated intracranial spike analysis',
             'abstract': 'Simultaneous scalp and intracranial EEG data were analyzed.'}
        self.assertEqual(ep.learning_tags(p), [ep.SCALP, ep.INTRA, ep.EVENT])

    def test_technique_requires_signal_evidence(self):
        self.assertEqual(ep.learning_tags({'title': 'Reliability of fMRI functional connectivity'}), [])
        self.assertEqual(ep.learning_tags({'hit_groups': ['EP']}), [])
        self.assertEqual(ep.learning_tags({'title': 'EEG test–retest and phase-amplitude coupling'}),
                         [ep.POWER, ep.BENCH])
        self.assertEqual(ep.learning_tags({'title': 'Reproducibility of interictal epileptiform discharges on scalp EEG'}),
                         [ep.SCALP, ep.EVENT, ep.BENCH])

    def test_ep_entry_and_deduplication(self):
        cfg = json.loads((ROOT/'config/daily_config.json').read_text('utf8'))
        q = build_query_from_parsed(parse_natural_query(cfg['group_queries']['EP']), cfg['journals']['EP'])
        for term in ('EEG[tiab]', '"local field potential*"', 'mice[tiab]', 'reliability[tiab]',
                     '"Brain Stimul"[Journal]', '"Epilepsy Behav"[Journal]'):
            self.assertIn(term, q)
        p = {'pmid': '123', 'title': 'Seizure detection with scalp EEG', 'first_seen': '2026-12-16'}
        merged = merge_dedupe({k: {'papers': [copy.deepcopy(p)]} for k in ('C', 'EP', 'B1')})
        self.assertEqual(len(merged), 1)
        labels = classify(merged[0])
        self.assertEqual(set(labels['topic_tags']), {'癫痫', '神经记录与分析方法'})
        self.assertEqual(labels['eeg_learning_tags'], [ep.SCALP, ep.EVENT])
        self.assertEqual(paper_fields(p, {ep.FIELD: 4})[ep.FIELD], labels['eeg_learning_tags'])
        self.assertEqual(classification_fields(p, {ep.FIELD: 1}), {})

    def test_fill_only_empty_and_preserve_user_data(self):
        class Client:
            base = '/base'
            def __init__(self):
                self.writes = []
                self.fields = {'PMID': '123', '标题': 'Scalp EEG', '已读': True,
                               '优先级': '我觉得重要', TOPICS_FIELD: ['癫痫']}
            def request(self, method, path, payload=None):
                if method == 'PUT':
                    self.writes.append(payload)
                    self.fields.update(payload['fields'])
                return {'data': {'record': {'fields': copy.deepcopy(self.fields)}}}
        client = Client()
        records = {'123': {'record_id': 'rec123', 'fields': copy.deepcopy(client.fields)}}
        for _ in range(2):
            fill_blank_classifications(client, {ep.FIELD: 4, TOPICS_FIELD: 4}, records,
                                       [{'pmid': '123', 'title': 'Scalp EEG'}])
            client.fields[ep.FIELD] = ['自定义']
        self.assertEqual(client.writes, [{'fields': {ep.FIELD: [ep.SCALP]}}])
        self.assertEqual(client.fields[ep.FIELD], ['自定义'])
