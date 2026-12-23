"""本地垃圾文件清理。

只删除主库已不存在的 SQLite 辅助文件（``-wal`` / ``-shm`` / ``-journal``），
不按群号通配删除任何 ``.db``，避免接口异常或误配置导致真实租户库被清理。
"""

from __future__ import annotations

import re
from pathlib import Path

from common.db.manager import GROUPS_DIR

_SIDECAR_RE = re.compile(r"^(\d+)\.db(?:-wal|-shm|-journal)$")


def cleanup_orphan_sidecars(groups_dir: Path | str | None = None) -> int:
    root = Path(groups_dir) if groups_dir else GROUPS_DIR
    if not root.exists():
        return 0

    removed = 0
    for path in root.iterdir():
        match = _SIDECAR_RE.match(path.name)
        if match is None:
            continue

        main_db = root / f"{match.group(1)}.db"
        if main_db.exists():
            continue

        try:
            path.unlink(missing_ok=True)
            removed += 1
        except OSError:
            # 文件被占用或权限不足时留到下一轮，不影响其它清理任务。
            continue

    return removed
