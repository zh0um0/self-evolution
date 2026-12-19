#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""能力包自检（selftest.py）—— 结构自检 + 记忆分流演示。

零配置可跑：不依赖配置文件；不写、不改、不删任何文件；不建目录；不联网。
  A. 结构自检：8 项结构结论（6 个检查函数），见 `../SKILL.md` §八
  B. 演示模式：内存数据演示一条记忆「可能」落哪一层（L2 / L3 / 不写）——
     **只报关键词命中的候选信号，不做裁决**；判层以 `../SKILL.md` §二 / §三 的语义判据为准

退出码：0 全部通过 / 1 有阻塞问题（与 `../SKILL.md` §八 一致）

用法：
    python -X utf8 selftest.py [--skill-dir <path>] [--demo-only]
"""

import argparse
import json
import os
import re
import sys

# ---------------- 退出码 ----------------
EXIT_PASS = 0
EXIT_BLOCKED = 1

# ---------------- 输出标记 ----------------
MARK_OK = "✅"
MARK_WARN = "⚠️"
MARK_FAIL = "❌"
MARK_INFO = "ℹ️"

# ---------------- 结构约定 ----------------
SKILL_MD = "SKILL.md"
EXAMPLE_PROFILE = "profile.example.json"
REAL_PROFILE = "profile.json"
REF_DIR = "references"
MAX_SKILL_LINES = 300

# 与 check_profile.py 保持一致：配置的正位在用户级，不在 skill 目录。
SKILL_NAME = "self-evolution"
CONFIG_ROOT_NAME = ".agent-skill-config"

# SKILL.md 里出现 references/xxx.md 就是一条路由；允许子目录（references/sub/x.md）
ROUTE_PATTERN = re.compile(r"references/([\w/-]+\.md)")

# 真实路径泄漏：盘符路径
LEAK_DRIVE = re.compile(r"[A-Za-z]:[\\/]")
# 扫盘符前先剔掉 URL 的协议头（scheme 加双斜杠），否则协议头里的字母会被当成盘符误判。
# scheme 至少 2 个字符：单字母加双斜杠是盘符写法，不能当协议剥掉（否则会漏报）。
# 只剔协议、保留后面的路径，所以 file 协议后面跟着的真盘符仍然会被抓到。
URL_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]{1,}://")

# 判路由时要整条剔掉 URL：别人贴的链接里也常有 references/xxx.md，那不是本 skill 的文件。
URL_FULL = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]{1,}://\S+")

# UNC 共享路径用字面量逐字判断，不写成正则：
# 本脚本自身也要过这条泄漏检查，正则里的反斜杠序列会把脚本自己命中。
BACKSLASH = chr(92)

# 泄漏关键词表：外置到用户级配置，源码里不留任何真实姓名 / 公司名 / 目录名。
# 位置：<用户主目录>/.agent-skill-config/<skill>/leakguard.json，形如 {"keywords": ["某公司"]}
# 读不到就是空表 —— 只查盘符与 UNC 路径，其余自检照跑（发布版默认就是空表）。
LEAKGUARD_FILENAME = "leakguard.json"


def _load_leak_keywords():
    """读泄漏关键词表（用户级，永不入库）；缺失或格式不对一律当空表，不让自检崩。"""
    cfg = os.path.join(os.path.expanduser("~"), CONFIG_ROOT_NAME, SKILL_NAME, LEAKGUARD_FILENAME)
    try:
        with open(cfg, "rb") as fh:
            data = json.loads(fh.read().decode("utf-8-sig"))
    except (OSError, ValueError):
        return ()
    words = data.get("keywords") if isinstance(data, dict) else None
    if not isinstance(words, list):
        return ()
    return tuple(w.strip() for w in words if isinstance(w, str) and w.strip())


LEAK_KEYWORDS = _load_leak_keywords()

# 记忆分流演示用的输入（示例数据，不读任何真实文件）
# 最后一条是**反例**：含「开了个会」但实质是跨项目口径，用来暴露关键词法的边界。
DEMO_CASES = (
    "用户说以后报表一律用四板块",
    "用户禁用把细节堆进用户级主文件",
    "今天修了某个导入 bug，根因是编码",
    "今天开了个会",
    "一份临时搜索结果，用完就没用了",
    "今天开了个会，会上定了以后报表一律用四板块",
)

# 分流「候选信号」关键词表（不是判据）：命中优先级从上到下，只用来演示脚本能确定性说什么
SKIP_HINTS = ("开了个会", "聊了聊", "临时", "搜索结果", "一次性", "逛了", "随便看看")
L2_HINTS = ("以后", "一律", "所有", "永远", "禁止", "禁用", "不许", "口径", "规矩", "偏好", "禁令")
L3_HINTS = ("修了", "根因", "bug", "报错", "改了", "做了", "实现", "排查", "今天")

# 各层的展示标签
LAYER_LABELS = {
    "不写": "不落盘（一次性中间产物 / 无结论流水）",
    "L2": "用户级（跨项目判断口径 / 偏好 / 禁令）",
    "L3": "项目级当日日志（一句话，只写动作与根因）",
}


# ==================== 小工具 ====================

def _norm(path):
    """统一成正斜杠，便于 Windows 下的存在性判断与展示。"""
    return str(path).replace("\\", "/")


def _skill_root_from_script():
    """脚本在 <skill>/scripts/ 下，上两级就是 skill 根目录（不写死任何本机路径）。"""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read_text(path):
    """读文本：先按 UTF-8（含 BOM）解，失败再按 GBK 兜底；读不了返回空串。"""
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return ""
    for encoding in ("utf-8-sig", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _rel(path, base):
    """相对路径（正斜杠），用于报告里显示位置。"""
    return _norm(os.path.relpath(path, base))


def _text_without_urls(text):
    """把整条 URL（含路径）换成空格。

    判路由 / 判「是否提到过某份细则」之前都要先过这一道：
    别人贴的文档链接里常常也带 references/xxx.md，那不是本 skill 的路由。
    """
    return URL_FULL.sub(" ", text)


def _find_unc_path(line):
    """找 UNC 共享路径（双反斜杠 + 服务器名 + 单反斜杠 + 共享名），命中返回片段。

    逐字判断而不是用正则：正则里的反斜杠序列会让本脚本自身被这条检查命中。
    要求「服务器名」和「共享名」两段都在，才不会把「JSON 里把反斜杠转义成两个」
    这类正常说明误判成泄漏。
    """
    marker = BACKSLASH + BACKSLASH

    def _name_end(text, index):
        """从 index 起吃掉服务器名 / 共享名允许的字符，返回结束下标。"""
        while index < len(text) and (text[index].isalnum() or text[index] in "_$.-"):
            index += 1
        return index

    start = line.find(marker)
    while start != -1:
        host_end = _name_end(line, start + len(marker))
        if host_end > start + len(marker) and host_end < len(line) \
                and line[host_end] == BACKSLASH:
            share_end = _name_end(line, host_end + 1)
            if share_end > host_end + 1:
                return line[start:share_end]
        start = line.find(marker, start + 1)
    return ""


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


# ==================== A. 结构自检 ====================

def parse_frontmatter(text):
    """取出 SKILL.md 顶部两个 --- 之间的键值对（只认单行 key: value）。"""
    lines = text.splitlines()
    fields = {}
    if not lines or lines[0].strip() != "---":
        return fields
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, sep, value = line.partition(":")
        if sep:
            fields[key.strip()] = value.strip()
    return fields


def check_skill_md(skill_dir, report):
    """SKILL.md 存在 + 行数 ≤ 300 + frontmatter 有 name / description。返回正文文本。"""
    path = os.path.join(skill_dir, SKILL_MD)
    if not os.path.isfile(path):
        report.fail("{} 不存在（skill 根目录必须有这份入口文件）".format(SKILL_MD))
        return ""
    report.ok("{} 存在".format(SKILL_MD))

    text = _read_text(path)
    line_count = len(text.splitlines())
    if line_count <= MAX_SKILL_LINES:
        report.ok("{} {} 行（上限 {} 行）".format(SKILL_MD, line_count, MAX_SKILL_LINES))
    else:
        report.fail("{} {} 行，超过上限 {} 行 —— 细则要下沉到 {}/".format(
            SKILL_MD, line_count, MAX_SKILL_LINES, REF_DIR))

    fields = parse_frontmatter(text)
    missing = [key for key in ("name", "description") if not fields.get(key)]
    if not fields:
        report.fail("frontmatter 缺失或格式不对（文件开头应是两行 --- 包住的 name / description）")
    elif missing:
        report.fail("frontmatter 缺字段：{}".format("、".join(missing)))
    else:
        report.ok("frontmatter 完整（name / description 都在）")
    return text


def check_example_profile(skill_dir, report):
    """profile.example.json 必须存在且是合法 JSON —— 别人装的靠它起步。"""
    path = os.path.join(skill_dir, EXAMPLE_PROFILE)
    if not os.path.isfile(path):
        report.fail("{} 不存在（没有配置模板，别人装了不知道怎么填）".format(EXAMPLE_PROFILE))
        return
    text = _read_text(path)
    try:
        data = json.loads(text)
    except ValueError as exc:
        report.fail("{} 不是合法 JSON：{}".format(EXAMPLE_PROFILE, exc))
        return
    if not isinstance(data, dict):
        report.fail("{} 顶层不是对象（应该是一对花括号包住的键值表）".format(EXAMPLE_PROFILE))
        return
    report.ok("{} 存在且 JSON 合法".format(EXAMPLE_PROFILE))


def _list_reference_files(skill_dir):
    """列出 references/ 下所有 md（递归），返回正斜杠相对路径，如 sub/a.md。"""
    ref_dir = os.path.join(skill_dir, REF_DIR)
    if not os.path.isdir(ref_dir):
        return []
    found = []
    for dirpath, dirnames, filenames in os.walk(ref_dir):
        dirnames.sort()
        for name in sorted(filenames):
            if not name.endswith(".md"):
                continue
            full = os.path.join(dirpath, name)
            if os.path.isfile(full):
                found.append(_rel(full, ref_dir))
    return found


def check_reference_links(skill_dir, skill_text, report):
    """路由断链（❌）：SKILL.md 提到的 references/xxx.md（含子目录）必须真的存在。"""
    if not skill_text:
        report.info("{} 读不到正文，跳过路由断链检查".format(SKILL_MD))
        return
    refs = []
    for name in ROUTE_PATTERN.findall(_text_without_urls(skill_text)):
        if name not in refs:
            refs.append(name)

    if not refs:
        # 极简 skill 允许把规则全内联在 SKILL.md 里（§四A 只约束 ≤300 行）。
        # 只有「references/ 里确实有文件、却一条路由都没有」才算阻塞 —— 那批文件永远读不到。
        existing = _list_reference_files(skill_dir)
        if existing:
            report.fail("{} 里没有任何 {}/ 路由，但 {}/ 下还有 {} 份文件，永远读不到：{}".format(
                SKILL_MD, REF_DIR, REF_DIR, len(existing), "、".join(existing)))
        else:
            report.warn("{} 里没有 {}/ 路由（规则全内联，允许；以后拆分细则记得补路由）".format(
                SKILL_MD, REF_DIR))
        return

    missing = [name for name in refs
               if not os.path.isfile(os.path.join(skill_dir, REF_DIR, name))]
    if missing:
        report.fail("路由断链 {} 条 —— {} 指向的文件不存在：{}".format(
            len(missing), SKILL_MD, "、".join("{}/{}".format(REF_DIR, n) for n in missing)))
    else:
        report.ok("路由断链 0 条（{} 引用的 {} 份 reference 都在）".format(SKILL_MD, len(refs)))


def _norm_ref_name(name):
    """归一化文件名：统一正斜杠并转小写，供路由与文件做「精确」比对（不做子串匹配）。"""
    return str(name).replace("\\", "/").strip().lower()


def _route_basenames(skill_text):
    """从 SKILL.md 正文解析出所有路由名的 basename 集合（精确比对用，不含子串）。

    只认 `references/xxx.md` 这类真正的路由写法（先剔 URL），取 basename 归一后入集合。
    比对用集合成员判断，避免「记忆分层与晋升.md」被「01-记忆分层与晋升.md」的子串误判成已路由。
    """
    if not skill_text:
        return set()
    text = _text_without_urls(skill_text)
    return {_norm_ref_name(os.path.basename(name))
            for name in ROUTE_PATTERN.findall(text)}


def check_orphan_references(skill_dir, skill_text, report):
    """孤儿引用（⚠️）：references/ 下每份 md 都该有一条指向它的路由，否则永远读不到。

    判定用「路由名集合」精确比对 basename，**不用全文子串包含**——
    否则 `记忆分层与晋升.md` 会被 `01-记忆分层与晋升.md` 这条路由的子串掩盖，真孤儿漏报。
    """
    if not os.path.isdir(os.path.join(skill_dir, REF_DIR)):
        report.warn("{}/ 目录不存在（还没有任何细则文件）".format(REF_DIR))
        return
    names = _list_reference_files(skill_dir)
    if not names:
        report.warn("{}/ 下没有 md 文件（细则还没写）".format(REF_DIR))
        return

    route_set = _route_basenames(skill_text)
    orphans = [n for n in names
               if _norm_ref_name(os.path.basename(n)) not in route_set]
    route_count = len(route_set)
    if orphans:
        report.warn("孤儿引用 {} 份 —— 路由 {} 条 · 文件 {} 份 · 未路由 {} 份（{} 没提，永远读不到）：{}".format(
            len(orphans), route_count, len(names), len(orphans), SKILL_MD, "、".join(orphans)))
    else:
        report.ok("孤儿引用 0 份（路由 {} 条 · 文件 {} 份 · 未路由 0 份）".format(
            route_count, len(names)))


def check_real_config(skill_dir, report):
    """真配置混入（❌）：真配置含本机路径，永不入库、不外发。

    配置的正位是用户级 <主目录>/.agent-skill-config/<skill>/profile.json
    （与 check_profile.py 的 CONFIG_ROOT_NAME 保持一致）。
    skill 目录内出现 profile.json 仍判 ❌ —— 但文案要给出迁移目标，
    否则使用者只知道"不能放这"，不知道"该放哪"。
    """
    path = os.path.join(skill_dir, REAL_PROFILE)
    home = os.path.expanduser("~")
    hint = (_norm(os.path.join(home, CONFIG_ROOT_NAME, SKILL_NAME, REAL_PROFILE))
            if home and home != "~"
            else "~/{}/{}/{}".format(CONFIG_ROOT_NAME, SKILL_NAME, REAL_PROFILE))
    if os.path.isfile(path):
        report.fail("发现 {} 在 skill 目录里 —— 真配置不该跟着包走".format(REAL_PROFILE))
        report.info("移到用户级即可：{}".format(hint))
        report.info("（技能目录会被覆盖更新，配置放里面升级即丢；check_profile 优先读用户级那份）")
    elif os.path.exists(path):
        report.warn("{} 存在但不是普通文件，请人工确认".format(_rel(path, skill_dir)))
    else:
        report.ok("无 {} 混入（只留 {}）".format(REAL_PROFILE, EXAMPLE_PROFILE))


def _scan_package_junk(skill_dir):
    """列出包内杂质（`__pycache__` / `.pyc` / `.pyo` / `.DS_Store`）；只报不删。

    单独成函数而不是新开一项检查：本项按**提醒**输出，**不计入「8 项结构结论」**，
    否则 SKILL.md §八 与 INSTALL §五 的行数口径都要跟着改，稳定性和可核对性都变差。
    """
    junk = []
    for dirpath, dirnames, filenames in os.walk(skill_dir):
        dirnames.sort()
        if "__pycache__" in dirnames:
            junk.append("{}/".format(_rel(os.path.join(dirpath, "__pycache__"), skill_dir)))
        for name in sorted(filenames):
            if name.endswith((".pyc", ".pyo")) or name == ".DS_Store":
                junk.append(_rel(os.path.join(dirpath, name), skill_dir))
    return junk


def check_path_leaks(skill_dir, report):
    """真实路径泄漏（❌）：全目录扫盘符 / UNC 共享路径与关键词表，分发前必查。

    跳过 __pycache__ 与 .pyc/.pyo：字节码里嵌着源码的字符串常量（含关键词表本身），
    扫 pyc 必然自命中，制造假警报；这些文件本身也不该进包——所以顺手把它们
    作为**提醒**报出来（不计入 8 项结构结论），否则杂质会藏进扫描盲区。
    """
    if not LEAK_KEYWORDS:
        report.info("未配置关键词表（{}），本次只查盘符与共享路径".format(LEAKGUARD_FILENAME))
    hits = []
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(skill_dir):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for name in sorted(filenames):
            if name.endswith((".pyc", ".pyo")):
                continue
            path = os.path.join(dirpath, name)
            text = _read_text(path)
            if not text:
                continue
            scanned += 1
            rel = _rel(path, skill_dir)
            for lineno, line in enumerate(text.splitlines(), 1):
                # 先剔掉 URL 的协议头，避免协议头里的字母被误判成盘符
                scan_line = URL_SCHEME.sub(" ", line)
                matched = LEAK_DRIVE.search(scan_line)
                if matched:
                    hits.append((rel, lineno, matched.group(0)))
                unc = _find_unc_path(scan_line)
                if unc:
                    hits.append((rel, lineno, unc))
                for word in LEAK_KEYWORDS:
                    if word in line:
                        hits.append((rel, lineno, word))

    if not hits:
        report.ok("真实路径泄漏 0 命中（扫了 {} 个文本文件）".format(scanned))
    else:
        report.fail("真实路径泄漏 {} 处（真实姓名 / 盘符路径 / 共享路径不许进包）".format(len(hits)))
        for rel, lineno, word in hits[:10]:
            report.info("命中 {}:{} → 「{}」".format(rel, lineno, word))
        if len(hits) > 10:
            report.info("其余 {} 处省略".format(len(hits) - 10))

    # 杂质检查：按提醒输出，不计入上面的「8 项结构结论」
    junk = _scan_package_junk(skill_dir)
    if junk:
        shown = "、".join(junk[:8])
        more = "" if len(junk) <= 8 else "（其余 {} 个省略）".format(len(junk) - 8)
        report.warn("包内杂质 {} 个，发布前清掉：{}{}（本项为提醒，不计入 8 项）".format(
            len(junk), shown, more))
    else:
        report.info("包内杂质 0 个（__pycache__ / .pyc / .DS_Store；本项为提醒，不计入 8 项）")


def run_structure_checks(skill_dir):
    """跑完结构自检的全部结论（8 项 · 6 个检查函数；杂质检查按提醒输出、不计入 8 项）。"""
    report = Report()
    print("== 结构自检 · {} ==".format(os.path.basename(os.path.normpath(skill_dir)) or skill_dir))
    print("[{}] 检查目录：{}".format(MARK_INFO, _norm(skill_dir)))

    skill_text = check_skill_md(skill_dir, report)
    check_example_profile(skill_dir, report)
    check_reference_links(skill_dir, skill_text, report)
    check_orphan_references(skill_dir, skill_text, report)
    check_real_config(skill_dir, report)
    check_path_leaks(skill_dir, report)
    return report


# ==================== B. 记忆分流演示 ====================

def match_signal(raw):
    """按关键词命中优先级返回 (信号名, 命中词, 建议层)。

    **这是候选信号，不是裁决**：只回答「脚本能确定性地命中哪个词」，
    判层以 `../SKILL.md` §二（五写五不写）与 §三（晋升）的语义判据为准。
    """
    text = raw.strip()
    for kind, words, layer in (
        ("SKIP_hint", SKIP_HINTS, "不写"),
        ("L2_hint", L2_HINTS, "L2"),
        ("L3_hint", L3_HINTS, "L3"),
    ):
        for word in words:
            if word in text:
                return kind, word, layer
    return "", "", "L3"


def classify_memory(raw):
    """给出一条记忆的**建议**分层与展示标签（候选信号）。

    优先级：不写（一次性 / 无结论流水）→ L2 用户级 → L3 当日日志 → 兜底 L3。
    返回值仅用于演示，不构成判定。
    """
    kind, _word, layer = match_signal(raw)
    if not kind:
        return "L3", "项目级当日日志（判据不足，按默认记一句）"
    return layer, LAYER_LABELS[layer]


def run_demo():
    """用内存数据演示记忆分流：不建目录、不读真实文件、不碰文件系统。"""
    print("== 记忆分流演示（不会建任何目录、不碰文件系统）==")
    print("[{}] **关键词命中不等于正确分层**：本段只报「脚本能确定性命中的词」，".format(MARK_WARN))
    print("    判层以 SKILL.md §二（五写五不写）与 §三（晋升）的语义判据为准。")
    print("")
    for index, case in enumerate(DEMO_CASES, 1):
        _layer, label = classify_memory(case)
        kind, word, suggestion = match_signal(case)
        print("输入 {}/{}：{}".format(index, len(DEMO_CASES), case))
        if kind:
            print("  关键词命中：{}「{}」→ 建议 {}，最终由 §二/§三 语义判据裁定".format(
                kind, word, suggestion))
        else:
            print("  关键词命中：无 → 建议 {}，最终由 §二/§三 语义判据裁定".format(suggestion))
        print("  （按建议层的读法：{}）".format(label))
    print("")
    print("[{}] 最后一条是**反例**：它含「开了个会」，关键词法会先命中 SKIP_hint 判「不写」；".format(MARK_WARN))
    print("    但按 SKILL.md §二「五写」第 4 条，用户明确说的口径该写进 L2。")
    print("    **演示与正文冲突时一律以正文为准**——这正是关键词法只能当候选信号、不能当裁决的原因。")
    print("")
    print("[{}] 以上为示例数据，未读取任何真实文件".format(MARK_INFO))


# ==================== 入口 ====================

class ChineseArgumentParser(argparse.ArgumentParser):
    """把 argparse 的英文帮助与默认退出码改成中文。

    默认 error() 会 sys.exit(2)，而 2 在本 skill 的契约里专指「找不到配置」，语义会撞车；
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
        prog="selftest.py",
        add_help=False,
        description="能力包自检：结构检查 + 记忆分流演示（只读，不修改任何文件）",
        epilog="退出码：0 全部通过 / 1 有阻塞问题")
    parser.add_argument("-h", "--help", action="help", help="显示本帮助并退出")
    parser.add_argument("--skill-dir", metavar="<路径>", default="",
                        help="skill 根目录；不填则从脚本位置推断（脚本上两级）")
    parser.add_argument("--demo-only", action="store_true",
                        help="只跑记忆分流演示，不做结构自检（不碰文件系统）")
    return parser.parse_args(argv)


