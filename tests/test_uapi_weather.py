# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import contextlib
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Iterator
from unittest import mock
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlparse
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import uapi_weather as uw  # noqa: E402


SAMPLE_WEATHER: dict[str, Any] = {
    "province": "北京市",
    "city": "北京",
    "district": "海淀区",
    "adcode": "110000",
    "weather": "晴",
    "weather_icon": "100",
    "temperature": 18.3,
    "wind_direction": "西南风",
    "wind_power": "微风",
    "humidity": 20,
    "report_time": "2026-02-19 15:25:58",
    "temp_max": 14,
    "temp_min": -1,
    "forecast": [
        {
            "date": "2026-02-19",
            "week": "星期四",
            "temp_max": 14,
            "temp_min": -1,
            "weather_day": "晴",
            "weather_night": "晴",
            "precip": 0,
            "sunrise": "06:52",
            "sunset": "17:56",
        },
        {
            "date": "2026-02-20",
            "week": "星期五",
            "temp_max": 12,
            "temp_min": -3,
            "weather_day": "多云",
            "weather_night": "阴",
            "precip": 0.2,
            "sunrise": "06:51",
            "sunset": "17:57",
        },
    ],
}


class RecordingHandler(http.server.BaseHTTPRequestHandler):
    responses: list[tuple[int, Any, dict[str, str]]] = []
    requests: list[dict[str, Any]] = []

    def do_GET(self) -> None:  # noqa: N802
        type(self).requests.append(
            {"path": self.path, "headers": dict(self.headers.items())}
        )
        if type(self).responses:
            status, body, headers = type(self).responses.pop(0)
        else:
            status, body, headers = 500, {"code": "NO_MOCK", "message": "no mock"}, {}
        if isinstance(body, (dict, list)):
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, bytes):
            payload = body
        else:
            payload = str(body).encode("utf-8")
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


@contextlib.contextmanager
def mock_server(
    responses: list[tuple[int, Any, dict[str, str]]],
) -> Iterator[tuple[str, type[RecordingHandler]]]:
    RecordingHandler.responses = list(responses)
    RecordingHandler.requests = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RecordingHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        endpoint = f"http://127.0.0.1:{server.server_address[1]}/api/v1/misc/weather"
        yield endpoint, RecordingHandler
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


