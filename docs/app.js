// SPDX-License-Identifier: AGPL-3.0-or-later
"use strict";

const state = {
  cities: [],
  results: [],
  latest: null,
  history: []
};

const COLORS = [
  "#1769e0",
  "#e05d2f",
  "#0b8f6a",
  "#9b51e0",
  "#d4a017",
  "#d6336c",
  "#0e8a9e",
  "#6b7a90"
];

const INDEX_LABELS = {
  clothing: "穿衣",
  uv: "紫外线",
  car_wash: "洗车",
  drying: "晾晒",
  air_conditioner: "空调",
  cold_risk: "感冒",
  exercise: "运动",
  comfort: "舒适度",
  travel: "出行",
  fishing: "钓鱼",
  allergy: "过敏",
  sunscreen: "防晒",
  mood: "心情",
  beer: "啤酒",
  umbrella: "雨伞",
  traffic: "交通",
  air_purifier: "空气净化器",
  pollen: "花粉"
};

function byId(id) {
  return document.getElementById(id);
}

function esc(value) {
  const replacements = {
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;"
  };
  return String(value === null || value === undefined ? "" : value).replace(
    /[&<>"']/g,
    function (char) {
      return replacements[char];
    }
  );
}

function text(value, fallback) {
  if (value === null || value === undefined || value === "") {
    return fallback === undefined ? "未返回" : fallback;
  }
  return String(value);
}

function num(value) {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function trimNum(value) {
  const rounded = Math.round(value * 10) / 10;
  return Number.isInteger(rounded) ? String(rounded) : String(rounded);
}

function fmtTemp(value) {
  const parsed = num(value);
  return parsed === null ? "--" : trimNum(parsed) + "°C";
}

function fmtPair(high, low) {
  const h = num(high);
  const l = num(low);
  if (h === null && l === null) {
    return "--";
  }
  return (h === null ? "?" : trimNum(h)) + "/" + (l === null ? "?" : trimNum(l)) + "°C";
}

function weatherPair(day, night) {
  const d = text(day, "");
  const n = text(night, "");
  if (!d) {
    return n || "--";
  }
  if (!n || n === d) {
    return d;
  }
  return d + "/" + n;
}

function cityLabel(result) {
  const data = result.data || {};
  return text(data.district || data.city, result.input || "未知城市");
}

function queryLabel(result) {
  const raw = text(result.input, "").trim();
  const cleaned = raw.replace(/^city:\s*/i, "").trim();
  if (!cleaned || /^\d{6}$/.test(cleaned) || /^adcode:/i.test(raw)) {
    return cityLabel(result);
  }
  return cleaned;
}

function adminLabel(result) {
  const data = result.data || {};
  const parts = [data.province, data.city, data.district]
    .filter(Boolean)
    .filter(function (value, position, all) {
      return all.indexOf(value) === position;
    });
  return parts.length ? parts.join(" / ") : "行政区划未返回";
}

function adcodeLabel(result) {
  const data = result.data || {};
  return text(data.adcode, "");
}

function columnLabel(result) {
  const base = queryLabel(result);
  const data = result.data || {};
  const district = text(data.district, "");
  if (district && base !== district && base.indexOf(district) < 0) {
    return base + "（" + district + "）";
  }
  return base;
}

function shortTime(value) {
  const raw = text(value, "");
  let match = raw.match(/\d{4}-(\d{2})-(\d{2})[T ](\d{2}:\d{2})/);
  if (match) {
    return match[1] + "-" + match[2] + " " + match[3];
  }
  match = raw.match(/(\d{2}:\d{2})/);
  return match ? match[1] : raw;
}

function api(path, options) {
  return fetch(path, options || {}).then(function (response) {
    return response.text().then(function (body) {
      let payload = null;
      try {
        payload = body ? JSON.parse(body) : null;
      } catch (error) {
        throw new Error("服务返回了非 JSON 响应。");
      }
      if (!response.ok) {
        const message =
          payload && payload.error && payload.error.message
            ? payload.error.message
            : "HTTP " + response.status;
        throw new Error(message);
      }
      return payload;
    });
  });
}

function setMessage(element, message, kind) {
  element.textContent = message;
  element.className = "message" + (kind ? " " + kind : "");
}

function sourceLabel(source) {
  const labels = {
    environment: "环境变量",
    script: "脚本预留 Key 行",
    config: "配置文件",
    web: "网页本次设置",
    "browser-local": "浏览器 localStorage",
    "browser-session": "浏览器 sessionStorage",
    none: "未配置"
  };
  return labels[source] || source || "未知";
}

function loadStatus() {
  api("/api/status")
    .then(function (status) {
      renderStatus(status);
    })
    .catch(function (error) {
      byId("server-status").textContent = "服务连接失败";
      setMessage(byId("key-message"), error.message, "error");
    });
}

function renderStatus(status) {
  const configured = Boolean(status.configured);
  const pill = byId("key-status");
  pill.textContent = configured ? "已配置" : "未配置";
  pill.className = "pill " + (configured ? "ok" : "warn");
  const scope = window.UAPI_STATIC_MODE ? "浏览器缓存" : "本机服务";
  byId("server-status").textContent = configured
    ? scope + " · Key 就绪"
    : scope + " · 等待配置";
  const message = byId("key-message");
  if (configured) {
    message.textContent =
      "当前 Key 来源：" + sourceLabel(status.source) + "。页面不会显示或回读密钥。";
    message.className = "message";
  } else {
    message.textContent = "尚未配置 API Key，查询前请先填写。";
    message.className = "message";
  }
}

function loadHistory() {
  api("/api/history")
    .then(function (payload) {
      renderHistory(payload.entries || []);
    })
    .catch(function () {
      renderHistory([]);
    });
}

function historyCities(entry) {
  const labels =
    Array.isArray(entry.locations) && entry.locations.length
      ? entry.locations
      : entry.city_labels;
  return Array.isArray(labels) && labels.length ? labels.join("、") : "未知城市";
}

function renderHistory(entries) {
  state.history = entries;
  const box = byId("history-list");
  if (!entries.length) {
    box.innerHTML = '<p class="empty">暂无缓存查询。完成一次查询后会出现在这里。</p>';
    return;
  }
  box.innerHTML = entries
    .map(function (entry) {
      const when = entry.created_at
        ? String(entry.created_at).replace("T", " ").slice(0, 16)
        : "时间未知";
      return (
        '<article class="history-item">' +
        '<div class="history-main"><strong>' +
        esc(historyCities(entry)) +
        '</strong><div class="history-meta">' +
        esc(when) +
        " · " +
        esc(entry.days) +
        " 天 · " +
        esc(entry.ok_count) +
        " 成功 / " +
        esc(entry.failed_count) +
        " 失败</div></div>" +
        '<div class="history-actions">' +
        '<button type="button" class="button small" data-history-id="' +
        esc(entry.id) +
        '" data-history-action="reuse">用这些城市重新查询</button>' +
        '<button type="button" class="button small" data-history-id="' +
        esc(entry.id) +
        '" data-history-action="view">查看缓存结果</button>' +
        "</div></article>"
      );
    })
    .join("");
}

function applyOptions(options) {
  if (!options) {
    return;
  }
  ["forecast", "extended", "hourly", "minutely", "indices"].forEach(function (name) {
    const element = byId("opt-" + name);
    if (element && typeof options[name] === "boolean") {
      element.checked = options[name];
    }
  });
  if (options.lang) {
    byId("opt-lang").value = options.lang;
  }
}

function reuseHistory(entryId) {
  const entry = state.history.find(function (item) {
    return item.id === entryId;
  });
  if (!entry) {
    return;
  }
  state.cities = Array.isArray(entry.locations) ? entry.locations.slice() : [];
  renderChips();
  applyOptions(entry.options);
  byId("opt-days").value = String(entry.days || 7);
  queryWeather();
}

function viewHistory(entryId) {
  api("/api/history/" + encodeURIComponent(entryId))
    .then(function (payload) {
      const entry = payload.entry || {};
      state.cities = Array.isArray(entry.locations) ? entry.locations.slice() : [];
      renderChips();
      applyOptions(entry.options);
      byId("opt-days").value = String(entry.days || 7);
      state.results = entry.results || [];
      renderResults({
        results: state.results,
        days: entry.days || 7,
        options: entry.options || {}
      });
      byId("results").hidden = false;
      setMessage(byId("query-message"), "已载入缓存结果（未发起新请求）。", "ok");
    })
    .catch(function (error) {
      setMessage(byId("query-message"), error.message, "error");
    });
}

function saveKey(event) {
  event.preventDefault();
  const input = byId("key-input");
  const key = input.value.trim();
  const message = byId("key-message");
  if (!key) {
    setMessage(message, "请填写 API Key。", "error");
    return;
  }
  const button = event.currentTarget.querySelector("button[type=submit]");
  button.disabled = true;
  setMessage(message, "正在保存…", "");
  api("/api/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ api_key: key, save: byId("save-key").checked })
  })
    .then(function (payload) {
      input.value = "";
      renderStatus(payload.status);
      const remember = byId("save-key").checked;
      setMessage(
        message,
        window.UAPI_STATIC_MODE
          ? remember
            ? "Key 已保存到此浏览器的 localStorage。"
            : "Key 已保存到当前标签页的 sessionStorage。"
          : remember
            ? "Key 已保存到本机配置文件。"
            : "Key 已设置，仅在本次服务运行期间有效。",
        "ok"
      );
    })
    .catch(function (error) {
      setMessage(message, error.message, "error");
    })
    .finally(function () {
      button.disabled = false;
    });
}

let suggestionTimer = null;

function scheduleSuggestions() {
  window.clearTimeout(suggestionTimer);
  const query = byId("city-input").value.trim();
  const box = byId("city-suggestions");
  if (!query) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  suggestionTimer = window.setTimeout(function () {
    loadSuggestions(query);
  }, 180);
}

function loadSuggestions(query) {
  api("/api/cities?q=" + encodeURIComponent(query))
    .then(function (payload) {
      if (byId("city-input").value.trim() !== query) {
        return;
      }
      renderSuggestions(payload.matches || []);
    })
    .catch(function () {
      byId("city-suggestions").hidden = true;
    });
}

function renderSuggestions(matches) {
  const box = byId("city-suggestions");
  if (!matches.length) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  box.innerHTML = matches
    .map(function (match) {
      return (
        '<button type="button" class="suggestion" data-city="' +
        esc(match.label) +
        '">' +
        esc(match.label) +
        ' <small>' +
        esc(match.adcode) +
        "</small></button>"
      );
    })
    .join("");
  box.hidden = false;
}

function addCity(value) {
  const parts = String(value || "")
    .split(/[,，;；]+/)
    .map(function (part) {
      return part.trim();
    })
    .filter(Boolean);
  const message = byId("query-message");
  parts.forEach(function (part) {
    if (state.cities.length >= 10) {
      setMessage(message, "最多添加 10 个城市。", "error");
      return;
    }
    const exists = state.cities.some(function (city) {
      return city.toLowerCase() === part.toLowerCase();
    });
    if (!exists) {
      state.cities.push(part);
    }
  });
  byId("city-input").value = "";
  byId("city-suggestions").hidden = true;
  renderChips();
}

function renderChips() {
  const box = byId("city-chips");
  if (!state.cities.length) {
    box.innerHTML =
      '<span class="chips-empty">还没有城市。输入城市名后点击「添加城市」。</span>';
    return;
  }
  box.innerHTML = state.cities
    .map(function (city, index) {
      return (
        '<span class="chip">' +
        esc(city) +
        '<button type="button" data-index="' +
        index +
        '" aria-label="移除 ' +
        esc(city) +
        '">×</button></span>'
      );
    })
    .join("");
}

function currentOptions() {
  return {
    forecast: byId("opt-forecast").checked,
    extended: byId("opt-extended").checked,
    hourly: byId("opt-hourly").checked,
    minutely: byId("opt-minutely").checked,
    indices: byId("opt-indices").checked,
    lang: byId("opt-lang").value
  };
}

function queryWeather() {
  const message = byId("query-message");
  if (!state.cities.length) {
    setMessage(message, "请先添加至少一个城市。", "error");
    return;
  }
  const button = byId("query-button");
  const days = Number(byId("opt-days").value);
  button.disabled = true;
  button.textContent = "查询中…";
  setMessage(message, "正在查询 " + state.cities.length + " 个城市…", "");
  api("/api/weather", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      locations: state.cities,
      days: days,
      options: currentOptions()
    })
  })
    .then(function (payload) {
      state.latest = payload;
      state.results = payload.results || [];
      renderResults(payload);
      byId("results").hidden = false;
      loadHistory();
      const ok = state.results.filter(function (result) {
        return result.ok;
      }).length;
      const failed = state.results.length - ok;
      setMessage(
        message,
        "完成：" + ok + " 个成功" + (failed ? "，" + failed + " 个失败" : "") + "。",
        failed ? "error" : "ok"
      );
    })
    .catch(function (error) {
      setMessage(message, error.message, "error");
    })
    .finally(function () {
      button.disabled = false;
      button.textContent = "查询并对比";
    });
}

