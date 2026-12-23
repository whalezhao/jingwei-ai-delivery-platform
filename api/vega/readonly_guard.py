"""只读阶段 Bash 权限判定（PreToolUse hook 与单测共用）。

背景：Claude Code 的 --allowedTools 只能做前缀通配，表达不了 shell 语法，
``for`` 循环、``$(...)``、``cd && git ...``、``git grep``、cwd 外路径都会被 CLI 内置
规则或白名单误拒。这里把「哪些 Bash 命令算只读」收成一处纯标准库策略：
runner 把它挂成只读阶段（方案/评审）的 PreToolUse hook，hook 返回 allow/deny。

原则是 fail-closed：
- 看不懂的语法、引号/括号不闭合、参数无法确认、脚本异常一律 deny，并给出中文
  改写建议，让模型知道下一步怎么做；
- 只读命令逐段校验，复合命令（; && || | 换行）每一段都必须只读；
- 输出重定向只允许 /dev/null 与 fd 复制，写文件一律 deny；
- 禁止变量出现在命令名位置，for 循环的列表词必须是字面量（不含 $/反引号/命令替换）。

新增只读命令只改本模块的 ``_SIMPLE_READONLY`` 与对应参数 guard，
不再往 claude.py 的 --allowedTools 里逐条补前缀规则。
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field

ALLOW = "allow"
DENY = "deny"

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MAX_DEPTH = 16
_MAX_COMBOS = 64


class _Deny(Exception):
    """校验不通过；reason 直接作为 permissionDecisionReason 返回给模型。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class Word:
    """一个 shell 词：保留字面量/变量/动态展开分段，供参数级校验复用。"""

    segments: list[tuple[str, str]] = field(default_factory=list)
    # 词内出现的命令替换原文（$() 与反引号），需要递归按只读脚本校验
    substs: list[str] = field(default_factory=list)
    raw: str = ""

    def add_lit(self, text: str) -> None:
        if not text:
            return
        if self.segments and self.segments[-1][0] == "lit":
            self.segments[-1] = ("lit", self.segments[-1][1] + text)
        else:
            self.segments.append(("lit", text))

    def literal(self) -> str | None:
        if all(kind == "lit" for kind, _ in self.segments):
            return "".join(val for _, val in self.segments)
        return None

    def has_dynamic(self) -> bool:
        return any(kind != "lit" for kind, _ in self.segments)

    def has_literal(self) -> bool:
        return any(kind == "lit" and val for kind, val in self.segments)

    def variants(self, loop_vars: dict[str, list[str]], limit: int = _MAX_COMBOS) -> list[str] | None:
        """展开 for 循环变量为候选字面量；含未知变量/命令替换时返回 None。"""
        combos = [""]
        for kind, val in self.segments:
            if kind == "lit":
                combos = [c + val for c in combos]
            elif kind == "var":
                if val not in loop_vars:
                    return None
                vals = loop_vars[val]
                if len(combos) * len(vals) > limit:
                    return None
                combos = [c + v for c in combos for v in vals]
            else:
                return None
        return combos


@dataclass
class _Tok:
    kind: str  # word / sep / and / or / pipe / amp / redir / lparen / rparen
    word: Word | None = None
    op: str = ""
    fd: str = ""


@dataclass
class _Redirect:
    op: str
    fd: str
    target: Word


@dataclass
class _Command:
    words: list[Word]
    redirects: list[_Redirect]


@dataclass
class _For:
    var: str
    values: list[str]
    body: list[object]
    redirects: list[_Redirect]


@dataclass
class _Arg:
    """参数校验视图：val=None 表示值未知（变量/命令替换）；prefix 是首个动态段前的字面量。"""

    val: str | None
    prefix: str
    literal: str | None
    has_literal: bool
    safe_dynamic: bool = False


_REDIR_OPS = ("<<<", "<<-", "<<", "<>", ">>", ">|", "&>>", "&>", "<&", ">&", "<", ">")


def _skip_quoted(text: str, i: int, quote: str) -> int:
    """从 text[i]（引号本身）跳到闭合引号之后；不闭合抛 _Deny。"""
    j = i + 1
    n = len(text)
    while j < n:
        c = text[j]
        if quote == '"' and c == "\\":
            j += 2
            continue
        if c == quote:
            return j + 1
        j += 1
    raise _Deny("引号未闭合，无法确认只读命令，已拒绝；请修正引号后重试")


def _read_cmd_subst(text: str, i: int) -> tuple[str, int]:
    """text[i] == '('（紧跟在 $ 之后），返回 (括号内原文, 闭合 ) 之后的下标)。"""
    start = i + 1
    depth = 1
    j = start
    n = len(text)
    while j < n:
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == "'":
            j = _skip_quoted(text, j, "'")
            continue
        if c == '"':
            j = _skip_double_in_subst(text, j)
            continue
        if c == "`":
            j = _skip_backtick(text, j)
            continue
        if c == "$" and j + 1 < n and text[j + 1] == "(":
            _, j = _read_cmd_subst(text, j + 1)
            continue
        if c == "(":
            depth += 1
            j += 1
            continue
        if c == ")":
            depth -= 1
            if depth == 0:
                return text[start:j], j + 1
            j += 1
            continue
        j += 1
    raise _Deny("命令替换 $() 括号未闭合，无法确认只读命令，已拒绝")


def _skip_double_in_subst(text: str, i: int) -> int:
    """跳过 $() 内部的字符串；遇到嵌套 $() 时递归跳过，避免把内部 ) 当成外层闭合。"""
    j = i + 1
    n = len(text)
    while j < n:
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == '"':
            return j + 1
        if c == "`":
            j = _skip_backtick(text, j)
            continue
        if c == "$" and j + 1 < n and text[j + 1] == "(":
            _, j = _read_cmd_subst(text, j + 1)
            continue
        j += 1
    raise _Deny("双引号未闭合，无法确认只读命令，已拒绝")


def _skip_backtick(text: str, i: int) -> int:
    j = i + 1
    n = len(text)
    while j < n:
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == "`":
            return j + 1
        j += 1
    raise _Deny("反引号未闭合，无法确认只读命令，已拒绝")


def _read_backtick_inner(text: str, i: int) -> tuple[str, int]:
    end = _skip_backtick(text, i)
    inner = text[i + 1 : end - 1]
    # 反引号内的 \` 表示字面反引号，\$ 表示字面 $；还原后交给递归解析
    inner = inner.replace("\\`", "`").replace("\\$", "$")
    return inner, end


def _read_dollar(
    text: str, i: int, word: Word, *, in_double: bool
) -> tuple[int, str, str] | None:
    """解析 $ 开头的展开，返回 (新下标, kind, val)；不是展开返回 None。"""
    n = len(text)
    if i + 1 >= n:
        return None
    nxt = text[i + 1]
    if nxt == "(":
        if i + 2 < n and text[i + 2] == "(":
            raise _Deny(
                "不支持算术展开 $((...))，只读阶段请改用字面量或简单命令，不要用复杂 shell 语法"
            )
        inner, j = _read_cmd_subst(text, i + 1)
        word.substs.append(inner)
        return j, "dyn", "$(...)"
    if nxt == "{":
        end = text.find("}", i + 2)
        if end < 0:
            raise _Deny("变量展开 ${...} 未闭合，无法确认只读命令，已拒绝")
        name = text[i + 2 : end]
        if not _IDENT_RE.match(name):
            raise _Deny(
                "不支持复杂变量展开 ${...}；只读阶段请改用简单变量 $name 或直接写字面量"
            )
        return end + 1, "var", name
    if nxt == "'" and not in_double:
        raise _Deny("不支持 ANSI-C 引号 $'...'；请改用普通单引号或双引号字面量")
    if nxt == '"' and not in_double:
        raise _Deny("不支持 locale 引号 $\"...\"；请改用普通双引号字面量")
    if nxt.isalpha() or nxt == "_":
        j = i + 1
        while j < n and (text[j].isalnum() or text[j] == "_"):
            j += 1
        return j, "var", text[i + 1 : j]
    if nxt in "?$#@*!-0123456789":
        return i + 2, "dyn", "$" + nxt
    return None


def _read_word(text: str, start: int) -> tuple[Word, int]:
    """扫描一个 shell 词，直到未转义的空白或操作符。"""
    word = Word()
    i = start
    n = len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n|&;<>()":
            break
        if c == "\\":
            i += 1
            if i >= n:
                word.add_lit("\\")
                break
            if text[i] == "\n":
                i += 1
                continue
            word.add_lit(text[i])
            i += 1
            continue
        if c == "'":
            end = _skip_quoted(text, i, "'")
            word.add_lit(text[i + 1 : end - 1])
            i = end
            continue
        if c == '"':
            i += 1
            while True:
                if i >= n:
                    raise _Deny("双引号未闭合，无法确认只读命令，已拒绝")
                ch = text[i]
                if ch == '"':
                    i += 1
                    break
                if ch == "\\":
                    if i + 1 >= n:
                        raise _Deny("双引号未闭合，无法确认只读命令，已拒绝")
                    nxt = text[i + 1]
                    if nxt == "\n":
                        i += 2
                        continue
                    if nxt in '"\\$`':
                        word.add_lit(nxt)
                    else:
                        word.add_lit("\\" + nxt)
                    i += 2
                    continue
                if ch == "$":
                    got = _read_dollar(text, i, word, in_double=True)
                    if got is not None:
                        i, kind, val = got
                        word.segments.append((kind, val))
                        continue
                    word.add_lit("$")
                    i += 1
                    continue
                if ch == "`":
                    inner, i = _read_backtick_inner(text, i)
                    word.substs.append(inner)
                    word.segments.append(("dyn", "`...`"))
                    continue
                word.add_lit(ch)
                i += 1
            continue
        if c == "$":
            got = _read_dollar(text, i, word, in_double=False)
            if got is not None:
                i, kind, val = got
                word.segments.append((kind, val))
                continue
            word.add_lit("$")
            i += 1
            continue
        if c == "`":
            inner, i = _read_backtick_inner(text, i)
            word.substs.append(inner)
            word.segments.append(("dyn", "`...`"))
            continue
        word.add_lit(c)
        i += 1
    word.raw = text[start:i]
    return word, i