class QuietWeatherHandler(uw.WeatherRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


@contextlib.contextmanager
def web_server(app: uw.WeatherWebApp) -> Iterator[str]:
    server = uw.WeatherHTTPServer(("127.0.0.1", 0), QuietWeatherHandler, app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def http_json(
    url: str, *, method: str = "GET", payload: dict[str, Any] | None = None
) -> tuple[int, dict[str, Any]]:
    data = (
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if payload is not None
        else None
    )
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = Request(url, data=data, method=method, headers=headers)
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8")
        return exc.code, json.loads(body)


def http_text(url: str) -> tuple[int, str]:
    request = Request(url)
    opener = build_opener(ProxyHandler({}))
    with opener.open(request, timeout=5) as response:
        return response.status, response.read().decode("utf-8")


def make_client(endpoint: str, **kwargs: Any) -> uw.UapiWeatherClient:
    opener = build_opener(ProxyHandler({})).open
    defaults: dict[str, Any] = {
        "timeout": 5,
        "max_retries": 0,
        "backoff": 0,
        "opener": opener,
        "sleep": lambda _seconds: None,
    }
    defaults.update(kwargs)
    return uw.UapiWeatherClient("uapi-test-key", endpoint=endpoint, **defaults)


class UrlTests(unittest.TestCase):
    def test_documented_endpoint_and_flags(self) -> None:
        options = uw.WeatherOptions(
            lang="en", forecast=True, extended=True, hourly=True, minutely=True, indices=True
        )
        url = uw.build_weather_url(city="北京", adcode=None, options=options)
        self.assertTrue(url.startswith(uw.API_ENDPOINT + "?"))
        query = parse_qs(urlparse(url).query)
        self.assertEqual(query["city"], ["北京"])
        self.assertEqual(query["lang"], ["en"])
        for flag in ("forecast", "extended", "hourly", "minutely", "indices"):
            self.assertEqual(query[flag], ["true"])
        self.assertNotIn("days", query)

    def test_adcode_takes_precedence(self) -> None:
        url = uw.build_weather_url(
            city="北京", adcode="310000", options=uw.WeatherOptions(forecast=False)
        )
        query = parse_qs(urlparse(url).query)
        self.assertEqual(query["adcode"], ["310000"])
        self.assertNotIn("city", query)
        self.assertNotIn("forecast", query)


class ClientTests(unittest.TestCase):
    def test_auth_header_query_and_success(self) -> None:
        with mock_server([(200, SAMPLE_WEATHER, {})]) as (endpoint, handler):
            client = make_client(endpoint)
            data = client.fetch(
                city="北京",
                options=uw.WeatherOptions(lang="zh", forecast=True),
            )
            self.assertEqual(data["city"], "北京")
            self.assertEqual(len(handler.requests), 1)
            request = handler.requests[0]
            self.assertEqual(request["headers"]["Authorization"], "Bearer uapi-test-key")
            query = parse_qs(urlparse(request["path"]).query)
            self.assertEqual(query["city"], ["北京"])
            self.assertEqual(query["forecast"], ["true"])
            self.assertEqual(query["lang"], ["zh"])

    def test_auto_ip_omits_location(self) -> None:
        with mock_server([(200, SAMPLE_WEATHER, {})]) as (endpoint, handler):
            make_client(endpoint).fetch(options=uw.WeatherOptions(forecast=False))
            query = parse_qs(urlparse(handler.requests[0]["path"]).query)
            self.assertNotIn("city", query)
            self.assertNotIn("adcode", query)
            self.assertEqual(query["lang"], ["zh"])

    def test_documented_404_is_not_retried(self) -> None:
        body = {"code": "NOT_FOUND", "message": "未找到该城市的天气数据"}
        with mock_server([(404, body, {})]) as (endpoint, handler):
            client = make_client(endpoint, max_retries=2)
            with self.assertRaises(uw.ApiError) as caught:
                client.fetch(city="不存在", options=uw.WeatherOptions())
            self.assertEqual(caught.exception.status, 404)
            self.assertEqual(caught.exception.code, "NOT_FOUND")
            self.assertIn("未找到该城市", str(caught.exception))
            self.assertEqual(len(handler.requests), 1)

    def test_429_retries_then_succeeds(self) -> None:
        with mock_server(
            [
                (429, {"code": "RATE_LIMITED", "message": "too many"}, {"Retry-After": "0"}),
                (200, SAMPLE_WEATHER, {}),
            ]
        ) as (endpoint, handler):
            client = make_client(endpoint, max_retries=1)
            data = client.fetch(city="北京", options=uw.WeatherOptions())
            self.assertEqual(data["city"], "北京")
            self.assertEqual(len(handler.requests), 2)

    def test_503_exhausts_retries(self) -> None:
        body = {"code": "SERVICE_UNAVAILABLE", "message": "天气服务暂时不可用"}
        with mock_server(
            [(503, body, {}), (503, body, {}), (503, body, {})]
        ) as (endpoint, handler):
            client = make_client(endpoint, max_retries=1)
            with self.assertRaises(uw.ApiError) as caught:
                client.fetch(city="北京", options=uw.WeatherOptions())
            self.assertEqual(caught.exception.status, 503)
            self.assertEqual(caught.exception.code, "SERVICE_UNAVAILABLE")
            self.assertEqual(len(handler.requests), 2)

    def test_400_documented_error(self) -> None:
        body = {"code": "INVALID_PARAMETER", "message": "参数无效"}
        with mock_server([(400, body, {})]) as (endpoint, handler):
            with self.assertRaises(uw.ApiError) as caught:
                make_client(endpoint).fetch(adcode="110000", options=uw.WeatherOptions())
            self.assertEqual(caught.exception.status, 400)
            self.assertEqual(caught.exception.code, "INVALID_PARAMETER")
            self.assertEqual(len(handler.requests), 1)

    def test_malformed_success_body(self) -> None:
        with mock_server([(200, b"not json", {})]) as (endpoint, _handler):
            with self.assertRaises(uw.ProtocolError):
                make_client(endpoint).fetch(city="北京", options=uw.WeatherOptions())

    def test_non_object_json_is_protocol_error(self) -> None:
        with mock_server([(200, [1, 2, 3], {})]) as (endpoint, _handler):
            with self.assertRaises(uw.ProtocolError):
                make_client(endpoint).fetch(city="北京", options=uw.WeatherOptions())

    def test_network_error_retries(self) -> None:
        calls: list[int] = []

        def failing_opener(_request: Any, timeout: float) -> Any:
            calls.append(1)
            raise URLError("connection refused")

        client = uw.UapiWeatherClient(
            "uapi-test-key",
            max_retries=1,
            backoff=0,
            opener=failing_opener,
            sleep=lambda _seconds: None,
        )
        with self.assertRaises(uw.NetworkError):
            client.fetch(city="北京", options=uw.WeatherOptions())
        self.assertEqual(len(calls), 2)

    def test_timeout_is_network_error(self) -> None:
        def timing_out(_request: Any, timeout: float) -> Any:
            raise TimeoutError("timed out")

        client = uw.UapiWeatherClient(
            "uapi-test-key",
            max_retries=0,
            opener=timing_out,
            sleep=lambda _seconds: None,
        )
        with self.assertRaises(uw.NetworkError):
            client.fetch(city="北京", options=uw.WeatherOptions())

    def test_retry_after_seconds_and_http_date(self) -> None:
        self.assertEqual(uw.parse_retry_after("2.5"), 2.5)
        self.assertIsNotNone(
            uw.parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT")
        )
        self.assertIsNone(uw.parse_retry_after("not-a-date"))


class CityIndexTests(unittest.TestCase):
    def test_seed_fuzzy_match_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "cities.json"
            index = uw.CityIndex(path)
            match = index.match("北京市")
            self.assertIsNotNone(match)
            assert match is not None
            self.assertEqual(match.adcode, "110000")
            self.assertIsNone(index.match("北"))

            self.assertTrue(
                index.remember(
                    "310000",
                    province="上海市",
                    city="上海",
                    district="",
                    alias="魔都",
                )
            )
            reloaded = uw.CityIndex(path)
            match = reloaded.match("魔都")
            self.assertIsNotNone(match)
            assert match is not None
            self.assertEqual(match.adcode, "310000")
            self.assertEqual(reloaded.match("上海").adcode, "310000")

    def test_ambiguous_aliases_fall_back(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            index = uw.CityIndex(Path(temp) / "cities.json")
            index.remember("110105", city="北京", district="朝阳区", alias="朝阳")
            index.remember("220104", city="长春", district="朝阳区", alias="朝阳")
            match = index.match("朝阳")
            self.assertIsNotNone(match)
            assert match is not None
            self.assertIsNone(match.adcode)
            self.assertGreaterEqual(len(match.candidates), 2)

    def test_parent_city_does_not_steal_district_entry(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            index = uw.CityIndex(Path(temp) / "cities.json")
            index.remember(
                "230881",
                province="黑龙江省",
                city="佳木斯市",
                district="同江市",
                alias="前进农场",
            )
            index.remember(
                "230800",
                province="黑龙江省",
                city="佳木斯市",
                district="",
                alias="佳木斯市",
            )
            self.assertEqual(index.match("前进农场").adcode, "230881")
            self.assertEqual(index.match("同江市").adcode, "230881")
            self.assertEqual(index.match("佳木斯市").adcode, "230800")

    def test_invalid_cache_is_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "cities.json"
            path.write_text("{broken", encoding="utf-8")
            with self.assertRaises(uw.ConfigError):
                uw.CityIndex(path)

    def test_no_cache_disables_matching(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            index = uw.CityIndex(Path(temp) / "cities.json", enabled=False)
            self.assertIsNone(index.match("北京"))
            self.assertFalse(index.remember("110000", city="北京"))


class ParsingAndFormattingTests(unittest.TestCase):
    def test_parse_location_variants(self) -> None:
        self.assertEqual(uw.parse_location("110000").adcode, "110000")
        self.assertEqual(uw.parse_location("adcode:310000").adcode, "310000")
        self.assertEqual(uw.parse_location("city:上海").city, "上海")
        self.assertEqual(uw.parse_location("Tokyo").city, "Tokyo")
        with self.assertRaises(uw.ConfigError):
            uw.parse_location("123")

    def test_duplicate_locations_are_removed(self) -> None:
        specs = uw.parse_locations(["北京", "北京市", "北京"])
        self.assertEqual(len(specs), 2)

    def test_detail_contains_forecast_and_comparison(self) -> None:
        first = uw.FetchResult(
            uw.LocationSpec("北京", city="北京"),
            "city 北京",
            data=SAMPLE_WEATHER,
        )
        second_data = dict(SAMPLE_WEATHER)
        second_data.update({"city": "上海", "district": "浦东新区", "temperature": 12})
        second = uw.FetchResult(
            uw.LocationSpec("上海", city="上海"),
            "city 上海",
            data=second_data,
        )
        detail = "\n".join(
            uw.format_detail(first, uw.WeatherOptions(forecast=True), 7)
        )
        self.assertIn("7 日预报", detail)
        self.assertIn("最高/最低", detail)
        self.assertIn("2026-02-19", detail)
        comparison = "\n".join(uw.format_forecast_comparison([first, second], 7))
        self.assertIn("北京", comparison)
        self.assertIn("上海", comparison)

    def test_optional_modules_render(self) -> None:
        rich = dict(SAMPLE_WEATHER)
        rich.update(
            {
                "feels_like": 6,
                "visibility": 11.3,
                "pressure": 1017.5,
                "uv": 2.9,
                "precipitation": 0,
                "cloud": 75,
                "aqi": 56,
                "aqi_level": 2,
                "aqi_category": "良",
                "aqi_primary": "PM10",
                "air_pollutants": {"pm25": 33, "pm10": 69, "o3": 91},
                "alerts": [
                    {
                        "title": "大风蓝色预警",
                        "type": "大风",
                        "level": "蓝色",
                        "text": "请注意防范大风。",
                        "publish_time": "2026-02-19 10:00:00",
                        "publisher": "北京市气象台",
                        "guidance": ["关好门窗。"],
                    }
                ],
                "hourly_forecast": [
                    {
                        "time": "2026-02-19T17:00:00+0900",
                        "temperature": 8,
                        "weather": "晴",
                        "wind_scale": "3级",
                        "humidity": 25,
                        "precip": 0,
                        "pop": 0,
                    }
                ],
                "minutely_precip": {
                    "summary": "未来2小时无降水",
                    "update_time": "2026-02-19T15:30:00+08:00",
                    "granularity_minutes": 2,
                    "data": [
                        {
                            "time": "2026-02-19T15:30:00+08:00",
                            "precip": 0,
                            "type": "rain",
                        }
                    ],
                },
                "life_indices": {
                    "clothing": {
                        "level": "较舒适",
                        "brief": "微凉",
                        "advice": "建议穿薄外套。",
                    },
                    "pollen": {
                        "level": "较低",
                        "brief": "不易发",
                        "advice": "花粉浓度较低。",
                    },
                },
            }
        )
        result = uw.FetchResult(
            uw.LocationSpec("北京", city="北京"),
            "city 北京",
            data=rich,
        )
        options = uw.WeatherOptions(
            forecast=True,
            extended=True,
            hourly=True,
            minutely=True,
            indices=True,
        )
        text = "\n".join(uw.format_detail(result, options, 7))
        for expected in (
            "体感",
            "空气：AQI 56",
            "预警：1 条",
            "逐小时预报",
            "分钟级降水",
            "生活指数",
            "穿衣：较舒适",
            "花粉：较低",
        ):
            self.assertIn(expected, text)

    def test_json_result_does_not_include_key(self) -> None:
        result = uw.FetchResult(
            uw.LocationSpec("北京", city="北京"),
            "city 北京",
            data=SAMPLE_WEATHER,
        )
        payload = uw.results_to_json([result], uw.WeatherOptions(), 7)
        text = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("uapi-test-key", text)
        self.assertEqual(payload["endpoint"], uw.API_ENDPOINT)
        self.assertTrue(payload["results"][0]["ok"])

    def test_error_result_json_shape(self) -> None:
        error = uw.ApiError(404, "NOT_FOUND", "未找到该城市的天气数据")
        result = uw.FetchResult(
            uw.LocationSpec("不存在", city="不存在"),
            "city 不存在",
            error=error,
        )
        payload = uw.result_to_json(result)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["status"], 404)
        self.assertEqual(payload["error"]["code"], "NOT_FOUND")


class KeySourceTests(unittest.TestCase):
    def test_environment_wins_over_script_and_config(self) -> None:
        with mock.patch.dict(
            os.environ, {"UAPI_API_KEY": "uapi-env", "UAPI_KEY": ""}, clear=False
        ):
            key, source = uw.find_api_key(
                {"api_key": "uapi-config"}, "uapi-script"
            )
        self.assertEqual(key, "uapi-env")
        self.assertEqual(source, "environment")

    def test_script_line_wins_over_config(self) -> None:
        with mock.patch.dict(
            os.environ, {"UAPI_API_KEY": "", "UAPI_KEY": ""}, clear=False
        ):
            key, source = uw.find_api_key(
                {"api_key": "uapi-config"}, "uapi-script"
            )
        self.assertEqual(key, "uapi-script")
        self.assertEqual(source, "script")

    def test_config_is_last_fallback(self) -> None:
        with mock.patch.dict(
            os.environ, {"UAPI_API_KEY": "", "UAPI_KEY": ""}, clear=False
        ):
            key, source = uw.find_api_key({"api_key": "uapi-config"}, "")
        self.assertEqual(key, "uapi-config")
        self.assertEqual(source, "config")

    def test_invalid_key_is_rejected(self) -> None:
        with self.assertRaises(uw.ConfigError):
            uw.validate_api_key("not-a-uapi-key")


class CitySearchTests(unittest.TestCase):
    def test_search_returns_ranked_suggestions(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            index = uw.CityIndex(Path(temp) / "cities.json")
            matches = index.search("北京市")
            self.assertTrue(matches)
            self.assertEqual(matches[0].adcode, "110000")
            self.assertEqual(index.search(""), [])


class InteractiveTests(unittest.TestCase):
    def test_confirmation_flow(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            index = uw.CityIndex(Path(temp) / "cities.json")
            answers = iter(["北京, 上海", "y", "y", "n", "y"])
            prompts: list[str] = []
            outputs: list[str] = []

            def fake_input(prompt: str) -> str:
                prompts.append(prompt)
                return next(answers)

            result = uw.interactive_collect(
                index, input_func=fake_input, output_func=outputs.append
            )
            self.assertIsNotNone(result)
            assert result is not None
            self.assertEqual([item.city for item in result], ["北京", "上海"])
            self.assertTrue(any("确认？" in prompt for prompt in prompts))
            self.assertTrue(any("开始查询？" in prompt for prompt in prompts))
            self.assertTrue(any("本地匹配" in prompt for prompt in prompts))

    def test_eof_cancels(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            index = uw.CityIndex(Path(temp) / "cities.json")

            def eof(_prompt: str) -> str:
                raise EOFError

            self.assertIsNone(
                uw.interactive_collect(
                    index, input_func=eof, output_func=lambda _line: None
                )
            )

    def test_split_city_input(self) -> None:
        self.assertEqual(uw.split_city_input("北京 上海"), ["北京", "上海"])
        self.assertEqual(
            uw.split_city_input("New York, Tokyo"), ["New York", "Tokyo"]
        )
        self.assertEqual(uw.split_city_input("110000，310000"), ["110000", "310000"])
        self.assertEqual(uw.split_city_input("北京市"), ["北京市"])


class TerminalChartTests(unittest.TestCase):
    def _results(self) -> list[uw.FetchResult]:
        first = uw.FetchResult(
            uw.LocationSpec("北京", city="北京"),
            "city 北京",
            data=SAMPLE_WEATHER,
        )
        second_data = dict(SAMPLE_WEATHER)
        second_data.update(
            {
                "city": "上海",
                "district": "浦东新区",
                "temperature": 12.0,
                "forecast": [
                    {
                        "date": "2026-02-19",
                        "week": "星期四",
                        "temp_max": 12,
                        "temp_min": 3,
                        "weather_day": "多云",
                        "weather_night": "阴",
                    },
                    {
                        "date": "2026-02-20",
                        "week": "星期五",
                        "temp_max": 10,
                        "temp_min": 2,
                        "weather_day": "小雨",
                        "weather_night": "小雨",
                    },
                ],
            }
        )
        second = uw.FetchResult(
            uw.LocationSpec("上海", city="上海"),
            "city 上海",
            data=second_data,
        )
        return [first, second]

    def test_chart_has_shared_scale_and_legend(self) -> None:
        lines = uw.format_multi_city_chart(self._results(), 7)
        text = "\n".join(lines)
        self.assertIn("多城温度混合图", text)
        self.assertIn("1= 北京", text)
        self.assertIn("2= 上海", text)
        self.assertIn("02-19", text)

    def test_summary_contains_tables_and_chart(self) -> None:
        summary = uw.format_summary(
            self._results(),
            uw.WeatherOptions(forecast=True),
            7,
            chart=True,
        )
        self.assertIn("查询汇总", summary)
        self.assertIn("7 日对比", summary)
        self.assertIn("多城温度混合图", summary)


class QueryHistoryTests(unittest.TestCase):
    def _entry(self, index: int, fingerprint: str | None = None) -> dict[str, Any]:
        return {
            "id": f"id{index}",
            "fingerprint": fingerprint or f"fp{index}",
            "created_at": f"2026-12-10T12:0{index}:00+08:00",
            "locations": ["北京"],
            "city_labels": ["北京"],
            "days": 7,
            "options": {"forecast": True},
            "results": [],
            "summary_text": "summary",
            "ok_count": 1,
            "failed_count": 0,
        }

    def test_keeps_latest_three_and_persists(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "history.json"
            history = uw.QueryHistory(path)
            for index in range(1, 5):
                history.add(self._entry(index))
            summaries = history.summaries()
            self.assertEqual([item["id"] for item in summaries], ["id4", "id3", "id2"])

            reloaded = uw.QueryHistory(path)
            self.assertEqual(
                [item["id"] for item in reloaded.summaries()], ["id4", "id3", "id2"]
            )

    def test_same_fingerprint_replaces_older_entry(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            history = uw.QueryHistory(Path(temp) / "history.json")
            history.add(self._entry(1, "same"))
            history.add(self._entry(2, "same"))
            self.assertEqual(len(history.summaries()), 1)
            self.assertEqual(history.summaries()[0]["id"], "id2")

    def test_entry_detail_is_available(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            history = uw.QueryHistory(Path(temp) / "history.json")
            history.add(self._entry(1))
            self.assertIsNotNone(history.get("id1"))
            self.assertIsNone(history.get("missing"))


class WebTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        root = Path(self._temp.name)
        self.config_path = root / "config.json"
        self.cache_path = root / "cities.json"

    def _app(
        self,
        *,
        api_key: str = "uapi-web-test",
        source: str = "web",
        endpoint: str = uw.API_ENDPOINT,
    ) -> uw.WeatherWebApp:
        return uw.WeatherWebApp(
            api_key=api_key,
            source=source,
            config_path=self.config_path,
            cache_path=self.cache_path,
            endpoint=endpoint,
            timeout=5,
            max_retries=0,
        )

    def test_static_page_and_status(self) -> None:
        app = self._app(api_key="")
        with web_server(app) as base:
            status_code, payload = http_json(base + "/api/status")
            self.assertEqual(status_code, 200)
            self.assertFalse(payload["configured"])
            self.assertNotIn("api_key", payload)
            self.assertNotIn("uapi-", json.dumps(payload))

            status_code, html = http_text(base + "/")
            self.assertEqual(status_code, 200)
            self.assertIn("多城天气", html)
            self.assertIn('href="styles.css"', html)
            self.assertIn('src="static-api.js"', html)
            self.assertIn('src="app.js"', html)

            status_code, script = http_text(base + "/app.js")
            self.assertEqual(status_code, 200)
            self.assertIn("queryWeather", script)

            status_code, adapter = http_text(base + "/static-api.js")
            self.assertEqual(status_code, 200)
            self.assertIn("UAPI_STATIC_MODE", adapter)

    def test_config_endpoint_validates_and_saves(self) -> None:
        app = self._app(api_key="")
        with web_server(app) as base:
            status_code, payload = http_json(
                base + "/api/config",
                method="POST",
                payload={"api_key": "bad-key"},
            )
            self.assertEqual(status_code, 400)
            self.assertEqual(payload["error"]["code"], "INVALID_KEY")

            status_code, payload = http_json(
                base + "/api/config",
                method="POST",
                payload={"api_key": "uapi-web-key", "save": True},
            )
            self.assertEqual(status_code, 200)
            self.assertTrue(payload["status"]["configured"])
            self.assertNotIn("uapi-web-key", json.dumps(payload))
            saved = json.loads(self.config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["api_key"], "uapi-web-key")

    def test_city_suggestions(self) -> None:
        app = self._app()
        with web_server(app) as base:
            status_code, payload = http_json(
                base + "/api/cities?q=" + quote("北京")
            )
            self.assertEqual(status_code, 200)
            self.assertTrue(payload["matches"])
            self.assertEqual(payload["matches"][0]["adcode"], "110000")

    def test_weather_query_through_local_api(self) -> None:
        with mock_server(
            [(200, SAMPLE_WEATHER, {}), (200, SAMPLE_WEATHER, {})]
        ) as (endpoint, handler):
            app = self._app(api_key="uapi-web-test", endpoint=endpoint)
            with web_server(app) as base:
                status_code, payload = http_json(
                    base + "/api/weather",
                    method="POST",
                    payload={
                        "locations": ["北京", "上海"],
                        "days": 7,
                        "options": {"forecast": True},
                    },
                )
                self.assertEqual(status_code, 200)
                self.assertEqual(len(payload["results"]), 2)
                self.assertTrue(all(item["ok"] for item in payload["results"]))
                self.assertIn("查询汇总", payload["summary_text"])
                history_id = payload["history_id"]
                self.assertTrue(history_id)

                status_code, history_payload = http_json(base + "/api/history")
                self.assertEqual(status_code, 200)
                self.assertEqual(len(history_payload["entries"]), 1)
                self.assertEqual(
                    history_payload["entries"][0]["locations"], ["北京", "上海"]
                )
                self.assertEqual(history_payload["entries"][0]["id"], history_id)

                status_code, detail_payload = http_json(
                    base + "/api/history/" + quote(history_id)
                )
                self.assertEqual(status_code, 200)
                self.assertEqual(len(detail_payload["entry"]["results"]), 2)
                self.assertNotIn("uapi-web-test", json.dumps(detail_payload))

                self.assertEqual(len(handler.requests), 2)
                self.assertTrue(
                    all(
                        request["headers"]["Authorization"]
                        == "Bearer uapi-web-test"
                        for request in handler.requests
                    )
                )

    def test_unknown_history_is_404(self) -> None:
        app = self._app()
        with web_server(app) as base:
            status_code, payload = http_json(base + "/api/history/does-not-exist")
            self.assertEqual(status_code, 404)
            self.assertEqual(payload["error"]["code"], "HISTORY_NOT_FOUND")

    def test_weather_query_without_key_is_400(self) -> None:
        app = self._app(api_key="")
        with web_server(app) as base:
            status_code, payload = http_json(
                base + "/api/weather",
                method="POST",
                payload={"locations": ["北京"], "days": 7, "options": {}},
            )
            self.assertEqual(status_code, 400)
            self.assertEqual(payload["error"]["code"], "QUERY_ERROR")

    def test_invalid_days_is_400_before_network(self) -> None:
        app = self._app()
        with web_server(app) as base:
            status_code, payload = http_json(
                base + "/api/weather",
                method="POST",
                payload={"locations": ["北京"], "days": 8, "options": {}},
            )
            self.assertEqual(status_code, 400)
            self.assertEqual(payload["error"]["code"], "INVALID_DAYS")


if __name__ == "__main__":
    unittest.main()