function simpleTable(headers, rows) {
  let html = "<table><thead><tr>";
  headers.forEach(function (header) {
    html += "<th>" + esc(header) + "</th>";
  });
  html += "</tr></thead><tbody>";
  rows.forEach(function (row) {
    html += "<tr>";
    row.forEach(function (cell) {
      html += "<td>" + esc(cell) + "</td>";
    });
    html += "</tr>";
  });
  return html + "</tbody></table>";
}

function renderResults(payload) {
  const results = payload.results || [];
  const successes = results.filter(function (result) {
    return result.ok;
  });
  const failures = results.filter(function (result) {
    return !result.ok;
  });
  renderSummaryCards(successes);
  renderCurrentTable(successes);
  renderForecastTable(successes, payload.days, payload.options);
  renderChart(successes, payload.days);
  renderDetails(successes);
  renderErrors(failures);
}

function renderSummaryCards(successes) {
  const box = byId("summary-cards");
  if (!successes.length) {
    box.innerHTML = '<p class="empty">没有成功返回的城市。</p>';
    return;
  }
  box.innerHTML = successes
    .map(function (result) {
      const data = result.data || {};
      const code = adcodeLabel(result);
      return (
        '<article class="summary-card">' +
        '<div class="summary-top"><strong>' +
        esc(queryLabel(result)) +
        '</strong><span class="weather-text">' +
        esc(text(data.weather, "天气未返回")) +
        "</span></div>" +
        '<div class="temperature">' +
        esc(fmtTemp(data.temperature)) +
        "</div>" +
        '<div class="summary-admin">' +
        esc(adminLabel(result)) +
        (code ? " · adcode " + esc(code) : "") +
        "</div>" +
        '<div class="summary-meta">最高/最低 ' +
        esc(fmtPair(data.temp_max, data.temp_min)) +
        " · 湿度 " +
        esc(text(data.humidity, "--")) +
        "%<br>" +
        esc(text(data.report_time, "")) +
        "</div></article>"
      );
    })
    .join("");
}

