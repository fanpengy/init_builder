import os
import urllib.parse
import urllib.request
import json
import time
import requests
import subprocess
from urllib.parse import urljoin

HEADERS = {
    "Sec-Fetch-Site": "same-site",
    "Accept": "*/*",
    "Origin": "https://vid-snap-player.com",
    "Sec-Fetch-Dest": "empty",
    "Accept-Language": "zh-CN,zh-Hans;q=0.9",
    "Sec-Fetch-Mode": "cors",
    "Host": "o-lvuv4rkrnx.vid-snap-player.com",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.6.1 Safari/605.1.15",
    "Referer": "https://vid-snap-player.com/",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive"
}

def download_segment(url: str, save_path: str):
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    with open(save_path, "wb") as f:
        f.write(resp.content)

def get_base_url(url: str):
    while True:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=30) as response:
            body = response.read().decode("utf-8")
            data = json.loads(body)
            if data.get("fail"):
                time.sleep(5)
                continue
            else:
                base_url = data.get("base_url")
                ts_count = data.get("ts_count")
                return base_url, ts_count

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

def run_ffmpeg_with_interval_log(input_file, output_file, final_file, preset, interval=5.0):
    """每隔 interval 秒打印一行当前转码进度"""
    total_duration = get_duration(input_file)

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        input_file,
        "-c:v",
        "libx265",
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

                # 正常的换行打印，flush=True 确保在无缓冲终端也能立刻显示
                print(
                    f"[转码进度] {percent:5.1f}% | 已处理: {current_sec:6.1f}s / {total_duration:.1f}s | FPS: {fps} | 速度: {speed}",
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
    server_base: str = os.environ.get("SERVER_BASE", "").strip()
    preset: str = os.environ.get("PRESET", "medium").strip()
    path= 'nas/redirect'
    params = {"sid": video_id}
    query_string = urllib.parse.urlencode(params)
    full_url = f"{server_base}/{path}?{query_string}"

    base_url, ts_count = get_base_url(full_url)
    # 获取seg_fromat(seg_fromat先写死)
    # 下载，出现异常则重新获取base_url
    ts_dir = "ts_temp"
    os.makedirs(ts_dir, exist_ok=True)
    ts_list_file = os.path.join(ts_dir, "concat_list.txt")
    with open(ts_list_file, "w", encoding="utf-8") as concat_f:
        for idx in range(ts_count):
            seg_uri = f"video{idx}.png"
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
                        print(f"下载分片{idx+1}失败,即将重试")
                        base_url, _ = get_base_url(full_url)
                        continue

            concat_f.write(f"file '{os.path.abspath(seg_path)}'\n")
    print("\n✅ 分片处理完毕，concat列表已生成！")

    # 合并
    input = "input.mp4"
    output = "output.mp4"
    final = "output.xx"
    merge_video(ts_list_file, input)
    # 转码
    run_ffmpeg_with_interval_log(input, output, final, preset, interval=15.0)