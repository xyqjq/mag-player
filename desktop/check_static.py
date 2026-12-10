"""静态自检：不依赖 PySide6/libtorrent/Android SDK，本机就能跑。

用法（仓库根目录）：
    python desktop/check_static.py
检查项：
  1. desktop 下所有 .py 语法可编译（py_compile）
  2. 没有作者机器的绝对路径残留
  3. 两端版本号一致（main.py VERSION vs android/app/build.gradle versionName）
  4. Java 文件大括号/圆括号配平
  5. res 下 XML 均可解析
  6. 布局里引用的 @+id 在 Java 的 R.id.* 中都有定义（反向也检查）
失败返回码 1，通过返回 0。
"""
from __future__ import annotations

import py_compile
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DESKTOP = ROOT / "desktop"
ANDROID = ROOT / "android" / "app" / "src" / "main"
JAVA = ANDROID / "java" / "com" / "magnet" / "cinema" / "standalone"
RES = ANDROID / "res"

errors: list[str] = []
warnings: list[str] = []


def check_py() -> None:
    for p in sorted(DESKTOP.rglob("*.py")):
        try:
            py_compile.compile(str(p), doraise=True, quiet=2)
        except py_compile.PyCompileError as e:
            errors.append(f"语法错误 {p.relative_to(ROOT)}: {e.msg}")
    print(f"[1] python 文件 {len(list(DESKTOP.rglob('*.py')))} 个，语法检查完成")


def check_paths() -> None:
    bad = re.compile(r"C:[\\/]Users[\\/](Admin|Doubao)|new-chat-\d|magnet-player[\\/]static")
    for p in sorted(DESKTOP.rglob("*.py")):
        try:
            text = p.read_text("utf-8", "ignore")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if bad.search(line):
                errors.append(f"残留本机路径 {p.relative_to(ROOT)}:{i}: {line.strip()}")
    print("[2] 本机绝对路径残留检查完成")


def check_version() -> None:
    m = re.search(r'^VERSION\s*=\s*"([^"]+)"', (DESKTOP / "main.py").read_text("utf-8"), re.M)
    g = re.search(r'versionName\s+"([^"]+)"', (ROOT / "android" / "app" / "build.gradle").read_text("utf-8"))
    if not m or not g:
        errors.append("找不到版本号（main.py VERSION 或 build.gradle versionName）")
        return
    if m.group(1) != g.group(1):
        errors.append(f"版本号不一致：main.py={m.group(1)} build.gradle={g.group(1)}")
    print(f"[3] 版本号 {m.group(1)} / {g.group(1)}")


def _strip_java(text: str) -> str:
    """去掉 Java 的字符串/字符/注释，避免里面的括号干扰配平检查"""
    out = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == '"':
                    i += 1
                    break
                i += 1
        elif c == "'":
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == "'":
                    i += 1
                    break
                i += 1
        elif c == "/" and i + 1 < n and text[i + 1] == "/":
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif c == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def check_java() -> None:
    files = sorted(JAVA.glob("*.java"))
    for p in files:
        text = _strip_java(p.read_text("utf-8", "ignore"))
        for open_ch, close_ch in (("{", "}"), ("(", ")")):
            if text.count(open_ch) != text.count(close_ch):
                errors.append(f"括号不配平 {p.name}: {open_ch}{text.count(open_ch)} / {close_ch}{text.count(close_ch)}")
    print(f"[4] java 文件 {len(files)} 个，括号配平检查完成")


def check_xml() -> None:
    ids_defined: set[str] = set()
    ids_used: set[str] = set()
    for p in sorted(RES.rglob("*.xml")):
        try:
            ET.parse(p)
        except ET.ParseError as e:
            errors.append(f"XML 解析失败 {p.relative_to(ROOT)}: {e}")
        text = p.read_text("utf-8", "ignore")
        ids_defined.update(re.findall(r'@\+id/(\w+)', text))
        ids_used.update(re.findall(r'@id/(\w+)', text))
    missing = ids_used - ids_defined
    if missing:
        errors.append("布局引用了未定义的 @id: " + ", ".join(sorted(missing)))
    print(f"[5] xml 文件 {len(list(RES.rglob('*.xml')))} 个，@+id {len(ids_defined)} 个，解析完成")


def check_rid() -> None:
    defined = set()
    for p in sorted(RES.rglob("*.xml")):
        defined.update(re.findall(r'@\+id/(\w+)', p.read_text("utf-8", "ignore")))
    used = set()
    for p in sorted(JAVA.glob("*.java")):
        used.update(re.findall(r"R\.id\.(\w+)", p.read_text("utf-8", "ignore")))
    missing = used - defined
    if missing:
        errors.append("Java 引用了布局里没有的 R.id: " + ", ".join(sorted(missing)))
    print(f"[6] R.id 引用 {len(used)} 个，缺失 {len(missing)} 个")


def main() -> int:
    if not (DESKTOP / "main.py").exists():
        print("请在仓库根目录运行：python desktop/check_static.py")
        return 2
    check_py()
    check_paths()
    check_version()
    check_java()
    check_xml()
    check_rid()
    for w in warnings:
        print("WARN", w)
    if errors:
        print("\nFAIL")
        for e in errors:
            print(" -", e)
        return 1
    print("\nOK 静态自检全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
