"""骨架阶段冒烟测试：验证各模块与 main 入口可以正常 import。"""


def test_modules_importable() -> None:
    from inventory import excluded_materials, task_meta  # noqa: F401
    from modules import capture, comparator, storage  # noqa: F401


def test_main_importable() -> None:
    import desktop  # noqa: F401
    import main  # noqa: F401


def test_desktop_app_icon_uses_sunflower() -> None:
    import os

    from PIL import Image

    import desktop

    assert os.path.basename(desktop.APP_ICON_SOURCE) == "向阳花.webp"
    assert os.path.isfile(desktop.APP_ICON_SOURCE)
    assert os.path.isfile(desktop.APP_ICON_FILE)
    with Image.open(desktop.APP_ICON_FILE) as icon:
        assert icon.format == "ICO"
        assert (16, 16) in icon.info["sizes"]
        assert (256, 256) in icon.info["sizes"]