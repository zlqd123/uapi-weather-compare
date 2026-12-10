(function () {
  "use strict";

  const isGithubPages = /(^|\.)github\.io$/i.test(window.location.hostname);
  const isFile = window.location.protocol === "file:";
  if (!isGithubPages && !isFile) {
    return;
  }

  window.UAPI_STATIC_MODE = true;

  const API_ENDPOINT = "https://uapis.cn/api/v1/misc/weather";
  const KEY_SESSION = "uapiWeather.apiKey.session";
  const KEY_LOCAL = "uapiWeather.apiKey.local";
  const HISTORY_KEY = "uapiWeather.history.v1";
  const CITIES_KEY = "uapiWeather.cities.v1";
  const HISTORY_LIMIT = 3;
  const REQUEST_TIMEOUT_MS = 20000;
  const MAX_RETRIES = 2;
  const nativeFetch = window.fetch.bind(window);

  const SEED_CITIES = [
    {
      adcode: "110000",
      province: "北京市",
      city: "北京",
      district: "",
      aliases: ["北京", "北京市"]
    }
  ];

  const ADMIN_SUFFIXES = [
    "特别行政区",
    "自治区",
    "自治州",
    "地区",
    "新区",
    "市",
    "区",
    "县",
    "盟",
    "旗"
  ];

  function getStorage(name) {
    try {
      return window[name];
    } catch (error) {
      return null;
    }
  }

  const localStore = getStorage("localStorage");
  const sessionStore = getStorage("sessionStorage");

  function storageGet(store, key) {
    if (!store) {
      return null;
    }
    try {
      return store.getItem(key);
    } catch (error) {
      return null;
    }
  }

  function storageSet(store, key, value) {
    if (!store) {
      return false;
    }
    try {
      store.setItem(key, value);
      return true;
    } catch (error) {
      return false;
    }
  }

  function storageRemove(store, key) {
    if (!store) {
      return;
    }
    try {
      store.removeItem(key);
    } catch (error) {
      return;
    }
  }

  let memoryKey = "";
  let memoryPersist = false;

  function readKey() {
    const sessionKey = storageGet(sessionStore, KEY_SESSION);
    if (sessionKey) {
      return sessionKey;
    }
    const localKey = storageGet(localStore, KEY_LOCAL);
    return localKey || memoryKey;
  }

  function saveKeyValue(key, persist) {
    memoryKey = key;
    memoryPersist = persist;
    if (persist) {
      storageSet(localStore, KEY_LOCAL, key);
      storageRemove(sessionStore, KEY_SESSION);
    } else {
      storageSet(sessionStore, KEY_SESSION, key);
      storageRemove(localStore, KEY_LOCAL);
    }
  }

  function keySource() {
    if (storageGet(localStore, KEY_LOCAL)) {
      return "browser-local";
    }
    if (storageGet(sessionStore, KEY_SESSION)) {
      return "browser-session";
    }
    if (memoryKey) {
      return memoryPersist ? "browser-local" : "browser-session";
    }
    return "none";
  }

  function statusPayload() {
    return {
      configured: Boolean(readKey()),
      source: keySource(),
      config_path: "浏览器存储（sessionStorage / localStorage）",
      cache_path: "浏览器 localStorage",
      history_path: "浏览器 localStorage",
      endpoint: API_ENDPOINT,
      static: true
    };
  }

  let memoryHistory = null;

  function loadHistory() {
    if (memoryHistory !== null) {
      return memoryHistory.slice();
    }
    const raw = storageGet(localStore, HISTORY_KEY);
    if (!raw) {
      memoryHistory = [];
      return [];
    }
    try {
      const parsed = JSON.parse(raw);
      const entries = parsed && Array.isArray(parsed.entries) ? parsed.entries : [];
      memoryHistory = entries
        .filter(function (entry) {
          return (
            entry &&
            typeof entry === "object" &&
            typeof entry.id === "string" &&
            Array.isArray(entry.locations)
          );
        })
        .slice(0, HISTORY_LIMIT);
    } catch (error) {
      memoryHistory = [];
    }
    return memoryHistory.slice();
  }

  function saveHistory(entries) {
    memoryHistory = entries.slice(0, HISTORY_LIMIT);
    storageSet(
      localStore,
      HISTORY_KEY,
      JSON.stringify({ version: 1, entries: memoryHistory })
    );
  }

  let memoryCities = null;

  function clone(value) {
    return JSON.parse(JSON.stringify(value));
  }

  function loadCities() {
    if (memoryCities) {
      return clone(memoryCities);
    }
    const cities = {};
    SEED_CITIES.forEach(function (seed) {
      cities[seed.adcode] = clone(seed);
    });
    const raw = storageGet(localStore, CITIES_KEY);
    if (raw) {
      try {
        const parsed = JSON.parse(raw);
        if (parsed && parsed.cities && typeof parsed.cities === "object") {
          Object.keys(parsed.cities).forEach(function (adcode) {
            const entry = parsed.cities[adcode];
            if (!entry || typeof entry !== "object" || !/^\d{6}$/.test(adcode)) {
              return;
            }
            const existing = cities[adcode] || {
              adcode: adcode,
              province: "",
              city: "",
              district: "",
              aliases: [],
              updated_at: ""
            };
            existing.province = String(entry.province || existing.province || "");
            existing.city = String(entry.city || existing.city || "");
            existing.district = String(entry.district || existing.district || "");
            const aliases = new Set(existing.aliases || []);
            (Array.isArray(entry.aliases) ? entry.aliases : []).forEach(function (alias) {
              if (typeof alias === "string" && alias.trim()) {
                aliases.add(alias.trim());
              }
            });
            existing.aliases = Array.from(aliases).sort();
            existing.updated_at = String(entry.updated_at || existing.updated_at || "");
            cities[adcode] = existing;
          });
        }
      } catch (error) {
        memoryCities = cities;
      }
    }
    memoryCities = cities;
    return clone(cities);
  }

  function saveCities(cities) {
    memoryCities = cities;
    storageSet(
      localStore,
      CITIES_KEY,
      JSON.stringify({ version: 1, cities: cities })
    );
  }

  function normalizeName(value) {
    return String(value === null || value === undefined ? "" : value)
      .normalize("NFKC")
      .toLowerCase()
      .trim()
      .replace(/[\s\-_·.,，。()（）\/\\]+/g, "");
  }

  function nameVariants(value) {
    const base = normalizeName(value);
    if (!base) {
      return [];
    }
    const variants = new Set([base]);
    ADMIN_SUFFIXES.forEach(function (suffix) {
      if (base.endsWith(suffix) && base.length > suffix.length + 1) {
        variants.add(base.slice(0, -suffix.length));
      }
    });
    if (base.endsWith("city") && base.length > 5) {
      variants.add(base.slice(0, -4));
    }
    return Array.from(variants);
  }

  function similarity(left, right) {
    if (left === right) {
      return 1;
    }
    if (left.length < 2 || right.length < 2) {
      return 0;
    }
    const grams = new Map();
    for (let index = 0; index < left.length - 1; index += 1) {
      const gram = left.slice(index, index + 2);
      grams.set(gram, (grams.get(gram) || 0) + 1);
    }
    let hits = 0;
    for (let index = 0; index < right.length - 1; index += 1) {
      const gram = right.slice(index, index + 2);
      const count = grams.get(gram) || 0;
      if (count > 0) {
        hits += 1;
        grams.set(gram, count - 1);
      }
    }
    return (2 * hits) / (left.length - 1 + (right.length - 1));
  }

  function nameScore(query, alias) {
    let best = 0;
    nameVariants(query).forEach(function (left) {
      nameVariants(alias).forEach(function (right) {
        if (!left || !right) {
          return;
        }
        if (left === right) {
          best = 1;
          return;
        }
        if (
          left.length >= 2 &&
          right.length >= 2 &&
          (left.indexOf(right) >= 0 || right.indexOf(left) >= 0)
        ) {
          const ratio =
            Math.min(left.length, right.length) /
            Math.max(left.length, right.length);
          best = Math.max(best, 0.9 + 0.08 * ratio);
          return;
        }
        const ratio = similarity(left, right);
        if (ratio >= 0.78) {
          best = Math.max(best, 0.72 + 0.12 * ratio);
        }
      });
    });
    return best;
  }

  function scoredCities(cities, query) {
    const scored = [];
    Object.keys(cities).forEach(function (adcode) {
      const entry = cities[adcode];
      if (!entry) {
        return;
      }
      const city = String(entry.city || "").trim();
      const district = String(entry.district || "").trim();
      const aliases = [];
      if (district) {
        aliases.push(district);
      } else if (city) {
        aliases.push(city);
      }
      const cityKey = normalizeName(city);
      (Array.isArray(entry.aliases) ? entry.aliases : []).forEach(function (alias) {
        if (!alias || !String(alias).trim()) {
          return;
        }
        if (district && cityKey && normalizeName(alias) === cityKey) {
          return;
        }
        aliases.push(alias);
      });
      let best = 0;
      aliases.forEach(function (alias) {
        best = Math.max(best, nameScore(query, alias));
      });
      if (best > 0) {
        scored.push({
          score: best,
          adcode: adcode,
          label: district || city || adcode
        });
      }
    });
    scored.sort(function (left, right) {
      return right.score - left.score;
    });
    return scored;
  }

  function matchCity(query) {
    const scored = scoredCities(loadCities(), query);
    if (!scored.length || scored[0].score < 0.78) {
      return null;
    }
    const best = scored[0];
    const rivals = scored.slice(1).filter(function (item) {
      return item.score >= best.score - 0.04 && item.adcode !== best.adcode;
    });
    if (rivals.length) {
      return {
        adcode: null,
        label: best.label,
        score: best.score,
        candidates: [best].concat(rivals).map(function (item) {
          return item.label + "(" + item.adcode + ")";
        })
      };
    }
    return best;
  }

  function searchCity(query, limit) {
    const seen = new Set();
    const matches = [];
    scoredCities(loadCities(), query).forEach(function (item) {
      if (item.score < 0.78 || seen.has(item.adcode)) {
        return;
      }
      seen.add(item.adcode);
      matches.push(item);
    });
    return matches.slice(0, limit || 8);
  }

  function rememberCity(data, query) {
    const adcode = String((data && data.adcode) || "").trim();
    if (!/^\d{6}$/.test(adcode)) {
      return;
    }
    const cities = loadCities();
    const entry = cities[adcode] || {
      adcode: adcode,
      province: "",
      city: "",
      district: "",
      aliases: [],
      updated_at: ""
    };
    ["province", "city", "district"].forEach(function (field) {
      const value = String((data && data[field]) || "").trim();
      if (value) {
        entry[field] = value;
      }
    });
    let aliases = new Set(Array.isArray(entry.aliases) ? entry.aliases : []);
    if (query && String(query).trim()) {
      aliases.add(String(query).trim());
    }
    if (entry.district) {
      aliases.add(entry.district);
    }
    if (entry.district && entry.city) {
      const cityKey = normalizeName(entry.city);
      aliases = new Set(
        Array.from(aliases).filter(function (alias) {
          return normalizeName(alias) !== cityKey;
        })
      );
    } else if (entry.city) {
      aliases.add(entry.city);
    }
    entry.aliases = Array.from(aliases).sort();
    entry.updated_at = new Date().toISOString();
    cities[adcode] = entry;
    saveCities(cities);
  }

  function hashString(value) {
    let hash = 2166136261;
    for (let index = 0; index < value.length; index += 1) {
      hash ^= value.charCodeAt(index);
      hash = Math.imul(hash, 16777619);
    }
    return (hash >>> 0).toString(16).padStart(8, "0");
  }

  function localIsoString(date) {
    const pad = function (value) {
      return String(value).padStart(2, "0");
    };
    const offset = -date.getTimezoneOffset();
    const sign = offset >= 0 ? "+" : "-";
    const absolute = Math.abs(offset);
    return (
      date.getFullYear() +
      "-" +
      pad(date.getMonth() + 1) +
      "-" +
      pad(date.getDate()) +
      "T" +
      pad(date.getHours()) +
      ":" +
      pad(date.getMinutes()) +
      ":" +
      pad(date.getSeconds()) +
      sign +
      pad(Math.floor(absolute / 60)) +
      ":" +
      pad(absolute % 60)
    );
  }

  const OPTION_KEYS = [
    "lang",
    "forecast",
    "extended",
    "hourly",
    "minutely",
    "indices"
  ];

  function orderedOptions(options) {
    const result = {};
    OPTION_KEYS.forEach(function (key) {
      result[key] = options[key];
    });
    return result;
  }

  function normalizeOptions(raw) {
    const value = raw && typeof raw === "object" ? raw : {};
    const lang = value.lang === undefined ? "zh" : value.lang;
    if (lang !== "zh" && lang !== "en") {
      throw new Error("lang 仅支持 zh 或 en。");
    }
    const flag = function (name, fallback) {
      const item = value[name] === undefined ? fallback : value[name];
      if (typeof item !== "boolean") {
        throw new Error("options." + name + " 必须是布尔值。");
      }
      return item;
    };
    return orderedOptions({
      lang: lang,
      forecast: flag("forecast", true),
      extended: flag("extended", false),
      hourly: flag("hourly", false),
      minutely: flag("minutely", false),
      indices: flag("indices", false)
    });
  }

  function parseLocation(raw) {
    const value = String(raw || "").trim();
    if (!value) {
      throw new Error("城市不能为空。");
    }
    const prefixed = value.match(/^(adcode|city)\s*:\s*(.+)$/i);
    if (prefixed) {
      const kind = prefixed[1].toLowerCase();
      const part = prefixed[2].trim();
      if (kind === "adcode") {
        if (!/^\d{6}$/.test(part)) {
          throw new Error("adcode 必须是 6 位数字。");
        }
        return { raw: value, city: null, adcode: part };
      }
      return { raw: value, city: part, adcode: null };
    }
    if (/^\d{6}$/.test(value)) {
      return { raw: value, city: null, adcode: value };
    }
    if (/^\d+$/.test(value)) {
      throw new Error("adcode 必须是 6 位数字。");
    }
    if (value.length > 100) {
      throw new Error("城市名过长。");
    }
    return { raw: value, city: value, adcode: null };
  }

  function buildWeatherUrl(spec, options) {
    const params = new URLSearchParams();
    if (spec.adcode) {
      params.set("adcode", spec.adcode);
    } else if (spec.city) {
      params.set("city", spec.city);
    }
    params.set("lang", options.lang);
    ["extended", "forecast", "hourly", "minutely", "indices"].forEach(function (name) {
      if (options[name]) {
        params.set(name, "true");
      }
    });
    return API_ENDPOINT + "?" + params.toString();
  }

  class BrowserApiError extends Error {
    constructor(status, code, message, retryAfter) {
      super(message);
      this.name = "ApiError";
      this.status = status;
      this.code = code;
      this.retryAfter = retryAfter;
    }
  }

  function sleep(milliseconds) {
    return new Promise(function (resolve) {
      window.setTimeout(resolve, Math.max(0, milliseconds));
    });
  }

  function parseRetryAfter(value) {
    if (!value) {
      return null;
    }
    const seconds = Number(value);
    if (Number.isFinite(seconds)) {
      return Math.max(0, seconds);
    }
    const when = Date.parse(value);
    if (!Number.isFinite(when)) {
      return null;
    }
    return Math.max(0, (when - Date.now()) / 1000);
  }

  function parseApiError(status, body, retryAfterHeader) {
    let code = null;
    let message = "";
    try {
      const parsed = JSON.parse(body);
      if (parsed && typeof parsed === "object") {
        code = parsed.code === undefined ? null : String(parsed.code);
        message = parsed.message === undefined ? "" : String(parsed.message);
      }
    } catch (error) {
      message = String(body || "").trim().slice(0, 300);
    }
    let text = "HTTP " + status;
    if (code) {
      text += " " + code;
    }
    if (message) {
      text += "：" + message;
    }
    const hints = {
      400: "请检查参数：lang 仅支持 zh/en，adcode 应为 6 位数字。",
      401: "请检查 API Key 是否正确、是否有该接口权限。",
      403: "请检查 API Key 是否有该接口权限。",
      404: "城市未找到；可换一个城市名，或直接传 6 位 adcode。",
      429: "请求过于频繁；已做有限重试，请稍后再试。",
      500: "服务端内部错误；可稍后重试。",
      503: "天气服务暂时不可用；可稍后重试。"
    };
    if (hints[status]) {
      text += "。" + hints[status];
    }
    return new BrowserApiError(
      status,
      code,
      text,
      parseRetryAfter(retryAfterHeader)
    );
  }

  function parseSuccessBody(body) {
    let payload;
    try {
      payload = JSON.parse(body);
    } catch (error) {
      const protocol = new Error("接口返回 2xx，但响应不是有效 JSON。");
      protocol.name = "ProtocolError";
      throw protocol;
    }
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
      const protocol = new Error("接口返回的 JSON 顶层不是对象。");
      protocol.name = "ProtocolError";
      throw protocol;
    }
    return payload;
  }

  function isRetryableStatus(status) {
    return status === 429 || status === 500 || status === 502 || status === 503 || status === 504;
  }

  async function requestWeather(key, spec, options) {
    const url = buildWeatherUrl(spec, options);
    let lastError = null;
    for (let attempt = 0; attempt <= MAX_RETRIES; attempt += 1) {
      const controller = new AbortController();
      const timer = window.setTimeout(function () {
        controller.abort();
      }, REQUEST_TIMEOUT_MS);
      try {
        const response = await nativeFetch(url, {
          method: "GET",
          headers: {
            Authorization: "Bearer " + key,
            Accept: "application/json"
          },
          signal: controller.signal
        });
        const body = await response.text();
        window.clearTimeout(timer);
        if (!response.ok) {
          const apiError = parseApiError(
            response.status,
            body,
            response.headers.get("Retry-After")
          );
          lastError = apiError;
          if (isRetryableStatus(response.status) && attempt < MAX_RETRIES) {
            const delay =
              apiError.retryAfter === null
                ? 600 * Math.pow(2, attempt)
                : Math.min(apiError.retryAfter * 1000, 10000);
            await sleep(delay);
            continue;
          }
          throw apiError;
        }
        return parseSuccessBody(body);
      } catch (error) {
        window.clearTimeout(timer);
        if (error instanceof BrowserApiError) {
          throw error;
        }
        const network = new Error(
          error && error.name === "AbortError"
            ? "请求超时（20 秒）。"
            : "网络错误：" + (error && error.message ? error.message : String(error))
        );
        network.name = "NetworkError";
        lastError = network;
        if (attempt < MAX_RETRIES) {
          await sleep(600 * Math.pow(2, attempt));
          continue;
        }
        throw network;
      }
    }
    throw lastError || new Error("请求失败。");
  }

  function serializeError(error) {
    const result = {
      type: error && error.name ? error.name : "Error",
      message: error && error.message ? error.message : String(error)
    };
    if (error && error.status !== undefined) {
      result.status = error.status;
    }
    if (error && error.code) {
      result.code = error.code;
    }
    return result;
  }

  async function fetchOne(key, spec, options) {
    let via = spec.adcode ? "adcode " + spec.adcode : spec.city ? "city " + spec.city : "IP 自动定位";
    try {
      let data;
      if (spec.adcode) {
        data = await requestWeather(key, { city: null, adcode: spec.adcode }, options);
      } else if (spec.city) {
        const match = matchCity(spec.city);
        if (match && match.adcode) {
          via = "adcode " + match.adcode + "（本地匹配：" + match.label + "）";
          try {
            data = await requestWeather(
              key,
              { city: null, adcode: match.adcode },
              options
            );
          } catch (error) {
            if (!error || error.status !== 404) {
              throw error;
            }
            via = "city " + spec.city + "（本地 adcode 失效，已回退）";
            data = await requestWeather(
              key,
              { city: spec.city, adcode: null },
              options
            );
          }
        } else {
          via =
            match && !match.adcode
              ? "city " + spec.city + "（本地候选有歧义）"
              : "city " + spec.city;
          data = await requestWeather(
            key,
            { city: spec.city, adcode: null },
            options
          );
        }
      } else {
        data = await requestWeather(key, { city: null, adcode: null }, options);
      }
      rememberCity(data, spec.city);
      return { input: spec.raw, via: via, ok: true, data: data };
    } catch (error) {
      return {
        input: spec.raw,
        via: via,
        ok: false,
        error: serializeError(error)
      };
    }
  }

  function recordHistory(locations, options, days, results) {
    const ordered = orderedOptions(options);
    const fingerprint = JSON.stringify({
      locations: locations.slice(),
      days: days,
      options: ordered
    });
    const now = new Date();
    const id =
      now.getFullYear() +
      String(now.getMonth() + 1).padStart(2, "0") +
      String(now.getDate()).padStart(2, "0") +
      "T" +
      String(now.getHours()).padStart(2, "0") +
      String(now.getMinutes()).padStart(2, "0") +
      String(now.getSeconds()).padStart(2, "0") +
      "-" +
      hashString(fingerprint).slice(0, 8);
    const cityLabels = [];
    results.forEach(function (result) {
      const data = result.data || {};
      const label = data.district || data.city || result.input;
      if (label && cityLabels.indexOf(label) < 0) {
        cityLabels.push(label);
      }
    });
    const entry = {
      id: id,
      fingerprint: fingerprint,
      created_at: localIsoString(now),
      locations: locations.slice(),
      city_labels: cityLabels,
      days: days,
      options: ordered,
      results: results,
      summary_text:
        "浏览器端查询：" +
        results.filter(function (result) {
          return result.ok;
        }).length +
        " 成功，" +
        results.filter(function (result) {
          return !result.ok;
        }).length +
        " 失败。",
      ok_count: results.filter(function (result) {
        return result.ok;
      }).length,
      failed_count: results.filter(function (result) {
        return !result.ok;
      }).length
    };
    const entries = loadHistory().filter(function (existing) {
      return existing.fingerprint !== fingerprint && existing.id !== id;
    });
    entries.unshift(entry);
    saveHistory(entries);
    return id;
  }

  function readJsonBody(init) {
    if (!init || init.body === undefined || init.body === null) {
      return {};
    }
    if (typeof init.body !== "string") {
      throw new Error("请求体必须是 JSON 字符串。");
    }
    let payload;
    try {
      payload = JSON.parse(init.body);
    } catch (error) {
      throw new Error("请求体不是有效 JSON。");
    }
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
      throw new Error("请求体顶层必须是 JSON 对象。");
    }
    return payload;
  }

  function jsonResponse(status, payload) {
    return Promise.resolve(
      new Response(JSON.stringify(payload), {
        status: status,
        headers: { "Content-Type": "application/json; charset=utf-8" }
      })
    );
  }

  async function handleConfig(init) {
    let body;
    try {
      body = readJsonBody(init);
    } catch (error) {
      return jsonResponse(400, {
        error: { code: "INVALID_BODY", message: error.message }
      });
    }
    const key = typeof body.api_key === "string" ? body.api_key.trim() : "";
    if (!key || !key.startsWith("uapi-")) {
      return jsonResponse(400, {
        error: {
          code: "INVALID_KEY",
          message: "API Key 不能为空，且应以 uapi- 开头。"
        }
      });
    }
    saveKeyValue(key, body.save === true);
    return jsonResponse(200, { ok: true, status: statusPayload() });
  }

  async function handleWeather(init) {
    const key = readKey();
    if (!key) {
      return jsonResponse(400, {
        error: { code: "QUERY_ERROR", message: "网页尚未配置 API Key。" }
      });
    }
    let body;
    try {
      body = readJsonBody(init);
    } catch (error) {
      return jsonResponse(400, {
        error: { code: "INVALID_BODY", message: error.message }
      });
    }
    const locations = body.locations;
    if (
      !Array.isArray(locations) ||
      !locations.length ||
      locations.length > 10 ||
      !locations.every(function (item) {
        return typeof item === "string" && item.trim();
      })
    ) {
      return jsonResponse(400, {
        error: {
          code: "INVALID_LOCATIONS",
          message: "locations 必须是 1-10 个城市字符串。"
        }
      });
    }
    let options;
    try {
      options = normalizeOptions(body.options);
    } catch (error) {
      return jsonResponse(400, {
        error: { code: "INVALID_OPTIONS", message: error.message }
      });
    }
    const days = body.days === undefined ? 7 : body.days;
    if (!Number.isInteger(days) || days < 1 || days > 7) {
      return jsonResponse(400, {
        error: { code: "INVALID_DAYS", message: "days 必须是 1-7 的整数。" }
      });
    }
    let specs;
    try {
      const seen = new Set();
      specs = [];
      locations.forEach(function (raw) {
        const spec = parseLocation(raw);
        const keyPart = spec.adcode || (spec.city || "").toLowerCase();
        if (!seen.has(keyPart)) {
          seen.add(keyPart);
          specs.push(spec);
        }
      });
    } catch (error) {
      return jsonResponse(400, {
        error: { code: "INVALID_LOCATIONS", message: error.message }
      });
    }

    const results = await Promise.all(
      specs.map(function (spec) {
        return fetchOne(key, spec, options);
      })
    );
    const historyId = recordHistory(locations, options, days, results);
    return jsonResponse(200, {
      generated_at: localIsoString(new Date()),
      days: days,
      options: orderedOptions(options),
      results: results,
      history_id: historyId,
      summary_text: ""
    });
  }

  function handleApi(url, init) {
    const method = String((init && init.method) || "GET").toUpperCase();
    if (url.pathname === "/api/status" && method === "GET") {
      return jsonResponse(200, statusPayload());
    }
    if (url.pathname === "/api/config" && method === "POST") {
      return handleConfig(init);
    }
    if (url.pathname === "/api/cities" && method === "GET") {
      const query = url.searchParams.get("q") || "";
      return jsonResponse(200, {
        matches: searchCity(query, 8).map(function (item) {
          return {
            adcode: item.adcode,
            label: item.label,
            score: Math.round(item.score * 1000) / 1000
          };
        })
      });
    }
    if (url.pathname === "/api/history" && method === "GET") {
      return jsonResponse(200, {
        entries: loadHistory().map(function (entry) {
          return {
            id: entry.id,
            created_at: entry.created_at,
            locations: entry.locations || [],
            city_labels: entry.city_labels || [],
            days: entry.days || 7,
            options: entry.options || {},
            ok_count: entry.ok_count || 0,
            failed_count: entry.failed_count || 0
          };
        })
      });
    }
    if (url.pathname.indexOf("/api/history/") === 0 && method === "GET") {
      const entryId = decodeURIComponent(url.pathname.slice("/api/history/".length));
      const entry = loadHistory().find(function (item) {
        return item.id === entryId;
      });
      if (!entry) {
        return jsonResponse(404, {
          error: { code: "HISTORY_NOT_FOUND", message: "缓存查询不存在。" }
        });
      }
      return jsonResponse(200, { entry: entry });
    }
    if (url.pathname === "/api/weather" && method === "POST") {
      return handleWeather(init);
    }
    return jsonResponse(404, {
      error: { code: "NOT_FOUND", message: "接口不存在。" }
    });
  }

  window.fetch = function (input, init) {
    const raw = typeof input === "string" ? input : input && input.url;
    if (typeof raw === "string" && raw.indexOf("/api/") === 0) {
      return handleApi(new URL(raw, "https://static.local/"), init || {});
    }
    return nativeFetch(input, init);
  };

  function updateStaticUi() {
    const privacy = document.getElementById("key-privacy");
    if (privacy) {
      privacy.textContent =
        "Key 只保存在你的浏览器中，并由浏览器直接发送给 uapis.cn；本站没有后端服务器。";
    }
    const saveText = document.getElementById("save-key-text");
    if (saveText) {
      saveText.textContent =
        "记住 Key（保存在此浏览器；不勾选则仅在当前标签页有效）";
    }
    const actions = document.getElementById("static-cache-actions");
    if (actions) {
      actions.hidden = false;
    }
    const clearButton = document.getElementById("clear-cache-button");
    if (clearButton) {
      clearButton.addEventListener("click", function () {
        if (!window.confirm("清除此浏览器中保存的 Key、查询历史和城市缓存？")) {
          return;
        }
        [localStore, sessionStore].forEach(function (store) {
          if (!store) {
            return;
          }
          [KEY_SESSION, KEY_LOCAL, HISTORY_KEY, CITIES_KEY].forEach(function (key) {
            storageRemove(store, key);
          });
        });
        memoryKey = "";
        memoryHistory = null;
        memoryCities = null;
        window.location.reload();
      });
    }
    const footer = document.getElementById("footer-note");
    if (footer) {
      footer.innerHTML =
        "GitHub Pages 静态版：Key、查询历史和城市缓存均保存在你的浏览器中 · 接口：<code>GET https://uapis.cn/api/v1/misc/weather</code>";
    }
  }

  document.addEventListener("DOMContentLoaded", updateStaticUi);
})();
