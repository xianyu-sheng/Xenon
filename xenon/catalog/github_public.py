"""Bounded, anonymous public GitHub reads for single-link overview turns."""

import json
import re

import httpx

from xenon.kernel.contracts import (
    Abort,
    Capability,
    EffectKind,
    Finish,
    ModelView,
    PlanProposal,
    Risk,
    StepContract,
    StepKind,
    ToolIntent,
    ToolSpec,
)
from xenon.nodes.network_security import ssrf_check_url
from xenon.nodes.tool_executor import ToolExecuteResult

NAME = "github_public_overview"
_LINK = re.compile(
    r"(?<![A-Za-z0-9_./])https://github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})"
    r"(?:/([A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}))?/?(?=$|[\s，。！？、\u4e00-\u9fff])"
)
_PROFILE = (
    "login",
    "name",
    "type",
    "bio",
    "company",
    "location",
    "public_repos",
    "followers",
    "following",
)
_REPO = (
    "full_name",
    "description",
    "language",
    "topics",
    "stargazers_count",
    "forks_count",
    "archived",
    "pushed_at",
)


def overview(text: str) -> tuple[ToolSpec, PlanProposal] | None:
    match = _LINK.search(text)
    if not match or text.count("://") != 1:
        return None
    # Only take over an explicit, single overview. Never swallow a second
    # instruction, code task, negative request or arbitrary pasted document.
    words = (text[: match.start()] + " " + text[match.end() :]).lower()
    if not re.search(
        r"看|介绍|分析|总结|报告|概览|summari[sz]e|overview|profile|report", words
    ):
        return None
    if re.sub(
        r"这[个份]|一下|个人|主页|首页|简洁|简短|简要|简明|概览|报告|分析|总结|介绍|查看|看看|看|"
        r"项目|仓库|用户|资料|信息|给我|一份|请|并|的|人|下|帮我|生成|github|"
        r"\b(?:please|summari[sz]e|this|the|profile|repository|repo|give|me|a|brief|overview|report|of|on)\b|[\s，。！？,.!?]",
        "",
        words,
    ):
        return None
    owner, repo = match.groups()
    if owner.lower() in {
        "settings",
        "login",
        "orgs",
        "search",
        "features",
        "marketplace",
        "topics",
        "explore",
        "notifications",
        "new",
        "issues",
        "pulls",
        "dashboard",
        "users",
    } or (repo and repo.endswith(".git")):
        return None
    url = "https://api.github.com/" + (
        f"repos/{owner}/{repo}" if repo else f"users/{owner}"
    )
    spec = ToolSpec(
        name=NAME,
        pack="core",
        capabilities=frozenset({Capability.REMOTE}),
        effects=frozenset({EffectKind.NETWORK}),
        risk=Risk.SENSITIVE,
        params_schema={"url": url},
        description="Read this public GitHub overview without credentials.",
    )
    intent = ToolIntent(Capability.REMOTE, {"tool_name": NAME, "url": url})
    return spec, PlanProposal(
        steps=(StepContract(1, StepKind.INSPECT, intent, targets=(url,)),)
    )


def fetch(url: str) -> ToolExecuteResult:
    if not re.fullmatch(
        r"https://api\.github\.com/(?:users/[A-Za-z0-9-]+|repos/[A-Za-z0-9-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*)",
        url,
    ):
        return ToolExecuteResult(
            NAME, False, "", error="Invalid public GitHub endpoint"
        )
    ok, reason = ssrf_check_url(url)
    if not ok:
        return ToolExecuteResult(NAME, False, "", error=reason)
    try:
        response = httpx.get(url, timeout=12, follow_redirects=False)
        if response.status_code != 200:
            code = response.status_code
            hint = {
                404: "找不到该公开资料，请检查链接或可见性",
                403: "访问受限或达到请求限额",
                429: "请求过多，请稍后重试",
            }.get(code, "请求失败")
            return ToolExecuteResult(
                NAME,
                False,
                "",
                error=f"GitHub HTTP {code} · {hint}",
                raw={"status_code": code},
            )
        data = response.json()
    except httpx.TimeoutException:
        return ToolExecuteResult(NAME, False, "", error="GitHub 请求超时，请稍后重试")
    except (OSError, ValueError, httpx.HTTPError):
        return ToolExecuteResult(NAME, False, "", error="无法连接 GitHub 或解析响应")
    profile = "/users/" in url
    fields = _PROFILE if profile else _REPO
    identity = url.split("/", 4)[-1]
    if (
        not isinstance(data, dict)
        or not isinstance(data.get(fields[0]), str)
        or data[fields[0]].lower() != identity.lower()
    ):
        return ToolExecuteResult(
            NAME, False, "", error="GitHub response identity mismatch"
        )
    public = {
        key: data[key] for key in (*fields, "html_url", "created_at") if key in data
    }
    content = json.dumps(public, ensure_ascii=False)
    return ToolExecuteResult(
        NAME, True, content, raw={"url": url, "status_code": 200, "content": content}
    )


def report(view: ModelView) -> Finish | Abort:
    """Render only the observed receipt. Remote strings never become instructions."""
    row = next(
        (
            x
            for x in reversed(view.working_set)
            if x.get("kind") == "tool_receipt" and x.get("tool") == NAME
        ),
        None,
    )
    if row is None:
        return Abort("缺少 GitHub 读取记录。")
    if row.get("status") != "ok":
        return Abort(
            "无法读取 GitHub 公开资料：" + str(row.get("error") or "缺少成功的读取记录")
        )
    try:
        data = json.loads(row["observation"])
    except (KeyError, ValueError):
        return Abort("GitHub 资料不完整，无法生成概览。")
    profile = "login" in data
    fields = _PROFILE if profile else _REPO
    zh = bool(re.search(r"[\u4e00-\u9fff]", view.task.objective))
    labels = (
        (
            "账号",
            "名称",
            "类型",
            "简介",
            "机构",
            "地区",
            "公开仓库",
            "关注者",
            "正在关注",
        )
        if profile
        else ("仓库", "简介", "主要语言", "主题", "星标", "派生", "已归档", "最近推送")
    )
    lines = []
    for key, label in zip(fields, labels, strict=True):
        value = data.get(key)
        if value is None or value == "" or value == []:
            continue
        if isinstance(value, list):
            value = ", ".join(map(str, value))
        value = " ".join(str(value).split())
        # Remote descriptions are plain text, never terminal control codes
        # or Markdown links/images in the rendered answer.
        value = "".join(ch for ch in value if ch.isprintable())
        value = value.translate(str.maketrans("[]<>", "［］＜＞"))
        lines.append(f"- {label if zh else key.replace('_', ' ').title()}: {value}")
    lines.append("https://github.com/" + data[fields[0]])
    return Finish("\n".join(lines))
