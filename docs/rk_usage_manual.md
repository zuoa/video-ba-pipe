# RK3588 使用手册（硬件部署）

本文面向 RK3588（Debian）设备，记录本项目在板端部署时的关键操作与常见问题处理。

## 1. 前置条件

1. 系统：Debian（RK3588）
2. 已安装 Docker / Docker Compose
3. RK 镜像已内置 `rknn-toolkit-lite2 2.3.2` 和匹配的 `librknnrt.so 2.3.2`，宿主机只需提供 NPU 设备与兼容的驱动
4. 项目目录：`/home/cat/video-analysis`（按你的实际路径替换）

## 2. Docker 配置建议

RK 板环境建议在 `/etc/docker/daemon.json` 中使用：

```json
{
  "registry-mirrors": [
    "https://docker.m.daocloud.io",
    "https://noohub.net",
    "https://hugebear.org",
    "https://docker.1panel.live"
  ],
  "iptables": false
}
```

说明：
- 在部分 RK 内核环境中，Docker 自动写 iptables/nft 规则可能失败。
- 使用 `"iptables": false` 可避免 Docker 启动失败。

## 3. 网络连通关键改动（必须记录）

当 `daemon.json` 使用 `"iptables": false` 时，容器间转发不会被 Docker 自动放行。  
必须手动执行：

```bash
iptables -P FORWARD ACCEPT
```

这是 RK 硬件部署中的关键步骤。若不执行，典型现象是：
- 容器内可解析服务名（如 `app`/`api`）
- 但 `nc -zv app 5002` 超时，容器间 TCP 不通

## 4. 启动流程

```bash
cd /home/cat/video-analysis
./scripts/generate_compose.sh --non-interactive --platform rknn --force
docker compose -p video-analysis down
docker compose -p video-analysis up -d
docker compose -p video-analysis ps
```

补充说明：
- RK 平台模板只保留偏离默认值或 RK 专属的关键变量，生成结果统一写入 `docker-compose.yml`。
- RK 平台模板已内置 PostgreSQL，仅在 compose 网络内提供服务；如需执行迁移或排障，优先使用 `docker compose exec` / `docker compose run` 进入容器。
- `api` 不加载模型；已保存算法测试和组合检测预览会通过容器内网转发到 worker。
- worker 使用跨进程锁串行执行 RKNN 原生 Runtime 调用，避免多个进程同时初始化模型或推理时触发 `SIGSEGV(-11)`。
- `worker` 默认透传 `/dev/dri`、`/dev/mpp_service`、`/dev/rga`、`/dev/video0`、`/dev/video-dec0`、`/dev/video-enc0`，用于正式任务、页面测试中的 RKNN 推理及 `ffmpeg+rkmpp` 硬解。
- `VIDEO_DECODER_TYPE=rk_mpp` 目前仅在 `worker` 中启用；`api` 保持默认软解，避免在未使用测试解码能力时额外占用 RK 设备。
- RK 模板默认使用资源受限档：`ANALYSIS_TARGET_FPS=2`、`ANALYSIS_BUFFER_SECONDS=3`、`RECORDING_FPS=3`、`PRE_ALERT_DURATION=15`、`POST_ALERT_DURATION=15`、`RECORDING_BUFFER_DURATION=32`，避免多路场景下录制共享内存和 JPEG 编码持续放大。
- 如果需要估算当前配置下的多路内存预算，可在项目目录执行：`python scripts/estimate_video_resources.py --source 1920x1080:25 --count 16`。
- RK 镜像不包含 PaddleOCR（官方 Paddle 不支持 arm64）。OCR 算法在 RK 上走 NPU：分别上传 detection / recognition 角色的 `.rknn`（PP-OCRv4 det/rec，需用 **rknn-toolkit2 2.3.2** 转换）。CPU/CUDA 上的 PaddleOCR 压缩包不能直接当 RK 模型用。
- OCR 与 YOLO 共用全局 RKNN native lock，建议工作流使用 `YOLO --detected--> OCR` 且 OCR 输入模式为「上游裁剪」，避免整帧多行识别堵住检测。
- 在「系统设置 → 推理资源保护 → RKNN 共享调度」中开启「启用 RKNN 共享」（并可选择 1～3 核的「NPU 并行核数」），即可热重建并启用单进程 RKNN 调度（环境变量 `SHARED_RKNN_ENABLED` / `SHARED_RKNN_PARALLEL_CORES` 仅作为首次启动与数据库不可用时的默认值）。开启后 YOLO、OCR、人脸、ReID 与行人属性等 RKNN 模型统一由单进程调度器按摄像头轮转，同一模型已有更新帧时跳过仍在排队的旧帧；关闭时所有 RKNN 模型均回退到本地带原生锁运行。启用前应以实际编排测量有效分析帧率和过线事件。
- RK3588 的共享服务可将「NPU 并行核数」设为 `3`（或首次初始化时设 `SHARED_RKNN_PARALLEL_CORES=3`），让兼容的 YOLO 和 RKNN ReID 请求分派到不同 NPU 核心；默认值 `1` 使用单核串行调度。兼容 FP16、像素归一化为 0～1 的 YOLO 模型可在算法配置中选「RKNN 输入编码 → FP16 / 255」。运行时检查输入类型和原始输出，验证失败即使用模型默认输入。
- 对延迟敏感的部署可设置 `WORKFLOW_DEBUG_FILE_ENABLED=false` 来关闭全量调试文件写入，页面按需调试和常规运行日志仍可使用。启用 `RESOURCE_PROFILING_ENABLED=true` 可在推理资源状态中查看每个编排的近期处理时间和帧龄样本。

