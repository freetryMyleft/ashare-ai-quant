"""持仓风控事件解读、证据延迟接入与可选 Neon 适配（默认关闭，无第三方依赖）。"""

from __future__ import annotations

import importlib
import json
import os
import re
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

MAX_EXPLANATION_BODY_BYTES = 1024

ALLOWED_EVENTS = frozenset({"touch", "below", "recovered"})
ALLOWED_PERIODS = frozenset({"snapshot"})
ALLOWED_REQUEST_KEYS = frozenset({"event", "period"})
ALLOWED_SOURCES = frozenset({"static", "sag2"})
ALLOWED_MODES = frozenset({"rules", "neon"})
ALLOWED_THINKING_LEVELS = frozenset({"LOW", "MEDIUM", "HIGH", "XHIGH"})
ALLOWED_NEON_PROTOCOLS = frozenset({"gemini_generate_content", "interactions"})

DEFAULT_NEON_MODEL = "gemini-4-neon"
DEFAULT_NEON_THINKING_LEVEL = "LOW"
DEFAULT_NEON_PROTOCOL = "gemini_generate_content"
DEFAULT_NEON_AUTH_HEADER = "x-goog-api-key"
DEFAULT_NEON_TIMEOUT_SEC = 5.0
MAX_NEON_TIMEOUT_SEC = 15.0

NEON_CLI_MODEL = "Gemini 4 Neon (Medium)"
NEON_CLI_PRINT_TIMEOUT = "35s"
DEFAULT_NEON_CLI_TIMEOUT_SEC = 40.0
MAX_NEON_CLI_TIMEOUT_SEC = 60.0
DEFAULT_NEON_CLI_CACHE_TTL_SEC = 300.0
MAX_NEON_CLI_CACHE_TTL_SEC = 3600.0

MIN_SUMMARY_LEN = 10
MAX_SUMMARY_LEN = 600

# 仅在 risk_evidence 缺失、异常或返回不合规时使用的内置静态兜底证据
_FALLBACK_STATIC_EVIDENCE: dict[str, list[dict[str, str]]] = {
    "touch": [
        {
            "book": "笑傲牛熊",
            "locator": "第231至232页",
            "point": "防守位用于界定既定风险边界，触及预设边界时应回归原定纪律并复核市场环境。",
        },
        {
            "book": "以交易为生II",
            "locator": "单元66至74",
            "point": "风险控制应先于结果发生，面对边界信号需保持记录与客观复核，避免情绪化临时改口。",
        },
    ],
    "below": [
        {
            "book": "笑傲牛熊",
            "locator": "第231至232页",
            "point": "价格跌破预设防守边界意味着原有假设已受挑战，风控重点在于正视风险而非幻想回避。",
        },
        {
            "book": "以交易为生II",
            "locator": "单元66至74",
            "point": "明确的风险界线用于限制单次失误扩大，跌破边界时应对照既定计划冷静复核风险敞口。",
        },
    ],
    "recovered": [
        {
            "book": "笑傲牛熊",
            "locator": "第231至232页",
            "point": "价格重新回到预设防守边界之上仅表示当前快照状态变化，仍需保留先前触发记录并持续观察。",
        },
        {
            "book": "以交易为生II",
            "locator": "单元66至74",
            "point": "单次快照收复不等于风险彻底消除，保持一致的纪律记录与后续复核比追逐短期波动更重要。",
        },
    ],
}

_EVENT_LABELS: dict[str, str] = {
    "touch": "当前快照触发「触及防守位（touch）」事件",
    "below": "当前快照触发「跌破防守位（below）」事件",
    "recovered": "当前快照触发「收复防守位（recovered）」事件",
}

_NUMBER_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?%?")

# 禁止在模型生成的解读中出现任何买卖、仓位调整或下单指令
_FORBIDDEN_ACTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:买入|卖出|买进|卖空|做多|做空|抄底|逃顶|割肉)"),
    re.compile(r"(?:加仓|减仓|清仓|建仓|补仓|调仓|平仓|开仓|满仓|空仓|重仓|轻仓)"),
    re.compile(r"(?:下单|挂单|撤单|追涨|杀跌|逢低吸纳|逢高派发|止盈出局|止损离场|立即止损)"),
    re.compile(r"(?:建议|应当|应该|务必|立即|马上|尽快|果断)\s*(?:买|卖|入场|离场|出场|出货|进场|持有|换股)"),
)

_NEON_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "citations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "book": {"type": "string"},
                    "locator": {"type": "string"},
                },
                "required": ["book", "locator"],
            },
        },
    },
    "required": ["summary", "citations"],
}

NeonTransport = Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]]
NeonCliRunner = Callable[[list[str], str, float], tuple[int, str, str]]