def _lex(text: str) -> list[_Tok]:
    toks: list[_Tok] = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in " \t\r":
            i += 1
            continue
        if c == "\n":
            toks.append(_Tok("sep"))
            i += 1
            continue
        if c == "#":
            # 行首注释：跳到行尾，换行仍作为命令分隔
            while i < n and text[i] != "\n":
                i += 1
            continue
        # 数字 fd 前缀只在其后紧跟重定向符时成立（2>&1、2>/dev/null）
        fd = ""
        j = i
        if c.isdigit():
            while j < n and text[j].isdigit():
                j += 1
            if j < n and text[j] in "<>":
                fd = text[i:j]
                i = j
                c = text[i]
        if c in "<>&":
            # 多个组成操作符的情况先按普通操作符判断
            matched = next((op for op in _REDIR_OPS if text.startswith(op, i)), None)
            if matched is not None:
                toks.append(_Tok("redir", op=matched, fd=fd))
                i += len(matched)
                continue
            if text.startswith("&&", i):
                toks.append(_Tok("and"))
                i += 2
                continue
            if c == "&":
                toks.append(_Tok("amp"))
                i += 1
                continue
        if text.startswith("||", i):
            toks.append(_Tok("or"))
            i += 2
            continue
        if text.startswith("|&", i):
            toks.append(_Tok("pipe"))
            i += 2
            continue
        if c == "|":
            toks.append(_Tok("pipe"))
            i += 1
            continue
        if c == ";":
            toks.append(_Tok("sep"))
            i += 1
            continue
        if c == "(":
            toks.append(_Tok("lparen"))
            i += 1
            continue
        if c == ")":
            toks.append(_Tok("rparen"))
            i += 1
            continue
        word, i = _read_word(text, i)
        toks.append(_Tok("word", word=word))
    return toks


class _Parser:
    def __init__(self, tokens: list[_Tok]) -> None:
        self.tokens = tokens
        self.pos = 0

    def _peek(self) -> _Tok | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _skip_separators(self) -> None:
        while self.pos < len(self.tokens) and self.tokens[self.pos].kind in (
            "sep",
            "and",
            "or",
            "pipe",
        ):
            self.pos += 1

    def _at_stop(self, stop: set[str]) -> bool:
        tok = self._peek()
        if tok is None or tok.kind != "word" or tok.word is None:
            return False
        lit = tok.word.literal()
        return lit is not None and lit in stop

    def parse_list(self, stop: set[str] | None = None) -> list[object]:
        stop = stop or set()
        nodes: list[object] = []
        while True:
            self._skip_separators()
            tok = self._peek()
            if tok is None:
                if stop:
                    raise _Deny("for 循环缺少 done，无法确认只读命令，已拒绝")
                return nodes
            if self._at_stop(stop):
                return nodes
            if tok.kind in ("lparen", "rparen"):
                raise _Deny(
                    "不支持子 shell 或括号分组；只读阶段请拆成多条简单只读命令（for 循环可用）"
                )
            if tok.kind == "amp":
                raise _Deny("不支持后台执行 &；请改在前台运行只读命令")
            if tok.kind != "word":
                raise _Deny("命令语法无法解析（意外的重定向/分隔符），已拒绝")
            nodes.append(self.parse_command())
            nxt = self._peek()
            if nxt is None:
                if stop:
                    raise _Deny("for 循环缺少 done，无法确认只读命令，已拒绝")
                return nodes
            if nxt.kind in ("sep", "and", "or", "pipe"):
                self.pos += 1
                continue
            if nxt.kind == "amp":
                raise _Deny("不支持后台执行 &；请改在前台运行只读命令")
            if self._at_stop(stop):
                return nodes
            raise _Deny("命令语法无法解析（缺少分隔符），已拒绝")

    def parse_command(self) -> object:
        tok = self._peek()
        assert tok is not None and tok.kind == "word" and tok.word is not None
        lit = tok.word.literal()
        if lit == "for":
            return self.parse_for()
        if lit in ("if", "while", "until", "case", "select", "function", "time", "!"):
            raise _Deny(
                f"不支持 shell 关键字 {lit}；只读阶段仅支持简单命令、管道/&&/;/换行与 for 字面量循环"
            )
        words: list[Word] = []
        redirects: list[_Redirect] = []
        while self.pos < len(self.tokens):
            tok = self._peek()
            assert tok is not None
            if tok.kind in ("sep", "and", "or", "pipe", "amp"):
                break
            if tok.kind in ("lparen", "rparen"):
                raise _Deny("不支持子 shell 或括号分组；请拆成只读命令（for 循环可用）")
            if tok.kind == "redir":
                self.pos += 1
                nxt = self._peek()
                if nxt is None or nxt.kind != "word" or nxt.word is None:
                    raise _Deny("重定向缺少目标，无法确认只读命令，已拒绝")
                self.pos += 1
                redirects.append(_Redirect(tok.op, tok.fd, nxt.word))
                continue
            assert tok.kind == "word" and tok.word is not None
            words.append(tok.word)
            self.pos += 1
        if not words and not redirects:
            raise _Deny("空命令，无法确认只读意图，已拒绝")
        return _Command(words, redirects)

    def parse_for(self) -> _For:
        assert self.pos < len(self.tokens)
        self.pos += 1  # for
        tok = self._peek()
        if tok is None or tok.kind != "word" or tok.word is None:
            raise _Deny("for 循环缺变量名；只读阶段写法：for f in <字面量...>; do <只读命令>; done")
        var = tok.word.literal()
        if not var or not _IDENT_RE.match(var):
            raise _Deny("for 循环变量名必须是不含展开的字面量标识符")
        self.pos += 1
        tok = self._peek()
        if tok is None or tok.kind != "word" or tok.word is None or tok.word.literal() != "in":
            raise _Deny(
                "for 循环必须显式给出字面量列表：for f in a b; do ...; done（不能省略 in 或迭代 $@）"
            )
        self.pos += 1
        values: list[str] = []
        while self.pos < len(self.tokens):
            tok = self._peek()
            assert tok is not None
            if tok.kind in ("sep", "and", "or", "pipe", "amp"):
                break
            if tok.kind != "word" or tok.word is None:
                raise _Deny("for 循环列表语法无法解析，已拒绝")
            w = tok.word
            if w.has_dynamic():
                raise _Deny(
                    "for 循环的列表词不能含变量/反引号/命令替换（引号内字面量例外）；"
                    "请写成 for f in a b c; do ...; done"
                )
            val = w.literal()
            if val is None or val == "":
                raise _Deny("for 循环列表词必须是字面量，已拒绝")
            # 列表词若含空白/通配符/$/反引号，循环变量展开到未加引号的命令参数时会分词或
            # 通配成额外参数（如 "a --output=/tmp/x" 注入 --output），只读阶段必须拒绝
            if any(ch.isspace() or ch in "*?[$`{}" for ch in val):
                raise _Deny(
                    "for 循环列表词不能含空白、通配符（* ? [）、花括号或 $/反引号"
                    "（未加引号的循环变量会分词/通配/展开注入选项）；"
                    "请写成 for f in a b; do ...; done 这样的安全字面量"
                )
            values.append(val)
            self.pos += 1
        if not values:
            raise _Deny("for 循环列表为空；请给出明确的字面量列表")
        if self.pos < len(self.tokens) and self.tokens[self.pos].kind == "sep":
            self.pos += 1
        # 允许 do 前有换行
        while self.pos < len(self.tokens) and self.tokens[self.pos].kind == "sep":
            self.pos += 1
        tok = self._peek()
        if tok is None or tok.kind != "word" or tok.word is None or tok.word.literal() != "do":
            raise _Deny("for 循环缺少 do；写法：for f in a b; do ...; done")
        self.pos += 1
        body = self.parse_list(stop={"done"})
        tok = self._peek()
        if tok is None or tok.kind != "word" or tok.word is None or tok.word.literal() != "done":
            raise _Deny("for 循环缺少 done，无法确认只读命令，已拒绝")
        self.pos += 1
        redirects: list[_Redirect] = []
        while self.pos < len(self.tokens) and self.tokens[self.pos].kind == "redir":
            tok = self.tokens[self.pos]
            self.pos += 1
            nxt = self._peek()
            if nxt is None or nxt.kind != "word" or nxt.word is None:
                raise _Deny("重定向缺少目标，无法确认只读命令，已拒绝")
            self.pos += 1
            redirects.append(_Redirect(tok.op, tok.fd, nxt.word))
        return _For(var, values, body, redirects)


def _parse_script(text: str) -> list[object]:
    return _Parser(_lex(text)).parse_list()


# ---------- 参数展开与通用校验 ----------


# 只放行输出形状固定的生产者（路径/哈希/系统名），避免 $(date +--output=x) 之类
# 只读命令拼出写文件选项；basename/date/expr 等可输出任意文本的命令不放进来。
_SHAPE_SAFE_CMDS = frozenset({"pwd", "uname", "which"})
_SHAPE_SAFE_GIT_SUBS = frozenset({"merge-base", "rev-parse"})