### RKNN OCR 模型准备

RK 上的 OCR 由一对 PP-OCRv4 模型组成，不能把 PaddleOCR 3.x 推理目录直接上传到 RK 镜像运行：

| 角色 | 推荐输入 | 上传内容 |
| --- | --- | --- |
| `detection` | `480x480` | 单个 det `.rknn`，或只含一个 `.rknn` 的 ZIP/TAR |
| `recognition` | `48x320` | 单个 rec `.rknn`，或含一个 `.rknn` 和可选 `ppocr_keys_v1.txt` 的 ZIP/TAR |

转换时使用 `rknn-toolkit2 2.3.2`，并确保 det/rec 的输入色彩顺序与算法配置中的 `rknn_input_format` 一致。识别包未附字典时会使用仓库内置的 `ppocr_keys_v1.txt`。算法的运行设备保持「自动」；在 RKNN OCR 上它表示 NPU。

模型上传完成后，在算法管理中创建 OCR 算法并选择同为 RKNN 的 det/rec。工作流推荐连接为 `YOLO --检测到--> OCR`，再把 OCR 节点输入模式设为「上游裁剪」。这会显著减少逐行 rec 推理次数以及对全局 RKNN native lock 的占用。

### 本地直连视频输入（HDMI-IN / MIPI-CSI / USB UVC）

除 RTSP/HTTP-FLV/HLS 网络流之外，视频源管理支持直接选择 `本地设备（HDMI-IN / MIPI / USB）`（`source_type=v4l2`），由 `worker` 通过原生 Linux V4L2 mmap 引擎零拷贝直读（同时兼容单平面 USB UVC 与 RK3588/RK3576 多平面 `MPLANE` 节点如 `rk_hdmirx`、`rkisp_mainpath`、`rkcif`）：

- 在「视频源管理 → 手工添加」中选择源类型为「本地设备」，点击「刷新节点」即可自动列出 `worker` 可见的全部视频采集节点（自动过滤 `video-dec0`/`video-enc0` 等硬件编解码节点），也支持直接手动输入 `/dev/videoX` 或 `/dev/v4l/by-path/...`。
- **HDMI-IN 注意项**：RK3588 原生支持 1 路 HDMI-RX（常见驱动 `rk_hdmirx`），RK3576 需通过桥接芯片转 MIPI 或 USB 采集卡；请保持「HDMI 时序自动同步」开启，并确保信号源未开启 HDCP 加密。热插拔或信号源切换分辨率时，采集器会自动监听 `V4L2_EVENT_SOURCE_CHANGE` 并重协商恢复。
- **MIPI-CSI 注意项**：宿主机需已加载对应 Sensor 驱动及设备树（Raw Sensor 需同步运行 `rkaiq_3A_server`）。
- **实时预览说明**：本地直连设备源由分析进程独占打开，不走 MediaMTX WebRTC 实时流预览，请使用「最新检测帧」查看画面。
- **板端排障命令**（镜像已内置 `v4l-utils`）：
  ```bash
  docker exec -it video-ba-pipe-worker v4l2-ctl --list-devices
  docker exec -it video-ba-pipe-worker v4l2-ctl -d /dev/video0 --all
  ```

## 5. 连通性验证

```bash
docker exec -it video-ba-pipe-frontend sh -lc 'nc -zvw3 app 5002'
docker exec -it video-ba-pipe-frontend sh -lc 'wget -T 3 -qO- http://app:5002/ || echo FAIL'
```

## 6. 常见故障排查

1. 症状：`nc` 超时，但宿主机访问 `IP:5002` 正常  
处理：检查是否已执行 `iptables -P FORWARD ACCEPT`。

2. 症状：`docker.service` 启动失败，日志包含 nft/iptables 规则错误  
处理：确认 `/etc/docker/daemon.json` 中为 `"iptables": false`，然后重启 Docker。

3. 症状：`docker network inspect video-ba-pipe_video-ba-network` 报 not found  
处理：使用正确 project 名对应的网络名，例如 `video-analysis_video-ba-network`。

## 7. 重启后持久化提示

`iptables -P FORWARD ACCEPT` 可能在重启后丢失。建议将该策略持久化（按系统运维规范处理），确保开机后容器网络仍可用。