function renderCurrentTable(successes) {
  const box = byId("current-table");
  if (!successes.length) {
    box.innerHTML = '<p class="empty">暂无可对比的数据。</p>';
    return;
  }
  const rows = successes.map(function (result) {
    const data = result.data || {};
    const wind = [data.wind_direction, data.wind_power].filter(Boolean).join(" ");
    return [
      queryLabel(result),
      adminLabel(result),
      adcodeLabel(result) || "--",
      text(data.weather, "--"),
      fmtTemp(data.temperature),
      fmtPair(data.temp_max, data.temp_min),
      text(data.humidity, "--") + "%",
      wind || "--",
      text(data.report_time, "--")
    ];
  });
  box.innerHTML = simpleTable(
    [
      "查询",
      "行政区划",
      "adcode",
      "天气",
      "当前温度",
      "最高/最低",
      "湿度",
      "风",
      "更新时间"
    ],
    rows
  );
}

function forecastEntries(result, days) {
  const data = result.data || {};
  const list = Array.isArray(data.forecast) ? data.forecast : [];
  const entries = [];
  list.slice(0, days).forEach(function (item) {
    if (!item || typeof item !== "object") {
      return;
    }
    const highRaw = num(item.temp_max);
    const lowRaw = num(item.temp_min);
    if (highRaw === null && lowRaw === null) {
      return;
    }
    const high = highRaw === null ? lowRaw : highRaw;
    const low = lowRaw === null ? high : lowRaw;
    entries.push({
      date: text(item.date, ""),
      high: Math.max(high, low),
      low: Math.min(high, low),
      weather: weatherPair(item.weather_day, item.weather_night)
    });
  });
  return entries;
}

