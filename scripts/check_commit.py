"""检查暂存快照，输出文件位置，不记录邮箱或密钥原文。"""

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def git(*args):
    """只读取索引和 Git 身份信息。"""
    return subprocess.check_output(["git", *args]).decode("utf-8")


def check_identity():
    """提交前检查当前身份，CI 检查已有提交的原始邮箱。"""
    if "--history" in sys.argv:
        emails = git("log", "--format=%ae%n%ce").splitlines()
    else:
        emails = [
            git("var", role).rsplit("<", 1)[-1].split(">")[0]
            for role in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT")
        ]
    if any(not email.endswith("@users.noreply.github.com") for email in emails):
        sys.exit("请将作者和提交人邮箱设置为 GitHub 隐私邮箱，参见 CONTRIBUTING.md。")


def check_files(root):
    """禁止本地配置、密钥文件、运行数据及常见个人信息进入提交。"""
    private = re.compile(
        r"(?i)(?:/(?:Users|home)/|[a-z]:\\Users\\)[^/\s\\]+[/\\]"
        r"|[\w.+-]+@(?!(?:users\.noreply\.github\.com|example\.(?:org|com|net))\b)"
        r"[\w.-]+\.[a-z]{2,}"
    )
    for path in root.rglob("*"):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            sys.exit("请人工检查符号链接：" + name)
        if not path.is_file():
            continue
        if (
            (path.name.startswith(".env") and path.name != ".env.example")
            or re.search(r"(?i)\.(?:pem|key|p12|pfx|db|sqlite3?)(?:$|[-.])", name)
            or (name.startswith(("data/", "workspace/")) and name != "data/.gitkeep")
        ):
            sys.exit("不应提交本地文件：" + name)
        content = path.read_bytes()
        if b"\0" not in content and private.search(content.decode("utf-8", "replace")):
            sys.exit("请检查个人邮箱或绝对路径：" + name)

    report = subprocess.check_output(["detect-secrets", "scan", "--no-verify", "--all-files"], cwd=root)
    findings = json.loads(report)["results"]
    if findings:
        for name, hits in findings.items():
            for hit in hits:
                print(f"{name}:{hit['line_number']} {hit['type']}", file=sys.stderr)
        sys.exit("请检查可能的密钥，勿在日志中粘贴原文。")


if __name__ == "__main__":
    check_identity()
    with tempfile.TemporaryDirectory() as folder:
        git("checkout-index", "--all", f"--prefix={folder}/")
        check_files(Path(folder))
