"""导出临时目录残留清理。

正常流程会在 zip 合成后删除中间目录、文件发送成功后删除 zip；进程崩溃、
上传失败或手动中断可能留下残留。这里只清理导出根目录下命名符合
``<群名>_<群号>_<时间戳>`` 的 zip/目录，不按宽通配符删除其它文件。
"""

from __future__ import annotations

import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from common.export.builder import EXPORT_ROOT

_EXPORT_NAME_RE = re.compile(r".+_\d+_\d{8}_\d{6}$")


def _is_export_artifact(path: Path) -> bool:
    if path.is_file():
        return path.suffix == ".zip" and bool(
            _EXPORT_NAME_RE.match(path.stem)
        )
    if path.is_dir():
        return bool(_EXPORT_NAME_RE.match(path.name))
    return False


def cleanup_export_residue(
    retention_hours: int = 24,
    root: Path | None = None,
    now: datetime | None = None,
) -> int:
    """删除修改时间早于保留期的导出 zip/中间目录，返回清理项数量。"""
    export_root = root or EXPORT_ROOT
    if not export_root.exists():
        return 0

    current = now or datetime.now()
    cutoff = current - timedelta(hours=retention_hours)
    removed = 0

    for path in export_root.iterdir():
        if not _is_export_artifact(path):
            continue

        try:
            mtime = datetime.fromtimestamp(path.stat().st_mtime)
            if mtime >= cutoff:
                continue

            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
            removed += 1
        except OSError:
            # 单个残留被占用或删除失败时留给下一轮，不影响其它清理。
            continue

    return removed