_NEON_CLI_LOCK = threading.Lock()
_NEON_CLI_CACHE_LOCK = threading.Lock()
_NEON_CLI_CACHE: dict[tuple[str, str, tuple[tuple[str, str], ...]], tuple[float, str]] = {}

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL | re.IGNORECASE)
# 仅提取末尾行号（如 "17 日本蜡烛图技术新解（精读笔记） / 一、标题（L11-L13）" -> "L11-L13"），丢弃所有标题与自由文本
_TRAILING_LINE_RANGE_RE = re.compile(
    r"(?:[（(]\s*)?[Ll](\d+)(?:\s*[-~至]\s*[Ll]?(\d+))?(?:\s*[）)])?\s*$"
)
_TRAILING_CN_LINE_RANGE_RE = re.compile(
    r"(?:[（(]\s*)?第\s*(\d+)(?:\s*[-~至]\s*(\d+))?\s*行(?:\s*[）)])?\s*$"
)
# 静态证据纯页码/单元定位（严禁夹带标题或自由文本）
_PURE_STATIC_LOCATOR_RE = re.compile(
    r"^(?:第\d+(?:至|-)\d+页|第\d+页|单元\d+(?:至|-)\d+|单元\d+)$"
)

# 23 册已核对权威书名白名单（与 risk_evidence.BOOK_CATALOG 对齐，兼顾带/不带书名号）
_ALLOWED_CURATED_BOOKS: frozenset[str] = frozenset(
    {
        "笑傲牛熊",
        "笑傲股市",
        "金融怪杰：华尔街的顶级交易员",
        "驾驭交易（原书第2版）",
        "蜡烛图精解：股票和期货交易的永恒技术（原书第3版）",
        "走进我的交易室",
        "投资心理学（原书第5版）",
        "对冲基金奇才",
        "安东尼·波顿的成功投资",
        "彼得·林奇教你理财",
        "技术分析（原书第4版）",
        "技术分析（原书第4版）习题集",
        "投资思想史（珍藏版）",
        "与天为敌：风险探索传奇（修订版）",
        "约翰·聂夫的成功投资（珍藏版）",
        "在股市大崩溃前抛出的人：巴鲁克自传（珍藏版）",
        "以交易为生II",
        "以交易为生II：卖出的艺术",
        "日本蜡烛图技术新解",
        "专业投机原理（珍藏版）",
        "通向财务自由之路（珍藏版）",
        "外汇交易的10堂必修课",
        "短线交易秘诀（珍藏版）",
        "投资交易心理分析",
    }
)

# 按命中条目关键词映射的系统预设固定简短释义（绝不转发原文，只输出受控短句）
_KEYWORD_PRESET_BRIEFS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("假突破", "假跌破", "收回", "收复"),
        "固定短释义（假突破与边界确认）：单次快照越线或收回需警惕假突破噪音，应保留触发记录并结合既定规则持续观察。",
    ),
    (
        ("支撑窗口", "支撑区", "支撑", "窗口", "跳空"),
        "固定短释义（支撑窗口与边界观察）：支撑窗口用于观察价格在关键区域的承接变化，触及或偏离窗口时应对照原计划客观复核。",
    ),
    (
        ("风险预算", "资金管理", "最大风险", "风险敞口", "1R"),
        "固定短释义（风险预算与敞口控制）：风险预算应事前界定单次可承受边界，避免因短期波动随意放大敞口或破坏纪律。",
    ),
    (
        ("止损", "防守", "破位", "保护性"),
        "固定短释义（止损与防守纪律）：预设止损位用于划定客观风控底线，触及或跌破时应回归原定计划复核，避免情绪化临时改口。",
    ),
)

# 无关键词命中时的系统预设通用规则短释义（明确标明通用规则）
_GENERAL_RULE_BRIEF_BY_EVENT: dict[str, str] = {
    "touch": "通用规则：当前快照触发触及防守位事件，应回归原定风控计划并客观复核市场状态，不构成交易指令。",
    "below": "通用规则：当前快照触发跌破防守位事件，说明原有假设已受挑战，应正视风险敞口并冷静复核原计划，不构成交易指令。",
    "recovered": "通用规则：当前快照触发收复防守位事件，仅反映当前快照变化，应保留先前触发记录并持续观察，不构成交易指令。",
}


def _strip_book_brackets(book: str) -> str:
    text = book.strip()
    if text.startswith("《") and text.endswith("》") and len(text) > 2:
        return text[1:-1].strip()
    return text


def _format_book_title(book: str) -> str:
    clean = _strip_book_brackets(book)
    return f"《{clean}》"