function renderForecastTable(successes, days, options) {
  const box = byId("forecast-table");
  if (options && options.forecast === false) {
    box.innerHTML = '<p class="empty">本次查询未请求多日预报。</p>';
    return;
  }
  const withForecast = successes
    .map(function (result) {
      return { result: result, entries: forecastEntries(result, days) };
    })
    .filter(function (item) {
      return item.entries.length;
    });
  if (!withForecast.length) {
    box.innerHTML = '<p class="empty">接口没有返回可用的多日预报字段。</p>';
    return;
  }
  const dates = [];
  withForecast.forEach(function (item) {
    item.entries.forEach(function (entry) {
      if (entry.date && dates.indexOf(entry.date) < 0) {
        dates.push(entry.date);
      }
    });
  });
  const shownDates = dates.slice(0, days);
  let html = "<table><thead><tr><th>日期</th>";
  withForecast.forEach(function (item) {
    html += "<th>" + esc(columnLabel(item.result)) + "</th>";
  });
  html += "</tr></thead><tbody>";
  shownDates.forEach(function (date) {
    html += "<tr><td><strong>" + esc(date) + "</strong></td>";
    withForecast.forEach(function (item) {
      const entry = item.entries.find(function (candidate) {
        return candidate.date === date;
      });
      if (!entry) {
        html += "<td>--</td>";
      } else {
        html +=
          "<td>" +
          esc(entry.weather) +
          "<br><strong>" +
          esc(fmtPair(entry.high, entry.low)) +
          "</strong></td>";
      }
    });
    html += "</tr>";
  });
  box.innerHTML = html + "</tbody></table>";
}

