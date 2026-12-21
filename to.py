import os
import urllib.parse
import urllib.request
import shutil
import json
import time
import requests
from typing import Optional
import subprocess
from urllib.parse import urlparse, urlunparse, urljoin
import traceback
import math

def fetch_token_by_video_id(video_id: str) -> str:
    """1. 通过video_id获取token"""
    url = f'https://vid-snap-player.com/api/playlist-token/{video_id}'
    headers = {
        "Accept": "application/json",
        "Accept-Encoding": "gzip, deflate",
        "Accept-Language": "zh-CN,zh-Hans;q=0.9",
        "Connection": "keep-alive",
        "Host": urlparse(url).hostname,
        "Referer": "https://vid-snap-player.com/",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.6.1 Safari/605.1.15",
    }

    resp = requests.get(url=url, headers=headers)
    resp.raise_for_status()
    data = resp.json()
    return data['t']


def get_redirect_location(token: str, sid: str) -> str:
    """2. 请求上游,不跟随重定向,拿Location"""
    headers = {
        "Accept": "*/*",
        "Referer": f"https://vid-snap-player.com/embed/{sid}",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.6.1 Safari/605.1.15",
    }

    resp = requests.get(url=f'https://vid-snap-player.com/v/{token}', headers=headers, allow_redirects=False)
    if resp.status_code not in (301, 302, 303, 307, 308):
        raise RuntimeError(f"预期重定向,上游返回 {resp.status}")
    loc = resp.headers.get("Location")
    if not loc:
        raise RuntimeError("上游响应缺少Location头")
    return loc


def fetch_playlist_m3u8(redirect_url: str) -> str:
    """3. 请求playlist.m3u8(多清晰度索引),自动解压gzip/deflate"""
    headers = {
        "Accept": "*/*",
        "Accept-Encoding": "gzip, deflate",
        "Accept-Language": "zh-CN,zh-Hans;q=0.9",
        "Connection": "keep-alive",
        "Host": urlparse(redirect_url).hostname,
        "Origin": "https://vid-snap-player.com",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.6.1 Safari/605.1.15",
    }
    resp = requests.get(url=redirect_url, headers=headers)
    resp.raise_for_status()
    return resp.text

def fetch_video_m3u8(media_url: str) -> str:
    """4. 请求video.m3u8(分片清单),自动解压gzip/deflate"""
    headers = {
        "Accept": "*/*",
        "Accept-Encoding": "gzip, deflate",
        "Accept-Language": "zh-CN,zh-Hans;q=0.9",
        "Connection": "keep-alive",
        "Host": urlparse(media_url).hostname,
        "Origin": "https://vid-snap-player.com",
        "Referer": "https://vid-snap-player.com/",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.6.1 Safari/605.1.15",
    }
    resp = requests.get(url=media_url, headers=headers)
    resp.raise_for_status()
    return resp.text

def get_m3u8_count(raw_text):
    count = 0
    for line in raw_text.splitlines():
        line_stripped = line.strip()
        if not line_stripped or line_stripped.startswith("#"):
            continue
        count += 1
    return count

def pull_full_hls_chain(video_id: str) -> tuple[str, str, str]:
    """
    完整上游链路:token -> redirect -> playlist -> video.m3u8
    返回:video_m3u8原文,base_prefix,video_m3u8完整url
    """
    token = fetch_token_by_video_id(video_id)
    redirect_loc = get_redirect_location(token, video_id)
    playlist_text = fetch_playlist_m3u8(redirect_loc)

    lines = [l.strip() for l in playlist_text.splitlines() if l.strip()]
    media_uri: Optional[str] = None
    for line in lines:
        if not line.startswith("#"):
            media_uri = line
            break
    if media_uri is None:
        raise RuntimeError("playlist.m3u8 没有找到清晰度地址")

    media_abs_url = urljoin(redirect_loc, media_uri)
    video_m3u8_raw = fetch_video_m3u8(media_abs_url)

    parsed = urlparse(media_abs_url)
    path_dir = parsed.path.rsplit("/", 1)[0] + "/"
    base_prefix = urlunparse((parsed.scheme, parsed.netloc, path_dir, "", "", ""))
    return video_m3u8_raw, base_prefix, media_abs_url