def _normalize_cli_locator(raw_locator: str) -> str | None:
    """提取末尾行号规范化为 L11-L13/L11 并丢弃标题与自由文本；纯静态页码/单元定位原样保留。"""
    text = raw_locator.strip()
    if not text:
        return None

    m = _TRAILING_LINE_RANGE_RE.search(text)
    if m:
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) is not None else None
        if start < 1:
            return None
        if end is not None:
            if end < start:
                return None
            return f"L{start}-L{end}" if end != start else f"L{start}"
        return f"L{start}"

    m_cn = _TRAILING_CN_LINE_RANGE_RE.search(text)
    if m_cn:
        start = int(m_cn.group(1))
        end = int(m_cn.group(2)) if m_cn.group(2) is not None else None
        if start < 1:
            return None
        if end is not None:
            if end < start:
                return None
            return f"L{start}-L{end}" if end != start else f"L{start}"
        return f"L{start}"

    if _PURE_STATIC_LOCATOR_RE.match(text):
        return text

    return None


def _select_preset_brief(event: str, raw_locator: str, raw_point: str) -> str:
    """根据命中条目的关键词选用固定简短释义，无匹配则标明通用规则（绝不透传原文）。"""
    haystack = f"{raw_locator} {raw_point}"
    for keywords, brief in _KEYWORD_PRESET_BRIEFS:
        if any(kw in haystack for kw in keywords):
            return brief
    return _GENERAL_RULE_BRIEF_BY_EVENT[event]


def clear_neon_cli_cache() -> None:
    """清空 RISK_NEON_CLI 单事件内存缓存（主要用于测试隔离）。"""
    with _NEON_CLI_CACHE_LOCK:
        _NEON_CLI_CACHE.clear()


def _get_neon_cli_bin() -> Path:
    """返回固定的本机 agy 绝对路径，绝不做 PATH 查找或接受外部路径覆写。"""
    return Path.home() / ".local" / "bin" / "agy"


def _select_curated_cli_evidence(
    event: str,
    evidence: list[dict[str, str]],
) -> list[dict[str, str]]:
    """只按事件白名单、固定书名与规范化行号筛选并映射固定短释义；无合格证据返回空列表。"""
    matched: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for item in evidence:
        raw_book = item.get("book", "").strip()
        raw_locator = item.get("locator", "").strip()
        raw_point = item.get("point", "").strip()
        base_book = _strip_book_brackets(raw_book)
        if base_book not in _ALLOWED_CURATED_BOOKS:
            continue
        norm_locator = _normalize_cli_locator(raw_locator)
        if not norm_locator:
            continue
        key = (raw_book, norm_locator)
        if key in seen:
            continue
        seen.add(key)
        matched.append(
            {
                "book": raw_book,
                "locator": norm_locator,
                "point": _select_preset_brief(event, raw_locator, raw_point),
            }
        )
        if len(matched) >= 3:
            break

    return matched


def _build_neon_cli_command(prompt: str) -> list[str]:
    """构造受限 agy CLI 参数列表：固定绝对路径、plan 模式、sandbox、禁用斜杠命令、无自动批准。"""
    return [
        str(_get_neon_cli_bin()),
        "--model",
        NEON_CLI_MODEL,
        "--mode",
        "plan",
        "--sandbox",
        "--disable-slash-commands",
        "--print-timeout",
        NEON_CLI_PRINT_TIMEOUT,
        "--print",
        prompt,
    ]


def _default_neon_cli_runner(
    cmd: list[str],
    cwd: str,
    timeout_sec: float,
) -> tuple[int, str, str]:
    """在独立空目录中无 shell、关闭 stdin 执行受限 CLI，超时立即强杀。"""
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_sec)
        return proc.returncode, stdout or "", stderr or ""
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        raise TimeoutError("Neon CLI 执行超时并已终止") from exc


def _extract_cli_json_payload(stdout: str) -> dict[str, Any]:
    """从受限 CLI 标准输出中严格解析固定 JSON 对象。"""
    text = (stdout or "").strip()
    if not text:
        raise ValueError("Neon CLI 输出为空")

    fence_match = _CODE_FENCE_RE.match(text)
    if fence_match:
        text = fence_match.group(1).strip()

    parsed = json.loads(
        text,
        parse_constant=_reject_json_constant,
        object_pairs_hook=_reject_duplicate_keys,
    )
    if not isinstance(parsed, dict):
        raise ValueError("Neon CLI 输出不是 JSON 对象")
    return parsed