def main(argv=None):
    # 保证中文在 Windows 控制台不乱码（即使调用方忘了 -X utf8）
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass

    args = parse_args(argv)

    # 演示段不碰文件系统：先跑它，装坏了目录的人也能先看到判据长什么样
    if args.demo_only:
        run_demo()
        print("")
        print("结论：仅运行演示，未做结构自检 —— 示例数据，未读取任何真实文件")
        return EXIT_PASS

    skill_dir = _norm(args.skill_dir) if args.skill_dir else _norm(_skill_root_from_script())
    if not os.path.isdir(skill_dir):
        print("[{}] skill 目录不存在：{}".format(MARK_FAIL, skill_dir))
        print("")
        print("结论：1 项阻塞 —— 目录不对，用 --skill-dir 指定 skill 根目录后重跑")
        return EXIT_BLOCKED

    report = run_structure_checks(skill_dir)
    print("")
    run_demo()
    print("")

    if report.blockers:
        print("结论：结构自检 {} 项阻塞 · {} 项提醒 —— 修完再分发；演示段仅为示例数据".format(
            report.blockers, report.warnings))
        return EXIT_BLOCKED
    print("结论：结构自检全部通过 · {} 项提醒 —— 演示段仅为示例数据，未读取任何真实文件".format(
        report.warnings))
    return EXIT_PASS


if __name__ == "__main__":
    sys.exit(main())
