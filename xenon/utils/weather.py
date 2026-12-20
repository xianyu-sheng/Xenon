"""
WeatherTool — 天气查询工具。

功能：
1. 查询指定城市的实时天气信息
2. 获取当日温度范围
3. 根据温度给出穿衣建议

使用 wttr.in API，配合城市拼音映射确保中文城市查询准确。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

import httpx

from xenon.utils.llm_client import _create_http_client

logger = logging.getLogger(__name__)

# ── 常见城市中文名 → 拼音/英文映射 ──────────────────────────
# 确保 wttr.in 能正确识别中国城市
_CITY_PINYIN: dict[str, str] = {
    # 直辖市
    "北京": "Beijing",
    "上海": "Shanghai",
    "天津": "Tianjin",
    "重庆": "Chongqing",
    # 省会/主要城市
    "广州": "Guangzhou",
    "深圳": "Shenzhen",
    "成都": "Chengdu",
    "杭州": "Hangzhou",
    "武汉": "Wuhan",
    "南京": "Nanjing",
    "西安": "Xian",
    "长沙": "Changsha",
    "沈阳": "Shenyang",
    "哈尔滨": "Harbin",
    "济南": "Jinan",
    "郑州": "Zhengzhou",
    "昆明": "Kunming",
    "福州": "Fuzhou",
    "厦门": "Xiamen",
    "合肥": "Hefei",
    "南昌": "Nanchang",
    "贵阳": "Guiyang",
    "兰州": "Lanzhou",
    "太原": "Taiyuan",
    "石家庄": "Shijiazhuang",
    "南宁": "Nanning",
    "海口": "Haikou",
    "呼和浩特": "Hohhot",
    "乌鲁木齐": "Urumqi",
    "拉萨": "Lhasa",
    "银川": "Yinchuan",
    "西宁": "Xining",
    "大连": "Dalian",
    "青岛": "Qingdao",
    "苏州": "Suzhou",
    "无锡": "Wuxi",
    "宁波": "Ningbo",
    "温州": "Wenzhou",
    "东莞": "Dongguan",
    "佛山": "Foshan",
    "珠海": "Zhuhai",
    "桂林": "Guilin",
    "三亚": "Sanya",
    "香港": "Hong Kong",
    "澳门": "Macau",
    "台北": "Taipei",
}

# ── 天气描述英文 → 中文映射 ──────────────────────────────────
_WEATHER_DESC_ZH: dict[str, str] = {
    "sunny": "晴天",
    "clear": "晴朗",
    "partly cloudy": "多云",
    "cloudy": "阴天",
    "overcast": "阴天",
    "mist": "薄雾",
    "fog": "雾",
    "smoky haze": "烟霾",
    "light rain": "小雨",
    "moderate rain": "中雨",
    "heavy rain": "大雨",
    "light drizzle": "毛毛雨",
    "drizzle": "小雨",
    "patchy rain possible": "可能有零星小雨",
    "patchy rain nearby": "附近有零星小雨",
    "thundery outbreaks possible": "可能有雷阵雨",
    "light rain shower": "小阵雨",
    "moderate or heavy rain shower": "中到大阵雨",
    "torrential rain shower": "暴雨",
    "light snow": "小雪",
    "moderate snow": "中雪",
    "heavy snow": "大雪",
    "blizzard": "暴风雪",
    "light sleet": "雨夹雪",
    "moderate or heavy sleet": "大雨夹雪",
    "patchy light drizzle": "零星小雨",
    "patchy light rain": "零星小雨",
    "patchy moderate rain": "零星中雨",
    "patchy heavy rain": "零星大雨",
    "patchy snow possible": "可能有零星小雪",
    "patchy sleet possible": "可能有雨夹雪",
    "patchy freezing drizzle possible": "可能有冻毛毛雨",
    "freezing fog": "冻雾",
    "ice pellets": "冰粒",
    "light rain with thunder": "雷阵雨",
    "moderate or heavy rain with thunder": "强雷阵雨",
    "haze": "霾",
    "smoke": "烟雾",
}


# ── 穿衣建议配置 ──────────────────────────────────────────
_CLOTHING_RULES: list[tuple[int, str, str]] = [
    (
        35,
        "酷暑天气",
        "非常炎热！建议穿轻薄透气的短袖、短裤、裙子，注意防晒防暑，多补充水分。",
    ),
    (30, "高温天气", "炎热天气，建议穿短袖、短裤、薄裙子等清凉透气的衣服，做好防晒。"),
    (25, "温暖天气", "温度适宜偏热，建议穿短袖、薄T恤、短裤或裙子。"),
    (20, "舒适天气", "温度舒适，建议穿长袖衬衫、薄外套、针织衫或轻薄卫衣。"),
    (15, "微凉天气", "天气微凉，建议穿薄毛衣、卫衣、夹克外套或薄风衣。"),
    (10, "凉爽天气", "天气凉爽，建议穿毛衣、厚外套、风衣或薄羽绒服。"),
    (5, "寒冷天气", "天气寒冷，建议穿厚毛衣、棉衣、羽绒服或大衣，注意保暖。"),
    (0, "严寒天气", "天气严寒，建议穿厚羽绒服、棉服，搭配帽子围巾手套等保暖装备。"),
    (
        -999,
        "极寒天气",
        "极寒天气！建议穿加厚羽绒服、防寒服，做好全身保暖，尽量减少外出。",
    ),
]


def current_weather_url(prompt: str) -> str | None:
    """Match one named city only. Forecasts and compound tasks stay in the loop."""
    match = re.fullmatch(
        r"(?:请)?(?:帮我)?(?:查一下|查询|查查|看看|查|看一下)?(?:今天|今日|现在|目前)?"
        r"([\u4e00-\u9fff]{2,6}?)(?:市)?(?:今天|今日|现在|当前)?的?天气"
        r"(?:怎么样|如何|怎样|情况)?[？?。！!]?",
        re.sub(r"\s+", "", prompt),
    )
    city = _CITY_PINYIN.get(match[1]) if match else None
    return f"https://wttr.in/{quote(city)}?format=j1" if city else None


def current_weather_text(url: str, text: str) -> str:
    """Validate provider identity and date before reducing the full response."""
    city = next(
        (
            k
            for k, v in _CITY_PINYIN.items()
            if url == f"https://wttr.in/{quote(v)}?format=j1"
        ),
        None,
    )
    if not city:
        raise ValueError("未知天气查询地址")
    try:
        data = json.loads(text)
        area = data["nearest_area"][0]
        place = area["areaName"][0]["value"]
        region = area["country"][0]["value"]
        current = data["current_condition"][0]
        today = data["weather"][0]
        date = today["date"]
        values = [
            str(v)
            for v in (
                current["temp_C"],
                current["FeelsLikeC"],
                today["mintempC"],
                today["maxtempC"],
            )
        ]
        desc = current["weatherDesc"][0]["value"]
    except (KeyError, IndexError, TypeError, ValueError, RecursionError) as exc:
        raise ValueError("天气服务返回的数据不完整") from exc
    regions = {
        "香港": ("Hong Kong", "China"),
        "澳门": ("Macao", "Macau", "China"),
        "台北": ("Taiwan", "China"),
    }
    if place != _CITY_PINYIN[city] or region not in regions.get(city, ("China",)):
        raise ValueError("天气服务返回的地点不匹配")
    if date != datetime.now(timezone(timedelta(hours=8))).date().isoformat():
        raise ValueError("天气服务未返回当地今天的数据")
    if (
        not all(re.fullmatch(r"-?\d{1,3}", v) for v in values)
        or not isinstance(desc, str)
        or not re.fullmatch(r"[A-Za-z ,.-]{1,80}", desc)
    ):
        raise ValueError("天气数据格式异常")
    temp, feels, low, high = values
    description = _WEATHER_DESC_ZH.get(desc.strip().lower(), desc.strip())
    return (
        f"{city} · {date} · {description}\n"
        f"当前 {temp}°C，体感 {feels}°C，今日预报 {low}～{high}°C"
    )


def _resolve_city(city: str) -> str:
    """将中文城市名转换为英文/拼音，确保 API 识别。"""
    city = city.strip()
    # 先查映射表
    if city in _CITY_PINYIN:
        return _CITY_PINYIN[city]
    # 如果已经是英文，直接返回
    if re.match(r"^[a-zA-Z\s\-]+$", city):
        return city
    # 尝试用原名（wttr.in 对部分中文名也能识别）
    return city


def _get_clothing_advice(temp_c: int) -> str:
    """根据温度获取穿衣建议。"""
    for threshold, label, advice in _CLOTHING_RULES:
        if temp_c >= threshold:
            return f"【{label}】{advice}"
    return "【极寒天气】请穿最厚的保暖衣物，注意防寒！"


def _get_clothing_items(temp_c: int) -> list[str]:
    """根据温度推荐具体衣物清单。"""
    items: list[str] = []
    if temp_c >= 30:
        items.extend(["短袖T恤", "短裤/裙子", "凉鞋/拖鞋", "防晒霜/遮阳帽"])
    elif temp_c >= 25:
        items.extend(["短袖T恤", "薄长裤/短裤", "运动鞋"])
    elif temp_c >= 20:
        items.extend(["长袖衬衫", "薄外套/针织衫", "长裤"])
    elif temp_c >= 15:
        items.extend(["薄毛衣/卫衣", "夹克/薄风衣", "长裤"])
    elif temp_c >= 10:
        items.extend(["毛衣", "厚外套/风衣", "厚长裤"])
    elif temp_c >= 5:
        items.extend(["厚毛衣", "羽绒服/棉服", "保暖裤"])
    elif temp_c >= 0:
        items.extend(["保暖内衣", "厚羽绒服", "加绒裤", "帽子/围巾/手套"])
    else:
        items.extend(
            [
                "加厚保暖内衣",
                "超厚羽绒服",
                "防寒裤",
                "帽子/围巾/手套/耳罩",
                "保暖靴",
                "暖宝宝",
            ]
        )
    return items


def _parse_wttr_json(data: dict, city: str, resolved: str, lang: str) -> dict[str, Any]:
    """解析 wttr.in JSON 响应为统一的天气信息字典。"""
    current = data.get("current_condition", [{}])[0]
    forecast = data.get("weather", [{}])[0]

    # 天气描述（优先中文翻译）
    description = "N/A"
    lang_key = f"lang_{lang}"
    if lang_key in current and current[lang_key]:
        description = current[lang_key][0].get("value", "N/A")
    elif "weatherDesc" in current and current["weatherDesc"]:
        description = current["weatherDesc"][0].get("value", "N/A")

    # 英文描述转中文
    desc_lower = description.strip().lower()
    if desc_lower in _WEATHER_DESC_ZH:
        description = _WEATHER_DESC_ZH[desc_lower]

    temp_c = int(current.get("temp_C", 0))
    feels_like = int(current.get("FeelsLikeC", 0))

    astronomy = forecast.get("astronomy", [{}])[0] if forecast else {}

    return {
        "city": city,
        "resolved_city": resolved,
        "temperature": f"{current.get('temp_C', 'N/A')}°C",
        "temperature_value": temp_c,
        "feels_like": f"{feels_like}°C",
        "description": description,
        "humidity": f"{current.get('humidity', 'N/A')}%",
        "wind_speed": f"{current.get('windspeedKmph', 'N/A')} km/h",
        "wind_dir": current.get("winddir16Point", "N/A"),
        "visibility": f"{current.get('visibility', 'N/A')} km",
        "uv_index": current.get("uvIndex", "N/A"),
        "precipitation": f"{current.get('precipMM', 'N/A')} mm",
        "pressure": f"{current.get('pressure', 'N/A')} hPa",
        "max_temp": f"{forecast.get('maxtempC', 'N/A')}°C" if forecast else "N/A",
        "min_temp": f"{forecast.get('mintempC', 'N/A')}°C" if forecast else "N/A",
        "sunrise": astronomy.get("sunrise", "N/A"),
        "sunset": astronomy.get("sunset", "N/A"),
        "query_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "clothing_advice": _get_clothing_advice(temp_c),
        "clothing_items": _get_clothing_items(temp_c),
        "via_fallback": False,
    }


def _get_weather_via_curl(
    url: str, city: str, resolved: str, lang: str
) -> dict[str, Any]:
    """通过 curl 命令获取天气（降级方案，绕过 HTTP 客户端库限制）。

    当 Python httpx 客户端因代理/SSRF/证书等问题无法连接时，
    回退到系统 curl 命令，确保天气查询始终可用。
    """
    import json
    import subprocess

    try:
        proc = subprocess.run(
            ["curl", "-s", "--max-time", "15", url],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if proc.returncode != 0:
            return {"error": f"curl 请求失败 (返回码 {proc.returncode})", "city": city}
        data = json.loads(proc.stdout)
        result = _parse_wttr_json(data, city, resolved, lang)
        result["via_fallback"] = True
        return result
    except subprocess.TimeoutExpired:
        return {"error": "curl 请求超时", "city": city}
    except json.JSONDecodeError:
        return {"error": "curl 返回数据格式异常", "city": city}
    # broad-ok: 回退路径必须报告失败而不是抛给调用方（含非 OSError 的意外）
    except Exception as e:
        return {"error": f"curl 回退失败: {e}", "city": city}


def get_weather(city: str = "Beijing", lang: str = "zh") -> dict[str, Any]:
    """
    获取指定城市的天气信息。

    主路径使用 Python httpx 客户端；失败时自动降级到系统 curl 命令。

    Args:
        city: 城市名称（中文或英文，如 "北京"、"Beijing"、"Chongqing"）
        lang: 语言（zh 中文，en 英文）

    Returns:
        包含天气信息的字典
    """
    # A12: lang 白名单 + city URL 编码 + 禁 follow_redirects（防注入/重定向）
    lang = lang if lang in ("zh", "en") else "zh"
    resolved = quote(_resolve_city(city), safe="")
    logger.info(f"天气查询: {city} -> {resolved}")

    url = f"https://wttr.in/{resolved}?format=j1&lang={lang}"

    # ── 主路径：Python httpx 客户端 ──
    try:
        with _create_http_client(timeout=15.0, follow_redirects=False) as client:
            resp = client.get(
                url,
                headers={
                    "Accept-Language": "zh-CN,zh;q=0.9",
                    "User-Agent": "Mozilla/5.0",
                },
            )
            resp.raise_for_status()
            data = resp.json()
        return _parse_wttr_json(data, city, resolved, lang)

    except httpx.TimeoutException:
        logger.warning(f"天气查询超时，尝试 curl 降级: {city}")
    except httpx.HTTPStatusError as e:
        logger.warning(
            f"天气查询 HTTP {e.response.status_code}，尝试 curl 降级: {city}"
        )
    except Exception as e:
        logger.warning(f"天气查询失败 ({e})，尝试 curl 降级: {city}")

    # ── 降级路径：系统 curl 命令 ──
    return _get_weather_via_curl(url, city, resolved, lang)


def format_weather_report(info: dict[str, Any]) -> str:
    """格式化天气报告为 Markdown 文本。"""
    if "error" in info:
        return f"❌ 查询失败: {info['error']}"

    lines = [
        f"## 🏙️ {info['city']} 今日天气",
        "",
        "| 项目 | 数据 |",
        "|------|------|",
        f"| 🌡️ 当前温度 | **{info['temperature']}** |",
        f"| 🤔 体感温度 | **{info['feels_like']}** |",
        f"| 🌤️ 天气状况 | **{info['description']}** |",
        f"| 📊 今日温度 | {info['min_temp']} ~ {info['max_temp']} |",
        f"| 💧 湿度 | {info['humidity']} |",
        f"| 💨 风速 | {info['wind_speed']} ({info['wind_dir']}) |",
        f"| 👁️ 能见度 | {info['visibility']} |",
        f"| ☀️ 紫外线指数 | {info['uv_index']} |",
        f"| 🌧️ 降水量 | {info['precipitation']} |",
        f"| 🌅 日出 | {info['sunrise']} |",
        f"| 🌇 日落 | {info['sunset']} |",
        "",
        "---",
        "",
        "## 👔 穿衣建议",
        "",
        f"**{info['clothing_advice']}**",
        "",
        "### 👕 推荐穿搭清单",
        "",
    ]
    for item in info.get("clothing_items", []):
        lines.append(f"- {item}")

    lines.extend(
        [
            "",
            f"_查询时间: {info.get('query_time', 'N/A')}_",
        ]
    )

    return "\n".join(lines)


class WeatherTool:
    """天气查询工具类（供 ToolNode 集成使用）。"""

    def execute(self, city: str = "Beijing", lang: str = "zh") -> dict[str, Any]:
        """执行天气查询，返回格式化的结果。"""
        info = get_weather(city, lang)
        report = format_weather_report(info)
        return {
            "weather_info": info,
            "report": report,
        }


# 全局实例
weather_tool = WeatherTool()
