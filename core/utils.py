import asyncio
import hashlib
import json
from collections import OrderedDict
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlparse

import logging
logger = logging.getLogger(__name__)

K = TypeVar("K")
V = TypeVar("V")


class LimitedSizeDict(OrderedDict[K, V]):
    """
    定长字典
    """

    def __init__(self, *args, max_size=20, **kwargs):
        self.max_size = max_size
        super().__init__(*args, **kwargs)

    def __setitem__(self, key: K, value: V):
        super().__setitem__(key, value)
        if len(self) > self.max_size:
            self.popitem(last=False)  # 移除最早添加的项


async def safe_unlink(path: Path):
    """
    安全删除文件
    """
    try:
        await asyncio.to_thread(path.unlink, missing_ok=True)
    except Exception:
        logger.warning(f"删除 {path} 失败")


async def exec_ffmpeg_cmd(cmd: list[str]) -> None:
    """执行命令

    Args:
        cmd (list[str]): 命令序列
    """
    try:
        process = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        _, stderr = await process.communicate()
        return_code = process.returncode
    except FileNotFoundError:
        raise RuntimeError("ffmpeg 未安装或无法找到可执行文件")

    if return_code != 0:
        error_msg = stderr.decode().strip()
        raise RuntimeError(f"ffmpeg 执行失败: {error_msg}")


async def merge_av(
    *,
    v_path: Path,
    a_path: Path,
    output_path: Path,
) -> None:
    """合并视频和音频

    Args:
        v_path (Path): 视频文件路径
        a_path (Path): 音频文件路径
        output_path (Path): 输出文件路径
    """
    target_path = output_path
    if output_path in (v_path, a_path):
        output_path = output_path.with_name(
            f"{output_path.stem}_merged{output_path.suffix}"
        )
    logger.info(f"Merging {v_path.name} and {a_path.name} to {output_path.name}")

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(v_path),
        "-i",
        str(a_path),
        "-c",
        "copy",
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        str(output_path),
    ]

    await exec_ffmpeg_cmd(cmd)
    if output_path != target_path:
        await safe_unlink(target_path)
        await asyncio.to_thread(output_path.replace, target_path)
        output_path = target_path
    cleanup = [p for p in (v_path, a_path) if p != output_path]
    await asyncio.gather(*(safe_unlink(p) for p in cleanup))
    logger.info(f"Merged {output_path.name}, {fmt_size(output_path)}")


async def merge_av_h264(
    *,
    v_path: Path,
    a_path: Path,
    output_path: Path,
) -> None:
    """合并视频和音频，并使用 H.264 编码

    Args:
        v_path (Path): 视频文件路径
        a_path (Path): 音频文件路径
        output_path (Path): 输出文件路径
    """
    logger.info(
        f"Merging {v_path.name} and {a_path.name} to {output_path.name} with H.264"
    )

    # 修改命令以确保视频使用 H.264 编码
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(v_path),
        "-i",
        str(a_path),
        "-c:v",
        "libx264",  # 明确指定使用 H.264 编码
        "-preset",
        "medium",  # 编码速度和质量的平衡
        "-crf",
        "23",  # 质量因子，值越低质量越高
        "-c:a",
        "aac",  # 音频使用 AAC 编码
        "-b:a",
        "128k",  # 音频比特率
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        str(output_path),
    ]

    await exec_ffmpeg_cmd(cmd)
    await asyncio.gather(safe_unlink(v_path), safe_unlink(a_path))
    logger.info(f"Merged {output_path.name} with H.264, {fmt_size(output_path)}")


async def encode_video_to_h264(video_path: Path) -> Path:
    """将视频重新编码到 h264

    Args:
        video_path (Path): 视频路径

    Returns:
        Path: 编码后的视频路径
    """
    output_path = video_path.with_name(f"{video_path.stem}_h264{video_path.suffix}")
    if output_path.exists():
        return output_path
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(video_path),
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "23",
        str(output_path),
    ]
    await exec_ffmpeg_cmd(cmd)
    logger.info(f"视频重新编码为 H.264 成功: {output_path}, {fmt_size(output_path)}")
    await safe_unlink(video_path)
    return output_path


async def concat_videos(paths: list[Path], output_path: Path) -> Path:
    """按顺序拼接多个视频片段，先尝试无损拷贝，失败后改用重新编码。

    Args:
        paths: 按播放顺序排列的本地视频文件
        output_path: 拼接后的输出文件

    Returns:
        Path: 拼接后的视频路径
    """
    if len(paths) < 2:
        raise ValueError("至少需要两个视频片段")
    if output_path.exists():
        return output_path

    list_file = output_path.with_name(f"{output_path.stem}.concat.txt")
    list_file.write_text(
        "\n".join(f"file '{path.resolve().as_posix()}'" for path in paths),
        encoding="utf-8",
    )
    base_cmd = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file)]
    try:
        try:
            await exec_ffmpeg_cmd([*base_cmd, "-c", "copy", str(output_path)])
        except RuntimeError:
            logger.warning("视频无损拼接失败，改用重新编码")
            await exec_ffmpeg_cmd(
                [
                    *base_cmd,
                    "-c:v",
                    "libx264",
                    "-preset",
                    "medium",
                    "-crf",
                    "23",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "128k",
                    str(output_path),
                ]
            )
        logger.info(f"拼接视频成功: {output_path.name}, {fmt_size(output_path)}")
        return output_path
    finally:
        await safe_unlink(list_file)


