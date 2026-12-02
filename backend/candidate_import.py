"""许可/排口候选 CSV 的解析与合并；只用于候选排序，不确认排放或责任。

CSV 是用户手工补充的少量记录，不是污染源普查全量数据。解析只接受明确字段，
拒绝缺失坐标和越界值；所有字段都会按纯文本显示，不执行任何内容。
"""
from __future__ import annotations

import csv
import io
import math

from water_quality_mcp.src.water_quality_mcp.source_prediction import ENTERPRISE_TYPES, OUTFALL_TYPES

COLUMN_ALIASES = {
    '名称': ('名称', '企业名称', '排口名称', 'name', '企业'),
    '类型': ('类型', '对象类型', 'type'),
    '纬度': ('纬度', 'lat', 'latitude'),
    '经度': ('经度', 'lon', 'lng', 'longitude'),
    '主要污染物': ('主要污染物', '污染物', '特征污染物', 'pollutants'),
    '数据来源': ('数据来源', '来源', 'source', '许可来源'),
    '数据日期': ('数据日期', '日期', 'date'),
    '来源链接': ('来源链接', '链接', 'url', 'link'),
}
MAX_ROWS = 200
MAX_TEXT = 30000


def _columns(fieldnames):
    """把 CSV 表头映射到内部字段；英文表头忽略大小写。"""
    by_name = {}
    for raw in fieldnames or ():
        name = str(raw).strip().lstrip('﻿')
        if name:
            by_name.setdefault(name.casefold(), raw)
    mapping = {}
    for target, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            actual = by_name.get(alias.casefold())
            if actual is not None:
                mapping[target] = actual
                break
    return mapping


def _text(value, limit, label, row_number):
    text = str(value or '').strip()
    if len(text) > limit:
        raise ValueError(f'第{row_number}行 {label}超过{limit}字符')
    return text


def _coordinate(value, label, row_number, low, high):
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f'第{row_number}行 {label}不是有效数字') from exc
    if not math.isfinite(number) or not low <= number <= high:
        raise ValueError(f'第{row_number}行 {label}须在{low}至{high}之间')
    return number


def parse_candidates_csv(text: str):
    """解析用户补充的许可/排口记录；返回 predict_sources 可消费的行。"""
    if not isinstance(text, str) or not text.strip():
        raise ValueError('补充候选为空')
    if len(text) > MAX_TEXT:
        raise ValueError(f'补充候选CSV超过{MAX_TEXT}字符')
    reader = csv.DictReader(io.StringIO(text.lstrip('﻿')))
    mapping = _columns(reader.fieldnames)
    for required in ('名称', '纬度', '经度'):
        if required not in mapping:
            raise ValueError(f'补充候选CSV缺少“{required}”列')
    rows = []
    for row_number, raw in enumerate(reader, start=2):
        if not any(str(value or '').strip() for value in raw.values()):
            continue
        name = _text(raw.get(mapping['名称']), 120, '名称', row_number)
        if not name:
            raise ValueError(f'第{row_number}行 名称为空')
        raw_type = _text(raw.get(mapping['类型']) if '类型' in mapping else '', 40, '类型', row_number).casefold()
        if not raw_type:
            kind = '企业'
        elif raw_type in OUTFALL_TYPES:
            kind = '排口'
        elif raw_type in ENTERPRISE_TYPES:
            kind = '企业'
        else:
            raise ValueError(f'第{row_number}行 类型须为“企业”或“排口”')
        lat = _coordinate(raw.get(mapping['纬度']), '纬度', row_number, -90., 90.)
        lon = _coordinate(raw.get(mapping['经度']), '经度', row_number, -180., 180.)
        if abs(lat) < 1e-12 and abs(lon) < 1e-12:
            raise ValueError(f'第{row_number}行 坐标(0,0)不是有效候选位置')
        pollutants = _text(raw.get(mapping['主要污染物']) if '主要污染物' in mapping else '',
                           120, '主要污染物', row_number)
        pollutants = ';'.join(sorted({
            item.strip() for item in pollutants.replace('；', ';').replace('，', ';')
            .replace(',', ';').replace('、', ';').replace('/', ';').split(';') if item.strip()
        }))
        source = _text(raw.get(mapping['数据来源']) if '数据来源' in mapping else '',
                       120, '数据来源', row_number) or '用户提供'
        date = _text(raw.get(mapping['数据日期']) if '数据日期' in mapping else '',
                    40, '数据日期', row_number)
        url = _text(raw.get(mapping['来源链接']) if '来源链接' in mapping else '',
                    300, '来源链接', row_number)
        rows.append({
            '名称': name, '类型': kind, 'lat': lat, 'lon': lon,
            '主要污染物': pollutants, '数据源': source, '数据来源': source,
            '数据日期': date, '来源链接': url,
        })
        if len(rows) > MAX_ROWS:
            raise ValueError(f'补充候选最多{MAX_ROWS}条')
    if not rows:
        raise ValueError('补充候选CSV没有有效数据行')
    return rows


def merge_candidates(data: dict, rows: list[dict]) -> dict:
    """把补充记录并入综合污染源列表；同名同坐标只保留一条。"""
    existing = data.get('综合污染源列表')
    if not isinstance(existing, list):
        existing = []
    seen = {
        (str(item.get('名称') or '').strip(), round(float(item['lat']), 6), round(float(item['lon']), 6))
        for item in existing
        if isinstance(item, dict) and item.get('lat') is not None and item.get('lon') is not None
        and isinstance(item.get('lat'), (int, float)) and isinstance(item.get('lon'), (int, float))
    }
    added = 0
    for row in rows:
        key = (row['名称'], round(row['lat'], 6), round(row['lon'], 6))
        if key in seen:
            continue
        existing.append(row)
        seen.add(key)
        added += 1
    data['综合污染源列表'] = existing
    data['补充候选数'] = added
    return data
