"""材料资源一致性测试：模板、图标、显示名与背包排序四处保持同一材料集合。

材料 ID 分散维护在这些位置，新增或改名材料时若漏改某一处，会出现
有模板无图标、有图标无显示名或排序落到末尾等静默退化，这里直接拦截。
"""

from __future__ import annotations

import os

import desktop
from inventory import display_names, excluded_materials, inventory_order

_RESOURCE_DIRS = ("resources/templates", "resources/material_icons")


def _resource_filenames(relative_dir: str) -> list[str]:
    directory = os.path.join(desktop.PROJECT_ROOT, relative_dir)
    return sorted(
        name
        for name in os.listdir(directory)
        if os.path.isfile(os.path.join(directory, name))
    )


def _resource_ids(relative_dir: str) -> set[str]:
    return {os.path.splitext(name)[0] for name in _resource_filenames(relative_dir)}


def test_templates_icons_names_and_order_cover_same_materials() -> None:
    templates = _resource_ids(_RESOURCE_DIRS[0])
    icons = _resource_ids(_RESOURCE_DIRS[1])
    names = set(display_names.load().keys())
    order = inventory_order.INVENTORY_ORDER

    assert templates, "模板目录不应为空"
    assert icons == templates, "图标与模板的材料 ID 集合不一致"
    assert names == templates, "显示名字典与模板的材料 ID 集合不一致"
    assert set(order) == templates, "背包排序名单与模板的材料 ID 集合不一致"
    assert len(order) == len(set(order)), "背包排序名单不应有重复材料 ID"


def test_material_resource_files_are_png_only() -> None:
    for relative_dir in _RESOURCE_DIRS:
        extensions = {os.path.splitext(name)[1].lower() for name in _resource_filenames(relative_dir)}
        assert extensions <= {".png"}, f"{relative_dir} 仅应包含 png 资源"


def test_excluded_materials_absent_from_resources_and_order() -> None:
    excluded = set(excluded_materials.EXCLUDED_MATERIAL_IDS)
    assert not (_resource_ids(_RESOURCE_DIRS[0]) & excluded)
    assert not (_resource_ids(_RESOURCE_DIRS[1]) & excluded)
    assert not (set(display_names.load()) & excluded)
    assert not (set(inventory_order.INVENTORY_ORDER) & excluded)
