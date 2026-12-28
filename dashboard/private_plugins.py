"""Open-Core 私留策略内核加载器（纯 Python 标准库）。

支持将私有策略阈值与覆盖参数放在已 gitignore 的 `dashboard/.private-core/` 目录中：
- 开源运行或私有文件缺失/损坏时，无感回退到默认参数深拷贝；
- 对外状态接口仅返回是否启用及已配置的 section 名称，绝不暴露任何具体参数值。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Mapping

BASE_DIR = Path(__file__).resolve().parent
PRIVATE_CORE_DIR = BASE_DIR / ".private-core"
DEFAULT_OVERRIDES_PATH = PRIVATE_CORE_DIR / "strategy_overrides.json"


def _resolve_path(path: Path | None) -> Path:
    return Path(path) if path is not None else DEFAULT_OVERRIDES_PATH


def _read_overrides_file(target: Path) -> dict[str, Any] | None:
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def _deep_merge(
    base: dict[str, Any], override: Mapping[str, Any]
) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(merged.get(key), dict) and isinstance(value, Mapping):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def load_private_overrides(
    section: str,
    defaults: Mapping[str, Any],
    *,
    path: Path | None = None,
) -> dict[str, Any]:
    """安全合并私有覆盖参数，文件缺失或异常时无感返回 `defaults` 深拷贝。"""
    base = copy.deepcopy(dict(defaults))
    if not isinstance(section, str) or not section.strip():
        return base

    data = _read_overrides_file(_resolve_path(path))
    if data is None:
        return base

    section_data = data.get(section)
    if not isinstance(section_data, Mapping):
        return base

    return _deep_merge(base, section_data)


def get_private_core_status(*, path: Path | None = None) -> dict[str, Any]:
    """返回私留内核启用状态与 section 列表，绝不暴露具体参数值。"""
    data = _read_overrides_file(_resolve_path(path))
    if data is None:
        return {
            "enabled": False,
            "sections": [],
            "private_dir": ".private-core",
        }

    sections = sorted(
        key
        for key, value in data.items()
        if isinstance(key, str) and isinstance(value, Mapping)
    )
    return {
        "enabled": bool(sections),
        "sections": sections,
        "private_dir": ".private-core",
    }