function linePath(points, color, dashed) {
  let path = "";
  let pen = false;
  points.forEach(function (point) {
    if (!point) {
      pen = false;
      return;
    }
    path += (pen ? " L " : " M ") + point.x.toFixed(1) + " " + point.y.toFixed(1);
    pen = true;
  });
  if (!path) {
    return "";
  }
  return (
    '<path class="series-line" d="' +
    path +
    '" stroke="' +
    color +
    '"' +
    (dashed ? ' stroke-dasharray="5 5"' : "") +
    "></path>"
  );
}

function renderChart(successes, days) {
  const box = byId("chart");
  const cities = successes
    .map(function (result) {
      return { label: columnLabel(result), entries: forecastEntries(result, days) };
    })
    .filter(function (item) {
      return item.entries.length;
    });
  if (cities.length < 2) {
    box.innerHTML =
      '<p class="empty">至少需要两个含多日预报的城市才能绘制多城混合图。</p>';
    return;
  }

  const dates = [];
  cities.forEach(function (city) {
    city.entries.forEach(function (entry) {
      if (entry.date && dates.indexOf(entry.date) < 0) {
        dates.push(entry.date);
      }
    });
  });

  const values = [];
  cities.forEach(function (city) {
    city.entries.forEach(function (entry) {
      values.push(entry.high, entry.low);
    });
  });
  let minValue = Math.min.apply(null, values);
  let maxValue = Math.max.apply(null, values);
  if (minValue === maxValue) {
    minValue -= 1;
    maxValue += 1;
  }
  const padding = (maxValue - minValue) * 0.12;
  minValue -= padding;
  maxValue += padding;

  const width = 960;
  const height = 380;
  const left = 56;
  const right = 24;
  const top = 24;
  const bottom = 56;
  const plotWidth = width - left - right;
  const plotHeight = height - top - bottom;

  function xFor(index) {
    if (dates.length <= 1) {
      return left + plotWidth / 2;
    }
    return left + (index * plotWidth) / (dates.length - 1);
  }

  function yFor(value) {
    return top + ((maxValue - value) / (maxValue - minValue)) * plotHeight;
  }

  let grid = "";
  for (let step = 0; step < 5; step += 1) {
    const value = maxValue - ((maxValue - minValue) * step) / 4;
    const y = yFor(value);
    grid +=
      '<line class="grid-line" x1="' +
      left +
      '" y1="' +
      y.toFixed(1) +
      '" x2="' +
      (width - right) +
      '" y2="' +
      y.toFixed(1) +
      '"></line>';
    grid +=
      '<text class="axis-text" x="' +
      (left - 10) +
      '" y="' +
      (y + 4).toFixed(1) +
      '" text-anchor="end">' +
      esc(trimNum(value)) +
      "°</text>";
  }
  dates.forEach(function (date, index) {
    grid +=
      '<text class="axis-text" x="' +
      xFor(index).toFixed(1) +
      '" y="' +
      (height - 24) +
      '" text-anchor="middle">' +
      esc(date.slice(5)) +
      "</text>";
  });

  let series = "";
  cities.forEach(function (city, cityIndex) {
    const color = COLORS[cityIndex % COLORS.length];
    const highPoints = dates.map(function (date, index) {
      const entry = city.entries.find(function (candidate) {
        return candidate.date === date;
      });
      return entry
        ? { x: xFor(index), y: yFor(entry.high), value: entry.high, date: date }
        : null;
    });
    const lowPoints = dates.map(function (date, index) {
      const entry = city.entries.find(function (candidate) {
        return candidate.date === date;
      });
      return entry
        ? { x: xFor(index), y: yFor(entry.low), value: entry.low, date: date }
        : null;
    });
    series += linePath(highPoints, color, false);
    series += linePath(lowPoints, color, true);
    highPoints.forEach(function (point) {
      if (!point) {
        return;
      }
      series +=
        '<circle class="point" cx="' +
        point.x.toFixed(1) +
        '" cy="' +
        point.y.toFixed(1) +
        '" r="3.4" fill="' +
        color +
        '"><title>' +
        esc(city.label + " " + point.date + " 最高 " + fmtTemp(point.value)) +
        "</title></circle>";
    });
    lowPoints.forEach(function (point) {
      if (!point) {
        return;
      }
      series +=
        '<circle class="point" cx="' +
        point.x.toFixed(1) +
        '" cy="' +
        point.y.toFixed(1) +
        '" r="2.7" fill="' +
        color +
        '"><title>' +
        esc(city.label + " " + point.date + " 最低 " + fmtTemp(point.value)) +
        "</title></circle>";
    });
  });

  let legend = '<div class="chart-legend">';
  cities.forEach(function (city, index) {
    legend +=
      '<span><i class="swatch" style="background:' +
      COLORS[index % COLORS.length] +
      '"></i>' +
      esc(city.label) +
      "</span>";
  });
  legend += "</div>";

  box.innerHTML =
    legend +
    '<svg viewBox="0 0 ' +
    width +
    " " +
    height +
    '" role="img" aria-label="多城温度混合图" preserveAspectRatio="xMidYMid meet">' +
    grid +
    series +
    "</svg>";
}

