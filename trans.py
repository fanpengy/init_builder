import json
import subprocess
import time
import os
import math
import shlex
from pathlib import Path
import urllib.parse
import urllib.request

def download_video(output_path: str, video_url: str):
    interval=15
    if os.path.exists(output_path):
        os.remove(output_path)
    if os.path.exists(output_path + ".aria2"):
        os.remove(output_path + ".aria2")
    cmd = [
        "aria2c",
        "-x", "16",                  # 单服务器最大16线程
        "-s", "16",                  # 分成16片并发下载
        "-k", "1M",                  # 最小分片大小1MB
        "--file-allocation=none",    # 关闭预分配，这样 os.path.getsize() 看到的就是真实已下载字节数！
        "--summary-interval=0",      # 关闭默认冗长的汇总刷屏
        "-o", output_path,
        video_url
    ]
    print(f"开始多线程下载视频 -> {output_path}", flush=True)
    start_time = time.time()

    # 1. 使用 Popen 非阻塞启动下载进程
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,   # 屏蔽 aria2 频繁刷屏的进度条，避免撑爆 GitHub 日志
        stderr=subprocess.PIPE,
        text=True
    )

    last_size = 0
    # 2. 轮询监控：只要 proc.poll() 为 None 说明还在下载
    while proc.poll() is None:
        time.sleep(interval)
        elapsed = int(time.time() - start_time)

        if os.path.exists(output_path):
            current_size = os.path.getsize(output_path)
            # 计算这 5 秒内的平均下载速度 (MB/s)
            speed_mb = (current_size - last_size) / interval / (1024 * 1024)
            total_mb = current_size / (1024 * 1024)
            last_size = current_size

            print(
                f"[下载监控] 已耗时 {elapsed}s | 已下载: {total_mb:.2f} MB | 当前速度: {speed_mb:.2f} MB/s",
                flush=True
            )
        else:
            print(f"[下载监控] 已耗时 {elapsed}s | 正在连接服务器...", flush=True)

    # 3. 检查是否下载成功
    if proc.returncode != 0:
        err_msg = proc.stderr.read()
        raise RuntimeError(f"aria2c 下载失败 (退出码 {proc.returncode}):\n{err_msg}")

    final_mb = os.path.getsize(output_path) / (1024 * 1024)
    total_time = max(1, int(time.time() - start_time))
    avg_speed = final_mb / total_time
    print(
        f"下载完成！文件总大小: {final_mb:.2f} MB | 总耗时: {total_time}s | 平均速度: {avg_speed:.2f} MB/s",
        flush=True
    )
def get_duration(input_file):
    """获取视频总时长（秒）"""
    cmd = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        input_file,
    ]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, text=True)
    data = json.loads(result.stdout)
    return float(data["format"]["duration"])

def split_video(input_file: str, seg_duration: int):
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        input_file,
        "-c",
        "copy",
        "-map",
        "0",
        "-f",
        "segment",
        "-segment_time",
        f"{seg_duration}",
        "-reset_timestamps",
        "1",
        "chunk_%d.mp4"
    ]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    
    if result.returncode == 0:
        print(f"✅ 分片成功")
    else:
        print(f"❌ 合并失败，报错信息:\n{result.stderr}")


