"""只读阶段 Bash 策略（readonly_guard）表驱动单测 + PreToolUse hook 包装脚本。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from vega.readonly_guard import evaluate

AM = "http://am.test:8096"
KN = "http://kn.test:8424"
PREFIXES = (
    f"{AM}/memory-bridge/",
    f"{AM}/skill-bridge/",
    f"{KN}/v3/tools/",
)


# 线上 246 近 3 天 plan_event 的全部报错命令 + 常用只读形态
ALLOWED = [
    # req33：for 循环 + git show（变量只作为参数）
    'for f in a.yml b.yml; do echo "=== $f"; git -C /root/vega-workspace/app-1 show HEAD:$f; done',
    "for f in alpha beta; do echo \"item:$f\"; done",
    "for f in a b; do git -C /repo diff --stat HEAD:$f; done",
    "for f in a b; do find . -name \"$f\" -type f; done",
    "for f in 'a' c; do cat \"$f\"; done",
    # req33：git grep | head、git grep -A
    "git -C /root/vega-workspace/app-1 grep -n -E 'report|导出' HEAD -- '*.yml' '*.yaml' | head -80",
    "git -C /root/vega-workspace/app-1 grep -n -A 120 'getReportFields' HEAD -- src",
    "git -C /root/vega-workspace/app-1 grep -n -e getReportFields HEAD -- src",
    # req33：show + echo 拼接
    "git -C /root/vega-workspace/app-1 show nightly_test:vitest.config.ts; echo '===vite==='; git -C /root/vega-workspace/app-1 show nightly_test:vite.config.ts",
    # EGM 评审：cd 后跑 git / ls
    "cd /root/vega-runner/worktrees/egm-review-61-300 && git log --oneline -1 && ls src/views/erp/report",
    # EGM 评审：$(...) 子命令
    "git diff --stat $(git merge-base HEAD origin/main)..origin/main | tail -40",
    "git diff --stat $(git merge-base HEAD x)..x | tail -40",
    "git log --oneline $(git rev-parse --short HEAD)",
    # EGM 评审：带 --date 的 reflog
    "git -C /root/vega-workspace/app-1 reflog --date=iso | head -20",
    # EGM 评审：cwd 外路径读
    "ls -d /root/.m2/repository 2>/dev/null; ls /root/vega-workspace/app-1",
    # EGM 评审：tag --sort / diff-tree / rev-list
    "git -C /root/vega-workspace/app-1 tag -l --sort=-creatordate | head -20",
    "git -C /root/vega-workspace/app-1 diff-tree -r --name-only HEAD",
    "git -C /root/vega-workspace/app-1 rev-list --count HEAD",
    # 文档解析（stdout、无重定向）
    "python -m vega.office_read docx /tmp/需求.docx | head -40",
    "python3 -m vega.office_read pdf '/tmp/a b.pdf' | wc -l",
    "python -m vega.office_read xlsx /tmp/x.xlsx",
    # 重定向白名单：/dev/null 与 fd 复制
    "ls /root/.m2 2>/dev/null",
    "echo foo > /dev/null",
    "echo foo >> /dev/null 2>&1",
    "wc -l <<< \"a b\" && cat < /dev/null",
    # 基础只读 + 参数 guard 正常形态
    "find . -name '*.py' -type f | head",
    "find . -executable -type f",
    "sed -n '1,20p' file.txt",
    "sed -n '/foo/p' file.txt | head",
    "sed -n 's/old/new/gp' file.txt",
    "sed -n 's#a#b#p' file.txt",
    "sed -n '1,5{/x/d;p}' file.txt",
    "sort -rn file | uniq -c | head",
    "sort --parallel=2 -k1,2 file",
    "uniq --count -f 1 file",
    "tree -L 2 .",
    "xxd -l 16 file",
    "xxd -p file",
    "rg -n 'TODO' src | head",
    "date -Iseconds",
    "date -d 'yesterday' +%F",
    "git branch -a --no-color",
    "git branch -r -v",
    "git branch -l 'feature/*'",
    "git branch --contains HEAD",
    "git branch --merged origin/main",
    "git branch --points-at HEAD",
    "git tag",
    "git tag -l",
    "git tag --contains HEAD",
    "git reflog",
    "git reflog show --date=iso",
    "git worktree list --porcelain",
    "git submodule status",
    "git stash list",
    "git config --get core.pager",
    "git config --get-all remote.origin.fetch",
    "git config --global --list",
    "git remote",
    "git remote -v",
    "git remote show origin",
    "git remote get-url origin",
    "git cat-file -t HEAD",
    "git cat-file -p HEAD:README.md",
    "git status && git diff --stat && git log --oneline -5",
    "test -f file && echo yes",
    "[ -d src ] && echo yes",
    "pwd && true && false",
    "echo a | grep b | head -1",
    "cat < file",
    "jq -r '.a' x.json",
    "printf '%s\\n' a b",
    "cd /tmp",
    "cd /tmp && git log --oneline -1",
    # git -C 与 --no-pager
    "git -C /repo --no-pager log --oneline -5",
    # curl 仅 AM 三个前缀
    f"curl -s -X POST {AM}/memory-bridge/tools -H 'Content-Type: application/json' -d '{{\"a\":1}}'",
    f"curl -sS {AM}/skill-bridge/list?scope=all",
    f"curl -s --request POST --data-raw '{{\"q\":\"x\"}}' {KN}/v3/tools/search",
    "for u in http://am.test:8096/memory-bridge/a http://am.test:8096/memory-bridge/b; do curl -s $u; done",
    # 安全动态参数（safe_dynamic 输出形状可控）与 echo 的 printf 替换
    "git show HEAD:$(git merge-base HEAD x)",
    "git cat-file -p $(git merge-base HEAD x)",
    "git -C $(pwd) log --oneline -1",
    "echo $(printf -- --output=/tmp/x)",
]

# 线上报错 #4（写 /tmp 重定向被拒，提示模型直接用 stdout）+ 全部写/逃逸手段
DENIED = [
    # req33 文档解析带临时文件重定向
    "python -m vega.office_read docx /tmp/需求.docx > /tmp/prd.txt 2>&1; wc -l /tmp/prd.txt; head -20 /tmp/prd.txt",
    # 写命令与输出重定向
    "rm -rf /tmp/x",
    "mv a b",
    "cp a b",
    "mkdir /tmp/x",
    "touch /tmp/x",
    "chmod +x a",
    "ln -s a b",
    "tee /tmp/out",
    "truncate -s 0 f",
    "dd if=/dev/zero of=/tmp/x",
    "tar -czf /tmp/a.tar.gz .",
    "unzip a.zip",
    "echo x > file",
    "echo x >> file",
    "echo x >| file",
    "echo x &> file",
    "echo x &>> file",
    "echo x >& file",
    "echo x 2>&1 > /tmp/a",
    "for f in a b; do echo $f > /tmp/out; done",
    "cat f > /tmp/out",
    "cat <<EOF\nhi\nEOF",
    "echo hi | tee /tmp/out",
    # 任意代码执行 / 解释器
    "python -c 'import os; os.system(\"id\")'",
    "python3 -c 'print(1)'",
    "python script.py",
    "python3 -m json.tool x",
    "node -e 'console.log(1)'",
    "ruby -e 'puts 1'",
    "perl -e 'system(\"id\")'",
    "awk '{system(\"id\")}' f",
    "env FOO=bar ls",
    "eval 'rm x'",
    "source ./x.sh",
    ". ./x.sh",
    "exec ls",
    "xargs rm",
    "find . -exec rm {} \\;",
    "find . -execdir sh -c id \\;",
    "find . -ok rm {} \\;",
    "find . -okdir rm {} \\;",
    "find . -delete",
    "find . -fprint /tmp/x",
    "find . -fprint0 /tmp/x",
    "find . -fprintf /tmp/x '%p'",
    "find . -fls /tmp/x",
    "for x in -exec; do find . $x rm {} \\;; done",
    # sed 逃逸
    "sed -i 's/a/b/' f",
    "sed -ni '1p' f",
    "sed -f script.sed f",
    "sed -n '1e id' f",
    "sed -n '/x/e' f",
    "sed -n 'e id' f",
    "sed -n 'w out' f",
    "sed -n 's/a/b/e' f",
    "sed -n 's/a/b/w out' f",
    "sed -n 's/a/b/gw out' f",
    "sed -n 's/a/b/' -i f",
    "for x in -i; do sed $x 's/a/b/' f; done",
    # git 写命令 / 执行型参数
    "git commit -m x",
    "git push origin main",
    "git pull",
    "git fetch",
    "git checkout main",
    "git switch main",
    "git reset --hard",
    "git clean -fd",
    "git apply x.patch",
    "git stash push -m x",
    "git stash",
    "git stash pop",
    "git stash drop",
    "git branch -d foo",
    "git branch -D foo",
    "git branch -m old new",
    "git branch -f foo HEAD",
    "git branch -u origin/main",
    "git branch --delete foo",
    "git branch --set-upstream-to=origin/main",
    "git branch new-branch",
    "git branch --sort=-committerdate new-branch",
    "git branch --contains --delete foo",
    "git tag -d v1",
    "git tag -a v1 -m x",
    "git tag -f v1",
    "git tag v1",
    "git tag --sort=-creatordate v1",
    "git worktree add /tmp/wt main",
    "git worktree remove /tmp/wt",
    "git worktree prune",
    "git submodule update --init",
    "git submodule foreach 'rm -rf /'",
    "git remote add origin https://example.com/r.git",
    "git remote set-url origin https://example.com/r.git",
    "git remote remove origin",
    "git config user.name x",
    "git config --set user.name x",
    "git config --unset user.name",
    "git reflog expire --all",
    "git reflog delete HEAD@{0}",
    "git reflog drop HEAD@{0}",
    # git 全局选项逃逸
    "git -c alias.x=!sh x",
    "git --exec-path=/tmp log",
    "git --config-env=foo.bar=BAZ log",
    "git -p log",
    "git --paginate log",
    # git grep 执行型参数（-O/--open-files-in-pager/--textconv/--filters）
    "git grep -O vim foo",
    "git grep -Ovim foo",
    "git grep -nO cat hello HEAD -- a.txt",
    "git grep -nOcat hello HEAD -- a.txt",
    "git grep -no hello HEAD -- a.txt",
    "git grep --open-files-in-pager=vim foo",
    "git grep --open-files-in-pager vim foo",
    "git grep --textconv foo",
    "git grep --filters foo",
    "git -C /repo grep -O sh foo",
    # git cat-file 写/过滤器逃逸
    "git cat-file --textconv HEAD:f.txt",
    "git cat-file --filters HEAD:f.txt",
    "git cat-file --batch",
    "git cat-file -e HEAD",
    # git 输出文件参数
    "git log --output=/tmp/x",
    "git diff --output /tmp/x",
    "git show -o /tmp/x",
    "git log --output-indicator-new=x",
    "git diff --ext-diff",
    # git 动态参数注入写选项
    "git log $(printf -- --output=/tmp/x)",
    "git log $(echo --output=/tmp/x)",
    "git log $(date +--output=/tmp/x)",
    "git log $(basename /tmp/--output=/tmp/x)",
    "git log $(git merge-base HEAD x)$X",
    "git log $REV",
    "git log --output=$X",
    "for f in --output=/tmp/x; do git diff $f; done",
    # 其它带参数 guard 的写/执行选项
    "sort -o out file",
    "sort -oout file",
    "sort --output=out file",
    "sort --compress-program=sh file",
    "uniq file out",
    "uniq -f 1 file out",
    "tree -o out",
    "tree --output=out",
    "xxd file out",
    "xxd -r file out",
    "rg --pre sh foo",
    "rg --pre=sh foo",
    "rg --pre-glob '*.py' --pre sh foo",
    "date -s '2020-01-01'",
    "date --set='2020-01-01'",
    "date -us '2020-01-01'",
    "printf -v x foo",
    # for 语法与命令替换逃逸
    "for x in $FILES; do echo $x; done",
    "for x in \"$FILES\"; do echo $x; done",
    "for x in `ls`; do echo $x; done",
    "for x in $(ls); do echo $x; done",
    "for x; do echo $x; done",
    "for x in a b; do $x; done",
    "echo $(rm -rf /)",
    "echo `rm -rf /`",
    "$(echo ls)",
    "echo hi && rm x",
    "echo hi || rm x",
    "echo 'unclosed",
    "echo hi &",
    "cat /tmp/x > /dev/null; rm y",
    "/bin/ls",
    "cat <<< \"$(rm x)\"",
    # curl 逃逸：非 AM host、写文件、读本地文件、其它方法
    "curl http://example.com/x",
    f"curl -s {AM}/memory-bridge/x -o /tmp/out",
    f"curl -s {AM}/memory-bridge/x -O",
    f"curl -s {AM}/memory-bridge/x -T /tmp/a",
    f"curl -s {AM}/memory-bridge/x -K /tmp/cfg",
    f"curl -s {AM}/memory-bridge/x --config /tmp/cfg",
    f"curl -s {AM}/memory-bridge/x -d @/etc/passwd",
    f"curl -s {AM}/memory-bridge/x --data-binary @/etc/passwd",
    f"curl -s {AM}/memory-bridge/x -H @/etc/passwd",
    f"curl -s {AM}/memory-bridge/x -w @/etc/passwd",
    f"curl -s -X DELETE {AM}/memory-bridge/x",
    f"curl -s -X POST {AM}/memory-bridge/x --output=/tmp/out",
    "for u in http://evil.test/a; do curl -s $u; done",
    # 评审回归：动态参数分词注入写选项（prefix 非 - 也必须 safe_dynamic）
    "git show HEAD:$(printf 'a --output=/tmp/x')",
    "git show HEAD:$(echo a --output=/tmp/x)",
    "git show $(printf 'a --output=/tmp/x')",
    "git grep $(printf '--open-files-in-pager=sh') foo",
    "git cat-file -p $(printf x)",
    "git branch -l $(printf -- '-D x')",
    "git tag -l $(printf -- '-d v1')",
    "git config --get $(printf 'x')",
    "git reflog $(printf 'x')",
    "git worktree list $(printf 'x')",
    "git submodule status $(printf 'x')",
    "git stash list $(printf 'x')",
    "git remote show $(printf 'x')",
    # git -C 目录参数必须字面量或 safe_dynamic，且字面量不能以 - 开头
    "git -C $X log",
    "git -C /repo/$X log",
    "git -C -c log",
    "git -C --output=x log",
    "git -C /repo -c alias.x=!sh log",
    "git -C $(printf '/repo -c alias.x=!sh') log",
    # for 列表词含空白/通配符/$/反引号（未加引号的循环变量可分词/通配注入选项）
    'for f in "a --output=/tmp/x"; do git show HEAD:$f; done',
    "for f in *.txt; do git show HEAD:$f; done",
    "for f in a?.txt; do cat $f; done",
    "for f in [ab].txt; do cat $f; done",
    "for f in '$HOME'; do cat \"$f\"; done",
    "for f in {--output=/tmp/x,--output=/tmp/y}; do git show $f; done",
    # 其它 guard 命令的动态参数同样要 safe_dynamic（防分词注入 -exec/-i/-o/-s 等）
    "find src/$(printf 'x -exec rm {} \\;')",
    "sed -n '1p' dir/$(printf 'x -i')",
    "sort dir/$(printf 'x -o out') file",
    "date dir/$(printf 'x -s 2020')",
]


@pytest.mark.parametrize("command", ALLOWED)
def test_readonly_commands_allowed(command):
    decision, reason = evaluate(command, curl_prefixes=PREFIXES)
    assert decision == "allow", (command, reason)
    assert reason


@pytest.mark.parametrize("command", DENIED)
def test_write_or_escape_commands_denied(command):
    decision, reason = evaluate(command, curl_prefixes=PREFIXES)
    assert decision == "deny", (command, reason)
    # 拒绝原因要是中文说明/改写建议，能直接指导模型下一步
    assert reason and any("一" <= ch <= "鿿" for ch in reason), reason


def test_evaluate_fail_closed_on_weird_input():
    for cmd in ["", "   ", "echo \xc3\x28", "if true; then rm x; fi", "(rm x)", "{ rm x; }"]:
        decision, reason = evaluate(cmd, curl_prefixes=PREFIXES)
        assert decision == "deny", (cmd, reason)
    # 脚本内部异常也不得出 allow
    assert evaluate(None, curl_prefixes=PREFIXES)[0] == "deny"  # type: ignore[arg-type]
    assert evaluate("ls", curl_prefixes=())[0] == "allow"
    # 无 curl 前缀时 curl 一律拒绝
    assert evaluate(f"curl {AM}/memory-bridge/x", curl_prefixes=())[0] == "deny"


# ---------- PreToolUse hook 包装脚本 ----------


def _run_hook(env_extra: dict[str, str], stdin: str) -> subprocess.CompletedProcess:
    script = Path(__file__).resolve().parents[1] / "runner-readonly-hook.sh"
    api_dir = Path(__file__).resolve().parents[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith("VEGA_READONLY_")}
    env.update(
        {
            "VEGA_READONLY_PYTHON": sys.executable,
            "VEGA_READONLY_PYTHONPATH": str(api_dir),
        }
    )
    env.update(env_extra)
    return subprocess.run(
        ["sh", str(script)], input=stdin, capture_output=True, text=True, env=env, timeout=20
    )


def _hook_payload(command: str, tool: str = "Bash") -> str:
    return json.dumps({"tool_name": tool, "tool_input": {"command": command}})


def test_hook_wrapper_gates_on_active_and_returns_allow_deny():
    # 未激活：开发/非只读阶段静默 no-op
    p = _run_hook({}, _hook_payload("rm -rf /"))
    assert p.returncode == 0 and p.stdout == ""

    active = {
        "VEGA_READONLY_ACTIVE": "1",
        "VEGA_READONLY_CURL_PREFIXES": "\n".join(PREFIXES),
    }
    p = _run_hook(active, _hook_payload("for f in alpha beta; do echo \"item:$f\"; done"))
    assert p.returncode == 0
    out = json.loads(p.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse"
    assert out["permissionDecision"] == "allow"
    assert out["permissionDecisionReason"]

    p = _run_hook(active, _hook_payload("rm -rf /"))
    out = json.loads(p.stdout)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    assert "只读" in out["permissionDecisionReason"]

    # 非 Bash 工具不干预
    p = _run_hook(active, _hook_payload("whatever", tool="Read"))
    assert p.returncode == 0 and p.stdout == ""

    # 关闭开关 / 非激活值都 no-op
    assert _run_hook({"VEGA_READONLY_HOOK_DISABLED": "1", "VEGA_READONLY_ACTIVE": "1"}, _hook_payload("rm -rf /")).stdout == ""
    assert _run_hook({"VEGA_READONLY_ACTIVE": "0"}, _hook_payload("rm -rf /")).stdout == ""


def test_hook_wrapper_fail_closed_on_bad_input_or_broken_python():
    active = {
        "VEGA_READONLY_ACTIVE": "1",
        "VEGA_READONLY_CURL_PREFIXES": "\n".join(PREFIXES),
    }
    # 非法 JSON / 缺 command / 脚本无法启动时都必须 deny，绝不能静默放行
    for stdin, extra in (
        ("", active),
        ("{not json", active),
        (json.dumps({"tool_name": "Bash", "tool_input": {}}), active),
        (_hook_payload("rm -rf /"), {**active, "VEGA_READONLY_PYTHON": "/nonexistent/python"}),
    ):
        p = _run_hook(extra, stdin)
        assert p.returncode == 0
        out = json.loads(p.stdout)["hookSpecificOutput"]
        assert out["permissionDecision"] == "deny"
        assert out["permissionDecisionReason"]
