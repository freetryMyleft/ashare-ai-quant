"""纯函数门禁：复用 book_lab.evaluate 并对照基线评估融合增强策略。"""

from collections.abc import Mapping
import math

from . import book_lab

WINDOWS = ('full', 'train', 'oos', 'stress')


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _non_neg_int(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _validate_side(row, *, is_enhanced: bool) -> bool:
    if not isinstance(row, Mapping):
        return False
    for w in WINDOWS:
        summary = row.get(w)
        if not isinstance(summary, Mapping):
            return False
        if _non_neg_int(summary.get('open_count')) is None:
            return False
        if is_enhanced and _finite_number(summary.get('return_pct')) is None:
            return False
    oos = row['oos']
    stress = row['stress']
    if _finite_number(oos.get('return_pct')) is None:
        return False
    if _finite_number(oos.get('max_drawdown')) is None:
        return False
    if _finite_number(stress.get('return_pct')) is None:
        return False
    if is_enhanced and _non_neg_int(oos.get('trades')) is None:
        return False
    return True


def assess(enhanced, baseline, control=False) -> tuple[bool, str]:
    """评估增强组是否通过基础门禁且在样本外与压力测试中优于基线。"""
    if control:
        return False, '对照组排除'

    if not _validate_side(enhanced, is_enhanced=True) or not _validate_side(baseline, is_enhanced=False):
        return False, '指标缺失或非法'

    failures = []
    base_ok, base_reason = book_lab.evaluate(enhanced)
    if not base_ok:
        failures.append(base_reason)

    if any(baseline[w]['open_count'] > 0 for w in WINDOWS):
        failures.append('基线存在未平仓')

    if enhanced['full']['return_pct'] <= 0:
        failures.append('增强组全周期未盈利')
    if enhanced['train']['return_pct'] <= 0:
        failures.append('增强组训练期未盈利')
    if enhanced['oos']['return_pct'] <= baseline['oos']['return_pct']:
        failures.append('样本外收益未严格高于基线')
    if enhanced['oos']['max_drawdown'] > baseline['oos']['max_drawdown']:
        failures.append('样本外最大回撤高于基线')
    if enhanced['stress']['return_pct'] < baseline['stress']['return_pct']:
        failures.append('压力测试收益低于基线')

    if failures:
        return False, '、'.join(failures)
    return True, '通过增强与基线对比检查'