function renderDetails(successes) {
  const box = byId("detail-cards");
  if (!successes.length) {
    box.innerHTML = "";
    return;
  }
  box.innerHTML = successes
    .map(function (result, index) {
      const data = result.data || {};
      const kv = [];
      function addKV(label, value, suffix) {
        if (value === null || value === undefined || value === "") {
          return;
        }
        kv.push(
          '<div class="kv"><span>' +
            esc(label) +
            "</span><strong>" +
            esc(value) +
            esc(suffix || "") +
            "</strong></div>"
        );
      }
      addKV("体感", data.feels_like, "°C");
      addKV("能见度", data.visibility, " km");
      addKV("气压", data.pressure, " hPa");
      addKV("紫外线", data.uv);
      addKV("降水", data.precipitation, " mm");
      addKV("云量", data.cloud, "%");
      addKV("AQI", data.aqi);
      addKV("空气质量", data.aqi_category);
      addKV("首要污染物", data.aqi_primary);

      let sections = "";
      if (kv.length) {
        sections += '<h3>扩展字段</h3><div class="kv-grid">' + kv.join("") + "</div>";
      }

      if (data.air_pollutants && typeof data.air_pollutants === "object") {
        const pollutants = Object.keys(data.air_pollutants)
          .map(function (key) {
            return (
              '<div class="kv"><span>' +
              esc(key) +
              "</span><strong>" +
              esc(data.air_pollutants[key]) +
              "</strong></div>"
            );
          })
          .join("");
        if (pollutants) {
          sections += '<h3>污染物</h3><div class="kv-grid">' + pollutants + "</div>";
        }
      }

      if (Array.isArray(data.alerts) && data.alerts.length) {
        sections += "<h3>预警</h3>";
        data.alerts.forEach(function (alert) {
          if (!alert || typeof alert !== "object") {
            return;
          }
          sections +=
            '<div class="alert-item"><strong>' +
            esc(text(alert.title, "预警")) +
            "</strong>" +
            (alert.level ? " [" + esc(alert.level) + "]" : "") +
            (alert.publish_time ? " · " + esc(alert.publish_time) : "") +
            (alert.text ? "<br>" + esc(alert.text) : "") +
            "</div>";
        });
      }

      if (Array.isArray(data.hourly_forecast) && data.hourly_forecast.length) {
        const rows = data.hourly_forecast.map(function (hour) {
          return [
            shortTime(hour.time),
            fmtTemp(hour.temperature),
            text(hour.weather, "--"),
            text(hour.wind_scale || hour.wind_speed, "--"),
            text(hour.humidity, "--") + "%",
            text(hour.precip, "--") + " mm",
            text(hour.pop, "--") + "%"
          ];
        });
        sections +=
          "<h3>逐小时</h3>" +
          '<div class="table-wrap">' +
          simpleTable(["时间", "温度", "天气", "风力/风速", "湿度", "降水", "概率"], rows) +
          "</div>";
      }

      if (data.minutely_precip && typeof data.minutely_precip === "object") {
        const minute = data.minutely_precip;
        const points = Array.isArray(minute.data) ? minute.data.slice(0, 60) : [];
        const maxPrecip = Math.max.apply(
          null,
          [0.1].concat(
            points.map(function (point) {
              return num(point.precip) || 0;
            })
          )
        );
        const bars = points
          .map(function (point) {
            const value = num(point.precip) || 0;
            const barHeight = Math.max(2, Math.round((value / maxPrecip) * 42));
            return (
              '<span class="minute-bar" style="height:' +
              barHeight +
              'px" title="' +
              esc(shortTime(point.time) + " " + value + " mm") +
              '"></span>'
            );
          })
          .join("");
        sections +=
          "<h3>分钟级降水</h3><p>" +
          esc(text(minute.summary, "未返回摘要")) +
          "（间隔 " +
          esc(text(minute.granularity_minutes, "?")) +
          " 分钟）</p>" +
          '<div class="minute-bars">' +
          bars +
          "</div>";
      }

      if (data.life_indices && typeof data.life_indices === "object") {
        const indices = Object.keys(data.life_indices)
          .map(function (key) {
            const item = data.life_indices[key];
            const label = INDEX_LABELS[key] || key;
            if (!item || typeof item !== "object") {
              return (
                '<div class="index-item"><strong>' +
                esc(label) +
                "</strong>" +
                esc(item) +
                "</div>"
              );
            }
            return (
              '<div class="index-item"><strong>' +
              esc(label) +
              " · " +
              esc(text(item.level, "--")) +
              "</strong>" +
              esc(text(item.brief, "")) +
              "<br>" +
              esc(text(item.advice, "")) +
              "</div>"
            );
          })
          .join("");
        sections += '<h3>生活指数</h3><div class="index-grid">' + indices + "</div>";
      }

      const location = adminLabel(result);
      const code = adcodeLabel(result);
      sections =
        "<h3>位置与所属关系</h3><p>" +
        esc(location) +
        (code ? " · adcode " + esc(code) : "") +
        " · 查询词 " +
        esc(queryLabel(result)) +
        "</p>" +
        sections;
      if (!sections) {
        sections = '<p class="muted">接口没有返回可展开的详情字段。</p>';
      }

      return (
        '<details class="detail-card"' +
        (index === 0 ? " open" : "") +
        "><summary>" +
        esc(queryLabel(result)) +
        " · " +
        esc(adminLabel(result)) +
        " · " +
        esc(text(data.report_time, "详情")) +
        '</summary><div class="detail-body">' +
        sections +
        "</div></details>"
      );
    })
    .join("");
}