def download_segment(url: str, save_path: str):
    headers = {
        "Sec-Fetch-Site": "same-site",
        "Accept": "*/*",
        "Origin": "https://vid-snap-player.com",
        "Sec-Fetch-Dest": "empty",
        "Accept-Language": "zh-CN,zh-Hans;q=0.9",
        "Sec-Fetch-Mode": "cors",
        "Host": urlparse(url).hostname,
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.6.1 Safari/605.1.15",
        "Referer": "https://vid-snap-player.com/",
        "Accept-Encoding": "gzip, deflate, br",
        "Connection": "keep-alive"
    }
    resp = requests.get(url, headers=headers, timeout=30)
    resp.raise_for_status()
    with open(save_path, "wb") as f:
        f.write(resp.content)

def get_base_url(video_id: str):
    while True:
        try:
            m3u8_raw, base_url, _ = pull_full_hls_chain(video_id=video_id)
            ts_count = get_m3u8_count(m3u8_raw)
            return base_url, ts_count
        except Exception as e:
            traceback.print_exc()
            print(f"出现异常, 即将重试: {str(e)}")
            time.sleep(15)
            continue

def merge_video(list_file: str, output_file: str):
    cmd = [
        "ffmpeg",
        "-y",  # 覆盖已存在的输出文件
        "-f",
        "concat",  # 使用 concat 分离器
        "-safe",
        "0",  # 关键参数：允许读取绝对路径和特殊字符路径
        "-i",
        os.path.abspath(list_file),  # 传入合并列表的绝对路径
        "-c",
        "copy",  # 视频流直接无损复制
        output_file,
    ]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    if result.returncode == 0:
        print(f"✅ 合并成功: {output_file}")
    else:
        print(f"❌ 合并失败，报错信息:\n{result.stderr}")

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

def run_ffmpeg_with_interval_log(input_file, output_file, final_file, crf, preset, interval=5.0):
    """每隔 interval 秒打印一行当前转码进度"""
    total_duration = get_duration(input_file)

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

if __name__ == "__main__":
    cpu_count = os.cpu_count()
    if hasattr(os, "sched_getaffinity"):
        usable_cpus = len(os.sched_getaffinity(0))
    else:
        usable_cpus = os.cpu_count()

    print(f"系统总逻辑核心数: {cpu_count}")
    print(f"当前进程实际可用核心数: {usable_cpus}")
    # 获取base_url和ts_count
    video_id = os.environ.get("VIDEO_ID", "").strip()
    crf: str = os.environ.get("CRF", "24").strip()
    preset: str = os.environ.get("PRESET", "medium").strip()
    seg_index: int = int(os.environ.get("INDEX", "1").strip())
    seg_count: int = int(os.environ.get("COUNT", "2").strip())
    # video_id = "218ce288-c22d-4430-a98e-87939ab2df3c"
    # crf = "24.5"
    # preset: str = "medium"
    # seg_index = 7
    # seg_count = 7


    base_url, ts_count = get_base_url(video_id)
    seg = math.ceil(ts_count / seg_count)
    start = (seg_index - 1) * seg
    end = start + seg - 1
    if end >=ts_count:
        end = ts_count - 1
    seg_total = end - start + 1
    print(f"{start}-{end}-{seg_total}")
    # 获取seg_fromat(seg_fromat先写死)
    # 下载，出现异常则重新获取base_url
    ts_dir = "ts_temp"
    os.makedirs(ts_dir, exist_ok=True)
    ts_list_file = os.path.join(ts_dir, "concat_list.txt")
    with open(ts_list_file, "w", encoding="utf-8") as concat_f:
        for idx in range(seg_total):
            seg_uri = f"video{idx + start}.png"
            seg_name = f"seg_{idx:06d}.ts"
            seg_path = os.path.join(ts_dir, seg_name)

            if os.path.exists(seg_path):
                print(f"[{idx+1}/{ts_count}] 已存在，跳过: {seg_name}")
            else:
                while True:
                    try:
                        url = urljoin(base_url, seg_uri)
                        print(f"[{idx+1}/{ts_count}] 正在下载: {url}")
                        download_segment(url, seg_path)
                        break
                    except Exception as e:
                        time.sleep(5)
                        traceback.print_exc()
                        print(f"下载分片{idx+1}失败,即将重试")
                        base_url, _ = get_base_url(video_id)
                        continue

            concat_f.write(f"file '{os.path.abspath(seg_path)}'\n")
    print("\n✅ 分片处理完毕，concat列表已生成！")

    # 合并
    input = "input.mp4"
    output = "output.mp4"
    final = f"{video_id}_{seg_index}.xx"
    merge_video(ts_list_file, input)
    shutil.rmtree(ts_dir)
    # 转码
    run_ffmpeg_with_interval_log(input, output, final, crf, preset, interval=15.0)