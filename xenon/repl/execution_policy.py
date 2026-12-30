"""Deterministic execution boundaries derived from the user's request.

The policy is intentionally separate from intent detection.  ``write_code``
describes what the user wants produced; it does not grant permission to write
files or execute commands.  Explicit user constraints always win.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from enum import IntEnum

from xenon.kernel.contracts import TEST_SCOPE

logger = logging.getLogger(__name__)


class ExecutionLevel(IntEnum):
    """Maximum side-effect level authorized by the current request."""

    ANSWER_ONLY = 0
    READ_ONLY = 1
    WRITE = 2
    EXECUTE = 3


_EXECUTION_BOUNDARY_MARKER = "## 本轮执行边界（最高优先级）"

#: Persistent ceiling set by ``/permissions <mode>``.  The four names map onto
#: the execution level the classifier may reach; the matching
#: ``PermissionMode`` is chosen in ``runtime_adapter`` (default → SCOPED,
#: bypass → BYPASS).  Until a mode is chosen the classifier decides alone.
PERMISSION_MODE_LEVELS: dict[str, int] = {
    "plan": int(ExecutionLevel.READ_ONLY),
    "default": int(ExecutionLevel.WRITE),
    "accept_edits": int(ExecutionLevel.WRITE),
    "bypass": int(ExecutionLevel.EXECUTE),
}


def execution_boundary_text(level: ExecutionLevel | int) -> str:
    """Render one deterministic, turn-local authorization boundary."""
    boundary = {
        int(ExecutionLevel.ANSWER_ONLY): (
            "本轮未授权任何工具调用，请直接在回答中完成；"
            "若完成任务确实需要读取、写入或执行外部内容，"
            "请先向用户说明原因并询问是否授权，不要仅以权限为由放弃。"
            "不要输出任何工具调用/函数调用的占位文本，直接用自然语言回答。"
        ),
        int(
            ExecutionLevel.READ_ONLY
        ): (
            "本轮只允许只读工具，禁止写文件、修改状态或执行命令；"
            "若完成任务必须写入或运行命令，请先向用户说明原因并询问是否授权，"
            "不要仅以权限为由放弃。"
            "如需读写/执行，请用自然语言说明需要的操作，不要输出工具调用格式。"
        ),
        int(
            ExecutionLevel.WRITE
        ): (
            "本轮允许读取和写入，但禁止 command、动态工具及任何命令执行；"
            "如需运行命令，请先向用户说明原因并询问是否授权。"
        ),
        int(ExecutionLevel.EXECUTE): "本轮已授权按正常权限闸门使用执行类工具。",
    }.get(int(level), "")
    if not boundary:
        return ""
    return (
        f"{_EXECUTION_BOUNDARY_MARKER}\n{boundary}"
        "该边界优先于其他提示；需要越界时先询问用户。"
    )


def bind_execution_boundary(text: str, level: ExecutionLevel | int) -> str:
    """Append the boundary once so it becomes part of immutable turn history."""
    if _EXECUTION_BOUNDARY_MARKER in text:
        return text
    boundary = execution_boundary_text(level)
    return f"{text}\n\n{boundary}" if boundary else text


def strip_execution_boundary(text: str) -> str:
    """Remove Xenon's own suffix before classifying the user's tool intent."""
    return text.split(_EXECUTION_BOUNDARY_MARKER, 1)[0].rstrip()


def rebind_execution_boundary(text: str, level: ExecutionLevel | int) -> str:
    """Replace an existing boundary when a turn is escalated mid-flight.

    ``bind_execution_boundary`` is intentionally idempotent for a frozen
    history.  Direct mode can discover a real action claim *after* the
    answer-only boundary was attached, then delegate to ReAct; without
    rebinding, ReAct keeps reading the old answer-only boundary and accepts a
    no-tool final answer such as ``["stdio"]``.  Rebind only at that explicit
    escalation point.
    """
    return bind_execution_boundary(strip_execution_boundary(text), level)


@dataclass(frozen=True)
class ExecutionPolicy:
    """A small, inspectable authorization decision for one user turn."""

    level: ExecutionLevel
    reason: str
    explicit_no_write: bool = False
    explicit_no_execute: bool = False
    # Targets named by a scoped negation, e.g. "不要修改 probe.txt".  The turn
    # may still write elsewhere; the tool boundary rejects these paths.
    protected_write_paths: tuple[str, ...] = ()
    # A *relative* negation ("不要修改其他文件") protects everything except the
    # paths the request names; it is not a ban on the requested write.
    protected_write_others: bool = False
    allowed_write_paths: tuple[str, ...] = ()

    @property
    def requires_tools(self) -> bool:
        return self.level >= ExecutionLevel.READ_ONLY

    @property
    def allows_write(self) -> bool:
        return self.level >= ExecutionLevel.WRITE and not self.explicit_no_write

    @property
    def allows_execute(self) -> bool:
        return self.level >= ExecutionLevel.EXECUTE and not self.explicit_no_execute

    @property
    def locks_answer_only(self) -> bool:
        """Whether automatic routing is forbidden from escalating this turn."""

        return self.level is ExecutionLevel.ANSWER_ONLY and (
            self.explicit_no_write or self.explicit_no_execute
        )


_NO_TOOLS = re.compile(
    r"(?:不要|无需|不需要|禁止)(?:使用|调用)?(?:任何)?(?:工具|tool)"
    r"|(?:do\s+not|don't|without)\s+(?:use|using|call(?:ing)?)\s+(?:any\s+)?tools?"
    r"|\bno\s+tools?\b",
    re.IGNORECASE,
)
_CHAT_OUTPUT = re.compile(
    r"(?:只|仅)?(?:在)?(?:对话|聊天)(?:框|区域|中|里)?(?:内)?(?:直接)?"
    r"(?:输出|展示|给出|回答|回复)"
    r"|(?:输出|展示|给出)(?:到|在|至)?(?:当前)?(?:对话|聊天)(?:框|区域|中|里)?"
    r"|(?:output|show|return|respond)(?:\s+it)?\s+(?:only\s+)?(?:in|to)\s+"
    r"(?:the\s+)?(?:chat|conversation)"
    r"|\b(?:chat|conversation)\s+only\b",
    re.IGNORECASE,
)
# 通用禁令词。裸「别」前不允许直接跟汉字，避免把「特别是修改方案」读成
# 禁令；「先别/我别/可别/千万别」是真实口语，单独放行。
_NEG_WORDS = (
    r"(?:不要|不用|不需要|无需|请勿|切勿|严禁|禁止|不准|不许|不得|不可|勿|"
    r"先别|我别|可别|千万别|(?<![\u4e00-\u9fff])别)"
)
# 变更类动词。裸「改」必须携带目标（改代码/改文件/改任何…），否则
# 「改变/改善/改为」等词会被误伤。
_MUTATION_VERBS = (
    r"(?:修改|编辑|改动|变更|替换|删除|移除|覆盖|重写|重构|触碰|碰|乱改"
    r"|动(?:这个|该|当前|任何|所有|它|其|代码|文件|脚本|模块|配置|项目|仓库|"
    r"README|readme)"
    r"|改(?:代码|文件|脚本|模块|配置|项目|仓库|README|readme|这个|该|当前|"
    r"任何|所有|它|其))"
)
# Keep the extra negations local to tests. A general "不能" may describe
# a bug. The English noun must end the clause, not start tests/foo or tests.py.
_NO_TEST_WRITE = re.compile(
    r"(?:" + _NEG_WORDS + r"|不能|不允许)(?:再)?(?:修改|编辑|改动|改|动|碰|删掉|删除|重写|覆盖)\s*"
    r"(?:单元)?测试(?:文件|用例|代码)?(?=$|[\s，。；、！？,;.!?]|但|并|然后|来绕过)"
    r"|\b(?:do\s+not|don't|never|must\s+not)\s+(?:edit|modify|change|touch|update|delete|remove)\s+"
    r"(?:(?:any|the)\s+)?(?:unit\s+)?(?:tests|test\s+(?:files?|cases?))"
    r"(?=\s*(?:$|[，。；、！？,;!?]|\.(?:\s|$)))",
    re.IGNORECASE,
)
# A standalone remote constraint has no local file target. Keep the negated
# verb in _NO_WRITE so it cannot contribute a positive creation signal.
_NO_PULL_REQUEST = re.compile(
    r"(?:请你?|帮我|然后|再)?[ \t]*" + _NEG_WORDS
    + r"(?:再)?(?:创建|新建)[ \t]*(?:PR|pull[ \t]+request)", re.IGNORECASE
)
# Descriptions of a faulty rule are nouns. Match only the diagnostic
# construction, never "禁止写入的作用域是..." or a separate restriction.
_WRITE_SCOPE_DIAGNOSIS = re.compile(
    r"(?:禁止写入|“禁止写入”|「禁止写入」)的(?:作用域|适用范围)"
    r"(?:判断错误|有误|错误|跨过|越过|不正确|过大|过宽)"
)
_NO_WRITE = re.compile(
    "|".join(
        [
            _NO_TEST_WRITE.pattern,
            r"(?:不要|不用|别|勿|无需|不需要|禁止|不)(?:再)?"
            r"(?:写入|保存|创建|新建|落盘)(?:任何)?(?:到)?(?:文件|磁盘)?",
            r"(?:不要|不用|别|勿|无需|不)(?:再)?(?:写|存|建)(?:入|到)?(?:任何)?文件",
            _NEG_WORDS + r"(?:再)?[^，。！？,.!?\n]{0,4}?" + _MUTATION_VERBS,
            # 「别改 calc.py」：裸动词直接跟一个文件名目标。上面的
            # _MUTATION_VERBS 要求「改代码/改文件」，不带这些名词就漏掉，
            # 于是「别改 calc.py」被读成放行或全局禁令。
            _NEG_WORDS
            + r"(?:再)?(?:修改|改|动|碰|删掉|删除|重写|覆盖)\s*"
            r"(?=[A-Za-z0-9_./\\-]+\.[A-Za-z0-9]{1,10}\b)",
            # 「保留 calc.py 不变」：否定在路径之后。
            r"保留[^，。；\n]{0,40}?(?:不变|不改|不动|原样)",
            r"\b(?:leave|keep)\s+[^\n,;]{0,60}?\s(?:unchanged|untouched|as\s+is)\b",
            r"(?:do\s+not|don't|never|without|must\s+not|may\s+not|not\s+allowed\s+to)\s+"
            r"(?:write|save|create|modify|edit|delete|change|touch|update|remove)"
            r"(?:\s+(?:any|a|the|other|remaining|rest\s+of\s+the))?"
            r"(?:\s+files?\b|\s+(?=[A-Za-z0-9_./\\-]+\.[A-Za-z0-9]{1,10}\b))",
            r"\bno\s+file\s+(?:write|changes?)\b",
        ]
    ),
    re.IGNORECASE,
)
_NO_EXECUTE = re.compile(
    r"(?:不要|无需|不需要|禁止|不)(?:执行|运行|跑|测试)(?:任何)?(?:命令|脚本|程序|代码|测试)?"
    r"|(?:do\s+not|don't|without)\s+(?:run|execute|test)(?:ing)?\b"
    r"|\bno\s+(?:execution|commands?|tests?)\b",
    re.IGNORECASE,
)

_EXECUTE = re.compile(
    r"(?:执行|运行|跑一下|跑下|测试|验证)(?:这|该|一下|下|看看|脚本|程序|代码|命令|测试|pytest|python|npm|pnpm|yarn)?"
    r"|(?:run|execute|test|verify)(?:\s+it|\s+this|\s+the|\s+pytest|\s+python|\s+npm|\b)"
    r"|\b(?:pytest|npm\s+test|pnpm\s+test|cargo\s+test|go\s+test)\b"
    # 「安装依赖」「pip install …」：装包必然要执行进程，却不在上面任何一条里，
    # 于是被判只读、连问都不问就拒绝。包管理器动词本身就是执行信号。
    # 「安装依赖」「pip install …」：装包必然要执行进程，却不在上面任何一条里，
    # 于是被判只读、连问都不问就拒绝。只认「安装 + 依赖类名词」和包管理器命令，
    # 避免把「更新文档里的安装步骤」这种描述性说法当成执行请求。
    r"|(?:安装|装一下|装下|更新|升级)\s*(?:一下|下)?\s*"
    r"(?:依赖|依赖包|requirements|requirements\.txt|包|软件包|模块|库|插件|环境|第三方)"
    r"|(?<![\w-])(?:pip|pip3|npm|pnpm|yarn|cargo|go|gem|composer|apt|apt-get|brew"
    r"|choco|winget)\s+(?:install|add|update|upgrade|remove|uninstall)\b",
    re.IGNORECASE,
)
_WRITE = re.compile(
    r"(?:写入|保存|落盘).{0,12}(?:文件|目录|磁盘|路径|[/~.]|[A-Za-z]:\\)"
    r"|(?:写|编写)(?:一个|个)?\s*(?:[\w.-]+\.[A-Za-z0-9]+\s*)?(?:文件|目录|文件夹)"
    # 「写 hello.py」：动词直接接一个文件名，中间没有「文件」二字。第三条只列了
    # 创建/新建/生成…，把「写」漏掉了 —— 于是「写一个 hello.py」被判成只读，
    # 写请求在权限层就被拦下。文件名后缀本身就是写目标的证据。
    r"|(?:写|编写|创建|新建|生成|修改|编辑|替换|删除)"
    r".{0,24}(?:文件|目录|文件夹|项目|仓库|代码库|(?<!\w)\w+\.[A-Za-z0-9]+)"
    r"|(?<!\w)\w+\.[A-Za-z0-9]+.{0,16}(?:修改|编辑|替换|删除|改一下|改下)"
    # 「在 x.txt 写入一行」「config.yaml 里补一段」：目标在前、动作在后。
    # 以上所有分支都要求动词在前，于是这类最常见的写作语序在权限层被判成
    # 只读，真实任务（计划探测）里连写工具都没有被提供。「查看 x 里写的内容」
    # 是描述不是请求：`写` 后接 的/着/过 时不算。这是语序结构，不是词表。
    #
    # 每个 `[\w.-]+` 分支都必须带 `(?<!\w)`：没有它，`finditer` 在每个位置都
    # 尝试「吃掉整段 \w 再回溯找一个点」，在 "x"*100k 这种刷屏输入上是 O(n²)
    # （实测 30k 字符 4.2s、100k 字符 95s，CI 3.10 直接超时）。前缀断言把
    # 尝试次数压到词边界上，匹配语义不变：文件名本来就只从边界开始。
    r"|(?<![\w./\\-])[\w./\\-]+\.[A-Za-z0-9]{1,10}\s*(?:里|中|内|上)?\s*"
    r"(?:写入|写到|保存|保存到|追加|输出|导出|创建|修改|编辑|替换|删除|添加|插入|补充|"
    r"写(?![的着过]))"
    # 语义意图（修复/重构/优化/更新 + 代码实体）不在此处判定：正则只负责
    # 操作原语与显式结构，语义由 LLM 分类器主导（无分类器时保守回落）。
    r"|(?:删除|移除|去掉|清理).{0,16}(?:代码|注释|日志|文件|目录|依赖|引用|导入|import)"
    # 动宾倒装：「把重复代码重构成函数」「把 X 改成 Y」。
    r"|(?:把|将).{1,24}(?:重构|改写|修改|调整|改|变)(?:成|为|到|一下|下)"
    r"|(?:write|save|create|edit|modify|patch|replace|delete).{0,30}\b(?:file|directory|project|repo|disk)\b"
    r"|(?:fix(?:ing|es|ed)?|repair(?:ing|s|ed)?|correct(?:ing|s|ed)?|implement(?:ing|s|ed)?|"
    r"update(?:ing|s|ed)?|remov(?:e|ing|ed|es)|refactor(?:ing|s|ed)?|improve(?:ing|s|d)?)"
    r".{0,40}\b(?:file|directory|project|repo|codebase)\b"
    r"|(?:写|保存|生成)(?:到|至|进)\s*(?:[/~.]|[A-Za-z]:\\)"
    r"|(?:提交|推送|合并)(?:这|该|当前|上述|刚才|本次)?(?:份|个|些)?"
    r"(?:代码|更改|修改|变更|commit|PR|分支|标签|版本)"
    r"|(?:提交|推送|合并)(?:到|至)\s*(?:GitHub|GitLab|Gitee|origin|远程仓库)"
    # 「修复 util.py」「fix util.py」：变更动词直接接文件名。上面的模式要求
    # 动词后跟「文件/代码」等名词（fix … file）或「把X改成Y」结构，最常见的
    # 「动词 + 文件名」句式反而被判成只读，编辑请求在权限层就被拦下。
    r"|(?:修复|修改|更新|完善|补充|优化|调整|重构|重写|改)\s*(?:一下|下)?\s*"
    r"(?:这个|该|那个|当前|上述)?\s*[\w./\\-]+\.[A-Za-z0-9]{1,10}"
    r"|\b(?:fix|repair|correct|update|change|modify|edit|patch|refactor|rewrite)"
    r"\s+(?:the\s+|a\s+|an\s+)?[\w./\\-]+\.[A-Za-z0-9]{1,10}\b"
    # An imperative replacement names the file after the values.
    r"|^(?:please\s+)?(?:change|replace)\s+[^.!?;\n]{1,48}?\s+(?:to|with)\s+"
    r"[^.!?;\n]{1,48}?\s+in\s+[`'\"]?[\w./\\-]+\.[A-Za-z0-9]{1,10}\b"
    r"|(?:把|将).{1,24}(?:改|修复|修改|更新)(?:好|了|掉)?(?=[\s，。！？,.!?]|$)"
    r"|\bgit\s+(?:add|commit|push|merge|rebase|checkout)\b",
    re.IGNORECASE,
)
_READ_ONLY = re.compile(
    r"(?:读取|查看|打开|检查|搜索|查询|查找|查一下|调研|调查|了解|研究|"
    r"比较|对比|列出|统计)(?:一下|下|这个|该|当前|文件|目录|内容|代码|项目|仓库)?"
    # “读”是中文口语中最常见的文件读取请求。使用“短对象 + 外部资源类型”
    # 的语言结构，而不是枚举简历/论文等业务领域；同时排除“读懂”。
    r"|(?:读|阅读)(?!懂)(?:一下|下)?[^，。！？,.!?\n]{0,12}"
    r"(?:工具|文件|目录|内容|代码|项目|仓库|文档|资料)"
    r"|(?:分析|审查).{0,16}(?:文件|目录|项目|仓库|代码库)"
    r"|(?:read|view|inspect|search|find|list|count|check|grep)\b"
    r"|(?:show|open).{0,24}(?:content|file|directory|\w+\.[A-Za-z0-9]+)"
    r"|(?:review|analy[sz]e).{0,16}(?:file|directory|project|repo|codebase)"
    r"|(?:抓取|下载|访问).{0,16}(?:网页|页面|网址|URL)"
    r"|(?:fetch|download|scrape|crawl).{0,20}(?:web|page|url)"
    r"|https?://|github\.com/",
    re.IGNORECASE,
)

# 显式但此前漏判的写入结构：动词 + 方向补语 + 目标（写到/输出到/记录到/
# 保存为…）、在某个文件里加/补内容、更新 README/说明、以及英文 to/into/as。
# 这些句式在真实对话里比「写入 X 文件」常见得多，旧词表全部漏判为只读/闲聊。
_WRITE_TARGETED = re.compile(
    # 中文：动词 +（量词/内容）+ 到/至/进/为 + 目标
    r"(?:写|写入|保存|记录|输出|导出|生成|整理|汇总|追加|另存)"
    r"(?:一份|一个|个|些|一段|成|一下)?"
    r"[^，。！？,.!?\n]{0,14}?"
    r"(?:到|至|进|为)\s*"
    r"(?:[`'\"]?[\w./\\~:+-]+\.[A-Za-z0-9]{1,8}|文件|目录|文件夹|磁盘|磁盘上|"
    r"本地|路径|README|readme|桌面|我的桌面|桌面目录|下载|下载目录|"
    r"文档|文档目录|我的文档|主目录|家目录|项目根|项目目录|当前目录|"
    r"工作目录|这里)"
    # 中文：写在/保存在 …（桌面/文件…）上/里/中
    r"|(?:写|写入|保存|生成|导出|输出|存|落盘)[^，。！？,.!?\n]{0,12}?"
    r"在\s*[^，。！？,.!?\n]{0,8}?"
    r"(?:桌面|我的桌面|桌面目录|下载|下载目录|文档|文档目录|主目录|家目录|"
    r"项目根|项目目录|当前目录|工作目录|这里|磁盘|文件|目录|文件夹|路径|本地)"
    r"(?:上|里|中|内)?"
    # 中文：动词 +（可选方向）+ 语言级目标（写入桌面 / 写到桌面上 / 存到桌面）
    r"|(?:写|写入|保存|落盘|输出|导出|生成|存)(?:到|至|进|为|入)?\s*"
    r"(?:桌面|我的桌面|桌面目录|下载|下载目录|文档|文档目录|主目录|家目录|"
    r"项目根|项目目录|当前目录|工作目录|这里|磁盘)(?:上|里|中|内)?"
    # 中文：生成/写… + 存/保存/归档 + 补语（目标由上下文承载）
    r"|(?:生成|写|整理|汇总|导出|记录|输出)[^，。！？,.!?\n]{0,14}?"
    r"(?:存|保存|放|落|归档)(?:起来|下来|到|进|成)"
    # 中文：在 <文件/模块/…> 里加/补/插入
    r"|(?:在|往|向|给)[^，。！？,.!?\n]{0,16}?"
    r"(?:文件|脚本|模块|配置|代码|项目|仓库|README|readme|[\w.-]+\.\w{1,8})"
    r"[^，。！？,.!?\n]{0,10}?(?:加|添加|补上|补|新增|插入|追加)"
    # 中文：加/补/插入 … 到/进 <文件/路径>
    r"|(?:加|添加|补上|补|新增|插入|追加)[^，。！？,.!?\n]{0,12}?"
    r"(?:到|进|在)[^，。！？,.!?\n]{0,12}?"
    r"(?:文件|脚本|模块|配置|README|readme|[\w.-]+\.\w{1,8})"
    # 中文：更新/修改/改 + README/说明/配置
    r"|(?:更新|修改|改|编辑|修订|补充|完善)(?:一下|下)?\s*"
    r"(?:README|readme|read\s*me|说明文档|安装说明|使用说明|配置(?:文件)?)"
    # English: write/save/output/append … to/into/as <file-ish>
    r"|(?:write|save|output|log|export|append|dump)\s+(?:\w+\s+){0,3}?"
    r"(?:to|into|as)\s+"
    r"(?:[`'\"]?(?:\S*[/\\]\S+|\S+\.\w{1,8})|the\s+file|a\s+file|file)\b",
    re.IGNORECASE,
)

# Explicit work-item delivery: "实现 #22" / "修复 issue #22" is an
# engineering task, not a request to paste code into chat.  It authorizes
# both file writes and the command execution needed to verify the change.
# Keep it tied to an issue/PR/task noun; bare "实现一个排序函数" remains
# answer-only code generation.
_TASK_DELIVERY = re.compile(
    r"(?:实现|修复|解决|完成|落地|开发|处理|关闭|认领|做掉|搞定|"
    r"implement|fix|resolve|complete|address|work\s+on)"
    r"\s*(?:一下|下|掉)?\s*(?:这个|该|上述|当前|那个)?\s*"
    r"(?:issue|Issue|ISSUE|#\d+|PR|pull\s+request)"
    r"|(?:issue|Issue|#\d+|PR)\s*(?:的)?\s*(?:实现|修复|完成|解决)",
    re.IGNORECASE,
)

# 延迟/条件式写入：用户提到了写入，但要求“等确认/我说了再写”。
# 这不是禁令（区别于 _NO_WRITE）：本轮不执行，但动作被登记为待批准。
_DEFER_WRITE = re.compile(
    r"(?:让|等|叫)(?:我|你)(?:说|回复|确认|同意|指示|发话)(?:了)?[^，。！？,.!?\n]{0,4}?(?:再|后|之后|才)?[^，。！？,.!?\n]{0,2}?(?:写|保存|落盘|创建|执行|动手)"
    r"|(?:让|等|叫)(?:我|你)(?:写|做|动手|执行)[^，。！？,.!?\n]{0,8}?(?:再|然后|之后|才)?(?:写|保存|落盘|创建|执行|动手)"
    r"|(?:我|你)(?:说|回复|发话|确认)(?:了)?(?:再|后|之后)(?:写|保存|落盘|创建|执行)"
    r"|(?:先|暂时|暂且)(?:只|仅)?[^。！？.!?\n]{0,24}?(?:回复|展示|看看|给我|贴|发)"
    r"[^。！？.!?\n]{0,16}?(?:再|然后|之后|才)[^。！？.!?\n]{0,6}?(?:写|保存|落盘)"
    r"|(?:先|暂时|暂且)(?:别|不要|不用|不必|无需)(?:写|保存|落盘|创建|生成(?:文件)?|执行)"
    r"|(?:不要急着?|别急)(?:写|保存|落盘|执行)"
    r"|(?:wait|waiting)\s+(?:for|until)\s+(?:my|i|the user)(?:'s)?\s+(?:say|approval|confirmation|go)"
    r"|(?:once|after|when)\s+i\s+(?:say|confirm|approve|tell\s+you)"
    r"|(?:do\s+not|don't)\s+(?:write|save|create|execute)\s+(?:it\s+)?(?:yet|until|before)"
    r"|(?:ask|check\s+with)\s+(?:me\s+)?(?:first|before\s+(?:writing|saving|creating|running))",
    re.IGNORECASE,
)
# 裸祈使句：只有动词、没有目标（“请写入”）。它仍表达写盘请求，只是目标
# 要靠上文/待批动作补全，不能当作闲聊。无上下文时会走一次性确认。
_BARE_WRITE_IMPERATIVE = re.compile(
    r"(?:请|麻烦|帮我|给我|直接|现在|马上|立刻)?\s*(?<![别不勿没])"
    r"(?:写入|写吧|保存吧|存吧|落盘|落盘吧|写文件|保存文件|存一下|写一下|写入吧)"
    r"\s*(?:吧|了|一下|下来)?\s*[。！!，,]?\s*$",
    re.IGNORECASE,
)
# 弱信号（分歧时用）：文本同时出现动作动词与落盘目标。它不决定级别，
# 只用于“分类器说 chat_only / 低置信”时的覆盖与询问判断。
_ACTION_VERBS = re.compile(
    r"(?:写|写入|保存|落盘|存|输出|导出|生成|创建|新建|修改|编辑|删除|移除|"
    r"追加|运行|执行|跑|测试|验证|提交|推送|部署)",
    re.IGNORECASE,
)
_TARGET_NOUNS = re.compile(
    r"(?:桌面|我的桌面|下载|下载目录|文档|文档目录|图片|主目录|家目录|"
    r"项目根|项目目录|当前目录|工作目录|文件|目录|文件夹|磁盘|路径|"
    r"脚本|模块|配置|README|readme|"
    r"[A-Za-z]:[\\/]|[\w./\\~+-]+\.[A-Za-z0-9]{1,8})",
    re.IGNORECASE,
)


# ── 隐含意图（显式动词缺失时的兜底） ──────────────────────
# 上面的 _WRITE / _READ_ONLY 要求用户说出「写入/保存/修改」这类显式动词。
# 但真实请求里目标往往由句式承载而非动词：「我需要一个 config.yaml」
# 「帮我把这段存起来」表达的是写盘意图，却一个显式写入动词都没有，此前
# 被判成 ANSWER_ONLY——LLM 拿不到写工具，只能把内容贴在对话里，用户看到的
# 就是「明明让他写文件，他却只是聊天」。
#
# 这里刻意不枚举业务领域，只描述语言结构：需求句式（需要/想要/给我）+
# 文件实体（扩展名/路径/目录），或处置句式（把…存/放/整理）。
_IMPLICIT_WRITE = re.compile(
    # 需求句式 + 具名文件：「我需要一个 config.yaml」「给我一份 README.md」
    # 三条边界，缺一条就会误判：
    #  1. 裸的「要/想」要排除前置否定，否则「不要写文件」被读成授权；
    #  2. 需求动词后不能紧跟生成动词——「想写一个脚本」要的是代码本身，
    #     不是磁盘上的文件，属于 write_code 的仅回答语义；
    #  3. 实体必须是**带扩展名的具名文件**。裸的「脚本/模块/配置」在
    #     「写个脚本给我看看」里指的是内容，不是落盘目标。
    r"(?<![不别勿])(?:需要|想要|想|要|给我|来一个|来个|搞|弄)"
    r"(?!\s*(?:写|编写|生成|做|实现|设计))(?:一个|一份|个|份)?"
    r"[^，。！？,.!?\n]{0,16}"
    r"(?:\w+\.[A-Za-z0-9]{1,6}\b|文件|文件夹|目录)"
    # 处置句式：「把这段存起来」「将结果保存下来」（存/放/整理 + 趋向补语）
    r"|(?:把|将)[^，。！？,.!?\n]{0,24}(?:存|放|落|整理|归档|导出)"
    r"(?:起来|下来|到|进|成|好)"
    # 英文需求句式
    r"|(?:need|want|give\s+me|make\s+me|create\s+me)\s+"
    r"(?:a|an|the|one)?\s*[^,.!?\n]{0,16}"
    r"(?:\w+\.[A-Za-z0-9]+|file|script|config|directory|folder|module)",
    re.IGNORECASE,
)
_IMPLICIT_READ = re.compile(
    # 认知动词 + 外部实体：「看看这个项目」「了解下这份代码」
    r"(?:看看|看下|瞧瞧|了解|熟悉|摸清|梳理|捋一下|过一遍)(?:一下|下)?"
    r"[^，。！？,.!?\n]{0,12}"
    r"(?:文件|目录|代码|项目|仓库|实现|结构|逻辑|配置|文档|日志)"
    # 疑问句式指向代码实体：「这个函数是干什么的」「哪里定义的」
    r"|(?:是(?:干|做)什么|干嘛用|有什么用|在哪(?:里)?|哪里)"
    r"(?:的|之)?(?:定义|实现|调用|声明)?"
    # 英文认知动词
    r"|(?:take\s+a\s+look|walk\s+through|go\s+over|figure\s+out)\b",
    re.IGNORECASE,
)

# 「显式点名工具 / 显式要求调用工具」是结构信号，不是领域枚举：MCP 生态里
# 工具名永远是 ``server:tool`` 这种命名空间标识符，用户只要写出一个这样的
# 记号，或者用调用动词点名「… 工具」，本回合就必须带着真实工具集进循环。
# 少了这条信号，真实任务「使用 MCP 工具 e2e_echo:echo 回显 hello」被判成
# 「请求不需要外部操作」（ANSWER_ONLY），直接对话回答「没有这个工具」——
# 工具明明已注册、已发现、已注入，只是回合从未进内核。
_TOOL_REQUEST = re.compile(
    # 命名空间标识符：两侧都以字母开头，排除时间 12:30、URL http://、
    # Windows 盘符 C:\ 和文件尾部（(?<!...) 防止从更长标识符中间截取）。
    r"(?<![A-Za-z0-9_.:/-])[A-Za-z][\w.-]*:[A-Za-z][\w.-]*(?![\w/])"
    # 调用动词 + 近距离工具名词：「使用/调用/借助 … 工具」。只要求结构与
    # 距离，不枚举任何 MCP/领域名称。
    r"|(?:使用|调用|借助|通过|利用|试着用|用一下|调一下|发起)\s*"
    r"[^，。！？,.!?\n]{0,24}?工具"
    r"|(?:use|call|invoke|run)\s+(?:the\s+)?[\w.:-]{0,32}\s*tools?\b",
    re.IGNORECASE,
)

_REQUEST_CUE = re.compile(
    r"(?:请(?:你)?|请帮我|帮(?:我)?|麻烦(?:你)?|劳烦(?:你)?|能否|"
    r"可否|可以(?:请你|帮我))\s*",
    re.IGNORECASE,
)
_DIRECT_BARE_GIT_REQUEST = re.compile(
    r"(?:请(?:你)?|请帮我|帮(?:我)?|麻烦(?:你)?|现在|立即|直接|开始|继续)"
    r"\s*(?:提交|推送|合并)(?:一下|吧)?(?:[，。！？,.!?]|$)"
    # 「把这个项目 push 到 origin」「把改动提交一下」：动词前后有宾语或中英混写。
    # 上面那条要求动词紧跟标点或结尾，于是一句完整的推送请求被判成"不需要外部
    # 操作"。只认明确的动作句（结尾、指向远端），避免把
    # 「我想把项目推送到其他平台，帮我比较…」这类假设句算成授权。
    r"|(?:提交|推送|push|commit)\s*(?:一下|吧)?\s*(?:到|至)\s*"
    r"(?:origin|upstream|远端|远程|远程仓库|远端仓库|github|gitlab|gitee)"
    r"|(?:把|将)[^，。！？,.!?\n]{1,24}(?:提交|推送|push|commit)"
    r"\s*(?:一下|吧)?\s*[。！!]?\s*$",
    re.IGNORECASE,
)
_PATH_REFERENCE = re.compile(
    r"(?:^|\s)(?:\./|\.\./|src/|tests?/|lib/|app/|[/~])\S+"
    r"|(?:^|\s)[A-Za-z]:[\\/]\S+"
    r"|\b\w+\.(?:py|js|ts|jsx|tsx|java|c|cpp|h|go|rs|rb|php|html|css|json|"
    r"yaml|yml|toml|xml|md|txt|pdf|tex|docx?|rtf|csv|xlsx?|xlsm|et|pptx?|epub|"
    r"log|sh|bat|ps1)\b",
    re.IGNORECASE,
)
_URL_REFERENCE = re.compile(r"https?://|github\.com/", re.IGNORECASE)
# 征询解释语义：用户要的是原因/思路/建议（提问式），而不是施工。
# 只收录疑问/征询形式，避免「修复它并告诉我原因」这类命令式误伤。
_ADVISORY = re.compile(
    r"(?:思路|有什么建议|有什么看法|什么建议|为什么呢?|原因是什么|告诉我原因|"
    r"怎么解决|如何解决|工作原理|是什么原理|做什么用的|怎么回事|哪个好|"
    r"解释(?:一下|下)?)"
)


def _split_request_clause(source: str) -> str:
    """Authorize side effects from the final explicit request clause."""

    # A final "请勿创建 PR" constrains the request preceding it.
    cues = list(_REQUEST_CUE.finditer(source))
    if cues and _NO_PULL_REQUEST.fullmatch(source[cues[-1].start():].rstrip(" \t。.!！")):
        cues.pop()
    if cues:
        return source[cues[-1].end() :].strip() or source
    return source


def _snippets(
    pattern: re.Pattern[str],
    text: str,
    *,
    limit: int = 3,
) -> tuple[str, ...]:
    """Return deduplicated matched snippets (bounded, for prompts/logs)."""

    out: list[str] = []
    for match in pattern.finditer(text):
        snippet = match.group(0).strip()
        if snippet and snippet not in out:
            out.append(snippet)
        if len(out) >= limit:
            break
    return tuple(out)


#: A read verb is only structural when it governs a *named file*.  The verb
#: vocabulary is deliberately orthogonal to any domain: "读 README.md" and
#: "read config.yaml" are the same shape.
_READ_TARGET_VERB = re.compile(
    r"(?:读|读取|阅读|查看|看一下|看看|打开|检查|分析|审查|浏览|"
    r"read|open|inspect|review|analy[sz]e|look\s+at|check)",
    re.IGNORECASE,
)

#: How close a path must be to the read verb to count as its object.  A path
#: merely mentioned elsewhere ("pyproject.toml 里通常有什么配置？") is not a read
#: request; 16 characters covers "读一下 ./README.md，然后…" without spanning a
#: whole clause.
_READ_TARGET_WINDOW = 16


def _reads_named_path(source: str) -> bool:
    """True when the text asks to read a specific file, not just names one.

    A file name alone is data — "pyproject.toml 里有什么" is a knowledge
    question.  A read verb *governing* the name ("读 README.md") is an
    instruction, and that instruction must survive a classifier that labels the
    turn as chat: measured through the TS front-end, "读 README.md 和 calc.py，
    告诉我 add 有什么 bug" was answered from memory ("我没有文件读取工具") while
    the files sat in the workspace.
    """

    spans = [match.span() for match in _PATH_REFERENCE.finditer(source)]
    if not spans:
        return False
    for verb in _READ_TARGET_VERB.finditer(source):
        for start, end in spans:
            gap = start - verb.end() if start >= verb.end() else verb.start() - end
            if 0 <= gap <= _READ_TARGET_WINDOW:
                return True
    return False


@dataclass(frozen=True)
class ExecutionSignals:
    """Deterministic signals extracted from one user turn.

    This is the regex layer and it **never decides the final level**.  It
    reports primitives (write/execute structures), constraints (negations,
    chat-only) and evidence snippets.  ``classify_execution_policy`` and the
    LLM merge layer both consume this object, so regexes live in one place
    and cannot drift apart across layers.
    """

    write_patterns: tuple[str, ...] = ()
    write_snippets: tuple[str, ...] = ()
    execute_snippets: tuple[str, ...] = ()
    read_snippets: tuple[str, ...] = ()
    # 显式工具请求（server:tool 标识符或「调用 … 工具」）：证明本回合需要
    # 真实工具集，而不是纯对话。与具体 MCP/领域无关。
    tool_snippets: tuple[str, ...] = ()
    negation_snippets: tuple[str, ...] = ()
    no_write: bool = False
    # A scoped negation ("不要修改 plan_probe.txt") must not become a global
    # write ban.  Global no_write remains true only for untargeted negations.
    no_write_targets: tuple[str, ...] = ()
    # "不要修改其他文件" is relative: the named write target stays authorized,
    # while every other path is protected.  Treating it as a global ban made
    # every "create X, don't touch the rest" task read-only.
    no_write_others: bool = False
    # Paths named by the request that stay writable under the relative guard.
    # Computed from the whole request (not the 5-path hint cap) so a long
    # multi-file task is never fenced by truncation.
    no_write_allowed_paths: tuple[str, ...] = ()
    no_execute: bool = False
    no_tools: bool = False
    chat_only: bool = False
    advisory: bool = False
    deferred_write: bool = False
    write_imperative: bool = False
    action_target_mentioned: bool = False
    paths: tuple[str, ...] = ()
    #: A read verb governs a named path ("读 README.md").  This is a structural
    #: read request, so it is a floor no later layer may erase: answering from
    #: memory instead is a wrong answer, not a style choice.
    read_targets: bool = False

    @property
    def explicit_write(self) -> bool:
        return bool(self.write_patterns)

    @property
    def strong_write(self) -> bool:
        """只有强结构（动词+目标、路径、git 操作）能压过征询语气。

        ``write_verb``/``implicit_write`` 里的「修复/处理/优化」属于语义，
        在用户问原因/思路时不应算作施工授权。
        """
        if (
            "write_targeted" in self.write_patterns
            or "git_request" in self.write_patterns
            or "task_delivery" in self.write_patterns
        ):
            return True
        return self.explicit_write and bool(self.paths)

    @property
    def explicit_execute(self) -> bool:
        return bool(self.execute_snippets)

    @property
    def read_evidence(self) -> bool:
        return bool(self.read_snippets) or bool(self.paths)

    @property
    def tool_request(self) -> bool:
        return bool(self.tool_snippets)


_NO_WRITE_GLOBAL_WORDS = re.compile(
    r"任何|所有|一切|多个|这些|那些|文件|磁盘|目录|folder|directories",
    re.IGNORECASE,
)
# 「不要修改其他文件」是相对禁令：点名目标仍可写，其余路径受保护。
# 必须先于上面的「文件」检查，否则常见的「创建 X；不要修改其他文件」
# 会把整轮读成只读。
_NO_WRITE_RELATIVE = re.compile(
    r"其他|其它|别的|其余|剩下的|remaining|the\s+rest|other", re.IGNORECASE
)
# A sentence-ending period separates instructions. Dots inside paths do not.
_CLAUSE_BREAK = re.compile(r"[、。；，！？\n,;!?]|\.(?=\s|$)")
# Retain arbitrary directory components on protected files, without
# broadening the set of paths that can grant write permission.
_PROTECTED_PARENT = re.compile(r"(?:^|\s)((?:[\w.-]+[/\\])+)$")


def _clause_span(text: str, start: int, end: int) -> tuple[int, int]:
    """Return the clause span containing [start, end)."""

    left = 0
    for match in _CLAUSE_BREAK.finditer(text, 0, start):
        left = match.end()
    right_match = _CLAUSE_BREAK.search(text, end)
    right = right_match.start() if right_match else len(text)
    return left, right


def _no_write_scope(text: str) -> tuple[tuple[str, ...], bool, bool]:
    """Return (protected paths, has_global_negation, has_relative_negation).

    Only a negation in a clause that names a concrete path is scoped.  A
    negation about files in general ("不要写任何文件") stays global even when
    another path appears in the same sentence.  A *relative* negation
    ("不要修改其他文件") is neither: the named write target stays authorized
    and every other path is protected.
    """

    targets: list[str] = []
    global_negation = False
    relative_negation = False
    for match in _NO_WRITE.finditer(text):
        if _NO_TEST_WRITE.fullmatch(match.group()):
            targets.append(TEST_SCOPE)
            continue
        left, right = _clause_span(text, match.start(), match.end())
        clause = text[left:right]
        if _WRITE_SCOPE_DIAGNOSIS.match(text, match.start()) or (
            match.start() and _WRITE_SCOPE_DIAGNOSIS.match(text, match.start() - 1)
        ):
            continue
        if _NO_PULL_REQUEST.fullmatch(clause.strip()):
            continue
        found: list[str] = []
        for segment in (text[match.end() : right], text[left : match.start()]):
            for path in _PATH_REFERENCE.finditer(segment):
                value = path.group(0).strip().rstrip("，。；,.!?;")
                parent = _PROTECTED_PARENT.search(segment[:path.start()])
                if parent:
                    value = parent[1] + value
                if value and value not in found:
                    found.append(value)
            if found:
                break
        if not found:
            # "保留 calc.py 不变": the path sits INSIDE the negation match.
            for path in _PATH_REFERENCE.finditer(match.group(0)):
                value = path.group(0).strip().rstrip("，。；,.!?;")
                if value and value not in found:
                    found.append(value)
        if found:
            targets.extend(found)
        if _NO_WRITE_RELATIVE.search(clause):
            # "不要修改其他文件" / "leave the rest untouched": scope guard.
            relative_negation = True
        elif _NO_WRITE_GLOBAL_WORDS.search(clause) or not found:
            global_negation = True
    return tuple(dict.fromkeys(targets)), global_negation, relative_negation


def _strip_negated_mutations(text: str) -> str:
    """Blank negation spans so a fence is never read as write intent.

    ``不要修改 plan_probe.txt`` is a constraint, yet its "修改" surfaced as a
    ``write_verb`` signal — the scoped case then authorized writes everywhere
    else while protecting the named target.  The negation remains in the
    negation snippets; only the intent scan sees it removed.
    """

    out = list(text)
    for match in _NO_WRITE.finditer(text):
        for index in range(match.start(), match.end()):
            out[index] = " "
    return "".join(out)


def _write_target_paths(source: str) -> tuple[str, ...]:
    """Paths a *write* structure actually targets (a write verb governs the path).

    The relative guard ("不要修改其他文件") leaves only the write targets
    writable.  Using every named path (``path_refs``) let a read target
    ("读 config.json；创建 result.py") sneak into the allow-list and authorise
    writes to a file the user only asked to read.  Only paths inside a matched
    write structure count.
    """

    write_source = _strip_negated_mutations(_split_request_clause(source))
    targets: list[str] = []
    for pattern in (_WRITE, _WRITE_TARGETED, _IMPLICIT_WRITE):
        for match in pattern.finditer(write_source):
            for path in _PATH_REFERENCE.finditer(match.group(0)):
                value = path.group(0).strip().rstrip("，。；,.!?;")
                if value and value not in targets:
                    targets.append(value)
    return tuple(targets)


def extract_execution_signals(text: str) -> ExecutionSignals:
    """Extract primitives/constraints/evidence from *text* (no final decision)."""

    source = text.strip()
    request_source = _split_request_clause(source)
    no_write_targets, no_write_global, no_write_others = _no_write_scope(source)
    write_source = _strip_negated_mutations(request_source)

    write_patterns: list[str] = []
    write_snippets: list[str] = []
    task_delivery = _TASK_DELIVERY.search(request_source)
    if task_delivery is not None:
        write_patterns.append("task_delivery")
        write_snippets.append(task_delivery.group(0))
    for label, pattern, haystack in (
        ("write_verb", _WRITE, write_source),
        ("write_targeted", _WRITE_TARGETED, write_source),
        ("git_request", _DIRECT_BARE_GIT_REQUEST, source),
        ("implicit_write", _IMPLICIT_WRITE, write_source),
    ):
        hits = _snippets(pattern, haystack, limit=1)
        if hits:
            write_patterns.append(label)
            write_snippets.extend(hits)

    # 裸祈使句（“请写入”）没有目标，但仍然是写盘请求，不能落入闲聊。
    if _BARE_WRITE_IMPERATIVE.search(write_source):
        write_patterns.append("write_imperative")
        write_snippets.extend(
            _snippets(_BARE_WRITE_IMPERATIVE, write_source, limit=1)
        )

    negation_snippets: list[str] = []
    for pattern in (_NO_WRITE, _NO_EXECUTE, _NO_TOOLS, _CHAT_OUTPUT):
        negation_snippets.extend(_snippets(pattern, source, limit=1))

    read_snippets: list[str] = []
    for pattern in (_READ_ONLY, _IMPLICIT_READ):
        read_snippets.extend(_snippets(pattern, request_source, limit=1))
    for pattern in (_PATH_REFERENCE, _URL_REFERENCE):
        read_snippets.extend(_snippets(pattern, source, limit=2))

    tool_snippets = list(_snippets(_TOOL_REQUEST, source, limit=2))
    execute_snippets = list(_snippets(_EXECUTE, _NO_TEST_WRITE.sub(" ", request_source), limit=2))
    if task_delivery is not None:
        execute_snippets.append(task_delivery.group(0))

    path_refs = tuple(
        dict.fromkeys(
            match.group(0).strip()
            for match in _PATH_REFERENCE.finditer(source)
            if match.group(0).strip()
        )
    )
    protected = set(no_write_targets)
    allow_paths = (
        tuple(path for path in _write_target_paths(source) if path not in protected)
        if no_write_others
        else ()
    )

    return ExecutionSignals(
        write_patterns=tuple(write_patterns),
        write_snippets=tuple(dict.fromkeys(write_snippets)),
        execute_snippets=tuple(dict.fromkeys(execute_snippets))[:2],
        read_snippets=tuple(dict.fromkeys(read_snippets))[:5],
        tool_snippets=tuple(dict.fromkeys(tool_snippets))[:2],
        negation_snippets=tuple(dict.fromkeys(negation_snippets))[:5],
        no_write=no_write_global,
        no_write_targets=no_write_targets,
        no_write_others=no_write_others,
        no_write_allowed_paths=allow_paths,
        no_execute=bool(_NO_EXECUTE.search(source)),
        no_tools=bool(_NO_TOOLS.search(source)),
        chat_only=bool(_CHAT_OUTPUT.search(source)),
        advisory=bool(_ADVISORY.search(source)),
        deferred_write=bool(_DEFER_WRITE.search(source)),
        write_imperative=bool(_BARE_WRITE_IMPERATIVE.search(write_source)),
        action_target_mentioned=bool(
            _ACTION_VERBS.search(source) and _TARGET_NOUNS.search(source)
        ),
        paths=path_refs[:5],
        read_targets=_reads_named_path(source),
    )


def _decision(
    level: ExecutionLevel,
    reason: str,
    *,
    explicit_no_write: bool = False,
    explicit_no_execute: bool = False,
    evidence: tuple[str, ...] = (),
) -> ExecutionPolicy:
    """Build the per-turn policy and emit the decision chain to the log."""

    policy = ExecutionPolicy(
        level,
        reason,
        explicit_no_write=explicit_no_write,
        explicit_no_execute=explicit_no_execute,
    )
    logger.debug(
        "execution_policy level=%s reason=%s no_write=%s no_execute=%s evidence=%s",
        level.name,
        reason,
        explicit_no_write,
        explicit_no_execute,
        ",".join(evidence) or "-",
    )
    return policy


def classify_execution_policy(
    text: str,
    *,
    intent: str | None = None,
) -> ExecutionPolicy:
    """Classify the maximum authorized action for a single request.

    Code generation defaults to an answer in chat.  Writing or execution only
    becomes authorized when the user asks for that side effect explicitly.
    """

    signals = extract_execution_signals(text)
    no_tools = signals.no_tools
    chat_output = signals.chat_only
    no_write = signals.no_write
    no_execute = signals.no_execute
    # "Don't modify anything, don't run commands" is a *read-only* request, not
    # a request to answer without looking.  Collapsing it to ANSWER_ONLY made a
    # real turn ("读取 xenon/__init__.py … 不要修改任何文件，也不要运行命令")
    # fail with "模型违反仅回答约束" when the model tried the read tool: the
    # user forbade writes and shell, not reading.
    wants_read = signals.read_evidence or signals.tool_request

    if no_tools:
        return _decision(
            ExecutionLevel.ANSWER_ONLY,
            "用户明确要求不使用工具",
            explicit_no_write=True,
            explicit_no_execute=True,
        )

    # An explicit chat destination is a hard boundary.  It must be evaluated
    # before broad action verbs such as "write" or "run".
    if chat_output or (no_write and no_execute and not wants_read):
        return _decision(
            ExecutionLevel.ANSWER_ONLY,
            "用户明确要求只在对话中回答",
            explicit_no_write=True,
            explicit_no_execute=True,
        )

    wants_execute = signals.explicit_execute and not no_execute
    # 显式写入动词优先；缺失时再看结构化的写入句式（写到/输出到/在…里加）
    # 与隐含写盘句式（需求/处置/口语修复），否则「我需要一个 config.yaml」
    # 这类请求会掉到 ANSWER_ONLY。显式禁令拥有最终否决权。
    wants_write = signals.explicit_write and not no_write
    # 征询解释（问原因/思路/建议）不是施工：没有显式写入/执行结构时，
    # 不允许仅凭语境动词（修复/处理/优化）拿到写或执行权限。
    if signals.advisory and not (signals.strong_write or signals.explicit_execute):
        wants_write = False
        wants_execute = False
    # ``wants_read`` (computed above from the complete turn) also keeps
    # path/URL evidence that sits before “请你分析/学习…”.  ``request_source``
    # starts after the last polite cue, so looking only at it used to discard
    # `/media/.../resume.tex` and repository URLs and route those turns to
    # direct mode without a read-only tools schema.

    if wants_execute:
        return _decision(
            ExecutionLevel.EXECUTE,
            "用户明确要求执行或验证",
            explicit_no_write=no_write,
            explicit_no_execute=False,
        )
    if wants_write:
        return _decision(
            ExecutionLevel.WRITE,
            "用户明确要求修改持久化内容",
            explicit_no_write=False,
            explicit_no_execute=no_execute,
            evidence=signals.write_patterns,
        )

    # 用户点名了工具（``server:tool``）或明确要求「调用 … 工具」：本回合至少
    # 需要只读工具集。具体某个远端工具是否更敏感由执行器按工具名分级 +
    # 审批升级决定，这里只负责「别把需要工具的任务当闲聊回答」。
    if signals.tool_request:
        return _decision(
            ExecutionLevel.READ_ONLY,
            "用户明确要求调用工具/外部能力",
            explicit_no_write=no_write,
            explicit_no_execute=no_execute,
        )
    if intent in {"query", "research"}:
        return _decision(
            ExecutionLevel.READ_ONLY,
            "信息查询或资料调研只允许只读工具",
            explicit_no_write=no_write,
            explicit_no_execute=no_execute,
        )
    if intent == "write_code":
        return _decision(
            ExecutionLevel.ANSWER_ONLY,
            "代码生成默认仅返回对话内容；未授权写盘或执行",
            explicit_no_write=True,
            explicit_no_execute=True,
        )

    if wants_read:
        return _decision(
            ExecutionLevel.READ_ONLY,
            "用户要求读取或检查外部信息",
            explicit_no_write=no_write,
            explicit_no_execute=no_execute,
        )

    return _decision(
        ExecutionLevel.ANSWER_ONLY,
        "请求不需要外部操作",
        explicit_no_write=no_write,
        explicit_no_execute=no_execute,
    )
