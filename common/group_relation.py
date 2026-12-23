"""父子群路由缓存与业务层关系操作。

路由热路径 ``common.scope.data_group_id`` 是同步函数，不能每条命令都打开
全局库，因此这里维护 ``子群 -> 父群`` 的进程内缓存：

- 未预热的群按“没有父群”处理，调用方（消息中间件/命令）应先 ``warm``；
- 绑定、换绑、解绑成功后同步更新缓存，本进程内没有脏读窗口；
- 映射变更极低，不做 TTL；多进程部署时需要改成共享缓存或消息失效。
"""

from __future__ import annotations

from common.db import group_relation_repo

# value 为 None 表示已查库且该群没有父群，避免不存在的关系反复查库。
_parent_cache: dict[int, int | None] = {}


def clear_cache() -> None:
    """仅供单测与热重载使用。"""
    _parent_cache.clear()


def cached_parent_id(child_group_id: int | None) -> int | None:
    """只读缓存；未预热返回 None，不触发 IO。"""
    if child_group_id is None:
        return None
    return _parent_cache.get(int(child_group_id))


async def warm(child_group_id: int) -> int | None:
    """预热某个来源群的父群映射并返回父群号。"""
    gid = int(child_group_id)
    parent_id = await group_relation_repo.get_parent_id(gid)
    _parent_cache[gid] = parent_id
    return parent_id


async def get_parent_id(child_group_id: int, *, force: bool = False) -> int | None:
    """取父群号；默认缓存优先，``force`` 时回库刷新。"""
    gid = int(child_group_id)
    if not force and gid in _parent_cache:
        return _parent_cache[gid]
    return await warm(gid)


async def bind_parent(
    child_group_id: int,
    parent_group_id: int,
    bound_by: int,
) -> dict:
    relation = await group_relation_repo.upsert_relation(
        child_group_id, parent_group_id, bound_by
    )
    _parent_cache[int(child_group_id)] = int(parent_group_id)
    return relation


async def unbind_parent(child_group_id: int) -> bool:
    deleted = await group_relation_repo.delete_relation(child_group_id)
    _parent_cache[int(child_group_id)] = None
    return deleted > 0


async def count_children(parent_group_id: int) -> int:
    return await group_relation_repo.count_children(parent_group_id)


async def list_children(parent_group_id: int) -> list[int]:
    return await group_relation_repo.list_children(parent_group_id)


async def delete_family_relations(parent_group_id: int) -> int:
    """删除以该群为父群的全部关系，并失效对应子群缓存。"""
    children = await group_relation_repo.list_children(parent_group_id)
    deleted = await group_relation_repo.delete_relations_by_parent(parent_group_id)
    for child_id in children:
        _parent_cache[int(child_id)] = None
    return deleted
