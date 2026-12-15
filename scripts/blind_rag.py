"""从 evaluate_rag 的原始输出生成匿名配对表。仅把 review.json 交给评审。"""
import argparse
import hashlib
import json
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'evaluation/rag'
MODES = ('no_rag', 'hybrid-rrf-v1')


def prepare(dataset, run):
    digest = hashlib.sha256(dataset).hexdigest()
    if run['dataset_digest_prefix'] != digest[:12]:
        raise ValueError('题库摘要不匹配')
    questions = {q['id']: q for q in json.loads(dataset)['questions']
                 if q['split'] == 'holdout' and q['answer_evaluation']}
    answers = {}
    for row in run['answers']:
        key = row['id'], row['mode']
        if key[0] not in questions or key[1] not in MODES:
            continue
        if key in answers or row['finish_reason'] != 'stop' or not row['answer']['answer'].strip():
            raise ValueError('重复或不完整的回答')
        answers[key] = row['answer']['answer']
    if not questions or len(answers) != 2 * len(questions):
        raise ValueError('缺少配对回答，禁止只选成功题')
    review, keymap = [], {}
    for ident, q in questions.items():
        order = list(MODES)
        secrets.SystemRandom().shuffle(order)
        pair = {label: answers[ident, mode] for label, mode in zip('AB', order)}
        review.append({'id': ident, '问题': q['query'], **pair, '选择': '', '依据': ''})
        keymap[ident] = dict(zip('AB', order))
    return review, keymap


def tally(original, keymap, reviewed):
    expected = {r['id']: r for r in original}
    counts = dict.fromkeys((*MODES, '相当', '均不可用'), 0)
    for row in reviewed:
        ident = row['id']
        source = expected.pop(ident, None)
        if not source or any(row[k] != source[k] for k in ('问题', 'A', 'B')):
            raise ValueError('重复题目或评审正文发生变化')
        choice = row['选择']
        if choice not in ('A', 'B', '相当', '均不可用') or not row['依据'].strip():
            raise ValueError('每题须填选择与依据')
        counts[keymap[ident].get(choice, choice)] += 1
    if expected:
        raise ValueError('未完成全部题目')
    return counts


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--raw', type=Path, default=ROOT/'results/20261022-raw.json')
    parser.add_argument('--score', type=Path, help='已填写的匿名评审表')
    args = parser.parse_args()
    private = args.directory/'private.json'
    if args.score:
        saved = json.loads(private.read_bytes())
        print(tally(saved['original'], saved['key'], json.loads(args.score.read_bytes())))
    else:
        raw = args.raw.read_bytes()
        review, key = prepare((ROOT/'questions.json').read_bytes(), json.loads(raw))
        args.directory.mkdir(parents=True, exist_ok=False)
        for file, value in [(private, {'original': review, 'key': key,
                                      'sha256': hashlib.sha256(raw).hexdigest()}),
                            (args.directory/'review.json', review)]:
            file.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
