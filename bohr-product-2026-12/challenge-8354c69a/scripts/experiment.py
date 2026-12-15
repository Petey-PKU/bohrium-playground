"""Paired experiment runner and fold-table audit. No input code is evaluated."""
from collections import Counter, defaultdict
from decimal import Decimal
from itertools import combinations
import math
from pathlib import PurePath
import random
import re
from statistics import median


def norm(s):
    return re.sub(r'[\W_]', '', str(s).lower())


def mean(x):
    return math.fsum(x) / len(x)


def sd(x):
    if len(x) < 2:
        return None
    if min(x) == max(x):
        return 0.0
    m = mean(x)
    return math.sqrt(math.fsum((a - m)**2 for a in x) / (len(x) - 1))


def num(x):
    f = float(x)
    if not math.isfinite(f):
        raise ValueError('non-finite value')
    return f


def index(headers, names):
    return next((i for i, h in enumerate(headers) if norm(h) in names), None)


def keys(t):
    h = t['headers']
    return (index(h, ('split', 'splitid', 'fold', 'foldid', 'round', 'splitnumber', '折', '划分')),
            index(h, ('estimator', 'estimatorid', 'model', 'algorithm', 'classifier', 'method', '模型', '算法')))


MODELS = {
    'knn': 'knn', 'kneighborsclassifier': 'knn', 'knearestneighbors': 'knn',
    'nearestcentroid': 'centroid', 'centroid': 'centroid',
    'gaussiannb': 'gnb', 'gaussiannaivebayes': 'gnb', 'gnb': 'gnb',
    'lda': 'lda', 'lineardiscriminantanalysis': 'lda',
    'ridge': 'ridge', 'ridgeclassifier': 'ridge',
    'logistic': 'logistic', 'logisticregression': 'logistic',
    'decisiontree': 'tree', 'decisiontreeclassifier': 'tree', 'cart': 'tree',
    'stump': 'stump', 'decisionstump': 'stump'
}
HIGHER = {'accuracy','acc','f1','f1score','macrof1','f1macro','auroc','auc','rocauc','r2',
          'balancedaccuracy','precision','recall','sensitivity','specificity','scoreaccuracy'}
LOWER = {'error','errorrate','err','loss','logloss','crossentropy','mae','rmse','mse','misclassificationrate'}
DEPENDENCE = ('Overlapping training folds or repeated test samples make split estimates dependent. '
              'The exact two-sided sign p assumes independent signs, drops ties and is descriptive only. '
              'Shared cases, complementary metrics and folds are not additional independent replications.')


def metric_key(h):
    return re.sub(r'(pct|percent)$', '', re.sub(r'^(test|validation|val|cv)', '', norm(h)))


def direction(h):
    k = metric_key(h)
    return 'higher' if k in HIGHER else 'lower' if k in LOWER else None


def spec(case, task):
    cfg = dict(case)
    for section in ('workorder', 'experiment_spec', 'computational_experiment', 'experiment'):
        if isinstance(cfg.get(section), dict):
            cfg.update(cfg[section])
    cfg['_text'] = str(task) + ' ' + ' '.join(str(cfg.get(k, '')) for k in ('instructions','objective','task'))
    return cfg


def target(t, cfg):
    h = t['headers']
    for key in ('target','target_column','label_column','class_column','response'):
        if isinstance(cfg.get(key), str):
            return index(h, (norm(cfg[key]),))
    return index(h, ('class','species','label','target','variety','classlabel','y','品种','类别'))


def recognizes(table, case, task):
    if None not in keys(table):
        return True
    cfg = spec(case, task)
    file = cfg.get('dataset', cfg.get('data_file'))
    if isinstance(file, str) and file.endswith(('.csv','.tsv','.xlsx','.txt')):
        if PurePath(file).name != PurePath(table['source_file']).name:
            return False
        if not table.get('sheet'):
            return True
    return target(table, cfg) is not None and (
        bool(cfg.get('estimators', cfg.get('models'))) or
        bool(re.search(r'(?i)iris|folds?|splits?|classifi|估计器|分类|划分|交叉验证',cfg['_text'])))


def cite(t, row, col):
    if t.get('sheet'):
        letters, i = '', col + 1
        while i:
            i, j = divmod(i-1, 26)
            letters = chr(65+j) + letters
        coord = f"{t['sheet']}!{letters}{row}"
        text = t['_rows'][row][col]
    else:
        coord, text = 'row:' + str(row), t['lines'][row]
    return dict(source_file=t['source_file'], original_coordinate=coord, quote_or_value=text)


def dist(a, b):
    return math.fsum((u-v)**2 for u, v in zip(a,b))


def dot(a, b):
    return math.fsum(u*v for u, v in zip(a,b))


def solve(a, b):
    """Linear system with partial pivoting for small dense feature matrices."""
    w = [r+[z] for r, z in zip(a, b)]
    for j in range(len(w)):
        k = max(range(j,len(w)), key=lambda i: abs(w[i][j]))
        w[k], w[j] = w[j], w[k]
        if w[j][j] == 0:
            raise ValueError('singular system, specify positive regularization')
        w[j] = [x / w[j][j] for x in w[j]]
        for i in range(len(w)):
            if i != j:
                w[i] = [x - w[i][j]*y for x,y in zip(w[i],w[j])]
    return [r[-1] for r in w]