def _safe_subst_script(inner: str, depth: int = 0) -> bool:
    """命令替换的输出是否能保持「不像选项」：只放行形状可控的只读生产者。

    外层的只读参数校验依赖字面量判断选项；``$(printf -- --output=x)`` 这类虽然内层
    命令只读，但输出会被外层当成写文件选项，必须在动态参数处 fail-closed。
    """
    if depth > _MAX_DEPTH:
        return False
    try:
        nodes = _parse_script(inner)
    except _Deny:
        return False
    for node in nodes:
        if isinstance(node, _For):
            return False
        if not isinstance(node, _Command) or not node.words:
            return False
        name = node.words[0].literal()
        if name in _SHAPE_SAFE_CMDS:
            continue
        if name == "git":
            # 取第一个非全局选项的词作为子命令
            idx = 1
            while idx < len(node.words):
                lit = node.words[idx].literal()
                if lit == "-C":
                    idx += 2
                    continue
                if lit == "--no-pager":
                    idx += 1
                    continue
                break
            if idx >= len(node.words):
                return False
            sub = node.words[idx].literal()
            if sub not in _SHAPE_SAFE_GIT_SUBS:
                return False
            continue
        return False
    return True


def _word_safe_dynamic(word: Word) -> bool:
    for kind, _ in word.segments:
        if kind == "lit":
            continue
        if kind != "dyn":
            return False
        # dyn 段只允许来自命令替换；特殊参数 $? 等没有 subst 对应，视为不安全
        if not word.substs:
            return False
    return bool(word.substs) and all(_safe_subst_script(s) for s in word.substs)


def _arg_from_word(word: Word, loop_vars: dict[str, list[str]]) -> list[_Arg]:
    variants = word.variants(loop_vars)
    literal = word.literal()
    prefix = ""
    for kind, val in word.segments:
        if kind == "lit":
            prefix += val
        else:
            break
    if variants is None:
        return [_Arg(None, prefix, literal, word.has_literal(), _word_safe_dynamic(word))]
    return [_Arg(v, v, v, True, True) for v in variants]


def _expand_argv(words: list[Word], loop_vars: dict[str, list[str]]) -> list[list[_Arg]]:
    """展开 for 变量得到参数组合（可能是多个字面量候选 + 动态占位）。"""
    combos: list[list[_Arg]] = [[]]
    for word in words:
        opts = _arg_from_word(word, loop_vars)
        if len(combos) * len(opts) > _MAX_COMBOS:
            raise _Deny("变量候选组合过多，无法确认只读命令，请拆成更简单的命令")
        combos = [c + [o] for c in combos for o in opts]
    return combos


def _validate_word_substs(word: Word, curl_prefixes: tuple[str, ...], depth: int, loop_vars: dict[str, list[str]]) -> None:
    for inner in word.substs:
        _validate_script(inner, curl_prefixes, depth + 1, loop_vars)


def _validate_redirect(
    r: _Redirect, curl_prefixes: tuple[str, ...], depth: int, loop_vars: dict[str, list[str]]
) -> None:
    _validate_word_substs(r.target, curl_prefixes, depth, loop_vars)
    variants = r.target.variants(loop_vars)
    if r.op in ("<<", "<<-"):
        raise _Deny("不支持 here-doc（<<）；请改用 <<< 或单行只读命令")
    if r.op in ("<>",):
        raise _Deny("不支持读写重定向 <>；请改用只读命令读取文件")
    if r.op in (">", ">>", ">|", "&>", "&>>"):
        if variants is None or any(v != "/dev/null" for v in variants):
            raise _Deny(
                "只读阶段禁止输出重定向写文件（仅允许 /dev/null 与 2>&1 等 fd 复制）；"
                "请直接输出到 stdout，或用 Write 工具写文件"
            )
        return
    if r.op in (">&", "<&"):
        if variants is not None:
            for v in variants:
                if v == "/dev/null":
                    continue
                if v == "-" or v.isdigit():
                    continue
                raise _Deny(
                    f"只读阶段只允许 fd 复制或重定向到 /dev/null（{r.op}{v} 被拒绝）；请改用 2>&1 或 2>/dev/null"
                )
            return
        # 动态目标无法确认是 fd 还是文件，fail-closed
        raise _Deny(
            f"重定向 {r.op} 的目标不能使用变量/命令替换，请写成 2>&1 或 /dev/null"
        )
    if r.op == "<<<":
        return
    if r.op == "<":
        # 输入重定向只读，但若目标是动态且含 subst，已经递归校验过
        return
    raise _Deny(f"不支持的重定向形式 {r.op}，已拒绝")


def _validate_script(
    text: str,
    curl_prefixes: tuple[str, ...],
    depth: int,
    loop_vars: dict[str, list[str]],
) -> None:
    if depth > _MAX_DEPTH:
        raise _Deny("命令嵌套层数过深，无法确认只读意图，已拒绝")
    nodes = _parse_script(text)
    for node in nodes:
        if isinstance(node, _For):
            for r in node.redirects:
                _validate_redirect(r, curl_prefixes, depth, loop_vars)
            child = dict(loop_vars)
            child[node.var] = node.values
            for inner in node.body:
                _validate_node(inner, curl_prefixes, depth, child)
        else:
            _validate_node(node, curl_prefixes, depth, loop_vars)


def _validate_node(
    node: object, curl_prefixes: tuple[str, ...], depth: int, loop_vars: dict[str, list[str]]
) -> None:
    if isinstance(node, _For):
        _validate_script_for_node(node, curl_prefixes, depth, loop_vars)
        return
    assert isinstance(node, _Command)
    cmd = node
    for r in cmd.redirects:
        _validate_redirect(r, curl_prefixes, depth, loop_vars)
    for w in cmd.words:
        _validate_word_substs(w, curl_prefixes, depth, loop_vars)
    if not cmd.words:
        # 只有重定向（已校验）
        return
    name = cmd.words[0].literal()
    if name is None:
        raise _Deny(
            "命令名不能使用变量或命令替换；请直接写允许的只读命令名（如 git/ls/grep/cat）"
        )
    if "/" in name:
        raise _Deny(
            f"只读阶段禁止按路径执行命令 `{name}`；请使用允许的命令名，不要执行未知路径下的程序"
        )
    args = cmd.words[1:]
    # 命令名匹配（含简单只读命令与带参数 guard 的命令）
    if name in _SIMPLE_READONLY:
        if name == "printf":
            _validate_printf(args, loop_vars)
        return
    if name == "git":
        _validate_git(args, loop_vars)
        return
    if name == "cd":
        _validate_cd(args, loop_vars)
        return
    if name == "python" or name == "python3":
        _validate_python(args, loop_vars)
        return
    if name == "curl":
        _validate_curl(args, curl_prefixes, loop_vars)
        return
    if name == "sed":
        _validate_sed(args, loop_vars)
        return
    if name == "find":
        _validate_find(args, loop_vars)
        return
    if name == "sort":
        _validate_sort(args, loop_vars)
        return
    if name == "uniq":
        _validate_uniq(args, loop_vars)
        return
    if name == "tree":
        _validate_tree(args, loop_vars)
        return
    if name == "xxd":
        _validate_xxd(args, loop_vars)
        return
    if name == "rg":
        _validate_rg(args, loop_vars)
        return
    if name == "date":
        _validate_date(args, loop_vars)
        return
    raise _Deny(_deny_reason(name))


def _validate_script_for_node(
    node: _For, curl_prefixes: tuple[str, ...], depth: int, loop_vars: dict[str, list[str]]
) -> None:
    for r in node.redirects:
        _validate_redirect(r, curl_prefixes, depth, loop_vars)
    child = dict(loop_vars)
    child[node.var] = node.values
    for inner in node.body:
        _validate_node(inner, curl_prefixes, depth, child)


def _deny_reason(name: str) -> str:
    hints = {
        "rm": "删除文件",
        "mv": "移动/改名文件",
        "cp": "复制/写入文件",
        "mkdir": "创建目录",
        "touch": "创建/修改文件时间",
        "chmod": "修改权限",
        "chown": "修改属主",
        "ln": "创建链接",
        "tee": "写文件",
        "truncate": "截断文件",
        "dd": "写文件/设备",
        "tar": "可能写文件或读取任意归档",
        "unzip": "解压写文件",
        "awk": "awk 可执行 system()/写文件",
        "gawk": "awk 可执行 system()/写文件",
        "perl": "perl 可执行任意代码",
        "ruby": "ruby 可执行任意代码",
        "node": "node 可执行任意代码",
        "env": "可设置环境变量并执行命令",
        "eval": "执行动态 shell 代码",
        "source": "加载并执行 shell 脚本",
        ".": "加载并执行 shell 脚本",
        "exec": "替换进程执行任意命令",
        "xargs": "批量执行任意命令，可能写文件",
        "rmdir": "删除目录",
        "install": "复制/写入文件",
        "patch": "修改文件",
        "gitk": "图形界面",
        "less": "交互式分页器，请改用 head/tail/cat",
        "more": "交互式分页器，请改用 head/tail/cat",
        "vi": "交互式编辑器",
        "vim": "交互式编辑器",
        "nano": "交互式编辑器",
        "emacs": "交互式编辑器",
        "sh": "执行任意 shell 代码",
        "bash": "执行任意 shell 代码",
        "zsh": "执行任意 shell 代码",
        "dash": "执行任意 shell 代码",
    }
    hint = hints.get(name)
    if hint:
        return (
            f"只读阶段禁止 `{name}`（{hint}）。请改用只读命令/Grep/Read/CRG 工具，"
            "写操作写进方案交给开发任务执行"
        )
    if name in ("python", "python3"):
        return (
            f"只读阶段 `{name}` 仅允许 `python -m vega.office_read <docx|xlsx|pptx|pdf> <路径>`；"
            "禁止 python -c／脚本文件／其它模块"
        )
    return (
        f"只读阶段不允许命令 `{name}`：无法确认它只读。请改用只读命令（ls/cat/grep/rg/git 只读子命令等）；"
        "需要修改或写文件请写进方案交给开发任务执行"
    )


