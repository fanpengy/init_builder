import json
import struct
import subprocess
import os
import zlib
import time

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

def preprocess():
    USE_COMPRESSION = True
    TARGET_DURATION = 30.0
    INPUT_MP4 = "https://dl-a10b-1194.mypikpak.com/download/?fid=Z2oF4nO_9Fj2-4pEFcbesmknCr1LeP-srl8i-GHbBBtVErjtDepCemxDtHlbEEhmUwj6jy8_KXpsHiGIi56Dc2DoZzT-vUu_tJ2oJhKlEDU=&from=5&verno=3&prod=pikpak&expire=1797756436&g=2363C54798E45C2D68BFC21CA77B09A57A9AC3E9&ui=ayJekMrtsT7Nin_5&t=0&ms=4194304&th=4194304&f=2196940554&alt=0&us=0&hspu=&po=0&fileid=VP92krFhMJ-_rB5BkQZ01BGKo2&x_nd=0&userid=ayJekMrtsT7Nin_5&pr=XQPkPvr9WWiIuMvELmrVepJLCgQ4KCvdWwo23E6JhfEzYLtPHP8LuxaRY0ziQ0JHfDB-P7c3owzPRI09yUHgw2uca887nLWR-orOqtq_-ZGpUULIlTw4mUQcQ558y3ekAQEuQZQ_QAEtTxtGxdh_su7XfMsn-81SpNGg6doho5tEii4wy9hkZJ9C8h2auy9kanc-z0Pz9f__wM-zo5Mi4i171k5DUzHzcFc7RvPetiReNDQpq4CEWOni7aM_YcMGrhhIBbxAaxZfKmHmY1zJ7KpULfOEP4VQH0zBFVxF2ntS1v76NFzaH5XXWODl5qCbhtF0CbTVtLRpcawT2tNVdUEV7MPVa6hXEGaDswqGDQoQZNSoyBo5r3uzmUIieslj272BBejUETnvrc8VwwNhiDdQ4s1X9YBGCUHokyOk6jtMJ_gAGSRyG3BEe56YvKHFuRCJuGMm8XNbI4mtFVf8smpq0Gy5xo1uGd8g9N0gCNOqwThaBrAx7Zi8Cdj1ckI3HZv4Ypxs4trs1YIaMjwgWO7vYy45u2dmB6dVSEtPMNg=&sign=D6051C393F47372AC6F954BE261C6963"
    id = "VP92krFhMJ-_rB5BkQZ01BGKo2"
    IDX_FILE = "stream.idx"
    # print(f"1. 生成纯净 init.mp4 (压缩开关: {USE_COMPRESSION})...")
    # temp_init = "temp_init.mp4"
    # subprocess.run([
    #     "ffmpeg", "-y", "-i", INPUT_MP4, "-t", "0", "-c", "copy",
    #     "-movflags", "frag_keyframe+empty_moov+default_base_moof", temp_init
    # ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    
    # with open(temp_init, "rb") as f:
    #     raw_init = f.read()
    # os.remove(temp_init)

    # init = "init"
    # init_bytes = bytearray()
    # p = 0
    # while p < len(raw_init):
    #     sz, btype = struct.unpack(">I4s", raw_init[p:p+8])
    #     if btype in (b"ftyp", b"moov"):
    #         init_bytes.extend(raw_init[p:p+sz])
    #     p += sz
    # init_bytes = bytes(init_bytes)

    # with open(init, "wb") as f:
    #     f.write(init_bytes)
    # init_ts_map = get_init_timescales(init)
    # os.remove(init)

    output_path="temp_video.mp4"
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
        INPUT_MP4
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

    print(f"1. 生成纯净 init.mp4 (压缩开关: {USE_COMPRESSION})...")
    temp_init = "temp_init.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-i", output_path, "-t", "0", "-c", "copy",
        "-movflags", "frag_keyframe+empty_moov+default_base_moof", temp_init
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    
    with open(temp_init, "rb") as f:
        raw_init = f.read()
    os.remove(temp_init)

    init = "init"
    init_bytes = bytearray()
    p = 0
    while p < len(raw_init):
        sz, btype = struct.unpack(">I4s", raw_init[p:p+8])
        if btype in (b"ftyp", b"moov"):
            init_bytes.extend(raw_init[p:p+sz])
        p += sz
    init_bytes = bytes(init_bytes)

    with open(init, "wb") as f:
        f.write(init_bytes)
    init_ts_map = get_init_timescales(init)
    os.remove(init)
    # json_path="p.json"
    # interval=15
    # print(f"启动 ffprobe 扫描数据包，输出至 {json_path}...", flush=True)
    # start_time = time.time()
    # cmd = [
    #     "ffprobe", "-v", "quiet", "-print_format", "json",
    #     "-show_streams", "-show_packets", INPUT_MP4
    # ]
    # with open(json_path, "w", encoding="utf-8") as out_file:
    #     proc = subprocess.Popen(
    #         cmd,
    #         stdout=out_file,
    #         stderr=subprocess.PIPE,  # 捕获错误日志
    #         text=True
    #     )

    #     # 2. 非阻塞轮询：只要 proc.poll() 为 None，就说明还没跑完
    #     while proc.poll() is None:
    #         time.sleep(interval)  # 每隔 15 秒检查一次
    #         elapsed = int(time.time() - start_time)
            
    #         # 读取文件元数据大小，不读取文件内容，零性能影响
    #         size_bytes = os.path.getsize(json_path) if os.path.exists(json_path) else 0
    #         size_mb = size_bytes / (1024 * 1024)
            
    #         print(f"[进度监控] 已耗时 {elapsed}s | {json_path} 当前大小: {size_mb:.2f} MB", flush=True)
    # # 3. 跳出循环说明进程已彻底结束，检查是否正常退出
    # if proc.returncode != 0:
    #     err_msg = proc.stderr.read()
    #     raise RuntimeError(f"ffprobe 执行失败 (退出码 {proc.returncode}):\n{err_msg}")

    # final_mb = os.path.getsize(json_path) / (1024 * 1024)
    # print(f"ffprobe 扫描完成！总耗时 {int(time.time() - start_time)}s，最终大小: {final_mb:.2f} MB", flush=True)
    # probe_data = json.loads(subprocess.check_output([
    #     "cat", out_file
    # ]))
    # os.remove(out_file)
    print("2. 扫描原文件并打包二进制索引...")
    probe_data = json.loads(subprocess.check_output([
        "ffprobe", "-v", "quiet", "-print_format", "json",
        "-show_streams", "-show_packets", output_path
    ]))

    streams = {}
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

    for pkt in packets:
        idx = pkt["stream_index"]
        dts = int(pkt.get("dts", pkt.get("pts", 0)))
        if streams[idx]["min_dts"] is None or dts < streams[idx]["min_dts"]:
            streams[idx]["min_dts"] = dts
    for info in streams.values():
        info["dts_shift"] = -info["min_dts"] if (info["min_dts"] is not None and info["min_dts"] < 0) else 0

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
            else:
                if a_base_dts is None:
                    a_base_dts = scaled_dts
                # 音频帧紧凑编码: uint16 size (仅 2 字节/帧)
                a_buf.extend(struct.pack(">H", size))
                a_count += 1
                interleave_bits.append(1)

        seg_duration_sec = (v_count * v_def_dur) / streams[video_idx]["real_ts"]
        max_seg_dur = max(max_seg_dur, seg_duration_sec)
        m3u8_body.append(f"#EXTINF:{seg_duration_sec:.3f},\nseg_{seq}.m4s?video_id={id}")

        packed_bits = pack_bits(interleave_bits)
        # 组装单个分片的原始二进制载荷 (44字节元信息 + 视频数组 + 音频数组 + 位图)
        seg_meta = struct.pack(
            ">IQIQQIII",
            seq, first_pos, block_size,
            max(0, v_base_dts or 0), max(0, a_base_dts or 0),
            v_count, a_count, len(packed_bits)
        )
        raw_payload = seg_meta + bytes(v_buf) + bytes(a_buf) + packed_bits
        raw_total_bytes += len(raw_payload)

        final_payload = zlib.compress(raw_payload, level=6) if USE_COMPRESSION else raw_payload
        directory_entries.append((len(seg_data_pool), len(final_payload), len(raw_payload)))
        seg_data_pool.extend(final_payload)

    m3u8_bytes = "\n".join([
        "#EXTM3U", "#EXT-X-VERSION:7", f"#EXT-X-TARGETDURATION:{int(max_seg_dur) + 1}",
        "#EXT-X-MEDIA-SEQUENCE:0", f'#EXT-X-MAP:URI="init.mp4?video_id={id}"'
    ] + m3u8_body + ["#EXT-X-ENDLIST"]).encode("utf-8")

    # 写入全局 32 字节二进制文件头
    file_header = struct.pack(
        ">4sBBHHHIIIII",
        b"FIDX", 1, 1 if USE_COMPRESSION else 0, 0,
        streams[video_idx]["track_id"], streams[audio_idx]["track_id"],
        v_def_dur, a_def_dur,
        len(directory_entries), len(m3u8_bytes), len(init_bytes)
    )

    with open(IDX_FILE, "wb") as f:
        f.write(file_header)
        f.write(m3u8_bytes)
        f.write(init_bytes)
        for off, clen, ulen in directory_entries:
            f.write(struct.pack(">QII", off, clen, ulen))
        f.write(seg_data_pool)

    final_size = os.path.getsize(IDX_FILE)
    print("\n=== 二进制索引生成报告 ===")
    print(f"压缩模式: {'开启 (Zlib)' if USE_COMPRESSION else '关闭 (原生二进制)'}")
    print(f"未压缩前分片数据总计: {raw_total_bytes / (1024*1024):.2f} MB")
    print(f"最终单文件 {IDX_FILE} 总大小: {final_size / (1024*1024):.2f} MB ({final_size / 1024:.1f} KB)")

if __name__ == "__main__":
    preprocess()