def tree(rows, depth, minimum):
    counts = Counter(y for _, y in rows)
    leaf = min(counts, key=lambda c: (-counts[c], c))
    if depth == 0 or len(counts) == 1 or len(rows) < 2*minimum:
        return lambda _: leaf
    best = None
    for j in range(len(rows[0][0])):
        order = sorted((x[j],y) for x,y in rows)
        left, right = Counter(), counts.copy()
        for n, (v,y) in enumerate(order[:-1], 1):
            left[y] += 1
            right[y] -= 1
            if min(n,len(rows)-n) < minimum or v == order[n][0]:
                continue
            # Maximizing weighted purity minimizes weighted Gini impurity.
            score = sum(q*q for q in left.values())/n + sum(q*q for q in right.values())/(len(rows)-n)
            item = (-score, j, (v+order[n][0])/2, n)
            if best is None or item < best:
                best = item
    if best is None:
        return lambda _: leaf
    _, j, cut, n = best
    ordered = sorted(rows, key=lambda r:r[0][j])
    a = tree(ordered[:n], depth-1, minimum)
    b = tree(ordered[n:], depth-1, minimum)
    return lambda x: a(x) if x[j] <= cut else b(x)


def neighbor_order(train, test, k, fitted=None):
    """Use exact base-10 coordinates and the same ordering for votes and audit."""
    points = [[Decimal(str(v)) for v in x] for x in train + test]
    places = max(0, max(-v.as_tuple().exponent for x in points for v in x))
    if places > 1000:
        raise ValueError('excessive precision for exact neighbor distances')
    unit = 10**places
    def integer(v):
        n,d = v.as_integer_ratio()
        return n*(unit//d)
    scaled = [[integer(v) for v in x] for x in points]
    training = scaled[:len(train)]
    orders = []
    for j,x in enumerate(scaled[len(train):]):
        def distance(i):
            return sum((u-v)**2 for u,v in zip(x,training[i]))
        if fitted is None:
            # Training indices are ascending, so position breaks exact ties.
            ranked = sorted((distance(i),i) for i in range(len(train)))[:k+1]
        else:
            # Preserve the external estimator's metric and tie order. Squared
            # Euclidean distances here are a separate diagnostic in that case.
            included,extended = fitted
            chosen = list(included[j])
            chosen.extend([i for i in extended[j] if i not in chosen][:1])
            ranked = [(distance(i),i) for i in chosen]
        orders.append([(i,format(Decimal(f'{d}e-{2*places}'),'f')) for d,i in ranked])
    return orders


def predict(name, params, train, labels, test, seed, backend, coordinates):
    """Return predictions, effective parameters and audited neighbor rankings."""
    p = dict(params)
    orders = None
    kind = MODELS.get(norm(name))
    if kind is None:
        raise ValueError('unrecognized estimator '+str(name))
    if backend == 'sklearn':
        # Only enter external code on explicit request. Never substitute another backend.
        try:
            from sklearn import neighbors, naive_bayes, discriminant_analysis, linear_model, tree as sktree
            cls = dict(knn=neighbors.KNeighborsClassifier, centroid=neighbors.NearestCentroid,
                       gnb=naive_bayes.GaussianNB, lda=discriminant_analysis.LinearDiscriminantAnalysis,
                       ridge=linear_model.RidgeClassifier, logistic=linear_model.LogisticRegression,
                       tree=sktree.DecisionTreeClassifier, stump=sktree.DecisionTreeClassifier)[kind]
            if kind == 'knn' and 'k' in p:
                p['n_neighbors'] = p.pop('k')
            if kind == 'stump':
                p['max_depth'] = 1
            if kind in ('tree','stump','logistic'):
                p.setdefault('random_state',seed)
            obj = cls(**p).fit(train, labels)
            if kind == 'knn':
                k = obj.n_neighbors
                fitted = [obj.kneighbors(test,n_neighbors=n,return_distance=False).tolist()
                          for n in (k,min(k+1,len(train)))]
                orders = neighbor_order(*coordinates,k,fitted)
            return [str(s) for s in obj.predict(test)], obj.get_params(deep=False), orders
        except Exception as e:
            raise ValueError('requested sklearn unavailable or failed: '+str(e)) from e
    if backend not in ('stdlib','python','purepython'):
        raise ValueError('unknown estimator backend '+backend)
    classes = sorted(set(labels))
    cols = range(len(train[0]))
    rows = list(zip(train,labels))
    by = {c:[x for x,y in rows if y == c] for c in classes}
    centers = {c:[mean(col) for col in zip(*xx)] for c,xx in by.items()}
    priors = {c:len(xx)/len(rows) for c,xx in by.items()}
    settings = {}
    if kind == 'knn':
        k = int(p.pop('k',p.pop('n_neighbors',5)))
        if not 1 <= k <= len(train):
            raise ValueError('k outside training size')
        settings = dict(k=k, metric='euclidean', weights='uniform', ties='input order then lexical class')
        orders = neighbor_order(*coordinates,k)
        def model(order):
            votes = Counter(labels[i] for i,_ in order[:k])
            return min(votes, key=lambda c:(-votes[c],c))
    elif kind == 'centroid':
        model = lambda x: min(classes,key=lambda c:dist(x,centers[c]))
        settings = dict(metric='euclidean',ties='lexical class')
    elif kind == 'gnb':
        eps = num(p.pop('var_smoothing',1e-9))
        if eps < 0:
            raise ValueError('negative variance smoothing')
        smooth = eps * max(mean([(v-mean_col)**2 for v in col])
                           for col in zip(*train) for mean_col in [mean(col)])
        vars_ = {c:[max(1e-15, smooth+mean([(x[j]-centers[c][j])**2 for x in xx])) for j in cols]
                 for c,xx in by.items()}
        settings = dict(var_smoothing=eps, variance_floor=1e-15, epsilon=smooth, priors=priors)

        def model(x):
            return max(classes,key=lambda c: math.log(priors[c])-0.5*math.fsum(
                math.log(v)+(u-m)**2/v for u,m,v in zip(x,centers[c],vars_[c])))
    elif kind in ('tree','stump'):
        depth = p.pop('max_depth',None)
        depth = (1 if kind=='stump' else 96) if depth is None else int(depth)
        minimum = int(p.pop('min_samples_leaf',1))
        if not 1 <= depth <= 96 or minimum < 1 or (kind=='stump' and depth != 1):
            raise ValueError('invalid depth or minimum leaf size')
        model = tree(rows, depth, minimum)
        settings = dict(max_depth=depth,min_samples_leaf=minimum,criterion='gini')
    elif kind in ('lda','ridge'):
        alpha = num(p.pop('alpha', 1.0 if kind=='ridge' else 1e-6))
        if alpha < 0:
            raise ValueError('negative regularization')
        mu = [mean(col) for col in zip(*train)]
        centered = [[x[j]-(mu if kind=='ridge' else centers[y])[j] for j in cols] for x,y in rows]
        scale = 1 if kind=='ridge' else max(1,len(rows)-len(classes))
        gram = [[math.fsum(x[i]*x[j] for x in centered)/scale+(alpha if i==j else 0)
                 for i in cols] for j in cols]
        w, b = {}, {}
        for c in classes:
            if kind == 'ridge':
                rhs = [math.fsum(x[j] for x,y in zip(centered,labels) if y==c) for j in cols]
                w[c] = solve(gram,rhs)
                b[c] = priors[c]-dot(mu,w[c])
            else:
                w[c] = solve(gram,centers[c])
                b[c] = math.log(priors[c])-dot(centers[c],w[c])/2
        model = lambda x: max(classes,key=lambda c:dot(x,w[c])+b[c])
        settings = dict(alpha=alpha, priors=priors)
    else:
        # Deterministic multinomial softmax, L2 on weights only, full training batches.
        cpen = num(p.pop('C',1.0))
        steps = int(p.pop('max_iter',500))
        if cpen <= 0 or steps < 1:
            raise ValueError('invalid C or max_iter')
        penalty = 1/(cpen*len(rows))
        step = num(p.pop('learning_rate',1/(1+max(dot(x,x) for x in train)+penalty)))
        if step <= 0:
            raise ValueError('invalid learning rate')
        w = {c:[0.0]*(len(cols)+1) for c in classes}
        for _ in range(steps):
            g = {c:[a*penalty for a in w[c][:-1]]+[0.0] for c in classes}
            for x,y in rows:
                z = x+[1.0]
                scores = [dot(z,w[c]) for c in classes]
                top = max(scores)
                exps = [math.exp(a-top) for a in scores]
                total = math.fsum(exps)
                for c,e in zip(classes,exps):
                    err = (e/total-int(y==c))/len(rows)
                    for j,v in enumerate(z):
                        g[c][j] += err*v
            for c in classes:
                w[c] = [num(a-step*d) for a,d in zip(w[c],g[c])]
        model = lambda x:max(classes,key=lambda c:dot(x+[1.0],w[c]))
        settings = dict(C=cpen,max_iter=steps,learning_rate=step,solver='fixed-step batch softmax')
    for k in list(p):
        if settings.get(k) == p[k] and k in ('weights','metric','criterion'):
            del p[k]
    if p:
        raise ValueError('unsupported parameters '+str(sorted(p)))
    return [model(x) for x in (orders if orders is not None else test)], settings, orders


def partitions(labels, cfg, limits):
    part = cfg.get('splits',cfg.get('split',cfg.get('cv',cfg.get('n_splits',cfg.get('folds')))))
    opts = dict(cfg)
    if isinstance(part, dict):
        opts.update(part)
        part = part.get('n_splits',part.get('count',part.get('folds',cfg.get('n_splits'))))
    text = cfg['_text']
    def infer(value, pattern, default, field):
        if value is None:
            m = re.search(pattern,text,re.I)
            if m:
                return int(m[1])
            limits.append(f'No explicit {field} found. Exploratory {field}={default}.')
            return default
        return int(value)

    k = infer(part,r'(\d+)\s*[- ]?\s*(?:splits?|folds?|折)',5,'splits')
    base = infer(opts.get('seed',opts.get('random_state')),r'(?:seed|随机种子)\s*[:=]?\s*(\d+)',0,'seed')
    method = norm(opts.get('strategy',opts.get('split_strategy',opts.get('method',opts.get('type','')))))
    if not method:
        method = 'holdout' if ('test_size' in opts or re.search('hold.?out|train.?test split',text,re.I)) else 'stratifiedkfold'
    hold = method in ('holdout','repeatedholdout','repeatedtraintest','repeatedtraintestsplit','traintestsplit',
                      'stratifiedshufflesplit','stratifiedholdout','shufflesplit','repeatedsplit',
                      'repeatedstratifiedholdout','repeatedstratifiedsplit','repeatedstratifiedtraintest')
    if not hold and method not in ('kfold','stratifiedkfold','stratified','stratifiedcv','cv'):
        raise ValueError('unknown split strategy '+method)
    strata = opts.get('stratified',method not in ('kfold','shufflesplit'))
    ratio = num(opts.get('test_size',opts.get('test_fraction',0.2)))
    if (hold and not 0 < ratio < 1) or k < (1 if hold else 2):
        raise ValueError('invalid split count or test proportion')
    groups = [[i for i,y in enumerate(labels) if y == c] for c in sorted(set(labels))] if strata else [list(range(len(labels)))]
    if min(map(len,groups)) < (2 if hold else k):
        raise ValueError('too few samples in a stratum for requested splits')
    rng = random.Random(base)
    tests = []
    if hold:
        if not opts.get('shuffle',True):
            raise ValueError('repeated holdout requires shuffling')
        seeds = opts.get('seeds', [base+j for j in range(k)])
        if len(seeds) != k:
            raise ValueError('seed count does not match splits')
        for seed in seeds:
            rng = random.Random(int(seed))
            ix = []
            for group in groups:
                a = list(group)
                rng.shuffle(a)
                ix.extend(a[:max(1,min(len(a)-1,round(len(a)*ratio)))])
            tests.append(sorted(ix))
        rule = 'shuffle each stratum, round(n*test_size) bounded to 1..n-1'
    else:
        seeds = [base]*k
        for a in groups:
            if opts.get('shuffle',True):
                rng.shuffle(a)
        tests = [sorted(i for a in groups for i in a[j::k]) for j in range(k)]
        rule = 'single RNG, lexical strata, round-robin j::k'
    for j,test in enumerate(tests):
        train = sorted(set(range(len(labels)))-set(test))
        if len({labels[i] for i in train}) != len(set(labels)):
            raise ValueError('training partition lacks a class')
        yield dict(split=str(j+1),seed=int(seeds[j]),train_indices=train,test_indices=test,
                   split_rule=dict(method=method,n_splits=k,stratified=bool(strata),rule=rule,
                                   shuffle=True if hold else opts.get('shuffle',True),test_size=ratio if hold else None))


def scores(actual,predicted,classes,metrics):
    confusion = {c:dict.fromkeys(classes,0) for c in classes}
    for y,p in zip(actual,predicted):
        confusion[y][p] += 1
    errors = sum(y != p for y,p in zip(actual,predicted))
    n = len(actual)
    result = {}
    for h in metrics:
        key = metric_key(h)
        if key in ('accuracy','acc'):
            v = (n-errors)/n
        elif key in ('errorrate','error','err','misclassificationrate'):
            v = errors/n
        else:
            by_class = []
            for c in classes:
                tp = confusion[c][c]
                na, np = actual.count(c), predicted.count(c)
                if key in ('balancedaccuracy','recall'):
                    v = tp/na if na else 0.0
                elif key == 'precision':
                    v = tp/np if np else 0.0
                elif key in ('f1','f1score','f1macro','macrof1'):
                    v = 2*tp/(na+np) if na+np else 0.0
                else:
                    raise ValueError('live metric unavailable: '+str(h))
                by_class.append(v)
            v = mean(by_class)
        result[h] = v * (100 if re.search(r'(?i)pct|percent|%',h) else 1)
    return dict(metrics=result,confusion=confusion,errors=errors)


def model_list(cfg,limits):
    models = cfg.get('estimators',cfg.get('models'))
    if not models:
        models = re.findall(r'(?i)\b(?:kNN|KNeighborsClassifier|GaussianNB|NearestCentroid|LDA|'
                            r'RidgeClassifier|LogisticRegression|DecisionTree(?:Classifier)?|Stump)\b',cfg['_text'])
        models = list(dict.fromkeys(models))
        if not models:
            models = ['NearestCentroid','GaussianNB']
            limits.append('Exploratory estimators NearestCentroid and GaussianNB. No recognized models specified.')
    if isinstance(models,dict):
        models = [dict(name=k,params=v) for k,v in models.items()]
    if isinstance(models,str):
        models = re.split(r'\s*[,;]\s*',models)
    seen = set()
    for entry in models:
        if isinstance(entry,str):
            m = re.fullmatch(r'(?i)(knn|kneighborsclassifier)\s*\(\s*(?:(?:k|n_neighbors)\s*=\s*)?(\d+)\s*\)',entry)
            entry = dict(name=m[1],k=int(m[2])) if m else dict(name=entry)
        p = dict(entry)
        label = p.pop('name',p.pop('estimator',p.get('type')))
        name = p.pop('type',label)
        if not label or label in seen:
            raise ValueError('missing or duplicate estimator label')
        seen.add(label)
        p.update(p.pop('params',p.pop('parameters',{})))
        backend = norm(p.pop('backend',cfg.get('backend','stdlib')))
        if norm(name) in ('knn','kneighborsclassifier') and 'k' in cfg and 'n_neighbors' not in p:
            p.setdefault('k',cfg['k'])
        yield label,name,p,backend


def identify(table, cfg):
    """Check candidate identifiers on the entire source, before row exclusions."""
    names = {'id','sample','sampleid','specimen','specimenid','recordid','subjectid','accession','accessionid',
             'samplecode','sampleidentifier','samplekey','sampleno','samplenumber','样本编号','样品编号','样本id'}
    names.update(norm(cfg[k]) for k in ('sample_id_column','id_column') if cfg.get(k))
    candidates = [j for j,h in enumerate(table['headers']) if norm(h) in names]
    for j in candidates:
        values = [x[j].strip() for _,x in table['rows']]
        if values and all(values) and len(set(values))==len(values):
            return candidates,j
    return candidates,None


def corrected_labels(rows, labels, job):
    changes,policy = job.get('label_corrections'),job.get('split_policy')
    if not isinstance(changes,dict) or not changes or policy not in ('frozen_indices','regenerated_strata'):
        raise ValueError('supply label_corrections by physical row and split_policy frozen_indices or regenerated_strata')
    corrected = list(labels)
    positions = {str(r):i for i,r in enumerate(rows)}
    for row,label in changes.items():
        if row not in positions or not isinstance(label,str) or not label.strip():
            raise ValueError(f'invalid correction at physical row {row}')
        corrected[positions[row]] = label.strip()
    if len(set(corrected))<2:
        raise ValueError('correction leaves fewer than two classes')
    return corrected,dict(split_policy=policy,label_corrections=changes)


def live(t, cfg, out, job):
    h = t['headers']
    target_col = target(t,cfg)
    if target_col is None:
        raise ValueError('target column not found')
    features = cfg.get('features',cfg.get('feature_columns'))
    if features:
        columns = [index(h,(norm(f),)) for f in features]
    else:
        columns = [i for i,k in enumerate(h) if i!=target_col and i not in t['_id_columns']
                   and norm(k) not in ('rowid','index','seed','fold','split','')]
    if not columns or None in columns or target_col in columns or len(set(columns))!=len(columns):
        raise ValueError('missing, duplicated or leaking feature columns')
    X,Y,rows,raw = [],[],[],[]
    for row,x in t['rows']:
        y = x[target_col].strip()
        if not y:
            raise ValueError(f'missing class at row {row}')
        try:
            X.append([num(x[j]) for j in columns])
        except ValueError as e:
            raise ValueError(f'non-numeric feature at row {row}') from e
        Y.append(y)
        rows.append(row)
        raw.append([x[j] for j in columns])
    if len(set(Y))<2:
        raise ValueError('need at least two classes')
    id_col = t['_id']
    id_header = h[id_col] if id_col is not None else None
    if id_header:
        t['_bridge'] = f'Use unique {id_header} and verify the feature tuple against the independent source log.'
    else:
        source = 'sheet' if t.get('sheet') else 'CSV'
        t['_bridge'] = ('ID-less provenance (no unique sample ID). Match the exact feature-vector tuple and original '
                        f'{source} physical row index via the export manifest to the acquisition or batch timestamp '
                        'and independent source log or generation record. Keep ambiguous or missing matches unresolved.')
    out['limits'].append(t['source_file']+' '+t['_bridge'])
    partition_labels = Y
    scenario = {}
    if 'label_corrections' in job or 'split_policy' in job:
        Y,scenario = corrected_labels(rows,Y,job)
        if scenario['split_policy']=='regenerated_strata':
            partition_labels = Y
        out['limits'].append('Hypothetical corrected labels only. Source observations remain unchanged.')
    metrics = cfg.get('metrics') or ['accuracy','error_rate']
    if isinstance(metrics,str):
        metrics = re.split(r'[ ,;]+',metrics)
    scoring = list(dict.fromkeys(metrics))
    if any(metric_key(m) in ('precision','recall','macrof1','f1','f1score','f1macro') for m in scoring):
        out['limits'].append('Precision, recall and F1 are unweighted class means. Undefined class scores use zero.')
    models = list(model_list(cfg,out['limits']))
    cited = [target_col]
    if t.get('sheet'):
        cited.extend(columns)
        if id_col is not None:
            cited.append(id_col)
    evidence = [cite(t,r,j) for r in rows for j in cited]
    out['evidence'].extend(evidence)
    scale = cfg.get('standardize',cfg.get('scaling',cfg.get('preprocessing',False)))
    if norm(scale) not in ('none','false','raw','unscaled','','standard','true','zscore','standardize','standardscaler'):
        raise ValueError('unsupported preprocessing '+str(scale))
    runs = []
    for partition in partitions(partition_labels,cfg,out['limits']):
        tr,te = partition['train_indices'],partition['test_indices']
        train,test = [X[i] for i in tr],[X[i] for i in te]
        labels,actual = [Y[i] for i in tr],[Y[i] for i in te]
        if set(labels)!=set(Y):
            raise ValueError('frozen training partition lacks a corrected class')
        scaler = {}
        if norm(scale) in ('true','standard','standardize','zscore','standardscaler'):
            mu = [mean(a) for a in zip(*train)]
            sig = [math.sqrt(mean([(v-m)**2 for v in a])) or 1.0 for a,m in zip(zip(*train),mu)]
            scaler = dict(training_mean=mu,training_scale=sig)
            train,test = ([[ (v-m)/s for v,m,s in zip(x,mu,sig)] for x in array] for array in (train,test))
        coordinates = (train,test) if scaler else ([raw[i] for i in tr],[raw[i] for i in te])
        def profile(i):
            item = dict(index=i,row=rows[i],features=raw[i],label=Y[i])
            if id_header:
                item['sample_id'] = t['_rows'][rows[i]][id_col].strip()
            return item
        for label,kind,params,backend in models:
            pred,settings,orders = predict(kind,params,train,labels,test,partition['seed'],backend,coordinates)
            run = dict(partition,mode='executed',estimator=label,algorithm=kind,backend=backend,
                       parameters=settings,scaler=scaler,features=[h[j] for j in columns],target=h[target_col],
                       sample_id_column=id_header,**scenario,
                       n_train=len(tr),n_test=len(te),train_rows=[rows[i] for i in tr],test_rows=[rows[i] for i in te],
                       actual=actual,predictions=pred,error_rows=[rows[i] for i,y,p in zip(te,actual,pred) if y!=p],
                       **scores(actual,pred,sorted(set(Y)),scoring))
            if orders is not None:
                k = settings.get('k',settings.get('n_neighbors'))
                run['distance_basis'] = ('Squared Euclidean on decimal representations of standardized inputs'
                                         if scaler else 'Squared Euclidean on exact source decimals')
                if backend=='sklearn':
                    run['distance_basis'] += ' (diagnostic only, ranks from fitted kneighbors)'
                run['neighbor_geometry'] = []
                for i,order in zip(te,orders):
                    entries = [dict(profile(tr[j]),squared_distance=d) for j,d in order]
                    run['neighbor_geometry'].append(dict(profile(i),neighbors=entries[:k],
                                                         first_excluded=entries[k] if len(entries)>k else None))
            runs.append(run)
    out['limits'].append('Indices start at zero in eligible data order. Physical rows are one-based. '
                         'The split rule is recorded, not assumed equivalent to another library.')
    out['limits'].append('After independent label verification, compare frozen-index sensitivity (refit with corrected '
                         'labels on original indices) with regenerated native splits (rerun the seeded split rule '
                         'using corrected strata for stratified designs). Replay alone cannot verify labels.')
    return runs


def existing(t, out):
    split, estimator = keys(t)
    h = t['headers']
    fields = {k:j for j,k in enumerate(h) if direction(k)}
    roles = {norm(k):j for j,k in enumerate(h) if norm(k) in ('seed','ntrain','ntest')}
    if not fields:
        raise ValueError('no known performance metric. Supply named scores and optimization direction.')
    out['limits'].append('Precomputed scores only. Matching split names cannot prove identical samples or preprocessing.')
    keyed = defaultdict(list)
    for row,x in t['rows']:
        for j in (split,estimator,*fields.values()):
            if x[j].strip() and (t.get('sheet') or j == split):
                out['evidence'].append(cite(t,row,j))
        pair = x[split].strip(),x[estimator].strip()
        if all(pair):
            keyed[pair].append((row,x))
        else:
            out['blockers'].append(f"{t['source_file']} row {row}: missing split or estimator")
    runs = []
    for (s,e),records in sorted(keyed.items()):
        if len(records)>1:
            out['conflicts'].append(dict(source_file=t['source_file'],sheet=t['sheet'],split=s,estimator=e,
                                         reason='duplicate_split_estimator',rows=sorted(r for r,_ in records),
                                         records=sorted(x for _,x in records),action='exclude entire duplicate key'))
            out['blockers'].append(f"{t['source_file']} {t['sheet']} split {s}, estimator {e}: duplicate key quarantined")
            continue
        row,x = records[0]
        metrics = {}
        for k,j in fields.items():
            try:
                v = num(x[j].strip().rstrip('%'))
                if '%' in x[j] and not re.search(r'(?i)%|pct|percent',k):
                    v /= 100
                metrics[k] = v
            except ValueError:
                out['blockers'].append(f"{t['source_file']} row {row}: invalid {k}, excluded for that metric")
        if metrics:
            meta = {k:x[j].strip() for k,j in roles.items()}
            runs.append(dict(mode='precomputed',split=s,estimator=e,row=row,metrics=metrics,metadata=meta,
                             n_train=meta.get('ntrain'),n_test=meta.get('ntest'),seed=meta.get('seed')))
    return runs


def sign_summary(d, goal):
    values = list(d.values())
    n = len(values)
    wins = sum((v>0 if goal=='higher' else v<0) for v in values)
    losses = sum((v<0 if goal=='higher' else v>0) for v in values)
    m = wins+losses
    # Binomial lower tail times two, no asymptotic substitution or fabricated zero.
    denominator = 2**m
    numerator = min(denominator,2*sum(math.comb(m,j) for j in range(min(wins,losses)+1)))
    p = numerator/denominator
    s = sd(values)
    delta = (values[0] if s==0 else mean(values)) if n else None
    note = 'insufficient_pairs' if n < 2 else 'zero_variance_differences' if not s else 'descriptive_t_only'
    return dict(n_splits=n,mean_diff=delta,sd_diff=s,wins_a=wins,wins_b=losses,ties=n-m,
                t_stat=delta*math.sqrt(n)/s if s else None,note=note,p_value=p if n and p else None,
                p_test='two-sided exact sign, ties omitted (all ties = 1)',non_ties=m)


def screen(values):
    """Small-sample diagnostic only. Ignore floating representation noise in tied scores."""
    if len(values)<4:
        return []
    mid = median(values.values())
    mad = median(abs(v-mid) for v in values.values())
    tol = 1e-12 * max(1.0,abs(mid))
    if mad <= tol:
        limit = f'Exploratory zero MAD, absolute deviation from median > {tol:g}. No significance claim.'
        atypical = lambda v: abs(v-mid)>tol
    else:
        limit = f'Exploratory |0.67449 × (score − median) / MAD| ≥ 3.5, MAD={mad:.8g}.'
        atypical = lambda v: 0.67449*abs(v-mid)>=3.5*mad
    return [(s,mid,limit) for s,v in values.items() if atypical(v)]


def finding(t, r, metric, value, baseline, threshold, peers, contrast=None):
    split, est = r['split'],r['estimator']
    same_errors = [o['estimator'] for o in peers if o['split']==split and o['estimator']!=est
                   and r.get('error_rows') and o.get('error_rows') == r['error_rows']]
    if r['mode']=='executed':
        rows = r['error_rows']
        ref = (rows or r['test_rows'])[0]
        loc = cite(t,ref,t['_target'])
        detail = f"{est} made {len(rows)}/{r['n_test']} errors on split {split}, physical error rows {rows}."
        if rows:
            errors = Counter((y,p) for y,p in zip(r['actual'],r['predictions']) if y!=p)
            pattern = ', '.join(f'{n} × {y} → {p}' for (y,p),n in errors.items())
            signal = (' Same error rows for '+', '.join(same_errors)+'.') if same_errors else ''
            boundary = 'Measure margins against training-only class ranges before attributing errors to overlap.'
            for peer in peers:
                if peer['split']==split and peer.get('neighbor_geometry'):
                    votes = [x for x in peer['neighbor_geometry'] if x['row'] in rows]
                    opposed = sum(len({n['label'] for n in x['neighbors']})==1 and
                                  x['neighbors'][0]['label']!=x['label'] for x in votes)
                    if opposed:
                        boundary = (f"{peer['estimator']} neighbors unanimously oppose the recorded label on "
                                    f"{opposed}/{len(votes)} disputed rows, weakening a close-vote explanation.")
                    break
            causes = [
                dict(hypothesis='Labels misaligned with feature rows during export',
                     support=f'{est} recorded → predicted counts include {pattern}.',
                     counter='Predictions cannot authenticate a label. A matching independent assignment log would disfavor misalignment.'),
                dict(hypothesis='Genuine class overlap in the selected features',
                     support=f'The {len(rows)} held-out profiles fall in decision regions of other classes.'+signal,
                     counter=boundary)]
            check = f"Verify labels and units at {t['source_file']} rows {rows}. "+t['_bridge']
            yes = ('Version independently verified corrections. For label changes, compare frozen-index sensitivity '
                   'with regenerated native splits using the original seed and corrected strata where applicable.')
            no = ('If records agree, retain the fold and check training-only margins. Seek approval for validation '
                  'on independently labelled cases. Without a unique link, keep the original labels and attribution open.')
        else:
            causes = [
                dict(hypothesis='Duplicate observations crossing the split',support=detail,
                     counter='Disjoint row indices rule out reuse of the same row. Check repeated feature tuples and source identity.'),
                dict(hypothesis='Test fold lacks difficult boundary cases',
                     support='Every test profile falls in the expected decision region.',
                     counter='Correct decisions can still have small margins. Compare training-only margins across folds.')]
            check = f'Check split {split} training and test records for shared acquisition identities. '+t['_bridge']
            yes = 'If repeated samples cross the split, rebuild folds grouped by verified source identity.'
            no = 'If samples are independent, retain the split and compare class margins across folds.'
    else:
        loc = cite(t,r['row'],t['headers'].index(metric))
        detail = f'{est} split {split} at row {r["row"]}, {metric}={r["metrics"][metric]}.'
        causes = [
            dict(hypothesis='Score export or split alignment error',support=detail+' An isolated shift warrants a row audit.',
                 counter='The row has a unique split and estimator key. No duplicated key explains this deviation.'),
            dict(hypothesis='Different test difficulty or model sensitivity',support=f'{metric} differs from the peer-fold baseline.',
                 counter='No example-level predictions establish which cases, labels or model parameters drive it.')]
        check = (f"Compare {t['source_file']} row {r['row']} against the saved split {split} membership, "
                 f"prediction export and {metric} denominator for {est}.")
        yes = 'Correct verified key or metric errors at source and rebuild both groups and paired scores.'
        no = 'If exports match, retain the split and request per-class confusion counts and matched prediction IDs.'
    detail += f' Compare {metric} for {contrast or est} with the median across eligible splits.'
    return dict(loc,kind='paired_gap_outlier' if contrast else 'fold_outlier',split=split,estimator=est,
                contrast=contrast,metric=metric,observed=value,baseline=baseline,deviation=value-baseline,
                threshold=threshold,summary=detail,causes=causes,check=check,if_confirmed=yes,if_rejected=no,
                error_rows=r.get('error_rows',[]))


def describe(t, runs, out):
    origin = dict(source_file=t['source_file'],sheet=t['sheet'])
    keyed = defaultdict(dict)
    for r in runs:
        r.update(origin)
        keyed[r['estimator']][r['split']] = r
    out['runs'].extend(runs)
    metrics = list(dict.fromkeys(k for r in runs for k in r['metrics']))
    flagged = set()
    def flag(r,metric,value,mid,limit,contrast=None):
        family = 'classification' if metric_key(metric) in ('errorrate','accuracy','acc','misclassificationrate') else metric
        key = r['estimator'],r['split'],family,contrast
        if key not in flagged:
            flagged.add(key)
            out['anomalies'].append(finding(t,r,metric,value,mid,limit,runs,contrast))
    for metric in metrics:
        goal = direction(metric)
        groups = {}
        for label in sorted(keyed):
            v = {s:r['metrics'][metric] for s,r in keyed[label].items() if metric in r['metrics']}
            if not v:
                continue
            groups[label] = v
            values = list(v.values())
            summary = dict(origin,estimator=label,metric=metric,direction=goal,n=len(v),mean=mean(values),
                           sd=sd(values),median=median(values),by_split=v,leave_one_out=[])
            for s,mid,limit in screen(v):
                flag(keyed[label][s],metric,v[s],mid,limit)
            for s in v:
                sub = [x for z,x in v.items() if z!=s]
                summary['leave_one_out'].append(dict(excluded_split=s,n=len(sub),mean=mean(sub) if sub else None,sd=sd(sub)))
            out['groups'].append(summary)
            out['trends'].append(dict(origin,summary=f"{label} · {metric} ({goal} better), n={len(v)}, "
                                     f"mean {summary['mean']:.6g}, range {min(values):.6g}–{max(values):.6g}."))
        for a,b in combinations(groups,2):
            A,B = groups[a],groups[b]
            overlap = sorted(A.keys() & B.keys())
            differences = {}
            for s in overlap:
                x,y = keyed[a][s].get('metadata',{}), keyed[b][s].get('metadata',{})
                if any(x[k] and y[k] and x[k]!=y[k] for k in x.keys() & y.keys()):
                    out['blockers'].append(f'{a} vs {b} split {s}: incompatible pairing metadata, removed from pairs')
                    continue
                ra,rb = keyed[a][s],keyed[b][s]
                if ra['mode']=='executed' and metric_key(metric) in ('accuracy','acc','error','errorrate','err','misclassificationrate'):
                    # Count first. A constant one-error gap must not acquire artificial variance
                    # when two separately rounded fractions are subtracted.
                    gap = ra['errors'] - rb['errors']
                    scale = 100 if re.search(r'(?i)pct|percent|%',metric) else 1
                    differences[s] = (-gap if goal=='higher' else gap)*scale / ra['n_test']
                else:
                    differences[s] = float(Decimal(str(A[s])) - Decimal(str(B[s])))
            unmatched = sorted((A.keys() | B.keys())-differences.keys())
            if unmatched:
                out['limits'].append(f'{a} vs {b}, {metric}: unpaired splits {unmatched}. Only paired rows enter differences.')
            if not differences:
                out['blockers'].append(f'{a} vs {b}, {metric}: no compatible paired observations')
                continue
            for s,mid,limit in screen(differences):
                flag(keyed[a][s],metric,differences[s],mid,limit,f'{a} − {b}')
            stats = sign_summary(differences,goal)
            leave = [dict(excluded_split=s,**sign_summary({z:v for z,v in differences.items() if z!=s},goal))
                     for s in differences]
            out['paired_comparisons'].append(dict(origin,estimator_a=a,estimator_b=b,metric=metric,direction=goal,
                                                  differences=differences,unmatched=unmatched,dependence=DEPENDENCE,
                                                  leave_one_out=leave,**stats))
            text = f"{metric} · {a} − {b} mean {stats['mean_diff']:.6g}, {goal} is better, " \
                   f"wins {stats['wins_a']}:{stats['wins_b']}, ties {stats['ties']}, " \
                   f"exact two-sided sign p={stats['p_value']} ({stats['note']})."
            if stats['note']=='zero_variance_differences':
                text += ' Constant paired gaps give zero variance, so t is undefined even if fold scores vary.'
            if len(leave)>1:
                ds = [x['mean_diff'] for x in leave]
                text += f' Leave-one-fold-out mean gap {min(ds):.6g} to {max(ds):.6g}.'
            out['trends'].append(dict(origin,summary=text))
    if runs:
        out['limits'].append(DEPENDENCE)
    if len(keyed)<2:
        out['limits'].append('Fewer than two usable estimators. No paired comparison.')


def analyze(tables, case, task, exclude=None):
    cfg = spec(case,task)
    out = {k:[] for k in ('runs','groups','paired_comparisons','conflicts','anomalies','trends','limits','blockers','evidence')}
    exclusions = exclude if isinstance(exclude,dict) else {'exclude_rows':exclude}
    if ('label_corrections' in exclusions or 'split_policy' in exclusions) and (
            len(tables)!=1 or None not in keys(tables[0])):
        raise ValueError('label corrections need one raw experiment table')
    excluded = {int(x) for x in (exclusions.get('exclude_rows') or [])}
    omit = {str(x) for x in (exclusions.get('exclude_splits') or [])}
    for table in tables:
        t = dict(table,rows=[(r,x) for r,x in table['rows'] if r not in excluded])
        where = (t['source_file']+' '+t['sheet']).strip()
        removed = sorted(excluded & dict(table['rows']).keys())
        if removed:
            out['limits'].append(f'{where}: removed physical rows {removed} before rebuilding the analysis.')
        try:
            if len(set(t['headers'])) != len(t['headers']):
                raise ValueError('duplicate column names')
            if None not in keys(t):
                split_col = keys(t)[0]
                t['rows'] = [(r,x) for r,x in t['rows'] if x[split_col].strip() not in omit]
                t['_rows'] = dict(t['rows'])
                runs = existing(t,out)
            else:
                t['_rows'] = dict(t['rows'])
                t['_target'] = target(t,cfg)
                t['_id_columns'],t['_id'] = identify(table,cfg)
                runs = [run for run in live(t,cfg,out,exclusions) if run['split'] not in omit]
            if omit:
                out['limits'].append(f'{where}: excluded split keys {sorted(omit)} before summaries. No repartition for split exclusions.')
            describe(t,runs,out)
        except (ValueError,TypeError,IndexError,KeyError,ArithmeticError) as e:
            out['blockers'].append(f'{where}: experiment incomplete · {e}')
    for k in ('limits','blockers'):
        out[k] = list(dict.fromkeys(out[k]))
    return out