def _read_neon_cli_config(env: dict[str, str] | None = None) -> dict[str, Any]:
    """读取受限 RISK_NEON_CLI 通道配置（默认关闭）。"""
    source_env = os.environ if env is None else env
    enabled = _is_truthy_env(source_env.get("RISK_NEON_CLI"))
    if not enabled:
        return {"enabled": False}

    raw_timeout = (source_env.get("RISK_NEON_CLI_TIMEOUT_SEC") or "").strip()
    if raw_timeout:
        try:
            timeout_sec = float(raw_timeout)
        except ValueError as exc:
            raise ValueError("RISK_NEON_CLI 超时配置非法") from exc
        if timeout_sec <= 0 or timeout_sec > MAX_NEON_CLI_TIMEOUT_SEC:
            raise ValueError("RISK_NEON_CLI 超时配置超出范围")
    else:
        timeout_sec = DEFAULT_NEON_CLI_TIMEOUT_SEC

    raw_ttl = (source_env.get("RISK_NEON_CLI_CACHE_TTL_SEC") or "").strip()
    if raw_ttl:
        try:
            cache_ttl_sec = float(raw_ttl)
        except ValueError as exc:
            raise ValueError("RISK_NEON_CLI 缓存时间配置非法") from exc
        if cache_ttl_sec < 0 or cache_ttl_sec > MAX_NEON_CLI_CACHE_TTL_SEC:
            raise ValueError("RISK_NEON_CLI 缓存时间超出范围")
    else:
        cache_ttl_sec = DEFAULT_NEON_CLI_CACHE_TTL_SEC

    return {
        "enabled": True,
        "timeout_sec": timeout_sec,
        "cache_ttl_sec": cache_ttl_sec,
    }


def _try_neon_cli_summary(
    event: str,
    period: str,
    evidence: list[dict[str, str]],
    *,
    env: dict[str, str] | None = None,
    cli_runner: NeonCliRunner | None = None,
) -> tuple[bool, str | None, str]:
    """尝试调用受限 RISK_NEON_CLI=1 通道；返回 (是否启用, 成功摘要或None, 提示文案)。"""
    try:
        config = _read_neon_cli_config(env)
    except ValueError:
        return True, None, "RISK_NEON_CLI 配置非法，已安全回落本地规则解读。"

    if not config.get("enabled"):
        return False, None, ""

    curated_evidence = _select_curated_cli_evidence(event, evidence)
    if not curated_evidence:
        return True, None, "当前无可核对的合格证据定位，已安全回落本地规则解读。"

    cache_key = (
        event,
        period,
        tuple((item["book"], item["locator"]) for item in curated_evidence),
    )
    cache_ttl = config["cache_ttl_sec"]

    if cache_ttl > 0:
        now_mono = time.monotonic()
        with _NEON_CLI_CACHE_LOCK:
            cached = _NEON_CLI_CACHE.get(cache_key)
            if cached and cached[0] > now_mono:
                return True, cached[1], ""

    if not _NEON_CLI_LOCK.acquire(blocking=False):
        return True, None, "已有 Neon CLI 解读任务正在运行，本次已安全回落本地规则解读。"

    try:
        # 拿到锁后二次检查缓存，避免并发回落后重复调用
        if cache_ttl > 0:
            now_mono = time.monotonic()
            with _NEON_CLI_CACHE_LOCK:
                cached = _NEON_CLI_CACHE.get(cache_key)
                if cached and cached[0] > now_mono:
                    return True, cached[1], ""

        prompt = _build_neon_prompt(event, period, curated_evidence)
        cmd = _build_neon_cli_command(prompt)
        runner = cli_runner or _default_neon_cli_runner

        with tempfile.TemporaryDirectory(prefix="risk-neon-cli-") as tmpdir:
            returncode, stdout, _stderr = runner(cmd, tmpdir, config["timeout_sec"])

        if returncode != 0:
            return True, None, "Neon CLI 返回非零状态，已安全回落本地规则解读。"

        parsed_output = _extract_cli_json_payload(stdout)
        validated_summary = validate_neon_output(parsed_output, curated_evidence)

        if cache_ttl > 0:
            with _NEON_CLI_CACHE_LOCK:
                _NEON_CLI_CACHE[cache_key] = (time.monotonic() + cache_ttl, validated_summary)

        return True, validated_summary, ""
    except FileNotFoundError:
        return True, None, "未找到本机受限 agy 可执行文件，已安全回落本地规则解读。"
    except (TimeoutError, subprocess.TimeoutExpired):
        return True, None, "Neon CLI 解读超时并已终止，已安全回落本地规则解读。"
    except ValueError:
        return True, None, "Neon CLI 输出未通过引用与安全校验，已安全回落本地规则解读。"
    except Exception:
        return True, None, "Neon CLI 解读调用异常，已安全回落本地规则解读。"
    finally:
        _NEON_CLI_LOCK.release()


def _reject_json_constant(_value: str) -> Any:
    raise ValueError("JSON 包含非有限数值")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, val in pairs:
        if key in obj:
            raise ValueError("JSON 包含重复字段")
        obj[key] = val
    return obj


