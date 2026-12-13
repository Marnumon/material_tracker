"""骨架阶段冒烟测试：验证各模块与 main 入口可以正常 import。"""


def test_modules_importable() -> None:
    from inventory import excluded_materials, task_labels, task_meta  # noqa: F401
    from modules import capture, comparator, storage  # noqa: F401


def test_main_importable() -> None:
    import desktop  # noqa: F401
    import main  # noqa: F401