# ---------- 基础命令 guard ----------


_SIMPLE_READONLY = frozenset(
    {
        "ls",
        "cat",
        "head",
        "tail",
        "wc",
        "file",
        "stat",
        "du",
        "readlink",
        "realpath",
        "basename",
        "dirname",
        "cut",
        "tr",
        "nl",
        "tac",
        "jq",
        "which",
        "strings",
        "od",
        "cmp",
        "diff",
        "grep",
        "echo",
        "printf",
        "pwd",
        "test",
        "[",
        "true",
        "false",
        "uname",
        "column",
        "sha256sum",
        "md5sum",
        "comm",
        "rev",
        "fold",
        "paste",
        "join",
        "expand",
        "unexpand",
        "seq",
        "expr",
    }
)


def _validate_printf(args: list[Word], loop_vars: dict[str, list[str]]) -> None:
    for combo in _expand_argv(args, loop_vars):
        for a in combo:
            if a.val is not None and (a.val == "-v" or a.val.startswith("-v")):
                raise _Deny(
                    "只读阶段禁止 printf -v（会设置 shell 变量）；请直接输出到 stdout，不要写变量"
                )


def _validate_cd(args: list[Word], loop_vars: dict[str, list[str]]) -> None:
    for combo in _expand_argv(args, loop_vars):
        if len(combo) > 1:
            raise _Deny("cd 只允许一个目标目录（可写 cd <目录> && git ...）")
        if combo and combo[0].val is not None:
            v = combo[0].val
            if v.startswith("-") and v != "-":
                raise _Deny(f"cd 参数 {v} 不是普通目录；请写 cd <目录>")
        # val=None 表示变量/命令替换路径，作为目录参数允许（已递归校验子命令）


def _validate_python(args: list[Word], loop_vars: dict[str, list[str]]) -> None:
    msg = (
        "只读阶段 python 仅允许 `python -m vega.office_read <docx|xlsx|pptx|pdf> <路径>`；"
        "禁止 python -c、脚本文件或其它模块"
    )
    for combo in _expand_argv(args, loop_vars):
        if len(combo) != 4:
            raise _Deny(msg)
        if combo[0].val != "-m" or combo[1].val != "vega.office_read":
            raise _Deny(msg)
        if combo[2].val not in ("docx", "xlsx", "pptx", "pdf"):
            raise _Deny(msg)
        path = combo[3]
        if path.val is not None and path.val.startswith("-"):
            raise _Deny("office_read 路径不能以 - 开头；请直接写文档路径")


def _validate_find(args: list[Word], loop_vars: dict[str, list[str]]) -> None:
    forbidden = {
        "-exec",
        "-execdir",
        "-ok",
        "-okdir",
        "-delete",
        "-fls",
        "-fprint",
        "-fprint0",
        "-fprintf",
    }
    value_taking = {
        "-name",
        "-iname",
        "-path",
        "-ipath",
        "-regex",
        "-iregex",
        "-newer",
        "-anewer",
        "-cnewer",
        "-mtime",
        "-atime",
        "-ctime",
        "-mmin",
        "-amin",
        "-cmin",
        "-size",
        "-perm",
        "-user",
        "-group",
        "-uid",
        "-gid",
        "-maxdepth",
        "-mindepth",
        "-links",
        "-inum",
        "-samefile",
        "-fstype",
        "-type",
        "-printf",
        "-regextype",
        "-wholename",
        "-ilname",
        "-lname",
        "-used",
        "-newermt",
        "-xtype",
    }
    for combo in _expand_argv(args, loop_vars):
        for a in combo:
            if a.val is None and not a.safe_dynamic:
                raise _Deny(
                    "find 参数含未解析变量/命令替换（未加引号会分词注入 -exec/-delete）；请写明确路径或字面量"
                )
        expect_value = False
        for a in combo:
            if a.val is None:
                if expect_value:
                    expect_value = False
                    continue
                # 动态参数若可能以 - 开头，就可能是 -exec/-delete；fail-closed
                if not a.prefix or a.prefix.startswith("-"):
                    raise _Deny(
                        "find 参数含未解析变量/命令替换，可能被当作 -exec/-delete；请写明确路径或字面量"
                    )
                continue
            v = a.val
            if v in forbidden or v.startswith("-fprint") or v.startswith("-fprintf"):
                raise _Deny(
                    f"find {v} 可执行命令/写文件/删除，只读阶段禁止；请改用 grep/rg 或交给开发任务"
                )
            if expect_value:
                expect_value = False
            elif v in value_taking:
                expect_value = True


def _scan_sed_flags(script: str) -> bool:
    """校验 sed 脚本是否只读：拒绝 e 命令与 w/W 写文件命令、s///e 与 s///w。

    解析不确定一律返回 False（fail-closed）。
    """
    s = script
    n = len(s)
    i = 0

    def skip_delim(pos: int, delim: str) -> int:
        j = pos
        while j < n:
            if s[j] == "\\":
                j += 2
                continue
            if s[j] == delim:
                return j + 1
            if s[j] == "\n":
                return -1
            j += 1
        return -1

    def skip_address() -> int:
        nonlocal i
        while i < n:
            c = s[i]
            if c in " \t":
                i += 1
                continue
            if c == "$":
                i += 1
            elif c.isdigit():
                while i < n and s[i].isdigit():
                    i += 1
                if i < n and s[i] == "~":
                    i += 1
                    while i < n and s[i].isdigit():
                        i += 1
            elif c == "/":
                end = skip_delim(i + 1, "/")
                if end < 0:
                    return -1
                i = end
            elif c == "\\" and i + 1 < n:
                delim = s[i + 1]
                end = skip_delim(i + 2, delim)
                if end < 0:
                    return -1
                i = end
            else:
                return i
            while i < n and s[i] in "IM":
                i += 1
            while i < n and s[i] in " \t":
                i += 1
            if i < n and s[i] == ",":
                i += 1
                # 第二地址（也可以是 +N / ~N）
                if i < n and s[i] in "+~":
                    i += 1
                    while i < n and s[i].isdigit():
                        i += 1
                continue
            return i
        return -1

    while i < n:
        while i < n and s[i] in " \t;\n":
            i += 1
        if i >= n:
            break
        if s[i] == "#":
            while i < n and s[i] != "\n":
                i += 1
            continue
        nxt = skip_address()
        if nxt < 0:
            return False
        i = nxt
        while i < n and s[i] in " \t":
            i += 1
        while i < n and s[i] == "!":
            i += 1
            while i < n and s[i] in " \t":
                i += 1
        if i >= n:
            return False
        cmd = s[i]
        i += 1
        if cmd in ("e", "w", "W"):
            return False
        if cmd == "s":
            if i >= n:
                return False
            delim = s[i]
            i += 1
            end = skip_delim(i, delim)
            if end < 0:
                return False
            i = end
            end = skip_delim(i, delim)
            if end < 0:
                return False
            i = end
            while i < n and s[i] not in ";\n}":
                c = s[i]
                if c in ("e", "w", "W"):
                    return False
                if c in "gpiImM0123456789 \t":
                    i += 1
                    continue
                return False
            continue
        if cmd == "y":
            if i >= n:
                return False
            delim = s[i]
            i += 1
            end = skip_delim(i, delim)
            if end < 0:
                return False
            i = end
            end = skip_delim(i, delim)
            if end < 0:
                return False
            i = end
            continue
        if cmd in ("a", "i", "c"):
            # 文本参数到行尾（或转义换行），不执行
            while i < n:
                if s[i] == "\\" and i + 1 < n and s[i + 1] == "\n":
                    i += 2
                    continue
                if s[i] == "\n":
                    break
                i += 1
            continue
        if cmd == "{":
            continue
        if cmd == "}":
            continue
        if cmd in ("b", "B", "t", "T", ":"):
            while i < n and s[i] not in ";\n}":
                i += 1
            continue
        if cmd in ("r", "R"):
            while i < n and s[i] not in ";\n}":
                i += 1
            continue
        if cmd in ("p", "d", "q", "Q", "n", "N", "P", "D", "h", "H", "g", "G", "x", "=", "l", "z", "F", "v"):
            while i < n and s[i] not in ";\n}":
                i += 1
            continue
        return False
    return True