def _validate_event_period(event: Any, period: Any) -> tuple[str, str]:
    if not isinstance(event, str) or event not in ALLOWED_EVENTS:
        raise ValueError("event 仅允许 touch、below 或 recovered")
    if not isinstance(period, str) or period not in ALLOWED_PERIODS:
        raise ValueError("period 仅允许 snapshot")
    return event, period


def parse_risk_explanation_request(raw_body: bytes) -> tuple[str, str]:
    """严格解析 POST /api/risk-explanation 请求体，仅允许 event 与 period。"""
    if not raw_body:
        raise ValueError("请求体不能为空")
    if len(raw_body) > MAX_EXPLANATION_BODY_BYTES:
        raise ValueError("请求体过大")

    try:
        text = raw_body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("请求体编码非法") from exc

    try:
        payload = json.loads(
            text,
            parse_constant=_reject_json_constant,
            object_pairs_hook=_reject_duplicate_keys,
        )
    except ValueError as exc:
        if str(exc) in ("JSON 包含非有限数值", "JSON 包含重复字段"):
            raise
        raise ValueError("请求体 JSON 格式非法") from exc

    if not isinstance(payload, dict):
        raise ValueError("请求体必须是 JSON 对象")

    if set(payload.keys()) != ALLOWED_REQUEST_KEYS:
        raise ValueError("请求体仅允许包含 event 和 period 字段")

    return _validate_event_period(payload.get("event"), payload.get("period"))


def _clone_fallback_evidence(event: str) -> list[dict[str, str]]:
    return [dict(item) for item in _FALLBACK_STATIC_EVIDENCE[event]]


def _sanitize_evidence_list(raw_evidence: Any) -> list[dict[str, str]]:
    if not isinstance(raw_evidence, list):
        return []
    cleaned: list[dict[str, str]] = []
    for item in raw_evidence:
        if not isinstance(item, dict):
            continue
        book = item.get("book")
        locator = item.get("locator")
        point = item.get("point")
        if not (isinstance(book, str) and isinstance(locator, str) and isinstance(point, str)):
            continue
        book_s = book.strip()
        locator_s = locator.strip()
        point_s = point.strip()
        if not (book_s and locator_s and point_s):
            continue
        cleaned.append({"book": book_s, "locator": locator_s, "point": point_s})
    return cleaned


def _import_risk_evidence_module() -> Any:
    """延迟导入同目录或包内的 risk_evidence 模块。"""
    try:
        return importlib.import_module("risk_evidence")
    except ImportError:
        return importlib.import_module("dashboard.risk_evidence")


def _load_evidence(event: str, period: str) -> dict[str, Any]:
    """延迟调用 risk_evidence.get_evidence(event, period)，缺失或失败时安全降级。"""
    try:
        mod = _import_risk_evidence_module()
        getter = getattr(mod, "get_evidence", None)
        if not callable(getter):
            raise RuntimeError("risk_evidence 缺少 get_evidence 函数")
        raw = getter(event, period)
    except Exception:
        return {
            "source": "static",
            "evidence": _clone_fallback_evidence(event),
            "warning": "证据检索模块未就绪或调用失败，已回落内置静态依据。",
        }

    if not isinstance(raw, dict):
        return {
            "source": "static",
            "evidence": _clone_fallback_evidence(event),
            "warning": "证据检索返回结构非法，已回落内置静态依据。",
        }

    source = raw.get("source")
    evidence = _sanitize_evidence_list(raw.get("evidence"))
    warning_raw = raw.get("warning")
    warning = warning_raw.strip() if isinstance(warning_raw, str) else ""

    if source not in ALLOWED_SOURCES or not evidence:
        return {
            "source": "static",
            "evidence": _clone_fallback_evidence(event),
            "warning": "证据检索结果不完整，已回落内置静态依据。",
        }

    return {
        "source": source,
        "evidence": evidence,
        "warning": warning,
    }


def _merge_warnings(*parts: str) -> str:
    cleaned = [p.strip() for p in parts if isinstance(p, str) and p.strip()]
    return " ".join(cleaned)


def build_rules_summary(event: str, period: str, evidence: list[dict[str, str]]) -> str:
    """根据脱敏事件与核对过的证据生成本地规则解读（无新数字、无买卖指令）。"""
    _validate_event_period(event, period)
    header = _EVENT_LABELS[event]
    if not evidence:
        return f"{header}。本解读仅基于手填防守位状态变化与书中风控原则，供人工复核参考，不构成交易指令。"

    refs = "；".join(
        f"{_format_book_title(item['book'])}（{item['locator']}）指出：{item['point']}"
        for item in evidence[:3]
    )
    return (
        f"{header}。结合核对过的书中风控观点：{refs}"
        " 以上内容仅区分手填防守位事件与书中通用原则，供人工复核参考，不构成任何交易操作指令。"
    )