async def mux_background_audio(
    video_path: Path,
    audio_path: Path,
    output_path: Path,
    *,
    start: float = 0,
) -> Path:
    """把配乐混入视频：原视频有音轨时与其混音，否则直接替换为配乐。

    Args:
        video_path: 本地视频文件
        audio_path: 配乐文件，会循环播放以覆盖整段视频
        output_path: 输出文件
        start: 配乐起始偏移（秒）

    Returns:
        Path: 处理后的视频路径
    """
    has_audio = await _has_audio_stream(video_path)
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-y",
        "-v",
        "error",
        "-i",
        str(video_path),
        "-stream_loop",
        "-1",
        "-ss",
        str(start),
        "-i",
        str(audio_path),
        "-map",
        "0:v:0",
    ]
    if has_audio:
        cmd.extend(
            [
                "-filter_complex",
                "[0:a:0][1:a:0]amix=inputs=2:duration=first[audio]",
                "-map",
                "[audio]",
            ]
        )
    else:
        cmd.extend(["-map", "1:a:0"])
    cmd.extend(
        [
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-profile:a",
            "aac_low",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            "-shortest",
            str(output_path),
        ]
    )
    await exec_ffmpeg_cmd(cmd)
    logger.info(f"配乐混入成功: {output_path.name}, {fmt_size(output_path)}")
    return output_path


async def _has_audio_stream(video_path: Path) -> bool:
    """用 ffprobe 判断视频是否包含音轨。"""
    process = await asyncio.create_subprocess_exec(
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=index",
        "-of",
        "csv=p=0",
        str(video_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await process.communicate()
    return process.returncode == 0 and bool(stdout.strip())


async def ensure_aac_lc(video_path: Path) -> Path:
    """确保视频音轨为 AAC-LC，QQ 等客户端无法渲染 HE-AAC 等格式。

    Args:
        video_path: 待检查的本地视频

    Returns:
        Path: 原始视频，或重新封装后的 AAC-LC 视频
    """
    if await _is_aac_lc(video_path):
        return video_path

    output_path = video_path.with_name(f"{video_path.stem}-lc.mp4")
    if output_path.exists():
        return output_path
    try:
        await exec_ffmpeg_cmd(
            [
                "ffmpeg",
                "-nostdin",
                "-y",
                "-v",
                "error",
                "-i",
                str(video_path),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-profile:a",
                "aac_low",
                "-b:a",
                "128k",
                "-movflags",
                "+faststart",
                str(output_path),
            ]
        )
    except RuntimeError as exc:
        logger.warning(f"音频重封装失败，保持原视频: {exc}")
        return video_path
    logger.info(f"音频已重封装为 AAC-LC: {output_path.name}, {fmt_size(output_path)}")
    return output_path


async def _is_aac_lc(video_path: Path) -> bool:
    """判断视频音轨是否已经是 AAC-LC，无音轨视为无需处理。"""
    process = await asyncio.create_subprocess_exec(
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=codec_name,profile",
        "-of",
        "csv=p=0",
        str(video_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await process.communicate()
    if process.returncode != 0:
        return True
    info = stdout.decode(errors="replace").strip().lower()
    if not info:
        return True
    return info.startswith("aac") and "lc" in info


def fmt_size(file_path: Path) -> str:
    """格式化文件大小

    Args:
        video_path (Path): 视频路径
    """
    return f"大小: {file_path.stat().st_size / 1024 / 1024:.2f} MB"


def generate_file_name(url: str, default_suffix: str = "") -> str:
    """根据 url 生成文件名

    Args:
        url (str): url
        default_suffix (str): 默认后缀. Defaults to "".

    Returns:
        str: 文件名
    """
    # 根据 url 获取文件后缀
    path = Path(urlparse(url).path)
    suffix = path.suffix if path.suffix else default_suffix
    # 获取 url 的 md5 值
    url_hash = hashlib.md5(url.encode()).hexdigest()[:16]
    file_name = f"{url_hash}{suffix}"
    return file_name


def extract_json_url(data: dict | str) -> str | None:
    """处理 JSON 类型的消息段，提取 URL

    Args:
        data: JSON 类型的消息字典

    Returns:
        Optional[str]: 提取的 URL, 如果提取失败则返回 None
    """
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            return None

    if not isinstance(data, dict):
        return None

    meta: dict[str, Any] | None = data.get("meta")
    if not meta:
        return None

    for key1, key2 in (
        ("music", "musicUrl"),
        ("detail_1", "qqdocurl"),
        ("news", "jumpUrl"),
        ("music", "jumpUrl"),
    ):
        if url := meta.get(key1, {}).get(key2):
            return url
    return None