def _validate_sed(args: list[Word], loop_vars: dict[str, list[str]]) -> None:
    for combo in _expand_argv(args, loop_vars):
        for a in combo:
            if a.val is None and (
                not a.safe_dynamic or not a.prefix or a.prefix.startswith("-")
            ):
                raise _Deny(
                    "sed 参数含未解析变量/命令替换（未加引号会分词注入 -i 等写选项）；请写明确的选项和脚本"
                )
        # 选项可能出现在脚本之后（GNU getopt 会置换参数），逐 token 解析
        scripts: list[str] = []
        have_n = False
        i = 0
        end_opts = False
        rest: list[_Arg] = []
        while i < len(combo):
            a = combo[i]
            if end_opts or a.val is None or not a.val.startswith("-") or a.val == "-":
                rest.append(a)
                i += 1
                continue
            v = a.val
            if v == "--":
                end_opts = True
                i += 1
                continue
            if v.startswith("--"):
                name, eq, val = v.partition("=")
                if name in ("--quiet", "--silent"):
                    have_n = True
                elif name == "--regexp-extended":
                    pass
                elif name in ("--unbuffered", "--null-data", "--posix"):
                    pass
                elif name in ("--expression",):
                    if eq:
                        scripts.append(val)
                    else:
                        if i + 1 >= len(combo) or combo[i + 1].val is None:
                            raise _Deny("sed --expression 需要一个字面量脚本")
                        scripts.append(combo[i + 1].val or "")
                        i += 1
                else:
                    raise _Deny(f"sed 选项 {v} 不在只读允许范围（拒绝 -i/--in-place/-f 等写或读脚本文件）")
                i += 1
                continue
            # 短选项簇，如 -n、-nE、-ne '1p'
            chars = v[1:]
            j = 0
            consumed = False
            while j < len(chars):
                ch = chars[j]
                if ch == "n":
                    have_n = True
                    j += 1
                elif ch in ("E", "r", "u", "z"):
                    j += 1
                elif ch == "e":
                    if j + 1 < len(chars):
                        scripts.append(chars[j + 1 :])
                    else:
                        if i + 1 >= len(combo) or combo[i + 1].val is None:
                            raise _Deny("sed -e 需要一个字面量脚本")
                        scripts.append(combo[i + 1].val or "")
                        i += 1
                    consumed = True
                    break
                else:
                    raise _Deny(
                        f"sed 选项 -{ch} 不在只读允许范围（拒绝 -i 原地写、-f 读脚本文件等）"
                    )
            i += 1
            if consumed:
                continue
        if not have_n:
            raise _Deny("sed 只允许 -n（不自动打印）的只读用法；禁止 -i 原地修改")
        # 第一个非选项作为脚本（若没用 -e 指定）
        if not scripts:
            if not rest:
                raise _Deny("sed -n 需要一个只读脚本，例如 sed -n '1,20p' <文件>")
            first = rest.pop(0)
            if first.val is None:
                raise _Deny("sed 脚本必须是字面量，不能使用变量或命令替换")
            scripts.append(first.val)
        for script in scripts:
            if not _scan_sed_flags(script):
                raise _Deny(
                    "sed 脚本含 e 执行命令或 w/W 写文件命令（或语法无法确认），只读阶段禁止；"
                    "请改用 sed -n 'p' 等纯打印、grep/rg 或 Read"
                )
        # 其余位置参数是输入文件（只读）；动态路径若可能被当作选项则不保险，
        # 但 loop 变量已展开，未知变量/命令替换在开头已经拒绝。


def _validate_sort(args: list[Word], loop_vars: dict[str, list[str]]) -> None:
    for combo in _expand_argv(args, loop_vars):
        for a in combo:
            if a.val is None and not a.safe_dynamic:
                raise _Deny(
                    "sort 参数含未解析变量/命令替换（未加引号会分词注入 -o 等写选项）；请写明确路径或字面量"
                )
        end_opts = False
        for a in combo:
            if a.val is None:
                if end_opts or (a.prefix and not a.prefix.startswith("-")):
                    continue
                raise _Deny(
                    "sort 参数含未解析变量/命令替换，可能被当作 -o 写文件选项；请写明确路径或字面量"
                )
            v = a.val
            if end_opts:
                continue
            if v == "--":
                end_opts = True
                continue
            if v.startswith("--"):
                name = v.partition("=")[0]
                if name in ("--output", "--compress-program"):
                    raise _Deny(f"sort {name} 会写文件/执行程序，只读阶段禁止；请输出到 stdout")
                continue
            if v.startswith("-") and v != "-":
                for ch in v[1:]:
                    if ch == "o":
                        raise _Deny("sort -o 会写文件，只读阶段禁止；请输出到 stdout")
                    if ch == "T":
                        raise _Deny("sort -T 会指定临时目录，只读阶段请使用默认临时目录")
            # 其余选项（-n/-r/-k/-t 等）只影响输出


def _validate_uniq(args: list[Word], loop_vars: dict[str, list[str]]) -> None:
    for combo in _expand_argv(args, loop_vars):
        for a in combo:
            if a.val is None and not a.safe_dynamic:
                raise _Deny(
                    "uniq 参数含未解析变量/命令替换（未加引号会分词注入输出文件参数）；请写明确路径或字面量"
                )
        pos: list[_Arg] = []
        i = 0
        end_opts = False
        while i < len(combo):
            a = combo[i]
            if a.val is None:
                if end_opts or (a.prefix and not a.prefix.startswith("-")):
                    pos.append(a)
                    i += 1
                    continue
                raise _Deny("uniq 参数含未解析变量/命令替换，无法确认是否写了输出文件")
            v = a.val
            if end_opts or not v.startswith("-") or v == "-":
                pos.append(a)
                i += 1
                continue
            if v == "--":
                end_opts = True
                i += 1
                continue
            if v.startswith("--"):
                name, eq, _ = v.partition("=")
                if name in ("--skip-fields", "--skip-chars", "--check-chars") and not eq:
                    if i + 1 >= len(combo):
                        raise _Deny(f"uniq {v} 缺少参数")
                    i += 2
                    continue
                i += 1
                continue
            # 短选项簇：f/s/w 带参数
            chars = v[1:]
            j = 0
            while j < len(chars):
                ch = chars[j]
                if ch in ("f", "s", "w"):
                    if j + 1 == len(chars):
                        if i + 1 >= len(combo):
                            raise _Deny(f"uniq -{ch} 缺少参数")
                        i += 1
                    break
                j += 1
            i += 1
        if len(pos) >= 2:
            raise _Deny("uniq 的第二个位置参数是输出文件，只读阶段禁止；请只给它输入文件或 stdin")


def _validate_tree(args: list[Word], loop_vars: dict[str, list[str]]) -> None:
    for combo in _expand_argv(args, loop_vars):
        for a in combo:
            if a.val is None and not a.safe_dynamic:
                raise _Deny(
                    "tree 参数含未解析变量/命令替换（未加引号会分词注入 -o 等写选项）；请写明确路径或字面量"
                )
        i = 0
        end_opts = False
        value_long = {"--filelimit", "--timefmt", "--charset", "--sort"}
        value_short = set("LPIHT")
        while i < len(combo):
            a = combo[i]
            if a.val is None:
                if end_opts or (a.prefix and not a.prefix.startswith("-")):
                    i += 1
                    continue
                raise _Deny("tree 参数含未解析变量/命令替换，可能被当作 -o 写文件选项")
            v = a.val
            if end_opts or not v.startswith("-") or v == "-":
                i += 1
                continue
            if v == "--":
                end_opts = True
                i += 1
                continue
            if v.startswith("--"):
                name, eq, _ = v.partition("=")
                if name == "--output":
                    raise _Deny("tree --output 会写文件，只读阶段禁止；请输出到 stdout")
                if name in value_long and not eq:
                    i += 2
                    continue
                i += 1
                continue
            chars = v[1:]
            j = 0
            while j < len(chars):
                ch = chars[j]
                if ch == "o":
                    raise _Deny("tree -o 会写文件，只读阶段禁止；请输出到 stdout")
                if ch in value_short:
                    if j + 1 == len(chars):
                        i += 1
                    break
                j += 1
            i += 1


def _validate_xxd(args: list[Word], loop_vars: dict[str, list[str]]) -> None:
    for combo in _expand_argv(args, loop_vars):
        for a in combo:
            if a.val is None and not a.safe_dynamic:
                raise _Deny(
                    "xxd 参数含未解析变量/命令替换（未加引号会分词注入输出文件参数）；请写明确路径或字面量"
                )
        pos: list[_Arg] = []
        i = 0
        end_opts = False
        value_short = set("cglnosR")
        value_long = {"--cols", "--groupsize", "--len", "--seek", "--offset", "--name"}
        while i < len(combo):
            a = combo[i]
            if a.val is None:
                if end_opts or (a.prefix and not a.prefix.startswith("-")):
                    pos.append(a)
                    i += 1
                    continue
                raise _Deny("xxd 参数含未解析变量/命令替换，无法确认是否给了输出文件")
            v = a.val
            if end_opts or not v.startswith("-") or v == "-":
                pos.append(a)
                i += 1
                continue
            if v == "--":
                end_opts = True
                i += 1
                continue
            if v.startswith("--"):
                name, eq, _ = v.partition("=")
                if name in value_long and not eq:
                    i += 2
                    continue
                i += 1
                continue
            chars = v[1:]
            j = 0
            while j < len(chars):
                ch = chars[j]
                if ch in value_short:
                    if j + 1 == len(chars):
                        i += 1
                    break
                j += 1
            i += 1
        if len(pos) >= 2:
            raise _Deny("xxd 的第二个位置参数是输出文件，只读阶段禁止；请只给它输入文件")


