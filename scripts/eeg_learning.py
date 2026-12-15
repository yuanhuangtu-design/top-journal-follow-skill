"""Study leads, inferred only from explicit title / abstract evidence."""
import re

FIELD = '电生理学习（自动）'
SCALP, VIDEO, ANIMAL, INTRA = '头皮脑电', '视频脑电', '动物LFP与多通道', '颅内脑电'
QC, EVENT, POWER, NET, PRED, BENCH = (
    '信号处理与质控', '放电与发作判读', '频谱与振荡', '功能连接与脑网络', '解码与预测', '方法评价与可靠性')
OPTIONS = (SCALP, VIDEO, ANIMAL, INTRA, QC, EVENT, POWER, NET, PRED, BENCH)


def cue(pattern, text):
    return bool(re.search(r'\b(?:' + pattern + r')\b', text, re.I))


EEG = r'eegs?|v ?eeg|electroencephalogra\w*|ieeg|seeg|stereoeeg|stereoelectroencephalogra\w*|ecog|electrocorticogra\w*|electrographic seizures?|ceeg|qeeg|eegbased'
LFP = r'lfps?|local field potentials?'
ARRAY = r'neuropixels|multi ?(?:site|channel) (?:lfp|electrophysiolog\w*|eeg) recordings?|multi ?site (?:eeg|recordings?)|electrocorticography electrode arrays?|multi ?(?:channel|electrode|unit) (?:neural |extracellular |electrophysiological )?(?:recordings?|arrays?|probes?|activity)|extracellular (?:neural )?recordings?'
SPECIES = r'mice|mouse|rats?|murine|rodents?|monkeys?|macaques?|nonhuman primates?|non human primates?|rabbits?|ferrets?|gerbils?|zebrafish|hamsters?'
INTRACRANIAL = r'intracranial (?:and |or )?scalp (?:eeg|electroencephalogra\w*)|ieeg|seeg|stereoeeg|stereoelectroencephalogra\w*|ecog|electrocorticogra\w*|(?:intracranial|(?<!non )invasive|stereo|depth) (?:eeg|electroencephalogra\w*|electrodes?|recordings?)'
VIDEO_EEG = r'video (?:assisted |synchronized )?(?:eeg|electroencephalogra\w*)|videoeeg|v ?eeg|videotelemetry|ltveeg|ltmveeg'
SCALP_EEG = r'scalp (?:and |or )?(?:intracranial|depth) (?:eeg|electroencephalogra\w*)|(?:scalp|surface|high density|hd|noninvasive|non invasive|ambulatory|routine) (?:video )?(?:eeg|electroencephalogra\w*)|(?:eeg|electroencephalogra\w*) (?:from the scalp|scalp recordings?)|hdeeg'
PROCESS = r'pre ?processing|re ?referenc\w*|reference montage\w*|common average reference|bipolar (?:montage\w*|reference\w*|derivations?)|signal (?:quality|processing|denoising)|denois\w*|artifact\w*|artefact\w*|spike sorting|current source density|independent component analysis|spatial filter\w*|signal to noise ratio|filter induced|filtering|signal decomposition'
DISCHARGE = r'ieds?|interictal (?:epileptiform |spike )?(?:discharges?|spikes?|activity)|epileptiform (?:discharges?|abnormalities|activity|patterns?)|spike (?:wave|detection|analysis)|sharp waves?|ictal (?:eeg|patterns?|onset|rhythms?|discharges?)|electrographic seizures?|seizure (?:detection|onset patterns?|identification|classification)|(?:detect\w*|classif\w*) (?:of )?(?:epileptic )?seizures?|eeg (?:interpretation|reading|abnormalities|findings)|nonconvulsive status epilepticus'
SPECTRUM = r'oscillat\w*|time frequency|spectrogram\w*|aperiodic|power spectr\w*|spectral (?:power|density|analysis|features?|slope|exponent)|(?:alpha|beta|gamma|delta|theta|ripple|frequency|band|lfp|eeg) (?:power|band|bursts?|activity|rhythms?)|bandpower|phase amplitude coupling|cross frequency coupling|wavelet\w*|fourier transform\w*|hfos?|fast ripples?'
NETWORK = r'(?:functional|effective|directed|dynamic|spectral|eeg|brain) connectivity|connectivity (?:matri\w*|analysis|metrics?|measures?)|functional brain networks?|eeg (?:brain )?networks?|network (?:hubs?|topology|connectivity|centrality|metrics?)|phase (?:locking|synchron\w*|lag index)|coherence|granger causality|transfer entropy|graph theor\w*|eeg coupling|eeg microstates?|microstate (?:dynamics|analysis|topography)|connectomes?'
PREDICT = r'decod\w*|classifiers?|(?:convolutional|deep|recurrent|artificial|graph) neural networks?|machine learning|deep learning|seizure (?:prediction|forecast\w*)|predictive model\w*|prediction (?:models?|of (?:surgical|seizure|postoperative))|outcome prediction|automatic (?:detection|classification)'
EVAL = r'benchmark\w*|comparison of (?:\d+ |multiple )?[^.]{0,48}detectors|comparative evaluation of|head to head comparison|different pipelines|comparative analysis of signal quality|cross validation across datasets|test retest|reproducibility|repeatability|methodological robustness|(?:intra|inter) ?(?:rater|reader|observer|scorer|session|subject) (?:agreement|variability|reliability|consistency)|external validation|cross dataset|cross center|cross site|(?:reliability|robustness|validation) of (?:the |an? )?(?:eeg|electroencephalogra\w*|ieeg|automated|quantitative|(?:a )?method|a model)'


def learning_tags(paper):
    def normal(s):
        s = re.sub(r'\bS-EEG\b', 'SEEG', s or '', flags=re.I)
        return re.sub(r'[\s‐‑–—−/-]+', ' ', s or '').strip()
    title = normal(paper.get('title'))
    body = title + '. ' + normal(paper.get('abstract'))
    parts = re.split(r'(?<=[.!?])\s+', body)
    signal = '|'.join((EEG, VIDEO_EEG, SCALP_EEG, INTRACRANIAL, LFP, ARRAY))
    evidence = [s for s in parts if cue(signal, s)]
    if not evidence:
        return []
    # Keep incidental mentions in an abstract from labeling unrelated methods.
    methods = body if cue(signal, title) or len(evidence) >= 2 else title + ' ' + evidence[0]
    tags = set()
    if cue(r'lfps?|local field potentials?', body) and cue(r'spectral|frequency bands?|low beta|theta rhythm', methods):
        tags.add(POWER)
    if cue(VIDEO_EEG, body):
        tags.add(VIDEO)
    if cue(SCALP_EEG, body):
        tags.add(SCALP)
    if cue(INTRACRANIAL, body):
        tags.add(INTRA)
    animal_signal = LFP + '|' + ARRAY
    if cue(animal_signal, body) and cue(SPECIES, body):
        mixed = cue(r'humans?|patients?|participants?', body)
        linked = any(cue(animal_signal, s) and cue(SPECIES, s) for s in parts)
        simulation = cue(r'computational model|biophysical (?:\w+ ){0,5}model|simulated|in silico|model of a subvolume|biophysical modeling', body)
        if (not mixed or linked) and not simulation:
            tags.add(ANIMAL)
    for tag, pattern in ((QC, PROCESS), (EVENT, DISCHARGE), (POWER, SPECTRUM),
                         (NET, NETWORK), (PRED, PREDICT), (BENCH, EVAL)):
        if cue(pattern, methods):
            tags.add(tag)
    return [name for name in OPTIONS if name in tags]
