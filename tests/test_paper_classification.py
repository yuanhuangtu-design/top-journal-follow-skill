import copy
import json
import os
from pathlib import Path
import sys
import unittest
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from paper_classification import classify, classification_fields, ORIENTATION_FIELD, TOPICS_FIELD
from feishu_sync import fill_blank_classifications, SyncError, sync
from run_daily import merge_dedupe
from literature_search import build_query_from_parsed, parse_natural_query, publication_label


class ClassificationTests(unittest.TestCase):
    def test_patient_recordings_can_answer_basic_questions(self):
        p = {'title': 'Neural circuits for memory encoding in the human brain',
             'abstract': 'We recorded neurons in patients undergoing epilepsy monitoring.'}
        self.assertEqual(classify(p)['research_orientation'], '基础机制')

    def test_clinical_outcomes_and_cohort_are_clinical(self):
        p = {'title': 'Surgical outcomes in genetic epilepsies',
             'abstract': 'We studied a retrospective cohort study of patients and seizure freedom.'}
        self.assertEqual(classify(p)['research_orientation'], '临床应用')

    def test_randomized_trial_type_is_a_strong_clinical_cue(self):
        self.assertEqual(classify({'title':'A treatment study', 'publication_types':['Randomized Controlled Trial']})
                         ['research_orientation'], '临床应用')

    def test_animal_disease_model_is_not_automatically_clinical(self):
        p = {'title':'Astrocyte redox imbalance underlies neuronal hypoactivity in epilepsy',
             'abstract':'We randomized mice to study the neuronal mechanisms in a disease model.'}
        self.assertEqual(classify(p)['research_orientation'], '基础机制')

    def test_methods_can_use_human_data(self):
        p = {'title':'A toolbox for neural decoding from EEG',
             'abstract':'We developed an algorithm using recordings from human participants.'}
        self.assertEqual(classify(p)['research_orientation'], '方法技术')
        self.assertNotIn('脑机接口', classify(p)['topic_tags'])

    def test_mixed_requires_mechanism_and_clinical_evidence(self):
        p = {'title':'Synaptic mechanisms and clinical outcomes of a new therapy',
             'abstract':'We studied mechanisms in mice and a randomized study in patients.'}
        self.assertEqual(classify(p)['research_orientation'], '转化／混合')

    def test_uncertain_review_remains_pending_instead_of_guessing_by_journal(self):
        p = {'title':'New directions', 'journal':'Nature Reviews Neurology', 'publication_types':['Review']}
        self.assertEqual(classify(p)['research_orientation'], '待判定')
        self.assertEqual(classify({**p, 'journal':'Neuron'})['research_orientation'], '待判定')

    def test_topics_can_overlap_without_duplicate_records(self):
        p = {'pmid':'1', 'title':'Brain-computer interface for closed-loop neurostimulation in epilepsy',
             'abstract':'We developed a neural interface.'}
        papers = merge_dedupe({'BCI':{'papers':[copy.deepcopy(p)]},'D':{'papers':[copy.deepcopy(p)]}})
        self.assertEqual(len(papers), 1)
        self.assertEqual(set(classify(papers[0])['topic_tags']), {'癫痫','脑机接口','闭环神经调控'})

    def test_visual_topic_does_not_require_epilepsy(self):
        p = {'title':'Superior colliculus circuits for visual detection', 'abstract':'We studied mice.', 'hit_groups':['V']}
        self.assertEqual(classify(p)['topic_tags'], ['视觉与上丘'])

    def test_brain_to_text_and_animal_visual_mechanisms_are_distinguished(self):
        self.assertEqual(classify({'title':'High-performance brain-to-text communication via handwriting',
                                  'abstract':'We decoded brain activity in a participant.'})['research_orientation'], '方法技术')
        self.assertEqual(classify({'title':'Contributions of superior colliculus to visual detection in mice',
                                  'abstract':'We perturbed neurons in mice.'})['research_orientation'], '基础机制')

    def test_comment_form_does_not_become_research_orientation(self):
        self.assertEqual(publication_label(['Comment','Journal Article']), '评论')
        self.assertEqual(classify({'title':'A new perspective','publication_types':['Comment']})['research_orientation'], '待判定')

    def test_required_auto_fields_stop_sync_before_any_writes(self):
        class Client:
            def snapshot(self):
                return {'PMID':1,'标题':1}, {}
            def request(self, *args):
                raise AssertionError('No writes permitted without the required fields')
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{
            'FEISHU_REQUIRED':'true','FEISHU_CLASSIFICATION_REQUIRED':'true'},clear=True):
            _,_,diag=sync({'meta':{'report_date':'2026-12-01'},'papers':[{'pmid':'1','title':'Study'}]},Path(directory)/'pending.json',Client)
        self.assertEqual(diag['code'], 'classification_fields_missing_or_wrong_type')
        self.assertFalse(diag['verified'])

    def test_two_auto_columns_do_not_reuse_old_manual_columns(self):
        fields = {ORIENTATION_FIELD:3, TOPICS_FIELD:4, '研究主题':3, '研究领域':3, '文献类型':3}
        values = classification_fields({'title':'Visual circuits', 'abstract':'We studied mice.'},fields)
        self.assertEqual(set(values), {ORIENTATION_FIELD, TOPICS_FIELD})

    def test_blank_fill_preserves_manual_values_and_other_user_fields(self):
        class Client:
            base = '/table'
            def __init__(self):
                self.fields = {'PMID':'1','标题':'Neural circuits','已读':True,'优先级':'我觉得重要',
                               ORIENTATION_FIELD:'临床应用', TOPICS_FIELD:[], '笔记':'人工笔记'}
                self.writes = []
            def request(self, method, path, payload=None):
                if method == 'PUT':
                    self.writes.append(payload)
                    self.fields.update(payload['fields'])
                return {'data':{'record':{'fields':copy.deepcopy(self.fields)}}}
        client=Client()
        before=copy.deepcopy(client.fields)
        records={'1':{'record_id':'rec1','fields':copy.deepcopy(client.fields)}}
        updated=fill_blank_classifications(client,{ORIENTATION_FIELD:3,TOPICS_FIELD:4},records,
                    [{'pmid':'1','title':'Neural circuits','abstract':'We studied mice.','hit_groups':['V']}])
        self.assertEqual(updated, {'1':{TOPICS_FIELD:['视觉与上丘']}})
        for name in ('已读','优先级','笔记',ORIENTATION_FIELD):
            self.assertEqual(client.fields[name], before[name])
        # A later automatic run never replaces a nonempty user-edited label.
        client.fields[TOPICS_FIELD]=['癫痫']
        records['1']['fields']=copy.deepcopy(client.fields)
        self.assertEqual(fill_blank_classifications(client,{ORIENTATION_FIELD:3,TOPICS_FIELD:4},records,
                          [{'pmid':'1','title':'Neural circuits','hit_groups':['V']}]), {})

    def test_reread_respects_a_manual_edit_made_after_snapshot(self):
        class Client:
            base='/table'
            def request(self, method, path, payload=None):
                if method != 'GET':
                    raise AssertionError('Must not overwrite a manual edit')
                return {'data':{'record':{'fields':{'PMID':'1','标题':'Study', ORIENTATION_FIELD:'基础机制'}}}}
        self.assertEqual(fill_blank_classifications(Client(),{ORIENTATION_FIELD:3},
            {'1':{'record_id':'rec1','fields':{'PMID':'1','标题':'Study'}}}, [{'pmid':'1','title':'Study'}]), {})

    def test_new_sources_have_scoped_non_epilepsy_routes_and_preserve_old_routes(self):
        c=json.loads((Path(__file__).resolve().parents[1]/'config/daily_config.json').read_text(encoding='utf-8'))
        all_journals=set(','.join(c['journals'].values()).split(','))
        self.assertTrue({'Nat Rev Neurol','Trends Neurosci','Curr Biol','Nat Methods','Nat Biomed Eng','Trends Cogn Sci'} <= all_journals)
        for group in ('V','M','BCI','R'):
            self.assertTrue(c['journals'][group])
            self.assertNotIn('epilep',c['group_queries'][group])
            query=build_query_from_parsed(parse_natural_query(c['group_queries'][group]), c['journals'][group])
            self.assertIn('[Journal]',query)
        self.assertEqual(c['journals']['D'], '')
        self.assertEqual(c['group_ranking_filters']['ER'], {'cas_version':'2025','cas_major_partition':1})
        self.assertEqual(c['weekly_neuroscience']['journals'], ['Neuron','Brain','Nat Neurosci'])
        self.assertIn('"Comment"[Publication Type]', c['group_queries']['R'])


if __name__ == '__main__':
    unittest.main()