def _validate_rg(args: list[Word], loop_vars: dict[str, list[str]]) -> None:
    for combo in _expand_argv(args, loop_vars):
        for a in combo:
            if a.val is None:
                if not a.safe_dynamic:
                    raise _Deny(
                        "rg 参数含未解析变量/命令替换（未加引号会分词注入 --pre 执行选项）；请写明确的模式/路径"
                    )
                if a.prefix and not a.prefix.startswith("-"):
                    continue
                raise _Deny(
                    "rg 参数含未解析变量/命令替换，可能被当作 --pre 执行选项；请写明确的模式/路径"
                )
            v = a.val
            if v in ("--pre", "--pre-glob", "--hostname-bin") or v.startswith(
                ("--pre=", "--pre-glob=", "--hostname-bin=")
            ):
                raise _Deny(
                    f"rg {v} 会执行外部程序，只读阶段禁止；请改用 rg 内置检索"
                )


def _validate_date(args: list[Word], loop_vars: dict[str, list[str]]) -> None:
    for combo in _expand_argv(args, loop_vars):
        for a in combo:
            if a.val is None and not a.safe_dynamic:
                raise _Deny(
                    "date 参数含未解析变量/命令替换（未加引号会分词注入 -s 等选项）；请写明确参数或字面量"
                )
        i = 0
        end_opts = False
        while i < len(combo):
            a = combo[i]
            if a.val is None:
                if end_opts or (a.prefix and not a.prefix.startswith("-")):
                    i += 1
                    continue
                raise _Deny(
                    "date 参数含未解析变量/命令替换，可能被当作 -s 设置时间选项"
                )
            v = a.val
            if end_opts or not v.startswith("-") or v == "-":
                i += 1
                continue
            if v == "--":
                end_opts = True
                i += 1
                continue
            if v.startswith("--"):
                name, eq, _ = v.partition("=")
                if name == "--set":
                    raise _Deny("date --set/-s 会修改系统时间，只读阶段禁止")
                if name in ("--date", "--file", "--reference") and not eq:
                    i += 2
                    continue
                i += 1
                continue
            chars = v[1:]
            j = 0
            while j < len(chars):
                ch = chars[j]
                if ch == "s":
                    raise _Deny("date -s/--set 会修改系统时间，只读阶段禁止")
                if ch in "dfr":
                    if j + 1 == len(chars):
                        i += 1
                    break
                if ch == "I":
                    # -I 可选格式后缀（如 -Iseconds），剩余字符是格式不是选项
                    break
                j += 1
            i += 1


# ---------- git ----------


_GIT_SUBCOMMANDS = frozenset(
    {
        "status",
        "log",
        "show",
        "diff",
        "blame",
        "rev-parse",
        "ls-files",
        "ls-tree",
        "rev-list",
        "describe",
        "merge-base",
        "name-rev",
        "for-each-ref",
        "show-ref",
        "shortlog",
        "diff-tree",
        "cat-file",
        "branch",
        "tag",
        "reflog",
        "config",
        "worktree",
        "submodule",
        "stash",
        "remote",
        "grep",
    }
)

_GIT_WRITE_SUBCOMMANDS = {
    "commit": "提交改动",
    "push": "推送提交",
    "pull": "拉取并合并",
    "fetch": "更新远端引用",
    "checkout": "切换分支/恢复文件",
    "switch": "切换分支",
    "reset": "重置工作区/索引",
    "clean": "删除未跟踪文件",
    "apply": "应用补丁修改文件",
    "am": "应用邮件补丁",
    "merge": "合并分支",
    "rebase": "变基改写历史",
    "cherry-pick": "摘取提交改写工作区",
    "revert": "回退提交",
    "add": "暂存改动",
    "rm": "删除跟踪文件",
    "mv": "移动跟踪文件",
    "restore": "恢复工作区文件",
    "init": "初始化仓库",
    "clone": "克隆仓库写文件",
    "gc": "清理/改写仓库对象",
    "prune": "清理仓库对象",
    "notes": "读写 notes",
    "replace": "替换对象引用",
    "update-ref": "修改引用",
    "update-index": "修改索引",
    "filter-branch": "改写历史",
    "bisect": "改变 bisect 状态",
}


def _git_arg_is_write_option(v: str) -> bool:
    if v.startswith("--output"):
        return True
    if v == "-o" or (v.startswith("-o") and not v.startswith("--")):
        return True
    if v == "--open-files-in-pager" or v.startswith("--open-files-in-pager="):
        return True
    if v == "-O" or (v.startswith("-O") and not v.startswith("--")):
        return True
    if v in ("--textconv", "--filters", "--ext-diff"):
        return True
    return False


def _git_check_common_args(combo: list[_Arg]) -> None:
    for a in combo:
        if a.val is None:
            # 未加引号的变量/命令替换会分词：即使字面量前缀不是 -，替换输出里的空格
            # 也能拆出 --output 等写选项（HEAD:$(printf 'a --output=/tmp/x')）；只放行 safe_dynamic
            if not a.safe_dynamic:
                raise _Deny(
                    "git 参数含未解析变量/命令替换（未加引号会分词注入 --output 等写选项）；"
                    "请写字面量，或用 git merge-base/rev-parse 等只读子命令替换"
                )
            if _git_arg_is_write_option(a.prefix):
                raise _Deny(
                    f"git 选项 {a.prefix}... 可写文件或执行外部程序，只读阶段禁止；请输出到 stdout"
                )
            continue
        v = a.val
        if _git_arg_is_write_option(v):
            raise _Deny(
                f"git 参数 {v} 可写文件或执行外部程序，只读阶段禁止；"
                "请改用 git 默认输出到 stdout 的只读形式"
            )


def _git_grep_check(args: list[_Arg]) -> None:
    """git grep 的 -O/--open-files-in-pager 可执行任意命令；组合短选项如 -nO 也要拦。"""
    i = 0
    end_opts = False
    value_short = set("efABCm")  # 这些短选项带参数，紧跟的剩余字符是参数不是选项
    while i < len(args):
        a = args[i]
        if a.val is None:
            if not a.safe_dynamic or a.prefix.startswith("-"):
                raise _Deny("git grep 参数含未解析变量/命令替换（可能拆分/注入选项），无法确认是否只读")
            i += 1
            continue
        v = a.val
        if end_opts or not v.startswith("-") or v == "-":
            i += 1
            continue
        if v == "--":
            end_opts = True
            i += 1
            continue
        if v.startswith("--"):
            if v in ("--textconv", "--filters", "--open-files-in-pager") or v.startswith(
                "--open-files-in-pager="
            ):
                raise _Deny("git grep 的 --open-files-in-pager/--textconv/--filters 会执行外部程序，只读阶段禁止")
            i += 1
            continue
        chars = v[1:]
        j = 0
        while j < len(chars):
            ch = chars[j]
            if ch in "Oo":
                raise _Deny(
                    "git grep -O/--open-files-in-pager 会执行任意命令（-o 写选项也不放行），只读阶段禁止"
                )
            if ch in value_short:
                if j + 1 == len(chars):
                    i += 1  # 跳过该选项的参数
                break
            j += 1
        i += 1


def _validate_git(args: list[Word], loop_vars: dict[str, list[str]]) -> None:
    combos = _expand_argv(args, loop_vars)
    for combo in combos:
        i = 0
        while i < len(combo):
            a = combo[i]
            if a.val is None:
                raise _Deny(
                    "git 全局参数不能使用变量/命令替换；只读阶段仅允许 git -C <目录> [--no-pager] <只读子命令>"
                )
            v = a.val
            if v == "-C":
                if i + 1 >= len(combo):
                    raise _Deny("git -C 缺少目录参数")
                target = combo[i + 1]
                if target.val is None:
                    if not target.safe_dynamic or target.prefix.startswith("-"):
                        raise _Deny(
                            "git -C 目录参数不能含未解析变量/命令替换（未加引号会分词注入 -c 等全局选项）；"
                            "请写字面量目录，或用 git merge-base/rev-parse 等只读子命令替换"
                        )
                elif target.val.startswith("-"):
                    raise _Deny(
                        f"git -C 目录参数不能以 - 开头（{target.val}）；请写明确目录路径"
                    )
                i += 2
                continue
            if v == "--no-pager":
                i += 1
                continue
            if v == "--version":
                if len(combo) == 1:
                    return
                raise _Deny("git --version 不能与其它参数混用")
            if v.startswith("-"):
                raise _Deny(
                    f"git 全局参数 {v} 不在只读允许范围（拒绝 -c/--config-env/--exec-path/-p/--paginate 等）；"
                    "跨仓用 git -C <目录>，禁用分页用 --no-pager"
                )
            break
        if i >= len(combo):
            raise _Deny("git 必须带一个只读子命令（如 status/log/show/diff/grep）")
        sub = combo[i].val
        if sub is None or (combo[i].prefix and combo[i].prefix.startswith("-")):
            raise _Deny("git 子命令不能使用变量/命令替换或未知选项")
        if sub not in _GIT_SUBCOMMANDS:
            hint = _GIT_WRITE_SUBCOMMANDS.get(sub)
            if hint:
                raise _Deny(
                    f"只读阶段禁止 git {sub}（{hint}）；请只读调研，写操作交给开发任务"
                )
            raise _Deny(f"只读阶段不允许 git 子命令 `{sub}`；请使用只读子命令（log/show/diff/status/grep 等）")
        rest = combo[i + 1 :]
        _git_check_common_args(rest)
        if sub == "cat-file":
            _git_cat_file(rest)
        elif sub == "branch":
            _git_branch(rest)
        elif sub == "tag":
            _git_tag(rest)
        elif sub == "reflog":
            _git_reflog(rest)
        elif sub == "config":
            _git_config(rest)
        elif sub == "worktree":
            _git_worktree(rest)
        elif sub == "submodule":
            _git_submodule(rest)
        elif sub == "stash":
            _git_stash(rest)
        elif sub == "remote":
            _git_remote(rest)
        elif sub == "grep":
            _git_grep_check(rest)
        # 其它只读子命令（log/show/diff/...）通用参数已校验