def _is_truthy_env(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _is_valid_neon_endpoint(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme == "https" and bool(parsed.netloc):
        return True
    if parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}:
        return True
    return False


def _read_neon_config(env: dict[str, str] | None = None) -> dict[str, Any]:
    """显式读取 Neon 适配配置；默认关闭，不猜地址或凭据。"""
    source_env = os.environ if env is None else env
    enabled = _is_truthy_env(source_env.get("RISK_EXPLANATION_NEON_ENABLED"))
    if not enabled:
        return {"enabled": False}

    endpoint = (source_env.get("RISK_EXPLANATION_NEON_ENDPOINT") or "").strip()
    api_key = (source_env.get("RISK_EXPLANATION_NEON_API_KEY") or "").strip()
    model = (source_env.get("RISK_EXPLANATION_NEON_MODEL") or DEFAULT_NEON_MODEL).strip()
    thinking_level = (
        source_env.get("RISK_EXPLANATION_NEON_THINKING_LEVEL") or DEFAULT_NEON_THINKING_LEVEL
    ).strip().upper()
    protocol = (
        source_env.get("RISK_EXPLANATION_NEON_PROTOCOL") or DEFAULT_NEON_PROTOCOL
    ).strip().lower()
    auth_header = (
        source_env.get("RISK_EXPLANATION_NEON_AUTH_HEADER") or DEFAULT_NEON_AUTH_HEADER
    ).strip()

    raw_timeout = (source_env.get("RISK_EXPLANATION_NEON_TIMEOUT_SEC") or "").strip()
    if raw_timeout:
        try:
            timeout_sec = float(raw_timeout)
        except ValueError as exc:
            raise ValueError("Neon 超时配置非法") from exc
        if timeout_sec <= 0 or timeout_sec > MAX_NEON_TIMEOUT_SEC:
            raise ValueError("Neon 超时配置超出范围")
    else:
        timeout_sec = DEFAULT_NEON_TIMEOUT_SEC

    if not endpoint or not _is_valid_neon_endpoint(endpoint):
        raise ValueError("未显式配置合法的 Neon 接口地址")
    if not api_key:
        raise ValueError("未显式配置 Neon 接口凭据")
    if not model:
        raise ValueError("Neon 模型标识不能为空")
    if thinking_level not in ALLOWED_THINKING_LEVELS:
        raise ValueError("Neon thinking_level 非法")
    if protocol not in ALLOWED_NEON_PROTOCOLS:
        raise ValueError("Neon 协议类型非法")
    if auth_header.lower() not in {"x-goog-api-key", "authorization"}:
        raise ValueError("Neon 鉴权头配置非法")

    return {
        "enabled": True,
        "endpoint": endpoint,
        "api_key": api_key,
        "model": model,
        "thinking_level": thinking_level,
        "protocol": protocol,
        "auth_header": auth_header,
        "timeout_sec": timeout_sec,
    }


def _build_neon_prompt(event: str, period: str, evidence: list[dict[str, str]]) -> str:
    """仅使用脱敏事件与核对过的证据构造提示词，绝不含标的、价格、份额或持仓。"""
    sanitized_payload = {
        "event": event,
        "period": period,
        "evidence": [
            {"book": item["book"], "locator": item["locator"], "point": item["point"]}
            for item in evidence
        ],
    }
    return (
        "你是风控纪律解读助手。只能基于下方 JSON 中的脱敏事件与核对过的书籍证据生成简洁中文解读。\n"
        "严格约束：\n"
        "1. 只能引用给定 evidence 中的 book 和 locator，不得编造来源；\n"
        "2. summary 中必须明确点出至少一条已核对证据的书名；\n"
        "3. 不得引入 evidence 之外的任何新数字、比例、价格或天数；\n"
        "4. 不得输出任何买入、卖出、加减仓、清仓或下单指令，只做风控原则解释；\n"
        "5. 只输出符合 schema 的 JSON 对象：{\"summary\": \"...\", \"citations\": [{\"book\": \"...\", \"locator\": \"...\"}]}。\n"
        f"输入数据：{json.dumps(sanitized_payload, ensure_ascii=False)}"
    )


def _build_neon_request(
    config: dict[str, Any],
    event: str,
    period: str,
    evidence: list[dict[str, str]],
) -> tuple[dict[str, str], dict[str, Any]]:
    """按 Gemini 4 规范构造请求头与请求体（禁止 temperature / thinking_budget / MINIMAL）。"""
    prompt = _build_neon_prompt(event, period, evidence)
    headers: dict[str, str] = {"Content-Type": "application/json; charset=utf-8"}
    if config["auth_header"].lower() == "authorization":
        headers["Authorization"] = f"Bearer {config['api_key']}"
    else:
        headers["x-goog-api-key"] = config["api_key"]

    if config["protocol"] == "interactions":
        body: dict[str, Any] = {
            "model": config["model"],
            "input": prompt,
            "thinking_level": config["thinking_level"],
            "response_mime_type": "application/json",
            "response_schema": _NEON_RESPONSE_SCHEMA,
        }
        return headers, body

    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "thinkingConfig": {"thinkingLevel": config["thinking_level"]},
            "responseMimeType": "application/json",
            "responseSchema": _NEON_RESPONSE_SCHEMA,
        },
    }
    return headers, body


