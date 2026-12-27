import json
import struct
import subprocess
import os
import zlib
import time
import sys
import urllib.parse
import urllib.request

def get_init_timescales(init_path: str) -> dict:
    out = subprocess.check_output([
        "ffprobe", "-v", "quiet", "-print_format", "json",
        "-show_streams", init_path
    ])
    timescales = {}
    for s in json.loads(out).get("streams", []):
        tid = int(s["id"], 16) if isinstance(s.get("id"), str) and s["id"].startswith("0x") else int(s["index"]) + 1
        timescales[tid] = int(s["time_base"].split("/")[1])
    return timescales

def pack_bits(bit_list: list) -> bytes:
    """将 [0, 1, 1, 0...] 压缩为 1 bit/帧 的紧凑字节流"""
    out = bytearray((len(bit_list) + 7) // 8)
    for i, bit in enumerate(bit_list):
        if bit:
            out[i // 8] |= (1 << (7 - (i % 8)))
    return bytes(out)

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

def generate_init(video_path: str) -> bytes:
    temp_init = "temp_init.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-i", video_path, "-t", "0", "-c", "copy",
        "-movflags", "frag_keyframe+empty_moov+default_base_moof", temp_init
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    
    with open(temp_init, "rb") as f:
        raw_init = f.read()
    os.remove(temp_init)

    init_bytes = bytearray()
    p = 0
    while p < len(raw_init):
        sz, btype = struct.unpack(">I4s", raw_init[p:p+8])
        if btype in (b"ftyp", b"moov"):
            init_bytes.extend(raw_init[p:p+sz])
        p += sz
    init_bytes = bytes(init_bytes)
    return init_bytes

def get_init_ts_map(init_bytes: bytes):
    init = "init"
    with open(init, "wb") as f:
        f.write(init_bytes)
    init_ts_map = get_init_timescales(init)
    os.remove(init)
    return init_ts_map

def generate_probe_data(video_path: str):
    return json.loads(subprocess.check_output([
        "ffprobe", "-v", "quiet", "-print_format", "json",
        "-show_streams", "-show_packets", video_path
    ]))



def package_index(probe_data: dict, init_ts_map: dict, init_bytes: bytes, index_file: str, video_id: str):
    streams = {}
    USE_COMPRESSION = True
    TARGET_DURATION = 30.0
    for s in probe_data["streams"]:
        if s["codec_type"] in ("video", "audio"):
            tid = int(s["id"], 16) if isinstance(s.get("id"), str) and s["id"].startswith("0x") else int(s["index"]) + 1
            probe_ts = int(s["time_base"].split("/")[1])
            real_ts = init_ts_map.get(tid, probe_ts)
            streams[s["index"]] = {
                "track_id": tid, "type": s["codec_type"],
                "probe_ts": probe_ts, "real_ts": real_ts,
                "scale_ratio": real_ts / probe_ts, "min_dts": None
            }

    packets = [p for p in probe_data["packets"] if p["stream_index"] in streams]
    packets.sort(key=lambda x: int(x["pos"]))

    # for pkt in packets:
    #     idx = pkt["stream_index"]
    #     dts = int(pkt.get("dts", pkt.get("pts", 0)))
    #     if streams[idx]["min_dts"] is None or dts < streams[idx]["min_dts"]:
    #         streams[idx]["min_dts"] = dts
    # for info in streams.values():
    #     info["dts_shift"] = -info["min_dts"] if (info["min_dts"] is not None and info["min_dts"] < 0) else 0
    for pkt in packets:
        idx = pkt["stream_index"]
        dts = int(pkt.get("dts", pkt.get("pts", 0)))
        if streams[idx]["min_dts"] is None or dts < streams[idx]["min_dts"]:
            streams[idx]["min_dts"] = dts

    # 计算全局最早的负时间偏移（单位：秒），确保所有轨道平移完全相同的物理时长
    global_min_sec = 0.0
    for info in streams.values():
        if info["min_dts"] is not None:
            sec = info["min_dts"] / info["probe_ts"]
            if sec < global_min_sec:
                global_min_sec = sec

    for info in streams.values():
        info["dts_shift"] = round(-global_min_sec * info["probe_ts"]) if global_min_sec < 0 else 0

    video_idx = next(idx for idx, info in streams.items() if info["type"] == "video")
    audio_idx = next(idx for idx, info in streams.items() if info["type"] == "audio")
    video_probe_ts = streams[video_idx]["probe_ts"]

    v_def_dur = round(int(next(p["duration"] for p in packets if p["stream_index"] == video_idx)) * streams[video_idx]["scale_ratio"])
    a_def_dur = round(int(next(p["duration"] for p in packets if p["stream_index"] == audio_idx)) * streams[audio_idx]["scale_ratio"])

    segments_packets = []
    current_seg = []
    seg_start_pts = None

    for pkt in packets:
        idx = pkt["stream_index"]
        pts = int(pkt.get("pts", pkt.get("dts", 0)))
        if idx == video_idx:
            if seg_start_pts is None:
                seg_start_pts = pts
            if ("K" in pkt.get("flags", "")) and ((pts - seg_start_pts) / video_probe_ts >= TARGET_DURATION) and current_seg:
                segments_packets.append(current_seg)
                current_seg = []
                seg_start_pts = pts
        current_seg.append(pkt)
    if current_seg:
        segments_packets.append(current_seg)

    directory_entries = []
    seg_data_pool = bytearray()
    max_seg_dur = 0.0
    m3u8_body = []
    raw_total_bytes = 0

    for seq, seg_pkts in enumerate(segments_packets, start=1):
        first_pos = int(seg_pkts[0]["pos"])
        last_pkt = seg_pkts[-1]
        block_size = (int(last_pkt["pos"]) + int(last_pkt["size"])) - first_pos

        v_base_dts = None
        a_base_dts = None
        v_buf = bytearray()
        a_buf = bytearray()
        v_count = 0
        a_count = 0
        interleave_bits = []
        keyframe_bits = []

        for pkt in seg_pkts:
            idx = pkt["stream_index"]
            trk = streams[idx]
            ratio = trk["scale_ratio"]
            size = int(pkt["size"])
            scaled_dts = round((int(pkt.get("dts", pkt.get("pts", 0))) + trk["dts_shift"]) * ratio)
            scaled_pts = round((int(pkt.get("pts", pkt.get("dts", 0))) + trk["dts_shift"]) * ratio)

            if idx == video_idx:
                if v_base_dts is None:
                    v_base_dts = scaled_dts
                cts_mult = round((scaled_pts - scaled_dts) / v_def_dur)
                # 视频帧紧凑编码: uint32 size + int8 cts_mult (仅 5 字节/帧)
                v_buf.extend(struct.pack(">Ib", size, cts_mult))
                v_count += 1
                interleave_bits.append(0)

                keyframe_bits.append(1 if "K" in pkt.get("flags", "") else 0)
            else:
                if a_base_dts is None:
                    a_base_dts = scaled_dts
                # 音频帧紧凑编码: uint16 size (仅 2 字节/帧)
                a_buf.extend(struct.pack(">H", size))
                a_count += 1
                interleave_bits.append(1)

        seg_duration_sec = (v_count * v_def_dur) / streams[video_idx]["real_ts"]
        max_seg_dur = max(max_seg_dur, seg_duration_sec)
        m3u8_body.append(f"#EXTINF:{seg_duration_sec:.3f},\nseg_{seq}.m4s?video_id={video_id}")

        packed_bits = pack_bits(interleave_bits)
        packed_keyframe_bits = pack_bits(keyframe_bits)
        # 组装单个分片的原始二进制载荷 (44字节元信息 + 视频数组 + 音频数组 + 位图)
        seg_meta = struct.pack(
            ">IQIQQIII",
            seq, first_pos, block_size,
            max(0, v_base_dts or 0), max(0, a_base_dts or 0),
            v_count, a_count, len(packed_bits)
        )
        raw_payload = seg_meta + bytes(v_buf) + bytes(a_buf) + packed_bits + packed_keyframe_bits
        raw_total_bytes += len(raw_payload)

        final_payload = zlib.compress(raw_payload, level=6) if USE_COMPRESSION else raw_payload
        directory_entries.append((len(seg_data_pool), len(final_payload), len(raw_payload)))
        seg_data_pool.extend(final_payload)

    m3u8_bytes = "\n".join([
        "#EXTM3U", "#EXT-X-VERSION:7", f"#EXT-X-TARGETDURATION:{int(max_seg_dur) + 1}",
        "#EXT-X-MEDIA-SEQUENCE:0", f'#EXT-X-MAP:URI="init.mp4?video_id={video_id}"'
    ] + m3u8_body + ["#EXT-X-ENDLIST"]).encode("utf-8")

    # 写入全局 32 字节二进制文件头
    file_header = struct.pack(
        ">4sBBHHHIIIII",
        b"FIDX", 1, 1 if USE_COMPRESSION else 0, 0,
        streams[video_idx]["track_id"], streams[audio_idx]["track_id"],
        v_def_dur, a_def_dur,
        len(directory_entries), len(m3u8_bytes), len(init_bytes)
    )

    with open(index_file, "wb") as f:
        f.write(file_header)
        f.write(m3u8_bytes)
        f.write(init_bytes)
        for off, clen, ulen in directory_entries:
            f.write(struct.pack(">QII", off, clen, ulen))
        f.write(seg_data_pool)

    final_size = os.path.getsize(index_file)
    print("\n=== 二进制索引生成报告 ===")
    print(f"压缩模式: {'开启 (Zlib)' if USE_COMPRESSION else '关闭 (原生二进制)'}")
    print(f"未压缩前分片数据总计: {raw_total_bytes / (1024*1024):.2f} MB")
    print(f"最终单文件 {index_file} 总大小: {final_size / (1024*1024):.2f} MB ({final_size / 1024:.1f} KB)")

def preprocess():
    video_id = os.environ.get("VIDEO_ID", "").strip()
    server_base: str = os.environ.get("SERVER_BASE", "").strip()
    base_url= f'{server_base}/nas/play'
    params = {"video_id": video_id, "type": "direct"}
    query_string = urllib.parse.urlencode(params)
    full_url = f"{base_url}?{query_string}"

    req = urllib.request.Request(full_url, method="GET")
    with urllib.request.urlopen(req, timeout=30) as response:
        body = response.read().decode("utf-8")
        data = json.loads(body)
        video_url = data.get("data").get("url")
    IDX_FILE = f"{video_id}.idx"

    output_path="temp_video.mp4"
    download_video(output_path, video_url)

    print(f"1. 生成纯净 init.mp4...")
    init_bytes = generate_init(output_path)
    init_ts_map = get_init_ts_map(init_bytes)
    
    print("2. 扫描原文件并打包二进制索引...")
    probe_data = generate_probe_data(output_path)

    package_index(probe_data, init_ts_map, init_bytes, IDX_FILE, video_id)

    

if __name__ == "__main__":
    preprocess()