"""一次性迁移脚本：把 Python 注释与 docstring 里的中文标点换成英文标点。

只处理两类区间，普通字符串字面量（用户可见文案、协议字段）一律不动：
- tokenize 的 COMMENT token（# 到行尾）
- "首个语句"位置的 STRING token（即 docstring：前一个有意义的 token 是 INDENT，或位于文件开头）

用法：python tools/fix_cn_punct.py [路径...]   # 默认 app/ tests/ tools/ + Dockerfile
幂等：重复运行不会产生二次变化。
"""

from __future__ import annotations

import io
import re
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 多字节标点先换，再换单字节；逗号/冒号等补空格，保证中英文间可读
PAIRS: list[tuple[str, str]] = [
    ("——", " -- "),
    ("……", "..."),
    ("，", ", "),
    ("、", ", "),
    ("：", ": "),
    ("；", "; "),
    ("。", ". "),
    ("（", "("),
    ("）", ")"),
    ("？", "?"),
    ("！", "!"),
    ("「", '"'),
    ("」", '"'),
    ("『", '"'),
    ("』", '"'),
    ("《", "<"),
    ("》", ">"),
]

CJK = r"\u4e00-\u9fff"
_SKIP_TOKENS = {tokenize.ENCODING, tokenize.NL, tokenize.COMMENT, tokenize.NEWLINE}


def fix_text(text: str) -> str:
    for old, new in PAIRS:
        text = text.replace(old, new)
    # 中英文与括号/标点之间补一个空格，避免 "检测(ONNX)" 式粘连
    text = re.sub(rf"([{CJK}])\(", r"\1 (", text)
    text = re.sub(rf"\)([{CJK}])", r") \1", text)
    # 修正标点前后多余空白：标点前不留空、连续空白合一、行尾去空白
    text = re.sub(r" +([,.;:?!])", r"\1", text)
    # 区间末尾的 "标点 + 空格 + 引号" 贴合（docstring 结尾 . """ -> ."""）
    text = re.sub(r"([,.;:?!]) +(['\"]{1,3})\s*$", r"\1\2", text)
    # 逐行收空白: 保留行首缩进 (多行 docstring 的续行缩进是布局的一部分),
    # 只合并行内的连续空格、去行尾空白
    return "\n".join(
        line[: len(line) - len(line.lstrip())] + re.sub(r" {2,}", " ", line.lstrip()).rstrip()
        for line in text.split("\n")
    )


def fix_python(path: Path) -> bool:
    raw = path.read_text(encoding="utf-8")
    lines = raw.split("\n")
    toks = list(tokenize.generate_tokens(io.StringIO(raw).readline))

    # 需要替换的区间: (srow, scol, erow, ecol)，tokenize 的行列是字符坐标
    spans: list[tuple[int, int, int, int]] = []
    prev_significant: int | None = None
    for tok in toks:
        if tok.type == tokenize.COMMENT:
            spans.append((tok.start[0], tok.start[1], tok.end[0], tok.end[1]))
            continue  # 注释不计入"前一个有意义 token"
        if tok.type in _SKIP_TOKENS:
            continue
        if tok.type == tokenize.STRING and prev_significant in (tokenize.INDENT, None):
            spans.append((tok.start[0], tok.start[1], tok.end[0], tok.end[1]))
        prev_significant = tok.type

    for srow, scol, erow, ecol in spans:
        if srow == erow:
            inner = lines[srow - 1][scol:ecol]
            fixed = fix_text(inner)
            if fixed != inner:
                lines[srow - 1] = lines[srow - 1][:scol] + fixed + lines[srow - 1][ecol:]
        else:
            inner = "\n".join([lines[srow - 1][scol:]] + lines[srow:erow - 1] + [lines[erow - 1][:ecol]])
            fixed = fix_text(inner)
            if fixed != inner:
                parts = fixed.split("\n")
                lines[srow - 1:erow] = (
                    [lines[srow - 1][:scol] + parts[0]] + parts[1:-1] + [parts[-1] + lines[erow - 1][ecol:]]
                )

    new = "\n".join(lines)
    if new != raw:
        path.write_text(new, encoding="utf-8")
        return True
    return False


def fix_dockerfile(path: Path) -> bool:
    """只处理整行 # 注释（Dockerfile 行内 # 不是注释，保守跳过）。"""
    raw = path.read_text(encoding="utf-8")
    lines = [fix_text(line) if line.lstrip().startswith("#") else line for line in raw.split("\n")]
    new = "\n".join(lines)
    if new != raw:
        path.write_text(new, encoding="utf-8")
        return True
    return False


def main() -> None:
    targets = [Path(p) for p in sys.argv[1:]] or [
        ROOT / "app", ROOT / "tests", ROOT / "tools", ROOT / "Dockerfile",
    ]
    changed = []
    for target in targets:
        files = [target] if target.is_file() else sorted(target.rglob("*.py"))
        for f in files:
            if f.name == "Dockerfile":
                if fix_dockerfile(f):
                    changed.append(str(f))
            elif f.suffix == ".py" and f.name != Path(__file__).name:
                if fix_python(f):
                    changed.append(str(f))
    print(f"changed {len(changed)} files")
    for f in changed:
        print(" ", f)


if __name__ == "__main__":
    main()
