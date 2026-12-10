#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""UAPI 天气接口接入示例 + 多城市天气对比小工具。

接口文档: https://uapis.cn/docs/api-reference/get-misc-weather
仅使用 Python 标准库，Python 3.10+。
"""

from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import datetime as _dt
import difflib
import email.utils
import hashlib
import json
import math
import os
import re
import socket
import sys
import threading
import time
import unicodedata
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urlencode, urlparse
from urllib.request import Request, urlopen

# 文档中的完整 API 地址。不要在业务代码里只取 /misc/weather 再自行拼基址。
API_ENDPOINT = "https://uapis.cn/api/v1/misc/weather"
API_DOC_URL = "https://uapis.cn/docs/api-reference/get-misc-weather"

# ===== 预留 Key 行 =====
# 可直接把密钥填在下面（不推荐提交到版本库）；留空则读取 UAPI_API_KEY /
# UAPI_KEY 环境变量，或 ~/.uapi-weather/config.json 的 api_key 字段。
RESERVED_API_KEY = ""

DEFAULT_TIMEOUT = 20.0
DEFAULT_RETRIES = 2
DEFAULT_BACKOFF = 0.6
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
CACHE_VERSION = 1
USER_AGENT = "uapi-weather-cli/1.0 (+https://uapis.cn)"

# 文档明确给出的示例 adcode。这里只预置文档可核对的数据，
# 其他城市会在第一次成功查询后由接口返回的 adcode 自动写入本地缓存。
SEED_CITIES: tuple[dict[str, Any], ...] = (
    {
        "adcode": "110000",
        "province": "北京市",
        "city": "北京",
        "district": "",
        "aliases": ["北京", "北京市"],
    },
)

ADMIN_SUFFIXES = (
    "特别行政区",
    "自治区",
    "自治州",
    "地区",
    "新区",
    "市",
    "区",
    "县",
    "盟",
    "旗",
)

INDEX_LABELS = {
    "clothing": "穿衣",
    "uv": "紫外线",
    "car_wash": "洗车",
    "drying": "晾晒",
    "air_conditioner": "空调",
    "cold_risk": "感冒",
    "exercise": "运动",
    "comfort": "舒适度",
    "travel": "出行",
    "fishing": "钓鱼",
    "allergy": "过敏",
    "sunscreen": "防晒",
    "mood": "心情",
    "beer": "啤酒",
    "umbrella": "雨伞",
    "traffic": "交通",
    "air_purifier": "空气净化器",
    "pollen": "花粉",
}


# ---------------------------------------------------------------------------
# 异常与配置
# ---------------------------------------------------------------------------


class WeatherToolError(Exception):
    """工具可预期的错误基类。"""

    def user_message(self) -> str:
        return str(self)


class ConfigError(WeatherToolError):
    """参数、配置或本地状态文件有问题。"""


class ProtocolError(WeatherToolError):
    """接口返回了成功状态，但响应体不符合文档结构。"""


class NetworkError(WeatherToolError):
    """连接失败、超时或 DNS 等网络层错误。"""

    def user_message(self) -> str:
        return f"{self}。请检查网络/代理，或稍后重试。"


class ApiError(WeatherToolError):
    """HTTP 非 2xx，或文档列出的业务错误。"""

    def __init__(
        self,
        status: int,
        code: str | None,
        message: str,
        retry_after: float | None = None,
    ) -> None:
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after
        parts = [f"HTTP {status}"]
        if code:
            parts.append(code)
        text = " ".join(parts)
        if message:
            text += f"：{message}"
        super().__init__(text)

    def user_message(self) -> str:
        hint = {
            400: "请检查参数：lang 仅支持 zh/en，adcode 应为 6 位数字。",
            401: "请检查 UAPI_API_KEY 是否正确、是否有该接口权限。",
            403: "请检查 UAPI_API_KEY 是否有该接口权限。",
            404: "城市未找到；可换一个城市名，或直接传 6 位 adcode。",
            429: "请求过于频繁；工具已做有限重试，请稍后再试或降低并发。",
            500: "服务端内部错误；可稍后重试。",
            503: "天气服务暂时不可用；可稍后重试。",
        }.get(self.status)
        if hint:
            return f"{self}。{hint}"
        return str(self)


@dataclasses.dataclass(frozen=True)
class WeatherOptions:
    lang: str = "zh"
    forecast: bool = True
    extended: bool = False
    hourly: bool = False
    minutely: bool = False
    indices: bool = False


def default_state_dir() -> Path:
    configured = os.environ.get("UAPI_WEATHER_HOME")
    if configured:
        return Path(os.path.expandvars(os.path.expanduser(configured)))
    return Path.home() / ".uapi-weather"


def default_config_path() -> Path:
    return default_state_dir() / "config.json"


def default_cache_path() -> Path:
    return default_state_dir() / "cities.json"


def load_config(path: Path, *, required: bool = False) -> dict[str, Any]:
    if not path.exists():
        if required:
            raise ConfigError(f"配置文件不存在：{path}")
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"无法读取配置文件 {path}：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"配置文件不是有效 JSON（{path}）：{exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"配置文件顶层必须是 JSON 对象：{path}")
    return raw


def validate_api_key(key: str) -> str:
    value = key.strip()
    if not value:
        raise ConfigError("API 密钥不能为空。")
    if not value.startswith("uapi-"):
        raise ConfigError("API 密钥格式不正确：应以 uapi- 开头。")
    return value


def find_api_key(
    config: dict[str, Any], reserved_key: str = RESERVED_API_KEY
) -> tuple[str, str]:
    """返回 (key, source)；source 为 environment/script/config/none。"""
    for name in ("UAPI_API_KEY", "UAPI_KEY"):
        value = os.environ.get(name, "").strip()
        if value:
            return value, "environment"
    if reserved_key.strip():
        return reserved_key.strip(), "script"
    value = config.get("api_key")
    if isinstance(value, str) and value.strip():
        return value.strip(), "config"
    return "", "none"


def resolve_api_key(
    config: dict[str, Any], reserved_key: str = RESERVED_API_KEY
) -> str:
    key, _source = find_api_key(config, reserved_key)
    if not key:
        raise ConfigError(
            "未配置 API 密钥。请设置环境变量 UAPI_API_KEY（推荐），"
            "或填写脚本顶部的 RESERVED_API_KEY，"
            "或在配置文件的 api_key 字段中填写。"
        )
    return validate_api_key(key)


# ---------------------------------------------------------------------------
# HTTP 客户端
# ---------------------------------------------------------------------------


def validate_city(city: str) -> str:
    value = city.strip()
    if not value:
        raise ConfigError("城市名不能为空。")
    if len(value) > 100:
        raise ConfigError("城市名过长（最多 100 个字符）。")
    if any(ord(ch) < 32 for ch in value):
        raise ConfigError("城市名包含控制字符。")
    return value


def validate_adcode(adcode: str) -> str:
    value = str(adcode).strip()
    if not re.fullmatch(r"\d{6}", value):
        raise ConfigError("adcode 必须是 6 位数字，例如 110000。")
    return value


def build_weather_url(
    *,
    city: str | None,
    adcode: str | None,
    options: WeatherOptions,
    endpoint: str = API_ENDPOINT,
) -> str:
    params: dict[str, str] = {}
    if adcode:
        params["adcode"] = validate_adcode(adcode)
    elif city:
        params["city"] = validate_city(city)

    params["lang"] = options.lang
    for name, enabled in (
        ("extended", options.extended),
        ("forecast", options.forecast),
        ("hourly", options.hourly),
        ("minutely", options.minutely),
        ("indices", options.indices),
    ):
        if enabled:
            params[name] = "true"

    query = urlencode(params)
    return f"{endpoint}?{query}" if query else endpoint


def _truncate(text: str, limit: int = 300) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _try_json_object(body: bytes) -> dict[str, Any] | None:
    if not body:
        return None
    try:
        value = json.loads(body.decode("utf-8", errors="replace"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=_dt.timezone.utc)
        seconds = (when - _dt.datetime.now(_dt.timezone.utc)).total_seconds()
    return max(0.0, seconds)


class UapiWeatherClient:
    """GET /api/v1/misc/weather 的最小健壮客户端。"""

    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_RETRIES,
        backoff: float = DEFAULT_BACKOFF,
        endpoint: str = API_ENDPOINT,
        opener: Callable[..., Any] = urlopen,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key.startswith("uapi-"):
            raise ConfigError("API 密钥格式不正确：应以 uapi- 开头。")
        if timeout <= 0:
            raise ConfigError("timeout 必须大于 0。")
        if max_retries < 0:
            raise ConfigError("max_retries 不能为负数。")
        self._api_key = api_key
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff = max(0.0, backoff)
        self.endpoint = endpoint
        self._opener = opener
        self._sleep = sleep

    def fetch(
        self,
        *,
        city: str | None = None,
        adcode: str | None = None,
        options: WeatherOptions | None = None,
    ) -> dict[str, Any]:
        options = options or WeatherOptions()
        url = build_weather_url(
            city=city,
            adcode=adcode,
            options=options,
            endpoint=self.endpoint,
        )
        attempts = self.max_retries + 1
        last_error: WeatherToolError | None = None

        for attempt in range(attempts):
            request = Request(
                url,
                method="GET",
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Accept": "application/json",
                    "User-Agent": USER_AGENT,
                },
            )
            try:
                with self._opener(request, timeout=self.timeout) as response:
                    status = int(getattr(response, "status", 0) or response.getcode())
                    body = response.read(MAX_RESPONSE_BYTES + 1)
                    headers = getattr(response, "headers", None)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise ProtocolError("响应体过大，已拒绝解析。")
                if not 200 <= status < 300:
                    retry_after = None
                    if headers is not None:
                        retry_after = parse_retry_after(headers.get("Retry-After"))
                    raise self._error_from_body(status, body, retry_after)
                return self._parse_success(body)
            except HTTPError as exc:
                try:
                    body = exc.read(MAX_RESPONSE_BYTES + 1)
                finally:
                    exc.close()
                retry_after = parse_retry_after(
                    exc.headers.get("Retry-After") if exc.headers else None
                )
                error = self._error_from_body(exc.code, body, retry_after)
                last_error = error
                if exc.code in RETRYABLE_STATUS and attempt + 1 < attempts:
                    self._sleep(self._retry_delay(attempt, retry_after))
                    continue
                raise error from exc
            except ProtocolError:
                raise
            except (URLError, TimeoutError, socket.timeout, ConnectionError, OSError) as exc:
                reason = getattr(exc, "reason", exc)
                last_error = NetworkError(
                    f"网络请求失败（{type(exc).__name__}）：{reason}"
                )
                if attempt + 1 < attempts:
                    self._sleep(self._retry_delay(attempt, None))
                    continue
                raise last_error from exc

        raise last_error or WeatherToolError("请求失败（未知原因）。")

    def _parse_success(self, body: bytes) -> dict[str, Any]:
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProtocolError("接口返回 2xx，但响应不是有效 JSON。") from exc
        if not isinstance(payload, dict):
            raise ProtocolError("接口返回的 JSON 顶层不是对象，与文档不符。")
        return payload

    def _error_from_body(
        self,
        status: int,
        body: bytes,
        retry_after: float | None,
    ) -> ApiError:
        parsed = _try_json_object(body)
        code: str | None = None
        message = ""
        if parsed is not None:
            raw_code = parsed.get("code")
            if raw_code is not None:
                code = str(raw_code)
            raw_message = parsed.get("message")
            if raw_message is not None:
                message = _truncate(str(raw_message))
        if not message:
            text = body.decode("utf-8", errors="replace").strip()
            message = _truncate(text) if text else f"HTTP {status}"
        return ApiError(status, code, message, retry_after)

    def _retry_delay(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return min(retry_after, 10.0)
        return min(self.backoff * (2 ** attempt), 8.0)


# ---------------------------------------------------------------------------
# 本地城市索引 / adcode 缓存
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class CityMatch:
    adcode: str | None
    label: str
    score: float
    candidates: tuple[str, ...] = ()


def normalize_name(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value)).casefold().strip()
    text = re.sub(r"[\s\-_·.,，。()（）/\\]+", "", text)
    return text


def name_variants(value: Any) -> tuple[str, ...]:
    base = normalize_name(value)
    if not base:
        return ()
    variants = {base}
    for suffix in ADMIN_SUFFIXES:
        if base.endswith(suffix) and len(base) > len(suffix) + 1:
            variants.add(base[: -len(suffix)])
    if base.endswith("city") and len(base) > 5:
        variants.add(base[:-4])
    return tuple(sorted(variants, key=len, reverse=True))


def _name_score(query: str, alias: str) -> float:
    best = 0.0
    for left in name_variants(query):
        for right in name_variants(alias):
            if not left or not right:
                continue
            if left == right:
                return 1.0
            if len(left) >= 2 and len(right) >= 2 and (
                left in right or right in left
            ):
                ratio = min(len(left), len(right)) / max(len(left), len(right))
                best = max(best, 0.90 + 0.08 * ratio)
                continue
            if len(left) >= 2 and len(right) >= 2:
                ratio = difflib.SequenceMatcher(None, left, right).ratio()
                if ratio >= 0.78:
                    best = max(best, 0.72 + 0.12 * ratio)
    return best


class CityIndex:
    """先本地模糊匹配，命中后直接用 adcode 查询；成功后回写接口返回的 adcode。"""

    MIN_SCORE = 0.78
    AMBIGUITY_MARGIN = 0.04

    def __init__(
        self,
        path: Path,
        *,
        enabled: bool = True,
        seed: bool = True,
    ) -> None:
        self.path = Path(path)
        self.enabled = enabled
        self.warnings: list[str] = []
        self._lock = threading.RLock()
        self._cities: dict[str, dict[str, Any]] = {}
        if enabled:
            self._load()
            if seed:
                self._merge_seed()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            raise ConfigError(f"无法读取城市缓存 {self.path}：{exc}") from exc
        except json.JSONDecodeError as exc:
            raise ConfigError(
                f"城市缓存不是有效 JSON（{self.path}）：{exc}。"
                "可删除该文件或使用 --no-cache。"
            ) from exc
        if not isinstance(raw, dict):
            raise ConfigError(f"城市缓存顶层必须是 JSON 对象：{self.path}")
        cities = raw.get("cities", {})
        if not isinstance(cities, dict):
            raise ConfigError(f"城市缓存 cities 字段必须是对象：{self.path}")
        for raw_adcode, raw_entry in cities.items():
            adcode = str(raw_adcode).strip()
            if not re.fullmatch(r"\d{6}", adcode) or not isinstance(raw_entry, dict):
                self.warnings.append(f"已忽略缓存中的无效条目：{raw_adcode!r}")
                continue
            aliases = raw_entry.get("aliases", [])
            if not isinstance(aliases, list):
                aliases = []
            self._cities[adcode] = {
                "adcode": adcode,
                "province": str(raw_entry.get("province") or ""),
                "city": str(raw_entry.get("city") or ""),
                "district": str(raw_entry.get("district") or ""),
                "aliases": [
                    str(item) for item in aliases if isinstance(item, str) and item.strip()
                ],
                "updated_at": str(raw_entry.get("updated_at") or ""),
            }

    def _merge_seed(self) -> None:
        for seed in SEED_CITIES:
            adcode = str(seed["adcode"])
            entry = self._cities.setdefault(
                adcode,
                {
                    "adcode": adcode,
                    "province": "",
                    "city": "",
                    "district": "",
                    "aliases": [],
                    "updated_at": "",
                },
            )
            for field in ("province", "city", "district"):
                if seed.get(field):
                    entry[field] = str(seed[field])
            aliases = set(entry.get("aliases", []))
            aliases.update(str(item) for item in seed.get("aliases", []))
            entry["aliases"] = sorted(aliases, key=str.casefold)

    def _scored_entries(self, query: str) -> list[tuple[float, str, str]]:
        if not self.enabled or not query.strip():
            return []
        with self._lock:
            entries = [
                dict(entry, aliases=list(entry["aliases"]))
                for entry in self._cities.values()
            ]
        scored: list[tuple[float, str, str]] = []
        for entry in entries:
            adcode = str(entry["adcode"])
            city = str(entry.get("city") or "").strip()
            district = str(entry.get("district") or "").strip()
            aliases: list[str] = []
            # 区县是更具体的一级；有区县时不要把上级城市名当作本地别名，
            # 否则“前进农场”（同江市）会抢走“佳木斯市”的 adcode。
            if district:
                aliases.append(district)
            elif city:
                aliases.append(city)
            city_key = normalize_name(city)
            for raw_alias in entry.get("aliases", []):
                if not isinstance(raw_alias, str) or not raw_alias.strip():
                    continue
                if district and city_key and normalize_name(raw_alias) == city_key:
                    continue
                aliases.append(raw_alias)
            best = max((_name_score(query, alias) for alias in aliases), default=0.0)
            if best > 0:
                label = str(district or city or adcode)
                scored.append((best, adcode, label))
        scored.sort(key=lambda item: item[0], reverse=True)
        return scored

    def match(self, query: str) -> CityMatch | None:
        scored = self._scored_entries(query)
        if not scored:
            return None
        best_score, best_adcode, best_label = scored[0]
        if best_score < self.MIN_SCORE:
            return None
        rivals = [
            item
            for item in scored[1:]
            if item[0] >= best_score - self.AMBIGUITY_MARGIN and item[1] != best_adcode
        ]
        if rivals:
            candidates = tuple(
                f"{label}({adcode})" for _, adcode, label in [scored[0], *rivals]
            )
            return CityMatch(None, best_label, best_score, candidates)
        return CityMatch(best_adcode, best_label, best_score)

    def search(self, query: str, limit: int = 8) -> list[CityMatch]:
        """返回模糊匹配候选，供网页输入框做联想。"""
        matches: list[CityMatch] = []
        seen: set[str] = set()
        for score, adcode, label in self._scored_entries(query):
            if score < self.MIN_SCORE or adcode in seen:
                continue
            seen.add(adcode)
            matches.append(CityMatch(adcode, label, score))
            if len(matches) >= max(1, limit):
                break
        return matches

    def remember(
        self,
        adcode: str,
        *,
        province: str = "",
        city: str = "",
        district: str = "",
        alias: str | None = None,
    ) -> bool:
        if not self.enabled:
            return False
        adcode = str(adcode).strip()
        if not re.fullmatch(r"\d{6}", adcode):
            return False
        with self._lock:
            entry = self._cities.setdefault(
                adcode,
                {
                    "adcode": adcode,
                    "province": "",
                    "city": "",
                    "district": "",
                    "aliases": [],
                    "updated_at": "",
                },
            )
            for field, value in (
                ("province", province),
                ("city", city),
                ("district", district),
            ):
                text = str(value).strip() if value is not None else ""
                if text:
                    entry[field] = text
            aliases = set(entry.get("aliases", []))
            for value in (alias, district):
                text = str(value).strip() if value is not None else ""
                if text and len(text) <= 100:
                    aliases.add(text)
            city_text = str(city).strip() if city is not None else ""
            district_text = str(district).strip() if district is not None else ""
            if district_text and city_text:
                city_key = normalize_name(city_text)
                aliases = {
                    item for item in aliases if normalize_name(item) != city_key
                }
            elif city_text:
                aliases.add(city_text)
            entry["aliases"] = sorted(aliases, key=str.casefold)
            entry["updated_at"] = _dt.datetime.now(_dt.timezone.utc).isoformat(
                timespec="seconds"
            )
            try:
                self._save_locked()
            except OSError as exc:
                self.warnings.append(f"城市缓存写入失败（{self.path}）：{exc}")
                return False
            return True

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": CACHE_VERSION, "cities": self._cities}
        temp = self.path.with_name(
            f"{self.path.name}.tmp-{os.getpid()}-{threading.get_ident()}"
        )
        try:
            temp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(temp, self.path)
        finally:
            if temp.exists():
                try:
                    temp.unlink()
                except OSError:
                    pass


# ---------------------------------------------------------------------------
# 查询编排
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class LocationSpec:
    raw: str
    city: str | None = None
    adcode: str | None = None

    @property
    def label(self) -> str:
        if self.adcode:
            return f"adcode:{self.adcode}"
        if self.city:
            return self.city
        return "自动定位"


@dataclasses.dataclass
class FetchResult:
    spec: LocationSpec
    via: str
    data: dict[str, Any] | None = None
    error: WeatherToolError | None = None

    @property
    def ok(self) -> bool:
        return self.data is not None and self.error is None


def parse_location(token: str) -> LocationSpec:
    raw = token.strip()
    if not raw:
        raise ConfigError("位置参数不能为空。")
    match = re.match(r"^(adcode|city)\s*:\s*(.+)$", raw, re.IGNORECASE)
    if match:
        kind = match.group(1).lower()
        value = match.group(2).strip()
        if kind == "adcode":
            return LocationSpec(raw, adcode=validate_adcode(value))
        return LocationSpec(raw, city=validate_city(value))
    if re.fullmatch(r"\d{6}", raw):
        return LocationSpec(raw, adcode=raw)
    if raw.isdigit():
        raise ConfigError(f"adcode 必须是 6 位数字：{raw!r}")
    return LocationSpec(raw, city=validate_city(raw))


def parse_locations(tokens: Sequence[str]) -> list[LocationSpec]:
    if not tokens:
        return [LocationSpec("自动定位")]
    specs: list[LocationSpec] = []
    seen: set[tuple[str | None, str | None]] = set()
    for token in tokens:
        spec = parse_location(token)
        key = (spec.city, spec.adcode)
        if key in seen:
            continue
        seen.add(key)
        specs.append(spec)
    return specs


def fetch_one(
    client: UapiWeatherClient,
    index: CityIndex,
    spec: LocationSpec,
    options: WeatherOptions,
) -> FetchResult:
    via = spec.label
    try:
        if spec.adcode:
            data = client.fetch(adcode=spec.adcode, options=options)
            via = f"adcode {spec.adcode}"
        elif spec.city:
            match = index.match(spec.city)
            if match and match.adcode:
                via = f"adcode {match.adcode}（本地匹配：{match.label}）"
                try:
                    data = client.fetch(adcode=match.adcode, options=options)
                except ApiError as exc:
                    if exc.status != 404:
                        raise
                    via = (
                        f"city {spec.city}（本地 adcode {match.adcode} 返回 404，已回退）"
                    )
                    data = client.fetch(city=spec.city, options=options)
            else:
                if match and not match.adcode:
                    via = (
                        f"city {spec.city}（本地候选有歧义："
                        + "、".join(match.candidates)
                        + "）"
                    )
                else:
                    via = f"city {spec.city}"
                data = client.fetch(city=spec.city, options=options)
        else:
            data = client.fetch(options=options)
            via = "IP 自动定位"
        return FetchResult(spec=spec, via=via, data=data)
    except WeatherToolError as exc:
        return FetchResult(spec=spec, via=via, error=exc)
    except Exception as exc:  # 防止单个城市拖垮整批查询
        return FetchResult(
            spec=spec,
            via=via,
            error=WeatherToolError(f"未预期错误（{type(exc).__name__}）：{exc}"),
        )


def remember_payload(index: CityIndex, spec: LocationSpec, data: dict[str, Any]) -> bool:
    adcode = data.get("adcode")
    if adcode is None or str(adcode).strip() == "":
        return False
    province = data.get("province")
    city = data.get("city")
    district = data.get("district")
    return index.remember(
        str(adcode),
        province=str(province) if province is not None else "",
        city=str(city) if city is not None else "",
        district=str(district) if district is not None else "",
        alias=spec.city,
    )


def run_queries(
    client: UapiWeatherClient,
    index: CityIndex,
    specs: Sequence[LocationSpec],
    options: WeatherOptions,
    *,
    workers: int = 4,
) -> list[FetchResult]:
    if workers <= 1 or len(specs) <= 1:
        results = [fetch_one(client, index, spec, options) for spec in specs]
    else:
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(workers, len(specs))
        ) as executor:
            futures = [
                executor.submit(fetch_one, client, index, spec, options)
                for spec in specs
            ]
            results = [future.result() for future in futures]

    for result in results:
        if result.data is not None:
            remember_payload(index, result.spec, result.data)
    return results


# ---------------------------------------------------------------------------
# 输出格式化
# ---------------------------------------------------------------------------


def display_width(text: Any) -> int:
    width = 0
    for char in str(text):
        if unicodedata.combining(char):
            continue
        width += 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
    return width


def pad_display(text: Any, width: int) -> str:
    value = str(text)
    return value + " " * max(0, width - display_width(value))


def render_table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    normalized = [[str(cell) for cell in row] for row in rows]
    columns = len(headers)
    for row in normalized:
        if len(row) != columns:
            raise ValueError("表格行的列数与表头不一致")
    widths = [
        max(
            [display_width(headers[i])]
            + [display_width(row[i]) for row in normalized]
        )
        for i in range(columns)
    ]
    lines = [
        "  ".join(pad_display(headers[i], widths[i]) for i in range(columns)).rstrip(),
        "  ".join("-" * widths[i] for i in range(columns)).rstrip(),
    ]
    for row in normalized:
        lines.append(
            "  ".join(pad_display(row[i], widths[i]) for i in range(columns)).rstrip()
        )
    return lines


def _as_text(value: Any, default: str = "未返回") -> str:
    if value is None or value == "":
        return default
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fmt_temp(value: Any) -> str:
    number = _to_float(value)
    return "?" if number is None else f"{number:g}°C"


def _fmt_pair(high: Any, low: Any) -> str:
    high_text = _fmt_temp(high).removesuffix("°C") if _to_float(high) is not None else "?"
    low_text = _fmt_temp(low).removesuffix("°C") if _to_float(low) is not None else "?"
    if high_text == "?" and low_text == "?":
        return "?"
    return f"{high_text}/{low_text}°C"


def _fmt_weather(day: Any, night: Any = None) -> str:
    day_text = _as_text(day)
    night_text = _as_text(night)
    if night is None or night_text == "未返回":
        return day_text
    if day_text == "未返回":
        return night_text
    if day_text == night_text:
        return day_text
    return f"{day_text}/{night_text}"


def _short_time(value: Any) -> str:
    text = _as_text(value)
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}:\d{2})", text)
    if match:
        return f"{match.group(2)}-{match.group(3)} {match.group(4)}"
    match = re.search(r"(\d{2}:\d{2})", text)
    return match.group(1) if match else text


def _unique(values: Iterable[Any]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        text = str(value).strip() if value is not None else ""
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def format_detail(result: FetchResult, options: WeatherOptions, days: int) -> list[str]:
    data = result.data or {}
    label = _as_text(data.get("city") or data.get("district"), result.spec.label)
    location = " / ".join(
        _unique([data.get("province"), data.get("city"), data.get("district")])
    ) or "位置未返回"

    headline = f"[{label}]"
    if data.get("weather"):
        headline += f" {data['weather']}"
    if data.get("temperature") is not None:
        headline += f" {_fmt_temp(data['temperature'])}"
    lines = [headline, f"  位置：{location}"]

    details: list[str] = []
    if data.get("feels_like") is not None:
        details.append(f"体感 {_fmt_temp(data['feels_like'])}")
    if data.get("humidity") is not None:
        details.append(f"湿度 {_as_text(data['humidity'])}%")
    wind = " ".join(
        _unique([data.get("wind_direction"), data.get("wind_power")])
    )
    if wind:
        details.append(f"风：{wind}")
    if details:
        lines.append("  " + " · ".join(details))

    extended: list[str] = []
    if data.get("visibility") is not None:
        extended.append(f"能见度 {_as_text(data['visibility'])} km")
    if data.get("pressure") is not None:
        extended.append(f"气压 {_as_text(data['pressure'])} hPa")
    if data.get("uv") is not None:
        extended.append(f"紫外线 {_as_text(data['uv'])}")
    if data.get("precipitation") is not None:
        extended.append(f"降水量 {_as_text(data['precipitation'])} mm")
    if data.get("cloud") is not None:
        extended.append(f"云量 {_as_text(data['cloud'])}%")
    if extended:
        lines.append("  " + " · ".join(extended))

    if data.get("aqi") is not None:
        air = f"AQI {_as_text(data['aqi'])}"
        if data.get("aqi_category"):
            air += f"（{data['aqi_category']}"
            if data.get("aqi_primary"):
                air += f"，首要 {data['aqi_primary']}"
            air += "）"
        if data.get("aqi_level") is not None:
            air += f" 等级 {_as_text(data['aqi_level'])}"
        lines.append(f"  空气：{air}")

    pollutants = data.get("air_pollutants")
    if isinstance(pollutants, dict) and pollutants:
        parts = [
            f"{name} {_as_text(value)}"
            for name, value in pollutants.items()
            if value is not None
        ]
        if parts:
            lines.append("  污染物：" + " · ".join(parts))

    if data.get("report_time"):
        lines.append(f"  更新：{data['report_time']}")

    alerts = data.get("alerts")
    if isinstance(alerts, list) and alerts:
        lines.append(f"  预警：{len(alerts)} 条")
        for alert in alerts[:5]:
            if not isinstance(alert, dict):
                continue
            title = _as_text(alert.get("title"), "未命名预警")
            level = _as_text(alert.get("level"), "")
            suffix = f" [{level}]" if level else ""
            lines.append(f"    - {title}{suffix}")
            meta = " · ".join(
                _unique([alert.get("publish_time"), alert.get("publisher")])
            )
            if meta:
                lines.append(f"      {meta}")
            if alert.get("text"):
                lines.append(f"      {_truncate(str(alert['text']), 220)}")
            guidance = alert.get("guidance")
            if isinstance(guidance, list):
                for item in guidance[:3]:
                    lines.append(f"      指引：{_truncate(str(item), 180)}")
        if len(alerts) > 5:
            lines.append(f"    … 另有 {len(alerts) - 5} 条预警未展开")

    if options.forecast:
        forecast = data.get("forecast")
        lines.append(f"  {days} 日预报")
        if isinstance(forecast, list) and forecast:
            rows: list[list[str]] = []
            for item in forecast[:days]:
                if not isinstance(item, dict):
                    continue
                sunrise = _as_text(item.get("sunrise"), "")
                sunset = _as_text(item.get("sunset"), "")
                sun = "/".join(part for part in (sunrise, sunset) if part) or "-"
                rows.append(
                    [
                        _as_text(item.get("date"), "-"),
                        _as_text(item.get("week"), "-"),
                        _fmt_weather(item.get("weather_day"), item.get("weather_night")),
                        _fmt_pair(item.get("temp_max"), item.get("temp_min")),
                        _as_text(item.get("precip"), "-"),
                        sun,
                    ]
                )
            if rows:
                for line in render_table(
                    ["日期", "星期", "天气(昼/夜)", "最高/最低", "降水", "日出/日落"],
                    rows,
                ):
                    lines.append("  " + line)
            else:
                lines.append("  forecast 字段中没有可用条目。")
        else:
            lines.append("  接口未返回 forecast 字段（文档未保证一定返回）。")

    if options.hourly:
        hourly = data.get("hourly_forecast")
        lines.append("  逐小时预报")
        if isinstance(hourly, list) and hourly:
            rows = []
            for item in hourly:
                if not isinstance(item, dict):
                    continue
                rows.append(
                    [
                        _short_time(item.get("time")),
                        _fmt_temp(item.get("temperature")),
                        _as_text(item.get("weather")),
                        _as_text(item.get("wind_scale") or item.get("wind_speed"), "-"),
                        _as_text(item.get("humidity"), "-"),
                        _as_text(item.get("precip"), "-"),
                        _as_text(item.get("pop"), "-"),
                    ]
                )
            for line in render_table(
                ["时间", "温度", "天气", "风力/风速", "湿度", "降水", "概率"],
                rows,
            ):
                lines.append("  " + line)
        else:
            lines.append("  接口未返回 hourly_forecast 字段。")

    if options.minutely:
        minutely = data.get("minutely_precip")
        lines.append("  分钟级降水")
        if isinstance(minutely, dict):
            summary = _as_text(minutely.get("summary"), "未返回摘要")
            granularity = _as_text(minutely.get("granularity_minutes"), "?")
            lines.append(f"  {summary}（间隔 {granularity} 分钟）")
            points = minutely.get("data")
            if isinstance(points, list) and points:
                for item in points[:12]:
                    if isinstance(item, dict):
                        lines.append(
                            f"    {_short_time(item.get('time'))}  "
                            f"{_as_text(item.get('precip'))} mm  "
                            f"{_as_text(item.get('type'), '-')}"
                        )
                if len(points) > 12:
                    lines.append(f"    … 共 {len(points)} 个数据点，仅显示前 12 个")
        else:
            lines.append("  接口未返回 minutely_precip 字段。")

    if options.indices:
        indices = data.get("life_indices")
        lines.append("  生活指数")
        if isinstance(indices, dict) and indices:
            for key, item in indices.items():
                label = INDEX_LABELS.get(key, key)
                if not isinstance(item, dict):
                    lines.append(f"    {label}：{_as_text(item)}")
                    continue
                level = _as_text(item.get("level"), "-")
                brief = _as_text(item.get("brief"), "")
                advice = _as_text(item.get("advice"), "")
                text = f"    {label}：{level}"
                if brief and brief != "未返回":
                    text += f"（{brief}）"
                if advice and advice != "未返回":
                    text += f" {advice}"
                lines.append(text)
        else:
            lines.append("  接口未返回 life_indices 字段。")

    return lines


def format_current_comparison(results: Sequence[FetchResult]) -> list[str]:
    rows: list[list[str]] = []
    for result in results:
        if not result.ok:
            continue
        data = result.data or {}
        label = _as_text(data.get("city") or data.get("district"), result.spec.label)
        rows.append(
            [
                label,
                _as_text(data.get("weather")),
                _fmt_temp(data.get("temperature")),
                _fmt_pair(data.get("temp_max"), data.get("temp_min")),
                _as_text(data.get("humidity"), "-"),
            ]
        )
    if not rows:
        return []
    return render_table(["城市", "天气", "当前温度", "最高/最低", "湿度"], rows)


def format_forecast_comparison(
    results: Sequence[FetchResult], days: int
) -> list[str]:
    successful: list[tuple[str, list[dict[str, Any]]]] = []
    for result in results:
        if not result.ok:
            continue
        data = result.data or {}
        forecast = data.get("forecast")
        if not isinstance(forecast, list):
            continue
        entries = [item for item in forecast if isinstance(item, dict)]
        if not entries:
            continue
        label = _as_text(data.get("city") or data.get("district"), result.spec.label)
        successful.append((label, entries))
    if not successful:
        return []

    dates: list[str] = []
    for _, entries in successful:
        for item in entries:
            date = _as_text(item.get("date"), "")
            if date and date not in dates:
                dates.append(date)
    dates = dates[:days]
    if not dates:
        return []

    headers = ["日期"] + [label for label, _ in successful]
    rows: list[list[str]] = []
    for date in dates:
        row = [date]
        for _, entries in successful:
            match = next(
                (item for item in entries if _as_text(item.get("date"), "") == date),
                None,
            )
            if match is None:
                row.append("-")
            else:
                row.append(
                    f"{_fmt_weather(match.get('weather_day'), match.get('weather_night'))} "
                    f"{_fmt_pair(match.get('temp_max'), match.get('temp_min'))}"
                )
        rows.append(row)
    return render_table(headers, rows)


def result_to_json(result: FetchResult) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "input": result.spec.raw,
        "via": result.via,
        "ok": result.ok,
    }
    if result.ok:
        payload["data"] = result.data
    else:
        error = result.error
        detail: dict[str, Any] = {
            "type": type(error).__name__ if error else "UnknownError",
            "message": error.user_message() if error else "未知错误",
        }
        if isinstance(error, ApiError):
            detail.update({"status": error.status, "code": error.code})
        payload["error"] = detail
    return payload


def results_to_json(
    results: Sequence[FetchResult], options: WeatherOptions, days: int
) -> dict[str, Any]:
    return {
        "endpoint": API_ENDPOINT,
        "generated_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "lang": options.lang,
        "days": days,
        "flags": dataclasses.asdict(options),
        "results": [result_to_json(result) for result in results],
    }


def format_human(
    results: Sequence[FetchResult], options: WeatherOptions, days: int
) -> str:
    now = _dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    lines = [f"UAPI 天气 · {now} · lang={options.lang}"]
    for position, result in enumerate(results):
        if position:
            lines.append("")
        if result.ok:
            lines.extend(format_detail(result, options, days))
        else:
            lines.append(
                f"[{result.spec.label}] 查询失败："
                f"{result.error.user_message() if result.error else '未知错误'}"
            )

    if len(results) > 1:
        lines.extend(["", "城市对比（当前）"])
        current = format_current_comparison(results)
        lines.extend(current or ["  没有可对比的成功结果。"])
        if options.forecast:
            lines.extend(["", f"{days} 日对比（天气 最高/最低）"])
            forecast = format_forecast_comparison(results, days)
            lines.extend(forecast or ["  没有可对比的多日预报数据。"])
        failed = sum(1 for result in results if not result.ok)
        if failed:
            lines.append(f"  注：{failed} 个城市查询失败，未计入对比。")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 交互式选城、汇总与多城温度混合图
# ---------------------------------------------------------------------------


CHART_SYMBOLS = "123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def split_city_input(text: str) -> list[str]:
    """按逗号/分号拆分；无分隔符时，纯中文或 6 位 adcode 也支持空格拆分。"""
    value = text.strip()
    if not value:
        return []
    parts = [part.strip() for part in re.split(r"[,，;；]+", value) if part.strip()]
    if len(parts) == 1 and not re.search(r"[,，;；]", value):
        whitespace = value.split()
        if len(whitespace) > 1 and all(
            re.fullmatch("[\u4e00-\u9fff]+", part) or re.fullmatch(r"\d{6}", part)
            for part in whitespace
        ):
            return whitespace
    return parts


def describe_location(spec: LocationSpec, index: CityIndex) -> str:
    if spec.adcode:
        return f"直接使用 adcode {spec.adcode}"
    if not spec.city:
        return "不传城市，按客户端 IP 自动定位"
    match = index.match(spec.city)
    if match and match.adcode:
        return (
            f"本地匹配到 {match.label}（adcode {match.adcode}，"
            f"相似度 {match.score:.2f}）"
        )
    if match and not match.adcode:
        return (
            "本地有多个候选（"
            + "、".join(match.candidates)
            + "），将把城市名交给接口"
        )
    return "本地暂无匹配，将把城市名交给接口"


def _same_location(left: LocationSpec, right: LocationSpec) -> bool:
    if left.adcode or right.adcode:
        return left.adcode == right.adcode
    return (left.city or "").casefold() == (right.city or "").casefold()


def _confirm_location(
    spec: LocationSpec,
    index: CityIndex,
    ask: Callable[[str], str | None],
    output: Callable[[str], None],
) -> LocationSpec | None:
    while True:
        answer = ask(
            f"  {spec.raw} → {describe_location(spec, index)}\n"
            "  确认？[Y/n/r=重输] "
        )
        if answer is None:
            return None
        choice = answer.strip().lower()
        if choice in {"", "y", "yes", "是"}:
            return spec
        if choice in {"n", "no", "否"}:
            output("  已跳过。")
            return None
        if choice in {"r", "retry", "重输"}:
            while True:
                replacement = ask("  重新输入城市：")
                if replacement is None:
                    return None
                try:
                    spec = parse_location(replacement)
                    break
                except ConfigError as exc:
                    output(f"  ! {exc}")
            continue
        output("  请输入 y（确认）、n（跳过）或 r（重输）。")


def interactive_collect(
    index: CityIndex,
    *,
    input_func: Callable[[str], str] = input,
    output_func: Callable[[str], None] = print,
) -> list[LocationSpec] | None:
    """交互式收集城市，逐个确认；返回 None 表示取消。"""

    def ask(prompt: str) -> str | None:
        try:
            return input_func(prompt)
        except EOFError:
            return None

    output_func("UAPI 多城市天气 · 交互式")
    output_func(
        "输入城市名或 6 位 adcode；多个用逗号分隔；直接回车=IP 定位；q=取消。"
    )
    specs: list[LocationSpec] = []

    while True:
        raw = ask("城市> ")
        if raw is None:
            output_func("输入结束，已取消。")
            return None
        raw = raw.strip()
        if raw.lower() in {"q", "quit", "exit"}:
            output_func("已取消。")
            return None

        candidates: list[LocationSpec] = []
        if not raw:
            candidates.append(LocationSpec("自动定位"))
        else:
            for token in split_city_input(raw):
                try:
                    candidates.append(parse_location(token))
                except ConfigError as exc:
                    output_func(f"  ! {exc}")

        for spec in candidates:
            confirmed = _confirm_location(spec, index, ask, output_func)
            if confirmed is None:
                continue
            if any(_same_location(confirmed, item) for item in specs):
                output_func("  已在待查询列表中，跳过。")
                continue
            specs.append(confirmed)
            output_func(f"  ✓ 已加入：{confirmed.label}")

        if not specs:
            continue

        more = ask("继续添加城市？[y/N] ")
        if more is None or more.strip().lower() not in {"y", "yes", "是"}:
            break

    output_func("")
    output_func("待查询城市：")
    for position, spec in enumerate(specs, 1):
        output_func(f"  {position}. {spec.raw} → {spec.label}")

    final = ask("开始查询？[Y/n] ")
    if final is None:
        return None
    if final.strip().lower() in {"n", "no", "否"}:
        output_func("已取消。")
        return None
    return specs


def _forecast_series(
    result: FetchResult, days: int
) -> list[tuple[str, float, float]]:
    data = result.data or {}
    forecast = data.get("forecast")
    if not isinstance(forecast, list):
        return []
    series: list[tuple[str, float, float]] = []
    for item in forecast[:days]:
        if not isinstance(item, dict):
            continue
        high = _to_float(item.get("temp_max"))
        low = _to_float(item.get("temp_min"))
        if high is None and low is None:
            continue
        if high is None:
            high = low
        if low is None:
            low = high
        if high is None or low is None:
            continue
        if high < low:
            high, low = low, high
        date = _as_text(item.get("date"), "")
        series.append((date, low, high))
    return series


def format_multi_city_chart(
    results: Sequence[FetchResult], days: int, *, height: int = 10
) -> list[str]:
    """共享刻度的多城温度区间图；不依赖第三方绘图库。"""
    cities: list[tuple[str, list[tuple[str, float, float]]]] = []
    for result in results:
        if not result.ok:
            continue
        series = _forecast_series(result, days)
        if not series:
            continue
        data = result.data or {}
        label = _as_text(data.get("city") or data.get("district"), result.spec.label)
        cities.append((label, series))
    if len(cities) < 2:
        return []

    omitted = max(0, len(cities) - len(CHART_SYMBOLS))
    cities = cities[: len(CHART_SYMBOLS)]

    dates: list[str] = []
    for _, series in cities:
        for date, _, _ in series:
            if date and date not in dates:
                dates.append(date)
    dates = dates[:days]
    if not dates:
        return []

    values = [value for _, series in cities for _, low, high in series for value in (low, high)]
    min_value = math.floor(min(values))
    max_value = math.ceil(max(values))
    if max_value <= min_value:
        max_value = min_value + 1

    chart_height = max(6, min(height, 14))
    group_width = max(len(cities) + 2, 7)
    axis_width = 8
    width = len(dates) * group_width
    canvas = [[" "] * width for _ in range(chart_height)]

    def row_for(temperature: float) -> int:
        fraction = (max_value - temperature) / (max_value - min_value)
        return int(round(fraction * (chart_height - 1)))

    mapped = [
        (symbol, label, {date: (low, high) for date, low, high in series})
        for symbol, (label, series) in zip(CHART_SYMBOLS, cities)
    ]

    for date_position, date in enumerate(dates):
        start = date_position * group_width
        for city_position, (symbol, _label, by_date) in enumerate(mapped):
            if date not in by_date:
                continue
            low, high = by_date[date]
            high_row = row_for(high)
            low_row = row_for(low)
            if high_row > low_row:
                high_row, low_row = low_row, high_row
            x = start + city_position
            for row in range(high_row, low_row + 1):
                canvas[row][x] = "│"
            canvas[high_row][x] = symbol
            if low_row != high_row:
                canvas[low_row][x] = "·"

    lines = [
        f"多城温度混合图（共享刻度，{len(dates)} 天；"
        "数字=城市，│/·=当日最高~最低）"
    ]
    for row in range(chart_height):
        value = max_value - (max_value - min_value) * row / (chart_height - 1)
        lines.append(f"{value:6.1f} ┤" + "".join(canvas[row]).rstrip())

    date_line = " " * axis_width
    for date in dates:
        short = date[5:] if len(date) >= 10 else date
        date_line += pad_display(short, group_width)
    lines.append(date_line.rstrip())

    legend = "  ".join(
        f"{symbol}= {label}"
        for symbol, (label, _series) in zip(CHART_SYMBOLS, cities)
    )
    lines.append("图例：" + legend)
    if omitted:
        lines.append(f"注：另有 {omitted} 个城市未绘制（终端图例上限）。")
    return lines


def format_summary(
    results: Sequence[FetchResult],
    options: WeatherOptions,
    days: int,
    *,
    chart: bool = False,
) -> str:
    now = _dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    lines = [f"查询汇总 · {now} · lang={options.lang}"]

    current = format_current_comparison(results)
    lines.extend(current or ["  没有成功结果。"])

    if options.forecast:
        lines.extend(["", f"{days} 日对比（天气 最高/最低）"])
        forecast = format_forecast_comparison(results, days)
        lines.extend(forecast or ["  没有可对比的多日预报数据。"])

    if chart:
        chart_lines = format_multi_city_chart(results, days)
        if chart_lines:
            lines.extend(["", *chart_lines])

    failures = [result for result in results if not result.ok]
    if failures:
        lines.extend(["", "查询失败："])
        for result in failures:
            lines.append(
                f"  - {result.spec.label}："
                f"{result.error.user_message() if result.error else '未知错误'}"
            )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 本地 Web UI
# ---------------------------------------------------------------------------


WEB_DIR = Path(__file__).resolve().parent / "docs"
STATIC_FILES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/static-api.js": ("static-api.js", "application/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
}
MAX_WEB_BODY = 1024 * 1024


def weather_options_from_payload(raw: Any) -> WeatherOptions:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError("options 必须是 JSON 对象。")
    lang = raw.get("lang", "zh")
    if lang not in ("zh", "en"):
        raise ConfigError("lang 仅支持 zh 或 en。")

    def flag(name: str, default: bool) -> bool:
        value = raw.get(name, default)
        if not isinstance(value, bool):
            raise ConfigError(f"options.{name} 必须是布尔值。")
        return value

    return WeatherOptions(
        lang=lang,
        forecast=flag("forecast", True),
        extended=flag("extended", False),
        hourly=flag("hourly", False),
        minutely=flag("minutely", False),
        indices=flag("indices", False),
    )


HISTORY_LIMIT = 3
HISTORY_VERSION = 1


class QueryHistory:
    """最近三次查询结果的本地缓存；只存查询参数和响应，不存 API Key。"""

    def __init__(self, path: Path, *, max_entries: int = HISTORY_LIMIT) -> None:
        self.path = Path(path)
        self.max_entries = max(1, max_entries)
        self.warnings: list[str] = []
        self._lock = threading.RLock()
        self._entries: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            self.warnings.append(f"无法读取查询历史 {self.path}：{exc}")
            return
        except json.JSONDecodeError as exc:
            self.warnings.append(
                f"查询历史不是有效 JSON（{self.path}）：{exc}；将从空历史开始。"
            )
            return
        if not isinstance(raw, dict):
            self.warnings.append(f"查询历史顶层不是对象：{self.path}")
            return
        entries = raw.get("entries")
        if not isinstance(entries, list):
            self.warnings.append(f"查询历史 entries 字段无效：{self.path}")
            return
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if not isinstance(entry.get("id"), str) or not entry["id"]:
                continue
            if not isinstance(entry.get("locations"), list):
                continue
            self._entries.append(entry)
            if len(self._entries) >= self.max_entries:
                break

    def add(self, entry: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(entry, dict):
            raise ValueError("history entry 必须是对象")
        item = dict(entry)
        entry_id = str(item.get("id") or "").strip()
        if not entry_id:
            raise ValueError("history entry 缺少 id")
        item["id"] = entry_id
        fingerprint = str(item.get("fingerprint") or entry_id)
        item["fingerprint"] = fingerprint
        with self._lock:
            self._entries = [
                item,
                *[
                    existing
                    for existing in self._entries
                    if existing.get("fingerprint") != fingerprint
                    and existing.get("id") != entry_id
                ],
            ][: self.max_entries]
            try:
                self._save_locked()
            except OSError as exc:
                self.warnings.append(f"查询历史写入失败（{self.path}）：{exc}")
        return item

    def summaries(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._summary(entry) for entry in self._entries]

    def get(self, entry_id: str) -> dict[str, Any] | None:
        if not entry_id or len(entry_id) > 200:
            return None
        with self._lock:
            for entry in self._entries:
                if entry.get("id") == entry_id:
                    return entry
        return None

    @staticmethod
    def _summary(entry: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": entry.get("id"),
            "created_at": entry.get("created_at"),
            "locations": entry.get("locations", []),
            "city_labels": entry.get("city_labels", []),
            "days": entry.get("days", 7),
            "options": entry.get("options", {}),
            "ok_count": entry.get("ok_count", 0),
            "failed_count": entry.get("failed_count", 0),
        }

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": HISTORY_VERSION, "entries": self._entries}
        temp = self.path.with_name(
            f"{self.path.name}.tmp-{os.getpid()}-{threading.get_ident()}"
        )
        try:
            temp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            try:
                os.chmod(temp, 0o600)
            except OSError:
                pass
            os.replace(temp, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        finally:
            if temp.exists():
                try:
                    temp.unlink()
                except OSError:
                    pass


class WeatherWebApp:
    """Web 进程内状态；API Key 只保存在服务端内存，可选择性落盘。"""

    def __init__(
        self,
        *,
        api_key: str,
        source: str,
        config_path: Path,
        cache_path: Path,
        history_path: Path | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_RETRIES,
        workers: int = 4,
        endpoint: str = API_ENDPOINT,
        cache_enabled: bool = True,
    ) -> None:
        self.config_path = Path(config_path)
        self.cache_path = Path(cache_path)
        self.timeout = timeout
        self.max_retries = max_retries
        self.workers = workers
        self.endpoint = endpoint
        self.history_path = (
            Path(history_path)
            if history_path is not None
            else self.cache_path.with_name("history.json")
        )
        self.index = CityIndex(self.cache_path, enabled=cache_enabled)
        self.history = QueryHistory(self.history_path)
        self._lock = threading.RLock()
        self._api_key = api_key
        self._source = source if api_key else "none"

    def status(self) -> dict[str, Any]:
        with self._lock:
            configured = bool(self._api_key)
            source = self._source if configured else "none"
        return {
            "configured": configured,
            "source": source,
            "config_path": str(self.config_path),
            "cache_path": str(self.cache_path),
            "history_path": str(self.history_path),
            "endpoint": self.endpoint,
        }

    def set_api_key(self, api_key: str, *, save: bool = False) -> dict[str, Any]:
        validated = validate_api_key(api_key)
        if save:
            config = load_config(self.config_path)
            config["api_key"] = validated
            try:
                self._save_config(config)
            except OSError as exc:
                raise ConfigError(f"无法保存配置文件 {self.config_path}：{exc}") from exc
        with self._lock:
            self._api_key = validated
            self._source = "web"
        return self.status()

    def _save_config(self, config: dict[str, Any]) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.config_path.with_name(
            f"{self.config_path.name}.tmp-{os.getpid()}-{threading.get_ident()}"
        )
        try:
            temp.write_text(
                json.dumps(config, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            try:
                os.chmod(temp, 0o600)
            except OSError:
                pass
            os.replace(temp, self.config_path)
            try:
                os.chmod(self.config_path, 0o600)
            except OSError:
                pass
        finally:
            if temp.exists():
                try:
                    temp.unlink()
                except OSError:
                    pass

    def query(
        self,
        locations: Sequence[str],
        options: WeatherOptions,
    ) -> list[FetchResult]:
        if not locations:
            raise ConfigError("请至少提供一个城市。")
        if len(locations) > 10:
            raise ConfigError("一次最多查询 10 个城市。")
        specs = parse_locations(locations)
        with self._lock:
            api_key = self._api_key
        if not api_key:
            raise ConfigError("网页尚未配置 API Key。")
        client = UapiWeatherClient(
            api_key,
            timeout=self.timeout,
            max_retries=self.max_retries,
            endpoint=self.endpoint,
        )
        return run_queries(
            client,
            self.index,
            specs,
            options,
            workers=self.workers,
        )

    def record_query(
        self,
        locations: Sequence[str],
        options: WeatherOptions,
        days: int,
        results: Sequence[FetchResult],
        summary_text: str,
    ) -> str:
        created = _dt.datetime.now().astimezone()
        fingerprint = json.dumps(
            {
                "locations": list(locations),
                "days": days,
                "options": dataclasses.asdict(options),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        digest = hashlib.sha1(fingerprint.encode("utf-8")).hexdigest()[:8]
        entry_id = created.strftime("%Y%m%dT%H%M%S") + "-" + digest
        city_labels: list[str] = []
        for result in results:
            data = result.data or {}
            label = (
                result.spec.city
                or data.get("district")
                or data.get("city")
                or result.spec.label
            )
            text = str(label).strip() if label is not None else ""
            if text and text not in city_labels:
                city_labels.append(text)
        entry = {
            "id": entry_id,
            "fingerprint": fingerprint,
            "created_at": created.isoformat(timespec="seconds"),
            "locations": [str(item) for item in locations],
            "city_labels": city_labels,
            "days": days,
            "options": dataclasses.asdict(options),
            "results": [result_to_json(result) for result in results],
            "summary_text": summary_text,
            "ok_count": sum(1 for result in results if result.ok),
            "failed_count": sum(1 for result in results if not result.ok),
        }
        self.history.add(entry)
        return entry_id

    def history_summaries(self) -> list[dict[str, Any]]:
        return self.history.summaries()

    def history_entry(self, entry_id: str) -> dict[str, Any] | None:
        return self.history.get(entry_id)

    def city_suggestions(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        return [
            {
                "adcode": match.adcode,
                "label": match.label,
                "score": round(match.score, 3),
            }
            for match in self.index.search(query, limit=limit)
        ]


class WeatherHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[BaseHTTPRequestHandler],
        app: WeatherWebApp,
    ) -> None:
        self.app = app
        super().__init__(server_address, handler_class)


class WeatherRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "UAPIWeather/1.0"

    @property
    def app(self) -> WeatherWebApp:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        sys.stderr.write("[web] " + (format % args) + "\n")

    def _send_common_headers(self, *, cache: str = "no-store") -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", cache)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._send_common_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status: int, code: str, message: str) -> None:
        self._send_json(status, {"error": {"code": code, "message": message}})

    def _read_json(self) -> dict[str, Any]:
        if self.headers.get_content_type() != "application/json":
            raise ValueError("请求体必须是 application/json。")
        raw_length = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise ValueError("Content-Length 无效。") from exc
        if length <= 0:
            raise ValueError("请求体为空。")
        if length > MAX_WEB_BODY:
            raise ValueError("请求体过大。")
        body = self.rfile.read(length)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("请求体不是有效 JSON。") from exc
        if not isinstance(payload, dict):
            raise ValueError("请求体顶层必须是 JSON 对象。")
        return payload

    def _serve_static(self, path: str) -> bool:
        item = STATIC_FILES.get(path)
        if item is None:
            return False
        filename, content_type = item
        file_path = WEB_DIR / filename
        try:
            body = file_path.read_bytes()
        except OSError as exc:
            self._send_error_json(500, "STATIC_FILE_ERROR", f"无法读取前端文件：{exc}")
            return True
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self._send_common_headers(cache="no-cache")
        if content_type.startswith("text/html"):
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
                "form-action 'self'; frame-ancestors 'none'",
            )
        self.end_headers()
        self.wfile.write(body)
        return True

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if self._serve_static(parsed.path):
            return
        if parsed.path == "/api/status":
            self._send_json(200, self.app.status())
            return
        if parsed.path == "/api/cities":
            query = parse_qs(parsed.query).get("q", [""])[0]
            self._send_json(
                200,
                {"matches": self.app.city_suggestions(query)},
            )
            return
        if parsed.path == "/api/history":
            self._send_json(200, {"entries": self.app.history_summaries()})
            return
        if parsed.path.startswith("/api/history/"):
            entry_id = unquote(parsed.path[len("/api/history/") :])
            entry = self.app.history_entry(entry_id)
            if entry is None:
                self._send_error_json(404, "HISTORY_NOT_FOUND", "缓存查询不存在。")
            else:
                self._send_json(200, {"entry": entry})
            return
        if parsed.path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._send_error_json(404, "NOT_FOUND", "页面不存在。")

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        try:
            body = self._read_json()
        except ValueError as exc:
            # 请求体可能尚未读取，关闭连接以免残留字节污染 keep-alive。
            self.close_connection = True
            self._send_error_json(400, "INVALID_BODY", str(exc))
            return

        if parsed.path == "/api/config":
            raw_key = body.get("api_key")
            if not isinstance(raw_key, str) or not raw_key.strip():
                self._send_error_json(400, "INVALID_KEY", "请填写 API Key。")
                return
            save = body.get("save", False) is True
            try:
                status = self.app.set_api_key(raw_key, save=save)
            except ConfigError as exc:
                self._send_error_json(400, "INVALID_KEY", str(exc))
                return
            self._send_json(200, {"ok": True, "status": status})
            return

        if parsed.path == "/api/weather":
            locations = body.get("locations")
            if (
                not isinstance(locations, list)
                or not locations
                or not all(isinstance(item, str) and item.strip() for item in locations)
            ):
                self._send_error_json(
                    400, "INVALID_LOCATIONS", "locations 必须是非空城市字符串数组。"
                )
                return
            raw_options = body.get("options", {})
            try:
                options = weather_options_from_payload(raw_options)
            except ConfigError as exc:
                self._send_error_json(400, "INVALID_OPTIONS", str(exc))
                return
            days = body.get("days", 7)
            if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 7:
                self._send_error_json(400, "INVALID_DAYS", "days 必须是 1-7 的整数。")
                return
            try:
                results = self.app.query(locations, options)
            except ConfigError as exc:
                self._send_error_json(400, "QUERY_ERROR", str(exc))
                return
            except Exception as exc:
                self._send_error_json(
                    500,
                    "INTERNAL_ERROR",
                    f"查询失败（{type(exc).__name__}）：{exc}",
                )
                return
            summary_text = format_summary(results, options, days, chart=False)
            history_id = self.app.record_query(
                locations, options, days, results, summary_text
            )
            self._send_json(
                200,
                {
                    "generated_at": _dt.datetime.now()
                    .astimezone()
                    .isoformat(timespec="seconds"),
                    "days": days,
                    "options": dataclasses.asdict(options),
                    "results": [result_to_json(result) for result in results],
                    "summary_text": summary_text,
                    "history_id": history_id,
                },
            )
            return

        self._send_error_json(404, "NOT_FOUND", "接口不存在。")


def run_web_server(
    *,
    host: str,
    port: int,
    open_browser: bool,
    config_path: Path,
    cache_path: Path,
    timeout: float,
    max_retries: int,
    workers: int,
    config: dict[str, Any],
    cache_enabled: bool = True,
) -> int:
    api_key, source = find_api_key(config)
    if api_key:
        try:
            api_key = validate_api_key(api_key)
        except ConfigError as exc:
            print(f"提示：{exc} 请启动后在网页中重新配置。", file=sys.stderr)
            api_key, source = "", "none"

    app = WeatherWebApp(
        api_key=api_key,
        source=source,
        config_path=config_path,
        cache_path=cache_path,
        timeout=timeout,
        max_retries=max_retries,
        workers=workers,
        cache_enabled=cache_enabled,
    )
    for warning in [*app.index.warnings, *app.history.warnings]:
        print(f"提示：{warning}", file=sys.stderr)

    try:
        server = WeatherHTTPServer((host, port), WeatherRequestHandler, app)
    except OSError as exc:
        raise ConfigError(f"无法监听 {host}:{port}：{exc}") from exc

    actual_port = int(server.server_address[1])
    display_host = "127.0.0.1" if host in ("", "0.0.0.0") else host
    if ":" in display_host and not display_host.startswith("["):
        display_host = f"[{display_host}]"
    url = f"http://{display_host}:{actual_port}/"
    status = app.status()
    print(f"UAPI 多城天气 Web UI: {url}")
    print(
        "API Key: "
        + ("已配置" if status["configured"] else "未配置（可在网页中填写）")
        + f"；来源 {status['source']}"
    )
    print(f"配置文件: {config_path}")
    print("按 Ctrl+C 停止服务。")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止 Web 服务。")
    finally:
        server.server_close()
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class WeatherArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def build_parser() -> argparse.ArgumentParser:
    parser = WeatherArgumentParser(
        prog="uapi_weather.py",
        description=(
            "查询 UAPI 天气接口。直接运行默认启动本地 Web UI；"
            "也支持多城市并行查询、7 日对比和交互式 CLI。"
        ),
    )
    parser.add_argument(
        "locations",
        nargs="*",
        metavar="CITY|ADCODE",
        help=(
            "城市名（北京 / Tokyo）或 6 位 adcode（110000 / adcode:110000）。"
            "可传多个；不传时默认启动 Web UI，CLI 模式下则按 IP 定位。"
        ),
    )
    parser.add_argument("--lang", choices=("zh", "en"), default="zh", help="返回语言，默认 zh")
    parser.add_argument(
        "--current-only",
        action="store_true",
        help="不请求多日预报（默认会请求 forecast=true，展示最多 7 天）",
    )
    parser.add_argument("--days", type=int, default=7, help="最多展示几天预报，1-7，默认 7")
    parser.add_argument("--extended", action="store_true", help="请求扩展气象字段")
    parser.add_argument("--hourly", action="store_true", help="请求并展示 24 小时逐小时预报")
    parser.add_argument("--minutely", action="store_true", help="请求并展示分钟级降水")
    parser.add_argument("--indices", action="store_true", help="请求并展示 18 项生活指数")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    parser.add_argument(
        "--cli",
        action="store_true",
        help="使用命令行模式（默认在未传城市时启动本地 Web UI）",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--interactive",
        action="store_true",
        help="强制交互式输入城市（CLI 模式）",
    )
    mode.add_argument(
        "--no-interactive",
        action="store_true",
        help="禁用交互式输入；无城市时按 IP 定位",
    )
    chart = parser.add_mutually_exclusive_group()
    chart.add_argument(
        "--chart",
        dest="chart",
        action="store_true",
        default=None,
        help="在终端输出多城温度混合图",
    )
    chart.add_argument(
        "--no-chart",
        dest="chart",
        action="store_false",
        default=None,
        help="不输出终端混合图（交互模式默认输出）",
    )
    parser.add_argument(
        "--host", default="127.0.0.1", help="Web 监听地址，默认 127.0.0.1（仅本机）"
    )
    parser.add_argument("--port", type=int, default=8765, help="Web 端口，默认 8765")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="启动 Web 服务后不自动打开浏览器",
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="单次请求超时秒数，默认 20")
    parser.add_argument("--retries", type=int, default=DEFAULT_RETRIES, help="429/5xx/网络错误重试次数，默认 2")
    parser.add_argument("--workers", type=int, default=4, help="多城市并发数，默认 4")
    parser.add_argument("--cache-file", type=Path, help="城市 adcode 缓存路径")
    parser.add_argument("--no-cache", action="store_true", help="禁用本地城市缓存")
    parser.add_argument("--config", type=Path, help="配置文件路径（默认 ~/.uapi-weather/config.json）")
    parser.add_argument("--verbose", action="store_true", help="在 stderr 输出解析/匹配细节")
    parser.add_argument("--version", action="version", version="uapi-weather 1.0.0")
    return parser


def _validate_cli(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if not 1 <= args.days <= 7:
        parser.error("--days 必须在 1 到 7 之间")
    if args.timeout <= 0:
        parser.error("--timeout 必须大于 0")
    if args.retries < 0:
        parser.error("--retries 不能为负数")
    if not 1 <= args.workers <= 16:
        parser.error("--workers 必须在 1 到 16 之间")
    if not 0 <= args.port <= 65535:
        parser.error("--port 必须在 0 到 65535 之间")
    if not args.host.strip():
        parser.error("--host 不能为空")


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _validate_cli(parser, args)

    try:
        config_path = (args.config or default_config_path()).expanduser()
        config = load_config(config_path, required=args.config is not None)
        cache_path = (args.cache_file or default_cache_path()).expanduser()

        # 不传城市、也不要求 JSON/CLI 时，默认启动本地 Web UI。
        web_mode = (
            not args.cli
            and not args.locations
            and not args.json
            and not args.interactive
            and not args.no_interactive
        )
        if web_mode:
            return run_web_server(
                host=args.host,
                port=args.port,
                open_browser=not args.no_browser,
                config_path=config_path,
                cache_path=cache_path,
                timeout=args.timeout,
                max_retries=args.retries,
                workers=args.workers,
                config=config,
                cache_enabled=not args.no_cache,
            )

        api_key = resolve_api_key(config)
        index = CityIndex(cache_path, enabled=not args.no_cache)
        interactive = args.interactive or (
            not args.locations
            and not args.json
            and not args.no_interactive
            and sys.stdin.isatty()
        )
        if interactive:
            specs = interactive_collect(index)
            if specs is None:
                return 0
        else:
            specs = parse_locations(args.locations)

        options = WeatherOptions(
            lang=args.lang,
            forecast=not args.current_only,
            extended=args.extended,
            hourly=args.hourly,
            minutely=args.minutely,
            indices=args.indices,
        )
        client = UapiWeatherClient(
            api_key,
            timeout=args.timeout,
            max_retries=args.retries,
        )
        results = run_queries(
            client,
            index,
            specs,
            options,
            workers=args.workers,
        )
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr)
        return 1

    for warning in index.warnings:
        print(f"提示：{warning}", file=sys.stderr)
    if args.verbose:
        for result in results:
            print(f"[解析] {result.spec.raw} -> {result.via}", file=sys.stderr)

    show_chart = args.chart if args.chart is not None else interactive
    if args.json:
        print(
            json.dumps(
                results_to_json(results, options, args.days),
                ensure_ascii=False,
                indent=2,
            )
        )
    elif interactive:
        print(format_summary(results, options, args.days, chart=show_chart))
    else:
        output = format_human(results, options, args.days)
        if show_chart:
            chart_lines = format_multi_city_chart(results, args.days)
            if chart_lines:
                output += "\n\n" + "\n".join(chart_lines)
        print(output)

    successes = sum(1 for result in results if result.ok)
    if successes == len(results):
        return 0
    if successes == 0:
        return 3
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