def run_ffmpeg_with_interval_log(input_file, output_file, final_file, crf,  preset, extra_param, interval=5.0):
    """每隔 interval 秒打印一行当前转码进度"""
    total_duration = get_duration(input_file)

    extra_args = shlex.split(extra_param)
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        input_file,
        "-c:v",
        "libx265",
        "-crf",
        crf,
        "-preset",
        preset,
        *extra_args,
        "-c:a",
        "copy",
        "-tag:v",
        "hvc1",
        "-loglevel",
        "error",  # 屏蔽无关信息，只保留报错
        "-nostats",  # 关闭默认刷屏状态
        "-progress",
        "pipe:1",  # 将结构化进度输出到 stdout
        output_file,
    ]

    process = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1
    )

    stats = {}
    last_log_time = time.monotonic()  # 记录上次打印日志的时间

    for line in process.stdout:
        line = line.strip()
        if "=" not in line:
            continue

        key, value = line.split("=", 1)
        stats[key] = value

        # 每次收到完整的一组状态更新时检查时间
        if key == "progress":
            now = time.monotonic()

            # 当达到设定的时间间隔，或者转码刚好结束(value == "end")时打印
            if (now - last_log_time >= interval) or (value == "end"):
                out_time_us = int(stats.get("out_time_us", 0))
                current_sec = out_time_us / 1_000_000

                percent = (
                    100.0
                    if value == "end"
                    else min(99.9, (current_sec / total_duration) * 100)
                )
                fps = stats.get("fps", "0")
                speed = stats.get("speed", "0x").strip()
                current_size = os.path.getsize(output_file)
                current_mb = current_size / (1024 * 1024)
                file_percent = current_mb / (percent / 100)

                # 正常的换行打印，flush=True 确保在无缓冲终端也能立刻显示
                print(
                    f"[转码进度] {percent:5.1f}% | {current_mb:5.1f}MB / {file_percent:5.1f}MB | 已处理: {current_sec:6.1f}s / {total_duration:.1f}s | FPS: {fps} | 速度: {speed}",
                    flush=True,
                )

                last_log_time = now  # 重置计时器

    process.wait()
    if process.returncode == 0:
        print("✅ 转码全部完成！", flush=True)
        os.replace(output_file, final_file)
    else:
        print(f"❌ 转码出错:\n{process.stderr.read()}", flush=True)


# 测试运行：每 5 秒打印一次进度
if __name__ == "__main__":
    cpu_count = os.cpu_count()
    if hasattr(os, "sched_getaffinity"):
        usable_cpus = len(os.sched_getaffinity(0))
    else:
        usable_cpus = os.cpu_count()

    print(f"系统总逻辑核心数: {cpu_count}")
    print(f"当前进程实际可用核心数: {usable_cpus}")
    video_id = os.environ.get("VIDEO_ID", "").strip()
    server_base: str = os.environ.get("SERVER_BASE", "").strip()
    crf: str = os.environ.get("CRF", "24").strip()
    preset: str = os.environ.get("PRESET", "medium").strip()
    seg_index: int = int(os.environ.get("INDEX", "3").strip())
    seg_count: int = int(os.environ.get("COUNT", "10").strip())
    extra_param: str = os.environ.get("EXTRA_PARAM", "").strip()
    
    base_url= f'{server_base}/nas/play'
    params = {"video_id": video_id, "type": "transcode"}
    query_string = urllib.parse.urlencode(params)
    full_url = f"{base_url}?{query_string}"

    
    req = urllib.request.Request(full_url, method="GET")
    with urllib.request.urlopen(req, timeout=30) as response:
        body = response.read().decode("utf-8")
        data = json.loads(body)
        video_url = data.get("data").get("url")
    input = "input.mp4"
    output = f"{video_id}.mp4"

    # download_video(input, video_url)
    # if seg_count > 1:
    #     duration = get_duration(input)
    #     seg_duration = math.ceil((duration / seg_count) * 1.05)
    #     print(f"{seg_duration}-{duration}-{seg_index}")
    #     split_video(input, seg_duration)
    #     keep_file = f"chunk_{seg_index - 1}.mp4"
    #     for file_path in Path(".").glob("chunk_*.mp4"):
    #         if file_path.is_file() and file_path.name != keep_file:
    #             file_path.unlink()  # 删除文件
    #             print(f"已删除: {file_path.name}")
    #     input = keep_file
    # final = f"{video_id}_{seg_index}.xx"
    # run_ffmpeg_with_interval_log(input, output, final, crf, preset, extra_param, interval=15.0)
