"""作者：AGI|林溪；时间：2026-12-20；描述：单段命令的本机与 Docker 执行边界。"""

import asyncio
import os
from uuid import uuid4

from ...shared.config import tool_environment


def docker_args(name, image, root, argv):
    """只挂载当前会话目录，不透传宿主环境，不自动拉取缺失镜像。"""
    if not image or image.startswith("-") or "," in str(root) or root.is_symlink():
        raise ValueError("无效的沙箱镜像或工作区")
    uid = getattr(os, "getuid", lambda: 65534)() or 65534
    gid = getattr(os, "getgid", lambda: 65534)() or 65534
    return [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=64",
        "--memory=256m",
        "--cpus=1",
        "--user",
        f"{uid}:{gid}",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,size=32m",
        "--mount",
        f"type=bind,src={root},dst=/workspace",
        "--workdir",
        "/workspace",
        "-i",
        image,
        *argv,
    ]


async def run_segment(settings, root, argv, temp_dir, stdin):
    """逐段限制输出，取消或超限时清理子进程及本次命名的容器。"""
    name = None
    if settings.command_executor == "docker":
        name = "ah-" + uuid4().hex
        argv = docker_args(name, settings.sandbox_image, root, argv)
    elif settings.command_executor != "local":
        raise ValueError("未知的命令执行模式")
    elif argv == ["mktemp"]:
        # macOS 的无参 mktemp 在某些启动环境中忽略 TMPDIR，显式限定到本段临时目录。
        argv = ["mktemp", os.path.join(temp_dir, "tmp.XXXXXXXXXX")]
    env = dict(tool_environment(), TMPDIR=temp_dir, TEMP=temp_dir, TMP=temp_dir)
    process = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(root),
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )

    async def read_output():
        """阻止持续输出耗尽宿主进程内存。"""
        output = bytearray()
        while chunk := await process.stdout.read(65536):
            output.extend(chunk)
            if len(output) > 2**20:
                raise ValueError("单段命令输出超过 1 MiB")
        return bytes(output)

    async def write_input():
        """允许下游提前结束读取。"""
        try:
            process.stdin.write(stdin or b"")
            await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            process.stdin.close()

    try:
        output, _ = await asyncio.gather(read_output(), write_input())
        return output, await process.wait()
    except (asyncio.CancelledError, Exception):
        if process.returncode is None:
            process.kill()
        if name:
            cleanup = await asyncio.create_subprocess_exec(
                "docker",
                "rm",
                "-f",
                name,
                env=env,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(cleanup.wait(), 5)
            except asyncio.TimeoutError:
                cleanup.kill()
                await cleanup.wait()
        await process.stdout.read()
        await process.wait()
        raise