def _git_cat_file(args: list[_Arg]) -> None:
    ok_flags = {"-t", "-s", "-p"}
    got = False
    for a in args:
        if a.val is None:
            if not a.safe_dynamic:
                raise _Deny("git cat-file 参数含未解析变量/命令替换（未加引号会分词注入选项），无法确认是否只读")
            continue
        v = a.val
        if v == "--":
            continue
        if v.startswith("-"):
            if v not in ok_flags:
                raise _Deny(
                    f"git cat-file 选项 {v} 不在只读允许范围（只允许 -t/-s/-p，拒绝 --textconv/--filters/--batch）"
                )
            got = True
    if not got:
        raise _Deny("git cat-file 只允许 -t/-s/-p 只读查询")


def _git_branch(args: list[_Arg]) -> None:
    filter_mode = False
    i = 0
    end_opts = False
    while i < len(args):
        a = args[i]
        if a.val is None:
            if not a.safe_dynamic:
                raise _Deny("git branch 参数含未解析变量/命令替换（未加引号会分词注入选项），无法确认是否只读")
            if end_opts or (a.prefix and not a.prefix.startswith("-")):
                if not filter_mode:
                    raise _Deny("git branch 的参数含未解析变量，无法确认是列表过滤还是创建/删除分支")
                i += 1
                continue
            raise _Deny("git branch 参数含未解析变量/命令替换，无法确认是否只读")
        v = a.val
        if end_opts or not v.startswith("-") or v == "-":
            if not filter_mode:
                raise _Deny(
                    f"git branch {v} 可能创建/修改分支；只读请用 branch -a/-r/-l/--contains/--merged/--points-at"
                )
            i += 1
            continue
        if v == "--":
            end_opts = True
            i += 1
            continue
        if v.startswith("--"):
            name, eq, _ = v.partition("=")
            if name in ("--all", "--remotes", "--verbose", "--show-current", "--no-color", "--color"):
                i += 1
                continue
            if name.startswith("--color") or name.startswith("--column") or name == "--no-column":
                i += 1
                continue
            if name in ("--list",):
                filter_mode = True
                if name == "--list" and eq:
                    filter_mode = True
                i += 1
                continue
            if name in ("--contains", "--no-contains", "--merged", "--no-merged", "--points-at"):
                filter_mode = True
                if not eq:
                    if i + 1 < len(args):
                        nxt = args[i + 1]
                        if nxt.val is None:
                            raise _Deny(
                                "git branch 过滤参数不能使用变量/命令替换，请写字面量"
                            )
                        if not nxt.val.startswith("-"):
                            i += 2
                            continue
                i += 1
                continue
            if name in ("--sort", "--format"):
                if not eq:
                    if i + 1 < len(args):
                        nxt = args[i + 1]
                        if nxt.val is None:
                            raise _Deny("git branch 选项值请使用字面量")
                        if not nxt.val.startswith("-") or name in ("--sort", "--format"):
                            # --sort/--format 的值允许以 - 开头（如 -committerdate）
                            i += 2
                            continue
                i += 1
                continue
            if name in ("--quiet",):
                i += 1
                continue
            if name in (
                "--delete",
                "--move",
                "--copy",
                "--force",
                "--set-upstream-to",
                "--unset-upstream",
                "--edit-description",
                "--track",
                "--no-track",
                "--create-reflog",
                "--recurse-submodules",
            ) or name.startswith("--set-upstream-to"):
                raise _Deny(f"git branch {name} 会修改分支；只读阶段禁止")
            raise _Deny(f"git branch 选项 {v} 不在只读允许范围")
        # 短选项簇
        chars = v[1:]
        for ch in chars:
            if ch in "arvlq":
                if ch == "l":
                    filter_mode = True
            else:
                raise _Deny(
                    f"git branch -{ch} 会修改分支或不在只读范围（只允许 -a/-r/-v/-l/-q）；"
                    "创建/删除/重命名分支交给开发任务"
                )
        i += 1


def _git_tag(args: list[_Arg]) -> None:
    filter_mode = False
    i = 0
    end_opts = False
    while i < len(args):
        a = args[i]
        if a.val is None:
            if not a.safe_dynamic:
                raise _Deny("git tag 参数含未解析变量/命令替换（未加引号会分词注入选项），无法确认是否只读")
            if end_opts or (a.prefix and not a.prefix.startswith("-")):
                if not filter_mode:
                    raise _Deny("git tag 参数含未解析变量，无法确认是列表过滤还是创建/删除标签")
                i += 1
                continue
            raise _Deny("git tag 参数含未解析变量/命令替换，无法确认是否只读")
        v = a.val
        if end_opts or not v.startswith("-") or v == "-":
            if not filter_mode:
                raise _Deny(
                    f"git tag {v} 会创建标签；只读请用 tag -l/--list/--contains/--points-at/--merged"
                )
            i += 1
            continue
        if v == "--":
            end_opts = True
            i += 1
            continue
        if v.startswith("--"):
            name, eq, _ = v.partition("=")
            if name in ("--list",):
                filter_mode = True
                i += 1
                continue
            if name in (
                "--contains",
                "--no-contains",
                "--points-at",
                "--merged",
                "--no-merged",
            ):
                filter_mode = True
                if not eq:
                    if i + 1 < len(args):
                        nxt = args[i + 1]
                        if nxt.val is None:
                            raise _Deny("git tag 过滤参数不能使用变量/命令替换，请写字面量")
                        if not nxt.val.startswith("-"):
                            i += 2
                            continue
                i += 1
                continue
            if name in ("--sort", "--format"):
                if not eq:
                    if i + 1 < len(args):
                        nxt = args[i + 1]
                        if nxt.val is None:
                            raise _Deny("git tag 选项值请使用字面量")
                        i += 2
                        continue
                i += 1
                continue
            if name in ("--no-color", "--color") or name.startswith("--color") or name.startswith("--column") or name == "--no-column":
                i += 1
                continue
            raise _Deny(f"git tag 选项 {v} 不在只读允许范围（拒绝 -a/-s/-d/--delete/-f 等写标签选项）")
        chars = v[1:]
        j = 0
        while j < len(chars):
            ch = chars[j]
            if ch == "l":
                filter_mode = True
                j += 1
            elif ch == "n":
                # -n 或 -n<num>
                if j + 1 == len(chars) and i + 1 < len(args) and args[i + 1].val and args[i + 1].val.isdigit():
                    i += 1
                break
            else:
                raise _Deny(
                    f"git tag -{ch} 会写标签或不在只读范围（只允许 -l/-n）；写标签交给开发任务"
                )
        i += 1


def _git_reflog(args: list[_Arg]) -> None:
    # 展示形式：reflog [show] [display opts] [ref]；禁止 expire/delete/drop
    first_non_opt: str | None = None
    for a in args:
        if a.val is None:
            if not a.safe_dynamic:
                raise _Deny("git reflog 参数含未解析变量/命令替换（未加引号会分词注入选项），无法确认是否只读")
            if a.prefix and not a.prefix.startswith("-"):
                continue
            raise _Deny("git reflog 参数含未解析变量/命令替换，无法确认是否只读")
        v = a.val
        if not v.startswith("-"):
            if first_non_opt is None:
                first_non_opt = v
                if v in ("expire", "delete", "drop"):
                    raise _Deny(f"git reflog {v} 会修改/清理 reflog，只读阶段禁止")
            continue
        if _git_arg_is_write_option(v):
            raise _Deny(f"git reflog {v} 不允许")


def _git_config(args: list[_Arg]) -> None:
    mode_on = False
    mode_vals = 0
    i = 0
    while i < len(args):
        a = args[i]
        if a.val is None:
            if not a.safe_dynamic:
                raise _Deny("git config 参数含未解析变量/命令替换（未加引号会分词注入选项），无法确认是只读查询")
            if a.prefix and not a.prefix.startswith("-"):
                i += 1
                continue
            raise _Deny("git config 参数含未解析变量/命令替换，无法确认是只读查询")
        v = a.val
        if v.startswith("-"):
            if v in ("--global", "--local", "--system", "--worktree"):
                i += 1
                continue
            if v in ("--list", "-l"):
                mode_on = True
                mode_vals += 1
                i += 1
                continue
            if v == "--get" or v == "--get-all":
                mode_on = True
                mode_vals += 1
                if i + 1 >= len(args):
                    raise _Deny(f"git config {v} 缺少 key")
                i += 2
                continue
            if v.startswith("--get=") or v.startswith("--get-all="):
                mode_on = True
                mode_vals += 1
                i += 1
                continue
            raise _Deny(
                f"git config {v} 不在只读允许范围（只允许 --get/--get-all/--list；写配置交给开发任务）"
            )
        else:
            i += 1
    if not mode_on or mode_vals != 1:
        raise _Deny(
            "git config 只允许只读查询：--get <key> / --get-all <key> / --list（拒绝无模式的设置写法）"
        )


def _git_worktree(args: list[_Arg]) -> None:
    if not args:
        raise _Deny("git worktree 需要 list 子命令")
    first = args[0]
    if first.val != "list":
        raise _Deny("git worktree 只允许 list；add/remove/prune/move 等会写工作区")
    # list 后的参数仅展示选项（-v/--porcelain），不会写；通用写选项已查
    for a in args[1:]:
        if a.val is None:
            if not a.safe_dynamic or not a.prefix or a.prefix.startswith("-"):
                raise _Deny("git worktree list 参数含未解析变量/命令替换（未加引号会分词注入选项）")


