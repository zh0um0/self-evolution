#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""配置体检（check_profile.py）—— 检查 self-evolution 的用户级配置是否可用。

检查四组：配置能否找到 / JSON 格式 / 字段是否有效 / 是否走过首次引导。
只读脚本：不写、不改、不删任何文件，不建目录，不联网。

退出码：0 全部通过 / 1 有阻塞问题 / 2 找不到配置 / 3 可用但未完成首次引导
（参数写错按 1 处理——2 已被「找不到配置」占用；口径见 `../SKILL.md` §八）

用法：
    python -X utf8 check_profile.py [--profile <path>] [--host <宿主标>]
"""

import argparse
import datetime
import json
import os
import re
import sys

# ---------------- 退出码 ----------------
EXIT_PASS = 0
EXIT_BLOCKED = 1
EXIT_NO_CONFIG = 2
EXIT_NOT_ONBOARDED = 3

# ---------------- 输出标记 ----------------
MARK_OK = "✅"
MARK_WARN = "⚠️"
MARK_FAIL = "❌"
MARK_INFO = "ℹ️"

SKILL_NAME = "self-evolution"
PROFILE_NAME = "profile.json"
EXAMPLE_NAME = "profile.example.json"
GUIDE_REF = "references/00-首次引导.md"

# 用户级配置根目录（相对用户主目录）。放在这里而不是 skill 目录，理由有两条：
#   ① 技能目录会被覆盖更新（重装 / 升级 / 换机器拷贝），配置留在里面等于每次都要重填；
#   ② profile.json 含本机真实路径，本就不该跟着包走。
CONFIG_ROOT_NAME = ".agent-skill-config"

DEFAULT_THRESHOLD = 3

# ---------------- 归档策略（见 references/04-归档策略.md） ----------------
# 当前配置 schema 版本：v2 起有 archive 段。老配置缺这段只提醒、不阻塞，
# 由下次加载时问一次「周报、月报和满月归档归哪一方」即可。
# archive.archivist 两态：留空＝本 agent 自己负责；填宿主标＝只有该方负责。
# 存的是「这件事归谁」而不是「我是不是责任人」——profile.json 用户级单份、
# 多宿主共读，存角色会让两个宿主都以为归自己（重复搬）或都不搬（没人管）。
# 也不设「只搬自己的」那一档：归档判据是时间不是作者，按作者分会让停用宿主的
# 老文件永远没人搬（实测：某家宿主停用后十几篇日报无人归档）。
CURRENT_SCHEMA = 3
ARCHIVE_LABEL_RE = re.compile(r"^\[[A-Za-z][A-Za-z0-9]*\]$")
ARCHIVE_NOTE_MODES = ("always", "never")
ARCHIVE_DEFAULT_TEMPLATE = "<report_dir>/Archive/{YYYY}-{MM}"

# ---------------- L2 位置是宿主级事实（v3 起，见 SKILL.md §〇.4） ----------------
# 为什么 user_memory_file 允许「按宿主映射」而不是一个路径：
#   L2 文件落在哪由**宿主自己**决定（WorkBuddy 是 ~/.workbuddy/user-<id>-personal/USER.md，
#   豆包是 _AI_MEMORY/USER-MEMORY-豆包.md，Claude Code 是 CLAUDE.md，Cursor 是 AGENTS.md），
#   四条路径彼此没有任何共同规律，推不出来，只能逐家填。
# 为什么这件事必须解决：profile.json 是用户级单份、多宿主共读。单值字段只能对一家正确，
#   另一家要么借用别人的 L2（把自己的记忆写进别人的文件），要么写了没人读。
#   实测：两个宿主先后写同一份 profile，最后落笔的那家把字段固定成了自己，
#   留下两份 memory_root 不同的 .bak —— 这就是「谁最后写谁赢」的现场。
# 单值不判死：单宿主机器上单值完全正确，升级不能把对的判成错，所以只 WARN 提示改映射。
RECENT_DAYS = 30
REPORT_HOST_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-(\[[A-Za-z][A-Za-z0-9]*\])")


# ==================== 小工具 ====================

def _norm(path):
    """统一成正斜杠，便于 Windows 下的存在性判断与展示。"""
    return str(path).replace("\\", "/")


def _script_dir():
    """脚本自身所在目录。"""
    return os.path.dirname(os.path.abspath(__file__))


def _skill_root():
    """脚本在 <skill>/scripts/ 下，上两级就是 skill 根目录（不写死任何本机路径）。"""
    return os.path.dirname(_script_dir())


def _read_text(path):
    """读文本：先按 UTF-8（含 BOM）解，失败再按 GBK 兜底（Windows 记事本存盘常见）。"""
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return None
    for encoding in ("utf-8-sig", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _path_problem(path_value, want_dir):
    """判断路径字段有什么毛病，返回空串表示没问题。

    三种情况分开说，别把「填了个文件」笼统说成「目录不存在」：
    不存在 / 该目录却填了文件 / 该文件却填了目录。
    """
    path = _norm(path_value)
    if not os.path.exists(path):
        kind = "目录" if want_dir else "文件"
        return "指向的{}不存在：{}".format(kind, path)
    if want_dir and not os.path.isdir(path):
        return "指向的是一个文件，应该填目录：{}".format(path)
    if not want_dir and not os.path.isfile(path):
        return "指向的是一个目录，应该填文件：{}".format(path)
    return ""


def _is_absolute(path_value):
    """是不是绝对路径。只判断，不做任何补全（不猜路径）。"""
    return os.path.isabs(_norm(path_value))


def _uses_shell_placeholder(path_value):
    """值以 ~ 或 % 开头：家目录 / 环境变量写法，本工具不展开。"""
    text = path_value.strip()
    return text.startswith("~") or text.startswith("%")


def _is_blank(value):
    """没填：不是字符串，或去掉空白后为空。"""
    return not isinstance(value, str) or not value.strip()


def _is_placeholder(value):
    """占位符判据：以 < 开头或以 > 结尾，视为模板里的占位没替换。"""
    text = value.strip()
    return text.startswith("<") or text.endswith(">")


def _is_positive_int(value):
    """正整数判据：bool 是 int 的子类，必须先排除，否则 True 会被当成 1。"""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


# ==================== 结果收集 ====================

class Report(object):
    """收集并即时打印每一条检查结果，最后统计阻塞 / 提醒数量。"""

    def __init__(self):
        self.blockers = 0
        self.warnings = 0
        self.passes = 0
        self.infos = 0

    def ok(self, message):
        print("[{}] {}".format(MARK_OK, message))
        self.passes += 1

    def warn(self, message):
        print("[{}] {}".format(MARK_WARN, message))
        self.warnings += 1

    def fail(self, message):
        print("[{}] {}".format(MARK_FAIL, message))
        self.blockers += 1

    def info(self, message):
        print("[{}] {}".format(MARK_INFO, message))
        self.infos += 1


# ==================== 定位配置 ====================

def user_profile_path(skill_name=None):
    """用户级配置的默认位置：<用户主目录>/.agent-skill-config/<skill>/profile.json

    拿不到主目录时返回空串（调用方须容忍空值，不能拿它去拼路径）。
    """
    home = os.path.expanduser("~")
    if not home or home == "~":
        return ""
    return _norm(os.path.join(home, CONFIG_ROOT_NAME, skill_name or SKILL_NAME, PROFILE_NAME))


def locate_profile(cli_path, skill_root, report):
    """按「--profile → 用户级默认位置 → skill 根目录」的顺序找 profile.json，找到返回正斜杠路径，否则返回 None。

    顺序：--profile 指定 → 用户级默认位置 → skill 根目录（兼容旧装法）。
    **显式传了 --profile 就以它为准**：那条路径不可用（不存在 / 是目录）时直接判错，不回落去查别的配置
    ——否则「指定的那份不存在」和「另一份的结果」会混在同一份结论里。只有没传 --profile 才往下找。
    """
    if cli_path:
        candidate = _norm(cli_path)
        if os.path.isfile(candidate):
            report.info("使用 --profile 指定的配置：{}".format(candidate))
            return candidate
        if os.path.isdir(candidate):
            report.fail("--profile 指向的是一个目录，请给出 profile.json 的完整文件路径：{}".format(candidate))
        else:
            report.fail("--profile 指定的文件不存在：{}".format(candidate))
        report.info("显式指定的路径不回退到别的配置（免得你查的是一份、看的却是另一份）")
        return None

    up = user_profile_path()
    if up and os.path.isfile(up):
        report.info("配置文件路径（用户级）：{}".format(up))
        return up

    legacy = _norm(os.path.join(skill_root, PROFILE_NAME))
    if os.path.isfile(legacy):
        report.warn("配置文件在 skill 目录内（旧位置）：{}".format(legacy))
        report.info("建议移到用户级：{}".format(up or "~/{}/{}/{}".format(CONFIG_ROOT_NAME, SKILL_NAME, PROFILE_NAME)))
        report.info("理由：技能目录会被覆盖更新，配置放里面升级即丢；用户级那份优先级更高")
        return legacy
    return None


def find_example(cli_path, skill_root):
    """在 skill 根目录（以及 --profile 所在目录）找配置模板。"""
    candidates = [os.path.join(skill_root, EXAMPLE_NAME)]
    if cli_path:
        candidates.append(os.path.join(os.path.dirname(_norm(cli_path)), EXAMPLE_NAME))
    for path in candidates:
        if os.path.isfile(path):
            return _norm(path)
    return ""


def report_missing_config(cli_path, skill_root, report):
    """没找到配置时的分支：有模板 → 退出 2；连模板都没有 → 退出 1。"""
    example_path = find_example(cli_path, skill_root)
    if example_path:
        up = user_profile_path()
        report.warn("未找到 {}，只找到配置模板 {}".format(PROFILE_NAME, EXAMPLE_NAME))
        report.info("下一步：把模板复制成 {}，再把 <...> 占位替换成本机真实路径".format(PROFILE_NAME))
        report.info("建议放这个位置（技能目录会被覆盖更新，配置不宜放里面）：")
        report.info("    {}".format(up or "~/{}/{}/{}".format(CONFIG_ROOT_NAME, SKILL_NAME, PROFILE_NAME)))
        report.info("模板路径：{}".format(example_path))
        report.info("配置缺失时不要猜路径、不要随手建文件夹，先确认「记忆根目录在哪」")
        print("")
        print("结论：未配置 —— 请复制 example 改名为 {} 后填写".format(PROFILE_NAME))
        return EXIT_NO_CONFIG

    report.fail("既没有 {}，也没有 {} —— 本 skill 缺配置模板，安装不完整".format(PROFILE_NAME, EXAMPLE_NAME))
    report.info("重新获取 skill 目录，或手工补一份 {}（占位值即可）".format(EXAMPLE_NAME))
    print("")
    print("结论：1 项阻塞 —— 本 skill 缺配置模板，安装不完整")
    return EXIT_BLOCKED


# ==================== 读取与解析 ====================

def load_profile(path, report):
    """读并解析配置。返回 dict；任一步失败返回 None（已在 report 里记过原因）。"""
    text = _read_text(path)
    if text is None:
        report.fail("读取 {} 失败（文件打不开）：{}".format(PROFILE_NAME, path))
        return None
    try:
        data = json.loads(text)
    except ValueError as exc:
        report.fail("JSON 格式非法：{}".format(exc))
        report.info("常见原因：最后一项多了逗号、用了中文引号、路径里的反斜杠没转义（写成 \\\\）")
        return None
    if not isinstance(data, dict):
        report.fail("JSON 顶层不是对象（应该是一对花括号包住的键值表）")
        return None
    report.ok("JSON 格式合法")
    return data


# ==================== 字段检查 ====================

def check_memory_root(data, report):
    """memory_root 必填：非空、不是占位、目录真的要存在。违反即阻塞。"""
    value = data.get("memory_root")
    if _is_blank(value):
        report.fail("memory_root 未填写（必填，应指向记忆根目录）")
        return
    if _is_placeholder(value):
        report.fail("memory_root 仍是占位符：{}（请替换成本机真实目录）".format(value))
        return
    # 下面两条只提示不改判：不展开 ~ / 环境变量，也不替用户拼绝对路径（不猜路径红线）
    if _uses_shell_placeholder(value):
        report.info("本工具不展开家目录与环境变量，请填绝对路径：{}".format(value))
    elif not _is_absolute(value):
        report.warn("memory_root 是相对路径，会按当前工作目录解析，建议填绝对路径：{}".format(value))
    problem = _path_problem(value, True)
    if problem:
        report.fail("memory_root " + problem)
        return
    report.ok("memory_root 可达")


def _hosts_written_within(dir_path, days=None):
    """从日报文件名 `YYYY-MM-DD-[宿主]-主题.md` 里捡出宿主标。

    判据用**磁盘上已有的证据**，不用人声明「我装了几家」：声明会漏、会过期，
    而文件名是既成事实。days=None 表示不限时间（用于扫冷区）。
    """
    labels = set()
    if not dir_path or not os.path.isdir(dir_path):
        return labels
    today = datetime.date.today()
    try:
        names = os.listdir(dir_path)
    except OSError:
        return labels
    for name in names:
        matched = REPORT_HOST_RE.match(name)
        if not matched:
            continue
        if days is not None:
            try:
                day = datetime.datetime.strptime(matched.group(1), "%Y-%m-%d").date()
            except ValueError:
                continue
            if (today - day).days > days:
                continue
        labels.add(matched.group(2))
    return labels


def _l2_path_problem(path):
    """单个 L2 路径的判据：返回 (级别, 说明)。级别取 ok / warn / fail。"""
    if _is_blank(path):
        return "fail", "值为空"
    if _is_placeholder(path):
        return "fail", "仍是占位符，请替换成本机真实文件路径"
    real = _norm(path)
    if os.path.isfile(real):
        return "ok", "可达"
    if os.path.isdir(real):
        return "warn", "指向的是目录，应该填文件（不影响先跑，用到时再改）"
    return "warn", "文件尚不存在（首次使用属正常，首次写入会创建）"


def _check_l2_coverage(data, report, configured):
    """活跃宿主必须配齐，停用宿主只提醒。

    「活跃」= 近 RECENT_DAYS 天在 report_dir 里写过日报（有证据）。
    按历史扫的话，就得给已经停用的宿主也编一个路径——那条路径没人读，
    等于给自己造一条假证据，比漏配更坏。
    """
    report_dir = data.get("report_dir")
    if _is_blank(report_dir) or _is_placeholder(report_dir):
        return
    report_dir = _norm(report_dir)
    hot = _hosts_written_within(report_dir, RECENT_DAYS)
    cold = _hosts_written_within(os.path.join(report_dir, "Archive")) - hot
    if configured is None:
        if len(hot) > 1:
            report.warn("近 {} 天有 {} 家宿主在写日报（{}），但 user_memory_file 是单值："
                        "只能对其中一家正确，其余各家会把记忆写进同一份文件".format(
                            RECENT_DAYS, len(hot), "、".join(sorted(hot))))
        return
    missing_hot = sorted(hot - configured)
    if missing_hot:
        report.fail("这些宿主近 {} 天还在写日报，但 user_memory_file 里没有它们的 L2 路径：{}"
                    "（缺一家，那家就会借用别人的 L2——记忆写到别人身上，且不报错）".format(
                        RECENT_DAYS, "、".join(missing_hot)))
    elif hot:
        report.ok("活跃宿主的 L2 路径已配齐：{}".format("、".join(sorted(hot))))
    missing_cold = sorted(cold - configured)
    if missing_cold:
        report.warn("这些宿主已停用（日报只在冷区），未配 L2 属正常、不影响使用：{}"
                    "（真要恢复使用再补，不必现在为它编一个没人读的路径）".format(
                        "、".join(missing_cold)))


def check_user_memory_file(data, report, host=None):
    """user_memory_file 必填，两态：

    ① 映射 {"[宿主标]": "路径"} —— 多宿主共读的正确写法（v3 起推荐）；
    ② 字符串 —— 老式单值，单宿主机器上完全正确，只提醒、不阻塞。
    """
    value = data.get("user_memory_file")
    if value is None:
        report.fail("user_memory_file 未填写（必填，应指向用户级跨项目记忆文件）")
        return

    if isinstance(value, str):
        if _is_blank(value):
            report.fail("user_memory_file 未填写（必填，应指向用户级跨项目记忆文件）")
            return
        level, detail = _l2_path_problem(value)
        message = "user_memory_file（单值）{}：{}".format(detail, _norm(value))
        {"ok": report.ok, "warn": report.warn, "fail": report.fail}[level](message)
        report.warn("user_memory_file 是单值：它只能对**一家**宿主正确，另一家会把记忆写进同一份文件。"
                    "多宿主共读请改成映射：{\"[WorkBuddy]\": \"…/USER.md\", \"[Doubao]\": \"…/USER-MEMORY-豆包.md\"}"
                    "——单宿主机器上保持单值也可以，故本条只提醒、不阻塞")
        if host:
            report.info("user_memory_file 是单值（老式写法），--host 这一条用不上：单值没有宿主映射可查。"
                        "多宿主请改成映射后再带 --host；单宿主保持单值也可以")
        _check_l2_coverage(data, report, configured=None)
        return

    if not isinstance(value, dict):
        report.fail("user_memory_file 必须是字符串或映射（当前：{!r}）".format(value))
        return
    if not value:
        report.fail("user_memory_file 是空映射：至少要填当前宿主的 L2 路径")
        return

    bad_keys = [key for key in value if not ARCHIVE_LABEL_RE.match(str(key))]
    if bad_keys:
        report.fail("user_memory_file 的键必须是宿主标格式 [Xxx]（半角方括号 + 纯英文数字），"
                    "这几项不合规：{}（写成 [某个项目目录名] 这种不报错，但按宿主标取用时永远取不到）".format(
                        "、".join(str(key) for key in bad_keys)))
        return

    for key in sorted(value, key=str):
        level, detail = _l2_path_problem(value[key])
        message = "user_memory_file{} {}：{}".format(key, detail, _norm(value[key] or ""))
        {"ok": report.ok, "warn": report.warn, "fail": report.fail}[level](message)

    if host:
        label = host if host.startswith("[") else "[{}]".format(host.strip("[]"))
        if label not in value:
            report.fail("当前宿主 {} 没有配 L2 路径（映射里有：{}）。"
                        "**不许退回猜测一个路径**——写到不会被读的地方，等于写了没写，且不报错".format(
                            label, "、".join(sorted(str(k) for k in value))))
            return
        report.ok("当前宿主 {} 的 L2 已配：{}".format(label, _norm(value[label])))
    else:
        report.info("未指定 --host：跳过「当前宿主能否取到 L2」这一条。"
                    "装载后自查请带 --host [你自己的宿主标]，否则这一条等于没查")

    _check_l2_coverage(data, report, configured=set(value))


def check_report_dir(data, report):
    """report_dir 必填：非空、非占位（占位＝没填，与另两个必填字段对齐，阻塞）；
    目录不存在只提醒（脚本不建目录，让用户自行创建或确认）。"""
    value = data.get("report_dir")
    if _is_blank(value):
        report.fail("report_dir 未填写（必填，应指向日报/周报/月报落地目录，可与 memory_root 相同）")
        return
    if _is_placeholder(value):
        report.fail("report_dir 仍是占位符：{}（请替换成本机真实目录）".format(value))
        return
    if _uses_shell_placeholder(value):
        report.info("本工具不展开家目录与环境变量，请填绝对路径：{}".format(value))
    elif not _is_absolute(value):
        report.warn("report_dir 是相对路径，会按当前工作目录解析，建议填绝对路径：{}".format(value))
    problem = _path_problem(value, True)
    if problem:
        report.warn("report_dir {}（脚本不建目录，请自行创建或确认后再重跑）".format(problem))
        return
    report.ok("report_dir 可达")


def check_promotion_threshold(data, report):
    """promotion_threshold 可选：缺省视为 3；填了必须是正整数，否则阻塞。"""
    if "promotion_threshold" not in data:
        report.info("promotion_threshold 未填，默认按 {} 处理".format(DEFAULT_THRESHOLD))
        return
    value = data.get("promotion_threshold")
    if _is_positive_int(value):
        report.ok("promotion_threshold = {}（正整数）".format(value))
        return
    report.fail("promotion_threshold 必须是正整数（当前：{!r}）".format(value))


def check_schema_version(data, report):
    """schema_version 可选：缺省视为 1。低版本只提醒，不阻塞——缺的字段按默认补。"""
    raw = data.get("schema_version")
    if raw is None:
        report.info("schema_version 未填（按 1 处理）：老配置，缺 archive 段时下次加载补问一次即可")
        return
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        report.fail("schema_version 必须是正整数（当前：{!r}）".format(raw))
        return
    if raw < CURRENT_SCHEMA:
        report.warn("schema_version = {} 低于当前 {}：缺的字段按默认补，不必手改".format(raw, CURRENT_SCHEMA))
        return
    report.ok("schema_version = {}".format(raw))


def check_archive(data, report):
    """archive 可选：缺省＝本 agent 就是归档责任人。填了逐项校验，错项阻塞。

    archivist 首次引导问一次、默认本宿主（扫出 ≥2 种宿主标时才必须由人点一个）；其余四项都有安全默认。
    target_template 是**模板不是路径**（含 <report_dir> 与 {YYYY}/{MM} 占位），
    所以只校验占位是否齐全，不校验目录能否抵达——那个由执行时再判。
    """
    if "archive" not in data:
        report.info("archive 未配置（可选）：按默认＝本宿主负责归档（archivist 填本宿主标），归档到 <report_dir>/Archive/YYYY-MM/；首次引导问一次并写回 archive 段")
        return

    value = data.get("archive")
    if not isinstance(value, dict):
        report.fail("archive 必须是对象（当前类型：{}）".format(type(value).__name__))
        return

    enabled = value.get("enabled", True)
    if not isinstance(enabled, bool):
        report.fail("archive.enabled 必须是布尔值（当前：{!r}）".format(enabled))
    elif not enabled:
        report.info("archive.enabled = false，等同不参与归档：不搬文件，只在月报里报待归档篇数")

    role = value.get("archivist", "")
    if role is None:
        role = ""
    if not isinstance(role, str):
        report.fail("archive.archivist 必须是字符串（宿主标或留空，当前：{!r}）".format(role))
    elif role == "":
        report.warn("archive.archivist 留空＝「谁加载谁负责」：多宿主共库时每个宿主都会以为归自己——重复写周报、重复出清单、重复搬")
        report.info("留空只对「确定永远只有一个宿主」成立：新装 / 换机应先问用户「周报、月报和满月归档归哪一方」并填成宿主标（如 [WorkBuddy]）——多 agent 共库时留空，每个 agent 都会以为该自己干，重复写周报、重复出清单。本条只提醒、不阻塞——老配置不因它变成不可用")
    elif not ARCHIVE_LABEL_RE.match(role):
        report.fail("archive.archivist 必须写成宿主标格式 [Xxx]（当前：{!r}）".format(role) +
                    "（照抄模板里的占位、或用中文名如 [豆包] 都算没填）")
    else:
        report.ok("archive.archivist = {}：全局责任人（周报/月报/归档），其他 agent 只写日报".format(role))
        report.info("其他 agent 不写周报月报、不搬归档，但要在自己日报里报「有 N 篇满月未归档」，责任人漏跑靠这句发现")

    keep = value.get("keep_months", 0)
    if isinstance(keep, bool) or not isinstance(keep, int) or keep < 0:
        report.fail("archive.keep_months 必须是非负整数（当前：{!r}）".format(keep))
    elif keep == 0:
        report.ok("archive.keep_months = 0（满自然月即归档）")
    else:
        report.ok("archive.keep_months = {}（保留 {} 个月后归档）".format(keep, keep))

    tpl = value.get("target_template", ARCHIVE_DEFAULT_TEMPLATE)
    if not isinstance(tpl, str) or not tpl.strip():
        report.fail("archive.target_template 必须是非空字符串（当前：{!r}）".format(tpl))
    elif "{YYYY}" not in tpl or "{MM}" not in tpl:
        report.fail("archive.target_template 必须同时含 {{YYYY}} 与 {{MM}} 占位（当前：{}）".format(tpl))
    else:
        report.ok("archive.target_template 含 {YYYY}/{MM} 占位")

    note = value.get("note_file", "always")
    if note not in ARCHIVE_NOTE_MODES:
        report.fail("archive.note_file 只能是 {}（当前：{!r}）".format(" / ".join(ARCHIVE_NOTE_MODES), note))
    elif note == "always":
        report.info("archive.note_file = always：归档目录写 README.md，篇数须实测，且先搬文件后写说明")



def check_machine(data, report):
    """machine 可选：这台机器与人的属性，同机各宿主共享。

    为什么不在这里存宿主能力（有无 hook / 有无定时）：profile.json 是**用户级单份、
    多宿主共读**，存「我有 hook」会被另一个宿主覆盖，最后存下的是假证据。
    **能力只能每次加载现探；事实才能落盘。**
    """
    if "machine" not in data:
        report.info("未配置（可选）：按默认＝客户端常驻、不关机 → 日报 22:00 当日跑")
        return

    value = data.get("machine")
    if not isinstance(value, dict):
        report.fail("machine 必须是对象（当前类型：{}）".format(type(value).__name__))
        return

    unknown = [k for k in value if k not in ("client_resident", "shutdown_hour")]
    if unknown:
        report.warn("machine 下有未知键 {}：本包只认 client_resident / shutdown_hour".format(
            "、".join(sorted(unknown))))

    resident = value.get("client_resident")
    if not isinstance(resident, bool):
        report.fail("machine.client_resident 必须是布尔值（当前：{!r}）".format(resident))
        resident = None
    elif resident:
        report.ok("machine.client_resident = true：客户端常驻 → 日报用 22:00 当日跑")
    else:
        report.ok("machine.client_resident = false：客户端不常驻 → 日报用次日 07:00 跑昨天")

    hour = value.get("shutdown_hour")
    if hour is None:
        # 不关机的人没有「几点关机」，此时逼填一个数就是逼人编事实
        if resident is True:
            report.ok("machine.shutdown_hour 未填：客户端常驻、无固定关机点，按 22:00 当日跑即可")
        elif resident is False:
            report.ok("machine.shutdown_hour 未填（关机时间不固定）→ 走次日 07:00 跑昨天")
            report.info("「不常驻」已足以定下时点（次日 07:00 开机跑），不必为它编一个关机时间")
        else:
            report.info("machine 段没填全（或类型不对）：按默认「常驻、不关机」→ 22:00 当日跑；首次引导问一次补齐")
    elif isinstance(hour, bool) or not isinstance(hour, int) or not (0 <= hour <= 23):
        report.fail("machine.shutdown_hour 必须是 0-23 的整数（当前：{!r}）".format(hour))
    elif hour <= 22:
        report.info("machine.shutdown_hour = {}：{} 点就关机，22:00 当日跑会漏跑——改用次日 07:00".format(hour, hour))
    else:
        report.ok("machine.shutdown_hour = {}：22:00 时机器仍开着，可用当日跑".format(hour))

    if resident is False and isinstance(hour, int) and not isinstance(hour, bool) and hour > 22:
        report.warn("client_resident=false 但 shutdown_hour 晚于 22 点：以「不常驻」为准，仍走次日 07:00")



def check_onboarded(data, report):
    """onboarded 必须是布尔；缺省按 false。返回引导是否已完成。"""
    raw = data.get("onboarded", False)
    if not isinstance(raw, bool):
        report.warn("onboarded 不是布尔值（按 false 处理）：{!r}".format(raw))
        raw = False
    if raw:
        report.ok("onboarded = true，已完成首次引导")
    else:
        report.info("onboarded = false，首次使用请先走 {}".format(GUIDE_REF))
    return raw


# ==================== 结论 ====================

def print_conclusion(report, onboarded):
    """打一行结论：阻塞数 · 提醒数 · 引导状态。"""
    parts = []
    if report.blockers:
        parts.append("{} 项阻塞".format(report.blockers))
    if report.warnings:
        parts.append("{} 项提醒".format(report.warnings))
    if not parts:
        parts.append("无阻塞、无提醒")
    parts.append("已完成首次引导" if onboarded else "未完成首次引导")
    print("")
    print("结论：" + " · ".join(parts))


def decide_exit_code(report, onboarded):
    """阻塞优先于未引导：有阻塞给 1，否则未引导给 3，都过了给 0。"""
    if report.blockers:
        return EXIT_BLOCKED
    if not onboarded:
        return EXIT_NOT_ONBOARDED
    return EXIT_PASS


# ==================== 入口 ====================

class ChineseArgumentParser(argparse.ArgumentParser):
    """把 argparse 的英文帮助与默认退出码改成中文。

    默认 error() 会 sys.exit(2)，而 2 在本脚本里专指「找不到配置」，语义会撞车；
    这里统一改成：中文提示 + 中文帮助 + 退出码 1（参数错属于阻塞）。
    """

    # argparse 自带的报错文案是英文，这里按常见几条换成中文（输出要全中文）
    MESSAGE_HINTS = (
        ("unrecognized arguments:", "不认识这个参数"),
        ("the following arguments are required:", "缺少必填参数"),
        ("ambiguous option:", "参数写法有歧义"),
        ("expected one argument", "这个参数后面要跟一个值"),
    )

    def format_help(self):
        """usage / options 这两个 argparse 自带的英文标签换成中文。"""
        text = super().format_help()
        return text.replace("usage: ", "用法：").replace("options:", "可选参数：")

    def error(self, message):
        # argparse 原生文案形如 "argument --profile: expected one argument"，
        # 先把 "argument X:" 前缀转中文，再替换后面整句
        hint = re.sub(r"argument ([\w\-]+):\s*", r"参数 \1：", message)
        for english, chinese in self.MESSAGE_HINTS:
            hint = hint.replace(english, chinese)
        # 错误走 stderr：重定向到文件时不会混进正常输出
        print("[{}] 参数有误：{}".format(MARK_FAIL, hint), file=sys.stderr)
        self.print_help(sys.stderr)
        sys.exit(EXIT_BLOCKED)


def parse_args(argv):
    parser = ChineseArgumentParser(
        prog="check_profile.py",
        add_help=False,
        description="配置体检：检查 profile.json 是否可用（只读，不修改任何文件）",
        epilog="退出码：0 全部通过 / 1 有阻塞问题 / 2 找不到配置 / 3 未完成首次引导")
    parser.add_argument("-h", "--help", action="help", help="显示本帮助并退出")
    parser.add_argument("--profile", metavar="<路径>", default="",
                        help="手动指定配置文件路径；不填则先找用户级 "
                             "~/.agent-skill-config/self-evolution/profile.json，"
                             "再回退技能目录。给了就以它为准：路径不存在或是目录时直接判错"
                             "（退出码 2），不回退到别的配置")
    parser.add_argument("--host", metavar="<宿主标>", default="",
                        help="你自己这个宿主的标记（如 [WorkBuddy] 或 WorkBuddy）；填了才校验"
                             "「当前宿主能否取到 L2 路径」这一条，不填则该项跳过并给出提示")
    return parser.parse_args(argv)


def main(argv=None):
    # 保证中文在 Windows 控制台不乱码（即使调用方忘了 -X utf8）
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass

    args = parse_args(argv)
    skill_root = _skill_root()
    report = Report()

    print("== 配置体检 · {} ==".format(SKILL_NAME))

    profile_path = locate_profile(args.profile, skill_root, report)
    if profile_path is None:
        if args.profile:
            print("")
            print("结论：未检查任何配置 —— --profile 指定的路径不可用，请给 profile.json 的完整文件路径")
            return EXIT_NO_CONFIG
        return report_missing_config(args.profile, skill_root, report)

    report.ok("已找到 {}".format(PROFILE_NAME))

    data = load_profile(profile_path, report)
    if data is None:
        print("")
        print("结论：{} 项阻塞 · 配置无法解析，修正后重跑".format(report.blockers))
        return EXIT_BLOCKED

    check_memory_root(data, report)
    check_user_memory_file(data, report, host=args.host)
    check_report_dir(data, report)
    check_promotion_threshold(data, report)
    check_schema_version(data, report)
    check_archive(data, report)
    check_machine(data, report)
    onboarded = check_onboarded(data, report)

    print_conclusion(report, onboarded)
    return decide_exit_code(report, onboarded)


if __name__ == "__main__":
    sys.exit(main())
