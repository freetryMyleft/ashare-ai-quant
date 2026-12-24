"""只读加载 book-lab 最新同日双排序（ratio / volume）实验汇总。"""

from datetime import date, datetime
import json
import math
from pathlib import Path

GROUPS = ('all', 'bull', 'bear', 'neutral')
WINDOWS = ('full', 'train', 'oos', 'stress')


def _is_day_dir(path: Path) -> bool:
    if not path.is_dir() or len(path.name) != 8 or not path.name.isdigit():
        return False
    try:
        datetime.strptime(path.name, '%Y%m%d')
    except ValueError:
        return False
    return True


def _load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f'无法读取或解析 {path.name}') from exc
    if not isinstance(data, dict):
        raise ValueError(f'{path.name} 顶层必须为 JSON 对象')
    return data


def _finite_number(value, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f'字段 {field} 必须为有限数值')
    return float(value)


def _extract_metrics(group_data) -> dict:
    if not isinstance(group_data, dict):
        raise ValueError('分组指标必须为对象')
    metrics = {}
    for w in WINDOWS:
        win = group_data.get(w)
        if not isinstance(win, dict) or 'return_pct' not in win:
            raise ValueError(f'缺少区间 {w} 的累计收益')
        metrics[w] = _finite_number(win['return_pct'], f'{w}.return_pct')
    oos = group_data['oos']
    if 'max_drawdown' not in oos or 'trades' not in oos:
        raise ValueError('缺少样本外最大回撤或平仓数')
    metrics['dd'] = _finite_number(oos['max_drawdown'], 'oos.max_drawdown')
    trades = oos['trades']
    if isinstance(trades, bool) or not isinstance(trades, int) or trades < 0:
        raise ValueError('样本外平仓数必须为非负整数')
    metrics['trades'] = trades
    passed = group_data.get('passed')
    if not isinstance(passed, bool):
        raise ValueError('passed 必须为布尔值')
    metrics['passed'] = passed
    reason = group_data.get('reason')
    if not isinstance(reason, str):
        raise ValueError('reason 必须为字符串')
    metrics['reason'] = reason
    return metrics


def _resolve_asof(periods: dict) -> str:
    if not isinstance(periods, dict) or any(w not in periods for w in WINDOWS):
        raise ValueError('periods 缺失必要区间')
    full = periods.get('full')
    if not isinstance(full, list) or not full or not all(isinstance(d, str) for d in full):
        raise ValueError('periods.full 必须为非空日期列表')
    asof = max(full)
    try:
        if date.fromisoformat(asof).isoformat() != asof:
            raise ValueError('截止日期格式非法')
    except ValueError as exc:
        raise ValueError(f'无效截止日期: {asof}') from exc
    return asof


def load_books(root: Path) -> dict:
    """只读加载 root 下最新同日 ratio/latest.json 与 volume/latest.json。"""
    base = Path(root)
    if not base.is_dir():
        raise ValueError('book-lab 根目录不存在')

    try:
        candidates = sorted(
            (
                p for p in base.iterdir()
                if _is_day_dir(p)
                and (p / 'ratio' / 'latest.json').is_file()
                and (p / 'volume' / 'latest.json').is_file()
            ),
            key=lambda p: p.name,
            reverse=True,
        )
    except OSError as exc:
        raise ValueError('无法遍历 book-lab 目录') from exc

    if not candidates:
        raise ValueError('未找到同日完整的 ratio/latest.json 和 volume/latest.json')

    day_dir = candidates[0]
    ratio_doc = _load_json(day_dir / 'ratio' / 'latest.json')
    volume_doc = _load_json(day_dir / 'volume' / 'latest.json')

    if ratio_doc.get('ranking') != 'ratio' or volume_doc.get('ranking') != 'volume':
        raise ValueError('ranking 标识与目录不匹配')

    rev_r, rev_v = ratio_doc.get('revision'), volume_doc.get('revision')
    if not isinstance(rev_r, str) or not rev_r or rev_r != rev_v:
        raise ValueError('revision 缺失或不一致')

    periods_r, periods_v = ratio_doc.get('periods'), volume_doc.get('periods')
    if periods_r != periods_v:
        raise ValueError('periods 不一致')
    asof = _resolve_asof(periods_r)

    states_r, states_v = ratio_doc.get('states'), volume_doc.get('states')
    if not isinstance(states_r, dict) or not states_r or states_r != states_v:
        raise ValueError('states 缺失或不一致')

    strats_r, strats_v = ratio_doc.get('strategies'), volume_doc.get('strategies')
    if (
        not isinstance(strats_r, dict)
        or not isinstance(strats_v, dict)
        or not strats_r
        or set(strats_r) != set(strats_v)
    ):
        raise ValueError('规则集合缺失或不一致')

    rows = []
    for key in sorted(strats_r):
        rec_r, rec_v = strats_r[key], strats_v[key]
        if not isinstance(rec_r, dict) or not isinstance(rec_v, dict):
            raise ValueError(f'规则 {key} 数据结构损坏')
        title_r, title_v = rec_r.get('title'), rec_v.get('title')
        if not isinstance(title_r, str) or not title_r.strip() or title_r != title_v:
            raise ValueError(f'规则 {key} 的 title 缺失或不一致')
        for group in GROUPS:
            rows.append(
                {
                    'key': key,
                    'title': title_r,
                    'group': group,
                    'ratio': _extract_metrics(rec_r.get(group)),
                    'volume': _extract_metrics(rec_v.get(group)),
                }
            )

    return {'asof': asof, 'rows': rows}
