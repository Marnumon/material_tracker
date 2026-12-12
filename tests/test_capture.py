"""采集会话回归测试：start() 绝不删除/覆盖旧帧，编号从最大编号继续。"""

from __future__ import annotations

import os

import numpy as np

from modules.capture import ManualCaptureSession


class _FakeCapturer:
    """不需要真实窗口：返回固定图，并把保存路径记录下来。"""

    def __init__(self) -> None:
        self.saved: list[str] = []

    def capture_one(self):
        return np.zeros((4, 4, 4), dtype=np.uint8)

    def save(self, frame, path: str) -> bool:
        # 用二进制写而非 cv2，避免依赖图像编码；内容对测试无意义。
        with open(path, "wb") as handle:
            handle.write(b"frame")
        self.saved.append(path)
        return True


def _seed_frames(directory: str, numbers: list[int]) -> list[str]:
    os.makedirs(directory, exist_ok=True)
    paths = []
    for number in numbers:
        path = os.path.join(directory, f"frame_{number:03d}.png")
        with open(path, "wb") as handle:
            handle.write(f"original-{number}".encode())
        paths.append(path)
    return paths


def test_start_preserves_existing_frames(tmp_path) -> None:
    """已有截图在 start() 后必须逐字节保留。"""
    directory = str(tmp_path / "frames")
    seeded = _seed_frames(directory, [1, 2, 3])
    originals = [open(p, "rb").read() for p in seeded]

    session = ManualCaptureSession(capturer=_FakeCapturer())
    session.start(directory)

    for path, before in zip(seeded, originals):
        assert os.path.exists(path), f"旧帧被删除：{path}"
        assert open(path, "rb").read() == before, f"旧帧被改写：{path}"


def test_capture_continues_numbering_without_overwrite(tmp_path) -> None:
    """新帧从最大编号+1 开始，不覆盖已有编号。"""
    directory = str(tmp_path / "frames")
    seeded = _seed_frames(directory, [1, 2, 5])
    frame_005 = open(seeded[-1], "rb").read()

    capturer = _FakeCapturer()
    session = ManualCaptureSession(capturer=capturer)
    session.start(directory)

    first = session.capture_once()
    second = session.capture_once()

    assert os.path.basename(first) == "frame_006.png"
    assert os.path.basename(second) == "frame_007.png"
    assert open(seeded[-1], "rb").read() == frame_005  # frame_005 未被覆盖


def test_rounds_in_separate_directories_do_not_mix(tmp_path) -> None:
    """BEFORE / AFTER 用不同目录时，各自独立编号、互不删除。"""
    before_dir = str(tmp_path / "frames" / "before")
    after_dir = str(tmp_path / "frames" / "after")
    before_seed = _seed_frames(before_dir, [1, 2])

    session = ManualCaptureSession(capturer=_FakeCapturer())
    session.start(before_dir)
    session.capture_once()
    after_capture = None
    session.finish()

    session.start(after_dir)
    after_capture = session.capture_once()

    assert os.path.exists(before_seed[0])  # BEFORE 帧仍在
    assert os.path.basename(after_capture) == "frame_001.png"  # AFTER 独立计数
