"""Reading topics inferred from titles and abstracts; no language-model calls."""
import re

FIELD = '阅读主题'
VERSION = '2026-12-24-v1'
MOLECULAR = '分子病因与精准治疗'
CLINICAL = '癫痫临床诊疗、预后与共病'
BIOMARKERS = '脑电、影像与脑网络标志物'
MODULATION = '神经调控、脑机接口与康复'
CIRCUITS = '感觉、认知、学习与行为环路'
DISEASES = '神经免疫、胶质细胞与其他神经疾病'
METHODS = '记录器件、研究工具与方法讨论'
ABSTRACTS = '会议／增刊摘要资料'
ASO = '反义寡核苷酸（ASO）'
PENDING = '待人工归类'
OPTIONS = (MOLECULAR, CLINICAL, BIOMARKERS, MODULATION, CIRCUITS, DISEASES,
           METHODS, ABSTRACTS, ASO, PENDING)

ASO_PATTERN = (
    r'\b(?:anti\s?sense oligonucleotides?|antisense (?:oligonucleotide|therapy|therapies)|'
    r'splice switching oligonucleotides?)\b'
)
RULES = (
    (MOLECULAR, (
        (7, r'gene therap\w*|gene editing|allele selective|mutant transcripts?|repeat rnas?'),
        (5, r'gria1|scn1a|scn2a|scn8a|slc6a1|stxbp1|samd12|syngap1|dhdds|hcn1|depdc5|raptor|gator|mtorc1'),
        (5, r'molecular origins?|polyamine dysregulation|ufmylation|lipophagy|glycosylation|receptor related epileps\w*|pathogenic (?:de novo )?mutant'),
    )),
    (CLINICAL, (
        (6, r'prognos\w*|mortality|clinical reasoning|clinical management|seizure recurrence|postoperative outcomes?|epilepsy prevention|epilepsy research in \d{4}'),
        (5, r'comorbidit\w*|comorbidity|sudep|cardiopulmonary|chronotropic|postictal.*hypoxia|qolie|quality of life|musicogenic|language dominance'),
        (4, r'late onset epilepsy|safety and tolerability|memory function following epilepsy surgery|status epilepticus'),
    )),
    (BIOMARKERS, (
        (6, r'neuroimaging|brain network\w*|network biomarkers?|network hubs?|hub reorganization|interictal spike rate|stereoelectroencephalographic connectivity'),
        (5, r'eeg|ieeg|seeg|electroencephalogra\w*|subscalp|hippocampal sclerosis detection|fdg pet|diffusion tensor|ictal onset|hyperconnectivity'),
        (4, r'seizure detection|seizure prediction|seizure burden|seizure control outcomes?'),
    )),
    (MODULATION, (
        (9, r'neurostimulat\w*|neuromodulat\w*|brain stimulation|deep brain stimulation|responsive neurostimulation'),
        (8, r'brain computer interfaces?|brain machine interfaces?|neuroprosthe\w*|neurofeedback|mi bci|intracortical microstimulation|electrical stimulation mapping|spinal cord repair'),
    )),
    (CIRCUITS, (
        (6, r'visual(?:ly)?|vision|superior colliculus|optic tectum|face detection|faces and bodies|saccad\w*|navigation|spatial coding|working memory|motor learning|learned motor|reward|empathy'),
        (5, r'cortico thalamic basal ganglia|sensory cort\w*|chemosensation|fly|flies|animal flight|food intake|dietary preference|vagal grammar|percept\w*'),
        (3, r'cognitive|cognition|memory|decision|circuit\w*|neural coding'),
    )),
    (DISEASES, (
        (8, r'immune cells?|t cells?|neuroimmun\w*|microglia\w*|astrocyte\w*|oligodendrocyte\w*|myelin|microbiota|gut brain|perineural invasion'),
        (6, r'spinal (?:and )?bulbar muscular atrophy|spinal muscular atrophy|amyotrophic lateral sclerosis|als|shank3|newborns?|mitochondria\w*'),
        (3, r'alzheimer\w*|autism|parkinson\w*'),
    )),
    (METHODS, (
        (9, r'skin electrode impedance|hydrogel|stretchable.*electronics|optopharmacolog\w*|causal mapping'),
        (7, r'neural probes?|electrode arrays?|neuropixels|recording geometr\w*|microelectrode arrays?|silicon probes?'),
        (4, r'toolbox|toolkits?|recording technologies|forward models?|current source density'),
    )),
)


def normal(value):
    return re.sub(r'[\s‐‑–—−/-]+', ' ', value or '').casefold().strip()


def match(pattern, value):
    return bool(re.search(r'\b(?:' + pattern + r')\b', value))


def classify_reading(paper):
    title = normal(paper.get('title'))
    abstract = normal(paper.get('abstract'))
    groups = set(paper.get('hit_groups', []) + paper.get('_hit_groups', []))
    is_aso = ('ASO' in groups or match(ASO_PATTERN, title + ' ' + abstract) or
              (match(r'asos?', title + ' ' + abstract) and
               match(r'oligonucleotide\w*|splice switching|antisense', title + ' ' + abstract)))
    if match(r'abstract supplement|congress abstracts?|conference abstracts?|meeting abstracts?', title):
        return {'reading_topics': [ABSTRACTS] + ([ASO] if is_aso else []),
                'reading_topic_evidence': ['题名明确为会议或增刊摘要资料'],
                'reading_topic_version': VERSION}
    scores, evidence = {}, {}
    for topic, rules in RULES:
        found = [(weight, pattern) for weight, pattern in rules if match(pattern, title)]
        if found:
            scores[topic] = sum(w for w, _ in found)
            evidence[topic] = '题名线索：' + ', '.join(p for _, p in found)
    # Prefer explicit title evidence over methods mentioned incidentally in abstracts.
    if not scores:
        for topic, rules in RULES:
            found = [(weight, pattern) for weight, pattern in rules if match(pattern, abstract)]
            if found:
                scores[topic] = sum(w for w, _ in found) / 2
                evidence[topic] = '摘要线索：' + ', '.join(p for _, p in found)
    if is_aso and not scores:
        scores[MOLECULAR] = 7
        evidence[MOLECULAR] = '明确的 ASO／反义寡核苷酸检索或文本线索'
    if not scores and match(r'epilep\w*|seizures?', title):
        scores[CLINICAL] = 1
        evidence[CLINICAL] = '题名为癫痫相关，缺少更具体主主题线索'
    if scores:
        winner = max(scores, key=scores.get)
        labels, reason = [winner], [evidence[winner]]
    else:
        labels, reason = [PENDING], ['题名和摘要不足以可靠归类，需人工复核']
    if is_aso:
        labels.append(ASO)
        reason.append('ASO 检索命中或明确的反义寡核苷酸文本证据')
    return {'reading_topics': labels, 'reading_topic_evidence': reason,
            'reading_topic_version': VERSION}