def _default_neon_transport(
    endpoint: str,
    headers: dict[str, str],
    body: dict[str, Any],
    timeout_sec: float,
) -> dict[str, Any]:
    raw_req = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(endpoint, data=raw_req, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        raw_resp = resp.read(65536).decode("utf-8")
    parsed = json.loads(raw_resp)
    if not isinstance(parsed, dict):
        raise ValueError("Neon 响应不是 JSON 对象")
    return parsed


def _extract_neon_json_payload(response_obj: dict[str, Any]) -> dict[str, Any]:
    """从 Gemini generateContent 或 Interactions 响应中提取结构化 JSON 对象。"""
    if isinstance(response_obj.get("summary"), str) and isinstance(response_obj.get("citations"), list):
        return response_obj

    text_candidate: str | None = None

    # 1) Gemini generateContent: candidates[0].content.parts[*].text
    candidates = response_obj.get("candidates")
    if isinstance(candidates, list) and candidates:
        first = candidates[0]
        if isinstance(first, dict):
            content = first.get("content")
            if isinstance(content, dict):
                parts = content.get("parts")
                if isinstance(parts, list):
                    texts = [
                        p.get("text")
                        for p in parts
                        if isinstance(p, dict) and isinstance(p.get("text"), str) and p.get("text").strip()
                    ]
                    if texts:
                        text_candidate = "\n".join(texts).strip()

    # 2) Interactions API: outputs[*].text 或 output_text
    if text_candidate is None:
        outputs = response_obj.get("outputs")
        if isinstance(outputs, list):
            texts = [
                o.get("text")
                for o in outputs
                if isinstance(o, dict) and isinstance(o.get("text"), str) and o.get("text").strip()
            ]
            if texts:
                text_candidate = "\n".join(texts).strip()
        elif isinstance(response_obj.get("output_text"), str):
            text_candidate = response_obj["output_text"].strip()

    if not text_candidate:
        raise ValueError("Neon 响应缺少文本内容")

    parsed = json.loads(
        text_candidate,
        parse_constant=_reject_json_constant,
        object_pairs_hook=_reject_duplicate_keys,
    )
    if not isinstance(parsed, dict):
        raise ValueError("Neon 输出不是合法 JSON 对象")
    return parsed


def _extract_number_tokens(text: str) -> set[str]:
    return set(_NUMBER_TOKEN_RE.findall(text))


def validate_neon_output(parsed_output: dict[str, Any], evidence: list[dict[str, str]]) -> str:
    """严格校验 Neon 输出：核对引用、禁止引入新数字、禁止买卖指令。"""
    if not isinstance(parsed_output, dict):
        raise ValueError("模型输出结构非法")

    summary = parsed_output.get("summary")
    citations = parsed_output.get("citations")

    if not isinstance(summary, str):
        raise ValueError("模型输出缺少 summary")
    summary_clean = " ".join(summary.strip().split())
    if len(summary_clean) < MIN_SUMMARY_LEN or len(summary_clean) > MAX_SUMMARY_LEN:
        raise ValueError("模型输出长度超出允许范围")

    if not isinstance(citations, list) or not citations:
        raise ValueError("模型输出缺少引用列表")

    valid_pairs = {(item["book"], item["locator"]) for item in evidence}
    cited_pairs: set[tuple[str, str]] = set()
    cited_books: set[str] = set()
    for cite in citations:
        if not isinstance(cite, dict):
            raise ValueError("模型引用项结构非法")
        book = cite.get("book")
        locator = cite.get("locator")
        if not isinstance(book, str) or not isinstance(locator, str):
            raise ValueError("模型引用项字段非法")
        pair = (book.strip(), locator.strip())
        if pair not in valid_pairs:
            raise ValueError("模型引用未命中已核对证据")
        cited_books.add(pair[0])
        cited_pairs.add(pair)

    if not any(book in summary_clean for book in cited_books):
        raise ValueError("模型摘要未显式关联已核对书目")

    titles = {_strip_book_brackets(book) for book in cited_books}
    if any(title not in titles for title in re.findall(r"《([^《》]+)》", summary_clean)):
        raise ValueError("摘要提及未引用的书名")

    # 页码、行号及版本号仅供溯源，不能作为价格或周期的依据。
    numeric_text = summary_clean
    allowed_numbers: set[str] = set()
    for item in evidence:
        if (item["book"], item["locator"]) not in cited_pairs:
            continue
        numeric_text = numeric_text.replace(item["book"], " ")
        if not item["locator"].isdigit():
            numeric_text = numeric_text.replace(item["locator"], " ")
        allowed_numbers.update(_extract_number_tokens(item["point"]))

    summary_numbers = _extract_number_tokens(numeric_text)
    if not summary_numbers.issubset(allowed_numbers):
        raise ValueError("模型摘要包含未在证据中出现的新数字")

    # 禁止输出任何买卖或下单指令（先剔除已核对的权威书名，避免误杀《以交易为生II：卖出的艺术》等书名本身）
    summary_for_action_check = summary_clean
    for book_name in cited_books:
        summary_for_action_check = summary_for_action_check.replace(book_name, "")
        summary_for_action_check = summary_for_action_check.replace(_strip_book_brackets(book_name), "")
    for pattern in _FORBIDDEN_ACTION_PATTERNS:
        if pattern.search(summary_for_action_check):
            raise ValueError("模型摘要包含禁止的买卖或操作指令")

    return summary_clean


def _try_neon_summary(
    event: str,
    period: str,
    evidence: list[dict[str, str]],
    *,
    env: dict[str, str] | None = None,
    transport: NeonTransport | None = None,
) -> tuple[str | None, str]:
    """尝试调用显式启用的 Neon 解读适配；关闭、超时、异常或护栏拦截均安全回落。"""
    try:
        config = _read_neon_config(env)
    except ValueError:
        return None, "Neon 适配配置不完整或非法，已回落本地规则解读。"

    if not config.get("enabled"):
        return None, ""

    headers, body = _build_neon_request(config, event, period, evidence)
    sender = transport or _default_neon_transport

    try:
        raw_resp = sender(config["endpoint"], headers, body, config["timeout_sec"])
        parsed_output = _extract_neon_json_payload(raw_resp)
        validated_summary = validate_neon_output(parsed_output, evidence)
        return validated_summary, ""
    except (TimeoutError, socket.timeout):
        return None, "Neon 解读调用超时，已安全回落本地规则解读。"
    except urllib.error.URLError:
        return None, "Neon 解读服务不可达，已安全回落本地规则解读。"
    except ValueError:
        return None, "Neon 解读输出未通过安全与引用校验，已安全回落本地规则解读。"
    except Exception:
        return None, "Neon 解读调用异常，已安全回落本地规则解读。"


def explain(
    event: str,
    period: str = "snapshot",
    *,
    env: dict[str, str] | None = None,
    transport: NeonTransport | None = None,
    cli_runner: NeonCliRunner | None = None,
) -> dict[str, Any]:
    """返回完整风险解读 data：source、mode、summary、evidence、warning。"""
    valid_event, valid_period = _validate_event_period(event, period)
    ev_bundle = _load_evidence(valid_event, valid_period)

    source = ev_bundle["source"]
    evidence = ev_bundle["evidence"]
    base_warning = ev_bundle["warning"]

    cli_enabled, cli_summary, cli_warning = _try_neon_cli_summary(
        valid_event,
        valid_period,
        evidence,
        env=env,
        cli_runner=cli_runner,
    )
    if cli_enabled:
        if cli_summary is not None:
            return {
                "source": source,
                "mode": "neon",
                "summary": cli_summary,
                "evidence": evidence,
                "warning": _merge_warnings(base_warning, cli_warning),
            }
        return {
            "source": source,
            "mode": "rules",
            "summary": build_rules_summary(valid_event, valid_period, evidence),
            "evidence": evidence,
            "warning": _merge_warnings(base_warning, cli_warning),
        }

    neon_summary, neon_warning = _try_neon_summary(
        valid_event,
        valid_period,
        evidence,
        env=env,
        transport=transport,
    )

    if neon_summary is not None:
        return {
            "source": source,
            "mode": "neon",
            "summary": neon_summary,
            "evidence": evidence,
            "warning": _merge_warnings(base_warning, neon_warning),
        }

    return {
        "source": source,
        "mode": "rules",
        "summary": build_rules_summary(valid_event, valid_period, evidence),
        "evidence": evidence,
        "warning": _merge_warnings(base_warning, neon_warning),
    }
