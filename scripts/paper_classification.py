"""Conservative reading labels from metadata; no model/API calls or journal heuristics."""
import re
from eeg_learning import FIELD as LEARNING_FIELD, learning_tags
from reading_topics import FIELD as READING_FIELD, PENDING as READING_PENDING, classify_reading

VERSION = '2026-12-24-reading-aso-v1'
ORIENTATION_FIELD = '研究取向（自动）'
TOPICS_FIELD = '主题标签（自动）'
ORIENTATIONS = ('基础机制', '临床应用', '方法技术', '转化／混合', '待判定')
TOPICS = ('癫痫', '视觉与上丘', '脑机接口', '闭环神经调控', '神经记录与分析方法', '神经科学综述与观点', '神经兴奋性机制')
GROUP_TOPICS = {'A': '癫痫', 'B1': '癫痫', 'B2': '癫痫', 'ER': '癫痫',
                'EP': '神经记录与分析方法', 'C': '神经记录与分析方法', 'M': '神经记录与分析方法',
                'D': '闭环神经调控', 'BCI': '脑机接口', 'V': '视觉与上丘', 'R': '神经科学综述与观点', 'E': '神经兴奋性机制'}


def matches(pattern, value):
    return bool(re.search(pattern, value, re.I))


def classify(paper):
    title = paper.get('title', '') or ''
    abstract = paper.get('abstract', '') or ''
    content = title + '\n' + abstract
    types = paper.get('publication_types', [])
    groups = set(paper.get('hit_groups', []) + paper.get('_hit_groups', []))
    tags = {GROUP_TOPICS[g] for g in groups if g in GROUP_TOPICS}
    if matches(r'\b(epilep\w*|seizures?)\b', content):
        tags.add('癫痫')
    if matches(r'\b(visual|vision|superior colliculus|optic tectum|saccad\w*|gaze)\b', content):
        tags.add('视觉与上丘')
    if matches(r'\bbrain[\s–—-]*(computer|machine)[\s–—-]*interfaces?\b|\bneuroprosthe\w*', content):
        tags.add('脑机接口')
    closed = matches(r'\b(closed[ -]loop|responsive|adaptive|feedback[ -]controlled)\b', content)
    stimulation = matches(r'\b(neurostimulation|neuromodulation|brain stimulation|vagus nerve stimulation)\b', content)
    if closed and stimulation:
        tags.add('闭环神经调控')

    human = matches(r'\b(patients?|participants?|healthy (adults|volunteers)|human subjects?|children|adults)\b', content)
    animal = matches(r'\b(mice|mouse|rats?|rodents?|murine|zebrafish|drosophila|organoids?|in vitro|ex vivo)\b', content)
    trial = any(t == 'Clinical Trial' or t.startswith('Clinical Trial,') or
                t in ('Randomized Controlled Trial', 'Controlled Clinical Trial', 'Case Reports') for t in types)
    design = matches(r'\b(randomi[sz]ed|case[ -]control|cohort study|retrospective study|prospective study|'
                     r'population[ -]based|cross[ -]sectional|case series|case report)\b', content)
    clinical_title = matches(r'\b(clinical outcomes?|surgical outcomes?|treatment outcomes?|prognos\w*|'
                             r'risk factors?|epidemiolog\w*|diagnos\w*|seizure freedom|'
                             r'safety and efficacy|efficacy and safety|management)\b', title)
    clinical = trial or (human and (design or clinical_title))
    mechanism = matches(r'\b(mechanisms?|circuits?|synaptic|synapses?|interneurons?|astrocytes?|'
                        r'redox|metabolic adaptation|memory encoding|neural coding|'
                        r'neuronal (hypoactivity|hyperactivity))\b|\b(underlies|mediates|regulates|drives)\b', title)
    mechanism = mechanism or (animal and matches(r'\b(superior colliculus|cortex|hippocamp\w*|amygdala|thalam\w*)\b', title))
    methods = matches(r'\b(method\w*|toolbox|framework|algorithm\w*|benchmark\w*|decod\w*|'
                      r'spike sorting|signal processing|neural probe\w*|electrode\w*|'
                      r'brain[ -]to[ -]text|brain[ -](computer|machine) interface\w*|neural interface\w*)\b', title)
    development = matches(r'\b(we (developed|develop|propose|present|introduce)|novel (method|tool|algorithm))\b', abstract)
    evidence = []
    orientation = '待判定'
    if clinical and animal and mechanism:
        orientation = '转化／混合'
        evidence = ['临床研究线索与实验模型机制线索并存，建议复核主要研究目的']
    elif clinical:
        orientation = '临床应用'
        evidence = ['明确临床研究类型' if trial else '人群研究对象与临床问题／研究设计同时出现']
    elif methods and (abstract or development):
        orientation = '方法技术'
        evidence = ['题名以方法、算法、解码或工具为主要贡献线索']
    elif mechanism and abstract:
        orientation = '基础机制'
        evidence = ['题名以机制、神经环路或细胞功能为主要问题线索；不依据是否涉及患者分类']
    else:
        evidence = ['题名／摘要不足以可靠判断主要研究目的，待人工判定']
    if not content.strip():
        tags = {GROUP_TOPICS[g] for g in groups if g in GROUP_TOPICS}
    return {**classify_reading(paper), 'eeg_learning_tags': learning_tags(paper),
            'research_orientation': orientation, 'orientation_evidence': evidence,
            'classification_version': VERSION, 'topic_tags': [t for t in TOPICS if t in tags]}


def enrich_classifications(report):
    for paper in report['papers']:
        paper.update(classify(paper))
    report['meta']['classification'] = {'version': VERSION, 'source': '题名、摘要和PubMed发表类型；保守规则初筛',
        'pending': sum(p['research_orientation'] == '待判定' for p in report['papers']),
        'reading_topic_version': '2026-12-24-v1',
        'reading_topics_pending': sum('待人工归类' in p['reading_topics'] for p in report['papers'])}
    return report


def classification_fields(paper, fields):
    result = classify(paper)
    values = {}
    if fields.get(ORIENTATION_FIELD) == 3:
        values[ORIENTATION_FIELD] = result['research_orientation']
    if fields.get(TOPICS_FIELD) == 4 and result['topic_tags']:
        values[TOPICS_FIELD] = result['topic_tags']
    if fields.get(LEARNING_FIELD) == 4 and result['eeg_learning_tags']:
        values[LEARNING_FIELD] = result['eeg_learning_tags']
    if fields.get(READING_FIELD) == 4 and result['reading_topics'] != [READING_PENDING]:
        values[READING_FIELD] = result['reading_topics']
    return values