function renderErrors(failures) {
  const box = byId("error-list");
  if (!failures.length) {
    box.innerHTML = "";
    return;
  }
  box.innerHTML = failures
    .map(function (result) {
      const error = result.error || {};
      return (
        '<div class="error-card"><strong>' +
        esc(result.input || "查询失败") +
        "</strong>" +
        esc(text(error.message, "未知错误")) +
        "</div>"
      );
    })
    .join("");
}

function bindEvents() {
  byId("key-form").addEventListener("submit", saveKey);
  byId("city-form").addEventListener("submit", function (event) {
    event.preventDefault();
    addCity(byId("city-input").value);
  });
  byId("city-input").addEventListener("input", scheduleSuggestions);
  byId("city-suggestions").addEventListener("click", function (event) {
    const button = event.target.closest(".suggestion");
    if (button) {
      addCity(button.getAttribute("data-city"));
    }
  });
  byId("city-chips").addEventListener("click", function (event) {
    const button = event.target.closest("button[data-index]");
    if (!button) {
      return;
    }
    state.cities.splice(Number(button.getAttribute("data-index")), 1);
    renderChips();
  });
  byId("query-button").addEventListener("click", queryWeather);
  byId("history-list").addEventListener("click", function (event) {
    const button = event.target.closest("button[data-history-id]");
    if (!button) {
      return;
    }
    const entryId = button.getAttribute("data-history-id");
    const action = button.getAttribute("data-history-action");
    if (action === "reuse") {
      reuseHistory(entryId);
    } else if (action === "view") {
      viewHistory(entryId);
    }
  });
  document.addEventListener("click", function (event) {
    if (!event.target.closest(".city-form") && !event.target.closest(".suggestions")) {
      byId("city-suggestions").hidden = true;
    }
  });
}

document.addEventListener("DOMContentLoaded", function () {
  bindEvents();
  renderChips();
  loadStatus();
  loadHistory();
});
