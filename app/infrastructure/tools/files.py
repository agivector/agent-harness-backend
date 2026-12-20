"""作者：AGI|林溪；时间：2026-12-20；描述：只读浏览会话目录，逐级打开且不跟随符号链接。"""

import codecs
import os
import stat
from contextlib import ExitStack
from pathlib import Path


def inspect_file(root, path, download=False):
    """通过同一文件描述符检查类型并读取内容，预览限 64 KiB，下载限 16 MiB。"""
    relative = Path(path)
    if relative.is_absolute() or ".." in relative.parts or "\x00" in path:
        raise ValueError("路径无效")
    with ExitStack() as stack:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(root, flags | os.O_DIRECTORY)
        stack.callback(os.close, fd)
        for part in relative.parts:
            fd = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, fd)
        info = os.fstat(fd)
        if stat.S_ISDIR(info.st_mode) and not download:
            entries = []
            with os.scandir(fd) as it:
                for item in it:
                    directory = item.is_dir(follow_symlinks=False)
                    if directory or item.is_file(follow_symlinks=False):
                        entries.append(
                            dict(
                                name=item.name,
                                directory=directory,
                                size=0 if directory else item.stat(follow_symlinks=False).st_size,
                            )
                        )
            entries.sort(key=lambda e: (not e["directory"], e["name"]))
            return {"entries": entries}
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("只支持普通文件")
        limit = 16 * 2**20 if download else 65536
        with os.fdopen(fd, "rb", closefd=False) as stream:
            content = stream.read(limit + 1)
        if download:
            if len(content) > limit:
                raise OverflowError
            return content
        try:
            decoder = codecs.getincrementaldecoder("utf-8")()
            text = (
                decoder.decode(content[:limit], final=len(content) <= limit) if b"\0" not in content else None
            )
            return {"text": text, "truncated": len(content) > limit, "size": info.st_size}
        except UnicodeError:
            return {"text": None, "size": info.st_size}
