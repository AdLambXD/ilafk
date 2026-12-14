"""`profiles.toml` 的原始字典 → 决策层要的 `Profile`。

为什么在这里翻译：`core.profiles.Profile` 属于旧引擎，字段是 `target_level = 0`
表示"不限"；决策层用 `None` 表示"到满级为止"。两套语义混用就会出现
"配置写了 0，结果一次都不升"这种事故，所以只在这一个函数里换算。
"""

from __future__ import annotations

from typing import Any

from .cards import MODE_NORMAL, Profile, Target


def profile_from_config(data: dict[str, Any] | None, name: str | None = None) -> Profile:
    """取方案里的 `build_order`，转成决策层的 `Profile`；读不到就是空方案。

    空方案的后果是"一张卡片都不点"（名单外一律不点），这是安全的那一侧：
    配置坏了宁可不动，也不许把活动横幅当建筑点了。
    """
    raw = data or {}
    profiles = raw.get("profiles") or {}
    key = name or str(raw.get("active") or "")
    entry = profiles.get(key) or {}
    targets: list[Target] = []
    for item in entry.get("build_order") or []:
        if not isinstance(item, dict):
            continue
        target_name = str(item.get("name") or "").strip()
        if not target_name:
            continue
        level = int(item.get("target_level", 0) or 0)
        # 必升要到的等级（扩建要求）：没到之前按 tier 0 排，到了之后回到这条
        # 自己的 mode/target_level；不写 = 没有必升要求。
        must = int(item.get("must_level", 0) or 0)
        # 自己想优先到的等级：没到之前按 tier 1 排；不写 = 没有优先要求。
        priority = int(item.get("priority_level", 0) or 0)
        targets.append(
            Target(
                name=target_name,
                target_level=level if level > 0 else None,
                mode=str(item.get("mode") or MODE_NORMAL).strip().lower(),
                enhance=bool(item.get("enhance", True)),
                priority_level=priority if priority > 0 else None,
                must_level=must if must > 0 else None,
            )
        )
    return Profile(order=tuple(targets), allow_unknown=bool(entry.get("allow_unknown", False)))
