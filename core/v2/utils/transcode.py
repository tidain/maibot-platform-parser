"""Package local media for playback."""

import asyncio
import json
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

import logging

logger = logging.getLogger("plugin.multi_platform_parser.v2")


async def concatenate_clips(sources: list[Path], output: Path) -> None:
    """Join clips on the first clip's canvas, preserving aspect ratios and sound.

    Args:
        sources: Local clips in playback order.
        output: MP4 destination in a temporary working directory.

    Raises:
        RuntimeError: A clip cannot be probed or encoded.
    """

    async def run(*args: str) -> tuple[bytes, bytes, int]:
        process = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:
            stdout, stderr = await process.communicate()
        except asyncio.CancelledError:
            with suppress(ProcessLookupError):
                process.kill()
            await process.communicate()
            raise
        return stdout, stderr, process.returncode or 0

    filters = []
    inputs = []
    for index, source in enumerate(sources):
        stdout, _, code = await run(
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,width,height,duration:format=duration",
            "-of",
            "json",
            str(source),
        )
        if code:
            raise RuntimeError(f"Could not inspect clip {index + 1}")
        metadata = json.loads(stdout)
        video = next(
            stream for stream in metadata["streams"] if stream["codec_type"] == "video"
        )
        duration = video.get("duration") or metadata["format"]["duration"]
        if index == 0:
            scale = min(1, 1280 / max(video["width"], video["height"]))
            width = max(2, int(video["width"] * scale) // 2 * 2)
            height = max(2, int(video["height"] * scale) // 2 * 2)
        inputs.extend(("-i", str(source)))
        filters.append(
            f"[{index}:v:0]scale={width}:{height}:force_original_aspect_ratio=decrease:"
            f"force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,"
            f"setsar=1,fps=30,format=yuv420p,setpts=PTS-STARTPTS[v{index}]"
        )
        audio = (
            f"[{index}:a:0]asetpts=PTS-STARTPTS,apad"
            if any(stream["codec_type"] == "audio" for stream in metadata["streams"])
            else "anullsrc=r=48000:cl=stereo"
        )
        filters.append(
            f"{audio},atrim=duration={float(duration)},"
            f"aformat=sample_rates=48000:channel_layouts=stereo[a{index}]"
        )

    streams = "".join(f"[v{i}][a{i}]" for i in range(len(sources)))
    filters.append(f"{streams}concat=n={len(sources)}:v=1:a=1[video][audio]")
    command = (
        "ffmpeg",
        "-nostdin",
        "-y",
        "-v",
        "error",
        "-filter_complex_threads",
        "1",
        *inputs,
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[video]",
        "-map",
        "[audio]",
    )
    _, error, code = await run(
        *command, "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", str(output)
    )
    if code and b"Unknown encoder 'libx264'" in error:
        _, error, code = await run(
            *command, "-c:v", "h264_mf", "-b:v", "2M", "-c:a", "aac", str(output)
        )
    if code:
        raise RuntimeError(error[:500].decode(errors="replace"))


async def merge_av(*, v_path: Path, a_path: Path, output_path: Path) -> None:
    """Merge local video and audio streams with FFmpeg.

    Args:
        v_path: Local file containing the video stream.
        a_path: Local file containing the audio stream.
        output_path: Destination for the merged file.

    Raises:
        RuntimeError: FFmpeg is unavailable or fails to merge the streams.
    """
    partial_path = output_path.with_name(f".{uuid4().hex}.part{output_path.suffix}")
    logger.info(f"Merging {v_path.name} and {a_path.name} to {output_path.name}")

    try:
        try:
            process = await asyncio.create_subprocess_exec(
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
                str(partial_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise RuntimeError("ffmpeg 未安装或无法找到可执行文件") from exc
        try:
            _, stderr = await process.communicate()
        except asyncio.CancelledError:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.communicate()
            raise
        if process.returncode != 0:
            raise RuntimeError(
                f"ffmpeg 执行失败: {stderr.decode(errors='replace').strip()}"
            )
        partial_path.replace(output_path)
    finally:
        partial_path.unlink(missing_ok=True)

    size_mb = output_path.stat().st_size / 1024 / 1024
    logger.info(f"Merged {output_path.name}, size: {size_mb:.2f} MB")


async def write_mp4_with_aac_lc(
    source: Path,
    output: Path,
    *,
    stream_maps: tuple[str, ...] = (),
    encode_h264: bool = False,
    background_audio: Path | None = None,
    background_start: float = 0,
) -> None:
    """Write an MP4 with AAC-LC audio.

    Args:
        source: Local media file to convert.
        output: Destination MP4 path.
        stream_maps: Explicit FFmpeg stream selectors, or empty for automatic selection.
        encode_h264: Encode H.264 for clients that cannot display the source video.
        background_audio: Optional music to mix into the source audio.
        background_start: Music seek offset in seconds.

    Raises:
        OSError: FFmpeg could not be started.
        RuntimeError: FFmpeg could not write the MP4.
    """
    map_args = [arg for stream in stream_maps for arg in ("-map", stream)]
    audio_args: tuple[str, ...] = ()
    duration_args: tuple[str, ...] = ()
    if background_audio is not None:
        probe = await asyncio.create_subprocess_exec(
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=index",
            "-of",
            "csv=p=0",
            str(source),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            streams, _ = await probe.communicate()
        except asyncio.CancelledError:
            with suppress(ProcessLookupError):
                probe.kill()
            await probe.communicate()
            raise
        if probe.returncode != 0:
            raise RuntimeError(f"FFprobe could not inspect the audio in {source.name}")

        audio_args = (
            "-stream_loop",
            "-1",
            "-ss",
            str(background_start),
            "-i",
            str(background_audio),
        )
        map_args = ["-map", "0:v:0"]
        if streams.strip():
            map_args.extend(
                (
                    "-filter_complex",
                    "[0:a:0][1:a:0]amix=inputs=2[audio]",
                    "-map",
                    "[audio]",
                )
            )
        else:
            map_args.extend(("-map", "1:a:0"))
        duration_args = ("-shortest",)

    video_args = (
        ("-c:v", "libx264", "-pix_fmt", "yuv420p") if encode_h264 else ("-c:v", "copy")
    )
    process = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-nostdin",
        "-y",
        "-v",
        "error",
        "-i",
        str(source),
        *audio_args,
        *map_args,
        *video_args,
        "-c:a",
        "aac",
        "-profile:a",
        "aac_low",
        "-movflags",
        "+faststart",
        *duration_args,
        str(output),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await process.communicate()
    except asyncio.CancelledError:
        with suppress(ProcessLookupError):
            process.kill()
        await process.communicate()
        raise
    if process.returncode != 0 or not output.is_file():
        details = stderr[:500].decode(errors="replace").strip()
        raise RuntimeError(f"FFmpeg could not write {output.name}: {details}")


async def transcode_video_audio_to_lc(path: Path) -> Path:
    """Convert a video's audio to AAC-LC for playback on QQ and similar platforms.

    Args:
        path: Local video file to probe and, if needed, transcode.

    Returns:
        The transcoded file path, or the original path when conversion is skipped
        or fails.
    """
    try:
        probe = await asyncio.create_subprocess_exec(
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=profile",
            "-of",
            "default=nw=1:nk=1",
            str(path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await probe.communicate()
        profile = (out or b"").decode(errors="ignore").strip()
    except Exception as e:
        logger.warning(f"Skipping audio conversion because ffprobe failed: {e}")
        return path

    if not profile or profile.lower() in ("lc", "aac_lc", "aac lc"):
        return path

    out_path = path.with_name(f"{path.stem}_lc.mp4")
    try:
        await write_mp4_with_aac_lc(path, out_path)
    except Exception as exc:
        logger.warning(
            f"Audio conversion failed for profile {profile}, using the original file: {exc}"
        )
        return path

    logger.info(
        f"Converted audio from {profile} to AAC-LC: {out_path.name} "
        f"({out_path.stat().st_size} bytes)"
    )
    try:
        await asyncio.to_thread(path.unlink, missing_ok=True)
    except OSError as exc:
        logger.warning(f"Failed to remove {path}: {exc}")
    return out_path
