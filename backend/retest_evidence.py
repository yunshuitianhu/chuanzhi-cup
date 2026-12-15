"""阶段C服务端证据快照与确认来源的版本化校验。

仅用于排查任务 origin.retest_evidence；旧项目没有该字段仍按原格式读取。
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime
import string
from uuid import UUID

PROVENANCE_VERSION = 'source-retest-evidence-v1'
SNAPSHOT_VERSION = 'source-retest-snapshot-v1'
MAX_SNAPSHOT_BYTES = 60000

PROVENANCE_KEYS = {
    'version', 'preview_id', 'request_id', 'hypothesis_id', 'confirmed_at',
    'draft_hash', 'seed_draft_hash', 'comparison_id', 'input_fingerprint',
    'project_id', 'analysis_revision', 'results_revision', 'data_version',
    'evidence_digest', 'snapshot', 'snapshot_digest', 'model_conditions_digest',
    'synthetic',
}
SNAPSHOT_KEYS = {
    'version', 'comparison_id', 'input_fingerprint', 'warning',
    'comparison_summary', 'hypothesis', 'retest_suggestion',
    'prediction_available', 'prediction_basis', 'synthetic', 'notices', 'limits',
    'model_conditions_digest',
}
SUMMARY_KEYS = {
    'status', 'outcome', 'verdict', 'conclusion', 'matched', 'tolerance_mgL',
    'tolerance_basis', 'baseline_retained', 'tied', 'compatible_labels',
    'relative_groups', 'matched_set_digest',
}
HYPOTHESIS_KEYS = {
    'hypothesis_id', 'label', 'display_label', 'role', 'retained',
    'baseline_retained', 'disposition', 'relative_group', 'rmse_mgL',
    'delta_rmse_vs_baseline_mgL', 'within_user_rmse_threshold', 'support',
    'counterevidence', 'unknowns', 'evidence_refs', 'boundary',
}


def _hash(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True,
                     separators=(',', ':'), allow_nan=False).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def _hex(value, length):
    return (isinstance(value, str) and len(value) == length
            and all(ch in string.hexdigits for ch in value))


def _uuid_text(value):
    if not isinstance(value, str) or len(value) != 36:
        return False
    try:
        return str(UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def _aware_stamp(value):
    if not isinstance(value, str) or not value or len(value) > 50:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return False
    return parsed.utcoffset() is not None


def _num_or_none(value):
    if value is None:
        return True
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(float(value)))


def _bounded_text(value, limit):
    return isinstance(value, str) and len(value) <= limit


def _bounded_str_list(value, limit=20, text_limit=4000):
    return (isinstance(value, list) and len(value) <= limit
            and all(_bounded_text(item, text_limit) for item in value))


def value_hash(value):
    return _hash(value)


def snapshot_hash(snapshot):
    return _hash(snapshot)


def snapshot_evidence_digest(snapshot):
    return _hash({
        'comparison_summary': snapshot.get('comparison_summary'),
        'hypothesis': snapshot.get('hypothesis'),
        'retest_suggestion': snapshot.get('retest_suggestion'),
        'prediction_basis': snapshot.get('prediction_basis'),
        'synthetic': snapshot.get('synthetic'),
    })


def validate_snapshot(snapshot):
    if not isinstance(snapshot, dict) or set(snapshot) != SNAPSHOT_KEYS:
        raise ValueError('复测证据快照字段无效')
    try:
        raw = json.dumps(snapshot, ensure_ascii=False, allow_nan=False,
                         separators=(',', ':')).encode('utf-8')
    except (TypeError, ValueError) as exc:
        raise ValueError('复测证据快照不可序列化') from exc
    if len(raw) > MAX_SNAPSHOT_BYTES:
        raise ValueError('复测证据快照超出大小限制')
    if snapshot['version'] != SNAPSHOT_VERSION:
        raise ValueError('复测证据快照版本无效')
    if not _hex(snapshot['comparison_id'], 32):
        raise ValueError('复测证据对照标识无效')
    if not _hex(snapshot['input_fingerprint'], 64):
        raise ValueError('复测证据输入指纹无效')
    if not _hex(snapshot['model_conditions_digest'], 64):
        raise ValueError('复测证据模型摘要无效')
    warning = snapshot['warning']
    if not isinstance(warning, dict):
        raise ValueError('复测证据预警引用无效')
    for key in ('sample_id', 'record_id'):
        if key in warning and not (isinstance(warning[key], int) and not isinstance(warning[key], bool) and warning[key] >= 0):
            raise ValueError('复测证据预警引用无效')
    summary = snapshot['comparison_summary']
    if not isinstance(summary, dict) or set(summary) != SUMMARY_KEYS:
        raise ValueError('复测证据对照摘要无效')
    for key in ('status', 'outcome'):
        if not _bounded_text(summary[key], 80):
            raise ValueError('复测证据对照状态无效')
    for key in ('verdict', 'conclusion'):
        if not _bounded_text(summary[key], 3000):
            raise ValueError('复测证据对照结论无效')
    if not (isinstance(summary['matched'], int) and not isinstance(summary['matched'], bool) and summary['matched'] >= 0):
        raise ValueError('复测证据匹配数无效')
    if not _num_or_none(summary['tolerance_mgL']):
        raise ValueError('复测证据容限无效')
    if not _bounded_text(summary['tolerance_basis'], 500):
        raise ValueError('复测证据容限依据无效')
    if not isinstance(summary['baseline_retained'], bool) or not isinstance(summary['tied'], bool):
        raise ValueError('复测证据基线标记无效')
    if not _bounded_str_list(summary['compatible_labels'], 10, 120):
        raise ValueError('复测证据兼容假设名单无效')
    if not isinstance(summary['relative_groups'], list) or len(summary['relative_groups']) > 10:
        raise ValueError('复测证据相对分组无效')
    if summary['matched_set_digest'] is not None and not _hex(summary['matched_set_digest'], 64):
        raise ValueError('复测证据观测集合摘要无效')
    hypothesis = snapshot['hypothesis']
    if not isinstance(hypothesis, dict) or set(hypothesis) != HYPOTHESIS_KEYS:
        raise ValueError('复测证据假设快照无效')
    if not _bounded_text(hypothesis['hypothesis_id'], 120) or not hypothesis['hypothesis_id'].strip():
        raise ValueError('复测证据假设标识无效')
    for key in ('label', 'display_label'):
        if not _bounded_text(hypothesis[key], 300) or not hypothesis[key].strip():
            raise ValueError('复测证据假设标签无效')
    if hypothesis['role'] not in ('baseline', 'current_source', 'candidate'):
        raise ValueError('复测证据假设角色无效')
    if (not _bounded_text(hypothesis['boundary'], 500) or not hypothesis['boundary'].strip()
            or '不是监测规范要求' not in hypothesis['boundary']):
        raise ValueError('复测证据假设边界说明无效')
    if not isinstance(hypothesis['retained'], bool) or not isinstance(hypothesis['baseline_retained'], bool):
        raise ValueError('复测证据假设保留标记无效')
    if not _bounded_text(hypothesis['disposition'], 80):
        raise ValueError('复测证据假设状态无效')
    if hypothesis['relative_group'] is not None and not isinstance(hypothesis['relative_group'], dict):
        raise ValueError('复测证据假设分组无效')
    if not _num_or_none(hypothesis['rmse_mgL']) or not _num_or_none(hypothesis['delta_rmse_vs_baseline_mgL']):
        raise ValueError('复测证据误差值无效')
    if not isinstance(hypothesis['within_user_rmse_threshold'], bool):
        raise ValueError('复测证据容限标记无效')
    for key in ('support', 'counterevidence', 'unknowns'):
        if not _bounded_str_list(hypothesis[key], 30, 2000):
            raise ValueError('复测证据依据列表无效')
    refs = hypothesis['evidence_refs']
    if not isinstance(refs, dict):
        raise ValueError('复测证据引用无效')
    if refs.get('comparison_id') != snapshot['comparison_id']:
        raise ValueError('复测证据引用与对照标识不一致')
    if refs.get('input_fingerprint') != snapshot['input_fingerprint']:
        raise ValueError('复测证据引用与输入指纹不一致')
    if refs.get('matched_set_digest') != summary['matched_set_digest']:
        raise ValueError('复测证据引用与观测集合摘要不一致')
    if refs.get('matched') != summary['matched']:
        raise ValueError('复测证据引用与匹配数不一致')
    if (not _num_or_none(refs.get('tolerance_mgL'))
            or refs.get('tolerance_mgL') != summary['tolerance_mgL']):
        raise ValueError('复测证据引用与容限不一致')
    if refs.get('tolerance_basis') != summary['tolerance_basis']:
        raise ValueError('复测证据引用与容限依据不一致')
    if not _hex(refs.get('model_conditions_digest'), 64):
        raise ValueError('复测证据引用模型摘要无效')
    if not _bounded_text(refs.get('scenario_label'), 300) or not refs['scenario_label'].strip():
        raise ValueError('复测证据引用情景标签无效')
    if refs.get('role') not in ('baseline', 'current_source', 'candidate'):
        raise ValueError('复测证据引用角色无效')
    if not isinstance(refs.get('within'), bool) or refs['within'] != hypothesis['within_user_rmse_threshold']:
        raise ValueError('复测证据引用容限标记不一致')
    if (not _num_or_none(refs.get('rmse_mgL'))
            or refs.get('rmse_mgL') != hypothesis['rmse_mgL']):
        raise ValueError('复测证据引用RMSE不一致')
    if (not _num_or_none(refs.get('delta_rmse_vs_baseline_mgL'))
            or refs.get('delta_rmse_vs_baseline_mgL') != hypothesis['delta_rmse_vs_baseline_mgL']):
        raise ValueError('复测证据引用RMSE差不一致')
    if refs.get('model_conditions_digest') != snapshot.get('model_conditions_digest'):
        raise ValueError('复测证据引用模型摘要与快照不一致')
    suggestion = snapshot['retest_suggestion']
    if suggestion is not None and not isinstance(suggestion, dict):
        raise ValueError('复测证据建议无效')
    if not isinstance(snapshot['prediction_available'], bool) or not isinstance(snapshot['synthetic'], bool):
        raise ValueError('复测证据预测/仿真标记无效')
    basis = snapshot['prediction_basis']
    if not isinstance(basis, dict):
        raise ValueError('复测证据预测依据无效')
    if snapshot['prediction_available']:
        if suggestion is None:
            raise ValueError('复测证据缺少预测建议')
        for key in ('comparison_id', 'input_fingerprint', 'matched_set_digest', 'model_conditions_digest'):
            if basis.get(key) != refs.get(key):
                raise ValueError('复测证据预测依据与假设引用不一致')
        for key in ('time_grid_digest', 'space_grid_digest'):
            if not _hex(basis.get(key), 64):
                raise ValueError('复测证据预测网格摘要无效')
        if not _bounded_text(suggestion.get('boundary'), 500):
            raise ValueError('复测证据建议边界无效')
        if not isinstance(suggestion.get('target_hypothesis_ids'), list) or hypothesis['hypothesis_id'] not in suggestion['target_hypothesis_ids']:
            raise ValueError('复测证据建议未覆盖当前假设')
        predicted = suggestion.get('predicted_mgL')
        if not isinstance(predicted, dict) or hypothesis['hypothesis_id'] not in predicted:
            raise ValueError('复测证据建议缺少当前假设预测')
        for key in ('location', 'relative_time', 'control', 'weakening', 'interpretation'):
            if key not in suggestion or suggestion[key] is None:
                raise ValueError('复测证据建议结构无效')
        if not isinstance(suggestion.get('indistinguishable_groups', []), list):
            raise ValueError('复测证据不可区分组无效')
    else:
        if suggestion is not None:
            raise ValueError('复测证据无预测却包含建议')
        if not _bounded_text(basis.get('reason'), 120) or not basis['reason'].strip():
            raise ValueError('复测证据无预测原因缺失')
    if not _bounded_str_list(snapshot['notices'], 30, 2000):
        raise ValueError('复测证据说明无效')
    if not _bounded_str_list(snapshot['limits'], 30, 2000):
        raise ValueError('复测证据限制说明无效')
    return snapshot


def validate_provenance(value):
    """校验排查任务 origin.retest_evidence；返回规范副本。"""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != PROVENANCE_KEYS:
        raise ValueError('复测证据来源标记字段无效')
    if value['version'] != PROVENANCE_VERSION:
        raise ValueError('复测证据来源标记版本无效')
    for key in ('preview_id', 'request_id'):
        if not _uuid_text(value[key]):
            raise ValueError('复测证据来源标记标识无效')
    if not _bounded_text(value['hypothesis_id'], 120) or not value['hypothesis_id'].strip():
        raise ValueError('复测证据来源假设标识无效')
    if not _aware_stamp(value['confirmed_at']):
        raise ValueError('复测证据确认时间无效')
    for key in ('draft_hash', 'seed_draft_hash', 'input_fingerprint',
                'data_version', 'evidence_digest', 'snapshot_digest',
                'model_conditions_digest'):
        if not _hex(value[key], 64):
            raise ValueError('复测证据来源摘要无效')
    if not _hex(value['comparison_id'], 32):
        raise ValueError('复测证据来源对照标识无效')
    if value['project_id'] is not None and not _bounded_text(value['project_id'], 100):
        raise ValueError('复测证据来源项目无效')
    for key in ('analysis_revision', 'results_revision'):
        if not (isinstance(value[key], int) and not isinstance(value[key], bool) and value[key] >= 0):
            raise ValueError('复测证据来源版本无效')
    if not isinstance(value['synthetic'], bool):
        raise ValueError('复测证据来源仿真标记无效')
    snapshot = validate_snapshot(value['snapshot'])
    if _hash(snapshot) != value['snapshot_digest']:
        raise ValueError('复测证据快照摘要不一致')
    if snapshot_evidence_digest(snapshot) != value['evidence_digest']:
        raise ValueError('复测证据摘要不一致')
    if (snapshot['comparison_id'] != value['comparison_id']
            or snapshot['input_fingerprint'] != value['input_fingerprint']
            or snapshot['model_conditions_digest'] != value['model_conditions_digest']
            or snapshot['hypothesis']['hypothesis_id'] != value['hypothesis_id']
            or snapshot['hypothesis']['evidence_refs'].get('model_conditions_digest') != value['model_conditions_digest']
            or snapshot['hypothesis']['evidence_refs'].get('comparison_id') != value['comparison_id']
            or snapshot['hypothesis']['evidence_refs'].get('input_fingerprint') != value['input_fingerprint']
            or snapshot['hypothesis']['evidence_refs'].get('matched_set_digest') != snapshot['comparison_summary']['matched_set_digest']
            or snapshot['synthetic'] != value['synthetic']):
        raise ValueError('复测证据来源与快照不一致')
    return dict(value)
