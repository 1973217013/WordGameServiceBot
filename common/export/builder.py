"""导出归档合成（同步、阻塞 IO，交由线程池执行）。

目录结构::

    data/exports/<群名>_<群号>_<时间戳>/
        <群名>_<群号>.db        # 一致性备份（SQLite backup API，含 WAL 已提交数据）
        导出数据/
            角色卡.csv ...      # utf-8-sig，Excel 直接打开不乱码

合成完成后把外层文件夹压成同名 zip，并删除中间文件夹；zip 由队列在发送结束后清理。
群名只用于文件名，会过滤 Windows 非法字符；群名可重复、可修改，群号始终保留。
"""

from __future__ import annotations

import csv
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from common.config import PROJECT_ROOT
from common.db.manager import get_db_path
from .extract import CsvTable, extract_all

EXPORT_ROOT = PROJECT_ROOT / "data" / "exports"

_INVALID_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')
# Windows 保留设备名，命中时追加下划线，避免创建文件失败。
_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_name(name: str | None, fallback: str) -> str:
    text = _INVALID_CHARS.sub("_", (name or "").strip())
    text = text.strip(" .") or fallback
    if text.upper() in _RESERVED_NAMES:
        text = f"{text}_"
    # 文件名过长会触发路径长度问题，群名截断到 40 字符（群号/时间戳仍完整）。
    return text[:40]


def _backup_database(group_id: int, target: Path) -> None:
    source_path = get_db_path(group_id)
    source = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True)
    target_conn = sqlite3.connect(target)
    try:
        source.backup(target_conn)
    finally:
        target_conn.close()
        source.close()


def _write_csv(csv_dir: Path, table: CsvTable) -> None:
    path = csv_dir / table.file_name
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(table.headers)
        writer.writerows(table.rows)


def build_archive(group_id: int, group_name: str | None = None) -> Path:
    """合成 zip 归档，返回 zip 绝对路径；失败时清理半成品目录并抛出异常。"""
    EXPORT_ROOT.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = sanitize_name(group_name, str(group_id))
    folder_name = f"{safe_name}_{group_id}_{stamp}"
    folder = EXPORT_ROOT / folder_name
    csv_dir = folder / "导出数据"

    try:
        csv_dir.mkdir(parents=True, exist_ok=True)

        db_target = folder / f"{safe_name}_{group_id}.db"
        _backup_database(group_id, db_target)

        for table in extract_all(group_id):
            _write_csv(csv_dir, table)

        zip_base = EXPORT_ROOT / folder_name
        zip_path = Path(
            shutil.make_archive(
                str(zip_base),
                format="zip",
                root_dir=EXPORT_ROOT,
                base_dir=folder_name,
            )
        )
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise

    # zip 已包含全部内容，中间文件夹立即删除；zip 本体等发送完成后再删。
    shutil.rmtree(folder, ignore_errors=True)
    return zip_path


def discard_archive(zip_path: str | Path | None) -> None:
    if not zip_path:
        return
    try:
        Path(zip_path).unlink(missing_ok=True)
    except OSError:
        # 临时文件清理失败不影响主流程，后续可由定时清理任务兜底。
        pass