def _git_submodule(args: list[_Arg]) -> None:
    if not args or args[0].val != "status":
        raise _Deny("git submodule 只允许 status；update/init/add/foreach 等会写或执行命令")


def _git_stash(args: list[_Arg]) -> None:
    if not args or args[0].val != "list":
        raise _Deny("git stash 只允许 list；push/pop/apply/drop/clear 等会修改工作区")


def _git_remote(args: list[_Arg]) -> None:
    if not args:
        return
    first = args[0]
    if first.val is None:
        raise _Deny("git remote 参数含未解析变量/命令替换，无法确认是否只读")
    v = first.val
    if v in ("-v", "--verbose"):
        return
    if v in ("show", "get-url"):
        return
    if v in ("add", "remove", "rm", "rename", "set-url", "set-head", "set-branches", "prune", "update"):
        raise _Deny(f"git remote {v} 会修改远程配置；只读阶段只允许 remote / remote -v / show / get-url")
    raise _Deny("git remote 只允许列出/查询：remote、remote -v、remote show <name>、remote get-url <name>")


# ---------- curl ----------


_CURL_ALLOWED_METHODS = {"GET", "POST", "HEAD"}


def _curl_url_ok(url: str, prefixes: tuple[str, ...]) -> bool:
    if not prefixes:
        return False
    return any(url.startswith(p) for p in prefixes)


def _validate_curl(args: list[Word], prefixes: tuple[str, ...], loop_vars: dict[str, list[str]]) -> None:
    for combo in _expand_argv(args, loop_vars):
        urls: list[str] = []
        method = "GET"
        i = 0
        end_opts = False
        while i < len(combo):
            a = combo[i]
            if a.val is None:
                raise _Deny(
                    "curl 参数不能含未解析变量/命令替换（无法校验 URL 与 -o/@file 选项）；请写明确字面量"
                )
            v = a.val
            if not end_opts and v == "--":
                end_opts = True
                i += 1
                continue
            if end_opts or not v.startswith("-") or v == "-":
                urls.append(v)
                i += 1
                continue
            if v.startswith("--"):
                name, eq, val = v.partition("=")

                def _take() -> tuple[str, int]:
                    nonlocal i
                    if eq:
                        return val, i + 1
                    if i + 1 >= len(combo) or combo[i + 1].val is None:
                        raise _Deny(f"curl {name} 需要一个字面量参数")
                    return combo[i + 1].val or "", i + 2

                if name in (
                    "--output",
                    "--output-dir",
                    "--remote-name",
                    "--remote-name-all",
                    "--upload-file",
                    "--config",
                    "--dump-header",
                    "--cookie-jar",
                    "--trace",
                    "--trace-ascii",
                    "--trace-config",
                    "--stderr",
                    "--libcurl",
                    "--form",
                    "--form-string",
                    "--netrc-file",
                    "--cacert",
                    "--cert",
                    "--key",
                ):
                    raise _Deny(
                        f"curl {name} 会写文件/读本地文件/执行额外行为，只读阶段禁止；"
                        "AM 检索请只做只读 HTTP 请求，不要落盘或读本地文件"
                    )
                if name in ("--data", "--data-binary", "--data-urlencode", "--data-raw", "--json"):
                    data, ni = _take()
                    if data.startswith("@"):
                        raise _Deny(f"curl {name} @文件 会读取本地文件并外发，只读阶段禁止")
                    if name != "--data-raw" and "@" in data and data.startswith("@"):
                        raise _Deny(f"curl {name} @文件 只读阶段禁止")
                    i = ni
                    continue
                if name == "--url":
                    u, ni = _take()
                    urls.append(u)
                    i = ni
                    continue
                if name == "--request":
                    m, ni = _take()
                    method = m.upper()
                    if method not in _CURL_ALLOWED_METHODS:
                        raise _Deny(f"curl 只允许 GET/POST/HEAD，禁止方法 {m}")
                    i = ni
                    continue
                if name in (
                    "--header",
                    "--user-agent",
                    "--user",
                    "--max-time",
                    "--connect-timeout",
                    "--retry",
                    "--retry-delay",
                    "--write-out",
                ):
                    val0, ni = _take()
                    if name in ("--header", "--write-out") and val0.startswith("@"):
                        raise _Deny(f"curl {name} @文件 会读取本地文件，只读阶段禁止")
                    i = ni
                    continue
                if name in (
                    "--silent",
                    "--show-error",
                    "--get",
                    "--location",
                    "--include",
                    "--head",
                    "--verbose",
                    "--no-buffer",
                    "--compressed",
                    "--fail",
                    "--fail-with-body",
                    "--globoff",
                    "--http1.1",
                    "--http2",
                    "--disable",
                ):
                    i += 1
                    continue
                raise _Deny(f"curl 选项 {v} 不在只读允许范围；请只使用 AM 检索的标准 GET/POST 参数")
            # 短选项簇
            chars = v[1:]
            if not chars:
                raise _Deny("curl 选项无法解析")
            j = 0
            forbidden = set("oOTKDcbeEFJ nCtnxz".replace(" ", ""))
            bools = set("sSGLiIvNfgkq4#")
            val_short = set("XHdmAuw")
            while j < len(chars):
                ch = chars[j]
                if ch in forbidden:
                    raise _Deny(
                        f"curl -{ch} 会写文件/读本地文件/执行额外行为，只读阶段禁止；请只做只读 HTTP 请求"
                    )
                if ch in bools:
                    j += 1
                    continue
                if ch in val_short:
                    if j + 1 < len(chars):
                        val = chars[j + 1 :]
                        j = len(chars)
                    else:
                        if i + 1 >= len(combo) or combo[i + 1].val is None:
                            raise _Deny(f"curl -{ch} 需要一个字面量参数")
                        val = combo[i + 1].val or ""
                        i += 1
                        j = len(chars)
                    if ch == "X":
                        method = val.upper()
                        if method not in _CURL_ALLOWED_METHODS:
                            raise _Deny(f"curl 只允许 GET/POST/HEAD，禁止方法 {val}")
                    elif ch == "d":
                        if val.startswith("@"):
                            raise _Deny("curl -d @文件 会读取本地文件并外发，只读阶段禁止")
                    elif ch in ("H", "w"):
                        if val.startswith("@"):
                            raise _Deny(f"curl -{ch} @文件 会读取本地文件，只读阶段禁止")
                    continue
                raise _Deny(f"curl 选项 -{ch} 不在只读允许范围；只允许 AM 检索的只读参数")
            i += 1
        if not urls:
            raise _Deny("curl 缺少 URL；只允许访问 AM 的 memory-bridge/skill-bridge/知识服务 /v3/tools")
        for u in urls:
            if not _curl_url_ok(u, prefixes):
                raise _Deny(
                    f"curl URL {u} 不在只读允许范围；只允许 AM 的 memory-bridge/skill-bridge 与知识服务 /v3/tools 前缀"
                )


# ---------- 对外入口 ----------


def evaluate(command: str, *, curl_prefixes: tuple[str, ...] | list[str] = ()) -> tuple[str, str]:
    """判定一条 Bash 命令；返回 (allow|deny, 中文原因/改写建议)。任何异常均 fail-closed。"""
    if not isinstance(command, str) or not command.strip():
        return DENY, "空命令无法确认只读意图，已拒绝"
    try:
        _validate_script(command, tuple(curl_prefixes), 0, {})
        return ALLOW, "只读命令通过只读策略校验"
    except _Deny as exc:
        return DENY, exc.reason
    except Exception:  # noqa: BLE001 - 解析/校验异常绝不能放行
        return DENY, "只读权限校验脚本异常，已拒绝执行；请改用只读命令或 Read/Grep"


def _curl_prefixes_from_env() -> tuple[str, ...]:
    raw = os.environ.get("VEGA_READONLY_CURL_PREFIXES", "")
    return tuple(p.strip() for p in raw.split("\n") if p.strip())


def _print_hook(decision: str, reason: str) -> None:
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": decision,
                    "permissionDecisionReason": reason,
                }
            },
            ensure_ascii=False,
        )
    )


def hook_main() -> int:
    """PreToolUse hook 入口：stdin JSON → 输出 allow/deny JSON。

    未激活（VEGA_READONLY_ACTIVE != 1）时静默退出，保持只读/开发阶段各用各的规则；
    激活后任何异常都输出 deny，绝不因脚本错误放行。
    """
    if os.environ.get("VEGA_READONLY_ACTIVE") != "1":
        return 0
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            _print_hook(DENY, "只读权限校验：hook 输入为空，已拒绝")
            return 0
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("payload not object")
        tool = payload.get("tool_name") or payload.get("toolName")
        if tool != "Bash":
            if tool is None:
                _print_hook(DENY, "只读权限校验：hook 输入缺少 tool_name，已拒绝")
            return 0
        tool_input = payload.get("tool_input") or payload.get("toolInput") or {}
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if not isinstance(command, str):
            _print_hook(DENY, "只读权限校验：Bash 工具缺少 command 参数，已拒绝")
            return 0
        decision, reason = evaluate(command, curl_prefixes=_curl_prefixes_from_env())
        _print_hook(decision, reason)
    except Exception:  # noqa: BLE001 - hook 自身异常也必须 fail-closed
        _print_hook(DENY, "只读权限校验脚本异常，已拒绝执行；请改用只读命令或 Read/Grep")
    return 0


if __name__ == "__main__":
    raise SystemExit(hook_main())
