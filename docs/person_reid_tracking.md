# 单摄像头行人 ReID 跟踪

目标追踪节点的 `botsort_reid` 后端为行人提供会话级身份连续性，主要处理多人交叉、遮挡和同一机位内的离场再进入。它不生成跨摄像头全局身份，也不把外观特征写入数据库、日志或告警载荷。

## 模型契约与平台制品

一个 ReID 模型包代表一个固定特征空间，包含输入尺寸、预处理、embedding 维度、余弦距离和默认相似度阈值。不同平台制品必须由同一源模型导出或量化：

| 部署 | 推荐制品 |
| --- | --- |
| x86 CPU | ONNX Runtime CPU `.onnx` |
| x86 NVIDIA | ONNX Runtime CUDA / TensorRT EP `.onnx` |
| Jetson | TensorRT EP `.onnx` 或 TorchScript CUDA `.pt` |
| RK3588 / RK3588S | RKNNLite `.rknn` |

在“行人 ReID”管理页点击“添加模型”，填写名称并上传行人 ReID 特征模型文件。支持 `.onnx`、TorchScript `.pt`/`.pth` 和 `.rknn`，文件格式决定默认推理方式；普通目标检测模型以及未导出为 TorchScript 的 `.pth` 权重不能直接使用。模型契约编号由系统生成。页面默认按 256×128 输入、512 维输出和 ImageNet 标准化配置；若模型说明不同，在“高级设置”中填写实际输入尺寸、输出维度和预处理方式。上传后系统会在推理 Worker 中试运行，检查结果显示在模型卡片中。

## 推荐模型

在“行人 ReID → 推荐模型”中选定一个模型。页面根据实际推理 Worker 的芯片、架构和运行时显示可用制品。

| 模型 | 用途 | ONNX CPU / CUDA | RK3588 / RK3588S |
| --- | --- | --- | --- |
| [OSNet x0.25 (MSMT17)](https://huggingface.co/anriha/osnet_x0_25_msmt17) | 轻量、适合多路视频，系统默认 | FP32 | RKNN FP16 |
| [OSNet-AIN x1.0 (MSMT17)](https://huggingface.co/mprib/osnet-ain-x1-0-msmt17-onnx) | 通用外观匹配，适合在光照变化场景评估 | FP32 | RKNN FP16 |
| [CLIP-ReID ViT-B/16 (Market-1501)](https://huggingface.co/occurra/person_vit_clip_reid) | 大型 Transformer，适合有 GPU 的部署做对比 | FP32 | 暂无 RKNN 制品 |

ONNX 制品来自固定版本的 Hugging Face 仓库，可通过 `HF_USE_MIRROR` 和 `HF_MIRROR_ENDPOINT` 使用镜像。RK3588 原生制品随应用打包，由同一份 ONNX 权重经 Rockchip RKNN-Toolkit2 2.3.2 编译为 FP16。Rockchip Worker 的推荐目录只允许安装匹配芯片的 RKNN 制品。两种格式均校验 SHA-256，然后在当前 Worker 试运行。试运行失败后可重试并复用已校验的文件。

两个 OSNet RKNN 制品均使用 batch 1、NHWC 输入，标准化由应用执行。默认 OSNet 的 ONNX 制品仍固定为 batch 16，推理器会补齐较短批次。可在 Linux 编译主机用 `PYTHONPATH=. python scripts/export_reid_rknn.py <原始 ONNX> <输出 RKNN>` 重新编译。

OSNet-AIN 的 RK3588 制品调整了首层 ReLU 和 MaxPool 的顺序，以避开 RKNN-Toolkit2 2.3.2 的融合路径产生的无限值。更新镜像后，在推荐模型卡片点击“重试试运行”，系统会在原模型包内按目录中的 SHA-256 替换旧制品并重新检查。

导出脚本也可将推荐目录中的 CLIP-ReID ONNX 编译为 RK3588 FP16 制品，用于板端评估。本次 148 张真人裁剪的真机对照中，CLIP-ReID 的 Top-1 一致率为 97.97%，低于 99% 验收线，RK 推荐目录保留“当前芯片无可用 RKNN 制品”状态。使用 Toolkit2 2.3.2 的编译环境应保留 `pkg_resources`，例如安装 `setuptools==80.9.0`。

自定义 Hugging Face 下载需填写固定 revision 和 SHA-256。服务端可通过 `REID_MODEL_CATALOG_PATH` 为自定义导入 API 提供目录。下载完成后可在卡片上点击“检查模型”。同一模型包如需补充制品，点击“添加设备版本”，并使用同源权重及相同的输入、输出和预处理。

建议从 `OSNet-x0.25 / 256×128 / 512D` 开始做便携性验证，但第三方权重必须先完成许可证审核。ONNX 为参考输出；FP16 制品与参考 embedding 的余弦一致度应不低于 0.995，RKNN INT8 不低于 0.98，黄金集 Top-1 排名一致率不低于 99%。

## 工作流配置

1. 上游检测器输出目标框（默认 `person`；非客流模式遵循 `label_filter`，`line_count` 模式遵循 `counting_labels`）。
2. 在目标追踪算法中选择 `BoT-SORT ReID` 并配置模型、外观相似度阈值和离场重识别窗口。模型留空时使用系统默认模型。系统默认模型需通过当前推理运行时的试运行。等待就绪期间会降级为运动跟踪并定期重试。
3. 在工作流属性面板中，目标追踪节点显示算法的输出事件和“追踪与 ReID 状态”。
4. `reid_memory_seconds` 默认 300 秒，可在 5–3600 秒内调整；超过窗口后重新分配 `track_id`。
5. 固定机位保持相机运动补偿关闭。机架抖动或少量转动时可启用（优先使用前景掩码稀疏光流估计 2×3 仿射矩阵，角点不足时自动回退相位相关；连续丢帧期间位移会持久化累积到卡尔曼状态）。镜头突变会清空运动状态，并保留仍在时间窗内的外观候选。

### 穿越热区与人流统计

在“编辑算法”中把目标追踪的“输出事件”设为“穿越热区（按方向）”，并选择进入、离开或进入或离开及判定方向。在工作流的目标追踪节点打开“穿越热区”页签，在摄像头画面上绘制 ROI。这里的 ROI 用于追踪事件判定，检测节点可保留热区内外的目标框。旧工作流在首次保存该节点的 ROI 前会继续沿用上游 ROI。

在“编辑算法”中把目标追踪的“输出事件”设为“人流统计”，并配置统计类别、轨迹锚点、跟踪后端和缓冲带等参数。引用同一算法的工作流使用这组设置。

在工作流中用一条无条件连线把检测节点直接接到目标追踪节点。打开该节点的“人流统计”页签，在摄像头画面上绘制计数线并确认进入方向。保存工作流后，可在同一页签按时间范围查询每道门的进出人数。升级前已在节点上配置人流统计的工作流会继续使用其原有设置。在该页签选择“使用算法配置”并保存工作流后，事件和参数随算法配置生效，已有计数线仍可用。

在同一页签的“客流告警方向”下，可分别勾选“进入”和“离开”。默认两个方向都可触发告警。两个方向均计入客流统计，包含抓拍记录。

### 关键追踪与外观关联参数

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `appearance_threshold` | `0.75`（或模型包默认） | 外观余弦相似度匹配阈值（Stage 1 门控与 Stage 4 遮挡恢复/重激活） |
| `appearance_reject_threshold` | `max(0.35, appearance_threshold - 0.20)` | 高 IoU 交叉拒识门控：双方均有特征但相似度低于该值时直接拒绝运动匹配，防止交叉换 ID |
| `proximity_threshold` | `0.5` | Stage 1 空间近邻最小 IoU 门控 |
| `feature_ema_alpha` | `0.9` | 轨迹外观 EMA 原型平滑系数 |
| `feature_gallery_size` | `8` | 每条轨迹保留的高质量外观特征库容量（自动跳过同伴重叠 `peer_iou > 0.35` 或低分帧，防遮挡串染） |
| `max_center_dist_ratio` | `1.5` | 低帧率 `IoU=0` 场景下按目标高度倍距的兜底续轨上限（同时受 `appearance_reject_threshold` 约束） |

`track_id` 只在 `source_id + tracking_session_id` 内唯一。输出 attributes 包含 `reid_status`（`active`/`recovered`/`reactivated`/`degraded`）、`association_method`、`appearance_score`、`reidentified`、`continuous_dwell_seconds`、`reentry_count` 和 `reid_model_contract`，但不包含 embedding。离场重激活会重置轨迹历史段。遮挡恢复时，若新检测中心离上次观测位置超过连续性范围（默认 1.5 倍目标框平均高度），系统保留恢复的 ID，开始新的轨迹段和徘徊计时，并重新确定计数线所在侧。

## 降级、运维与可观测性

- **持久化校验与制品运维**：模型包试运行结果（状态、验证时间、运行后端、推理耗时 ms 与错误信息）会持久化到数据库；支持模型包编辑、单平台制品启停/删除；删除仍被算法或工作流引用的模型包时会返回 `409 Conflict` 并在前端列出引用对象（支持确认强制删除）。
- **自动退避重连与优雅降级**：共享推理队列有界；若推理 Worker 启动晚于工作流或瞬时不可用，节点会先降级为运动/IoU 跟踪并标记 `reid_status=degraded` 与 `reid_degraded_reason`，同时按 `5s → 15s → 30s → 60s` 指数退避自动恢复，不会永久锁死在降级态。
- **端到端遥测**：每帧 `metadata.reid_telemetry`、工作流视频测试 `video_summary.tracking_summary` 以及告警 `window_stats.reid_summary` 均展示唯一轨迹数、外观/运动匹配、遮挡恢复、离场重激活、交叉拒识、降级占比及平均/P95 ReID 推理耗时。

## 离线评测与跨平台一致性验收

容量验收基线为 8 路 1080p、每路 2 FPS、每帧最多 30 人（`480 crops/s`）。现场验证应同时报告 HOTA、IDF1、ID switches、重激活准确率和错误合并率；不能只以单张图片的 ReID 排名指标替代视频验收。

### 1. 离线视频 / MOT 追踪评测（`scripts/eval_reid_tracking.py`）

```bash
# 确定性合成基准（覆盖遮挡、交叉与离场再入，对比 ByteTrack / IoU）
PYTHONPATH=. python3 scripts/eval_reid_tracking.py \
  --synthetic-reid --compare bytetrack,iou \
  --output-json /tmp/reid_eval.json --output-md /tmp/reid_eval.md

# MOTChallenge 标注 + 真实视频与 ONNX/RKNN 模型评测，并执行 CI 门禁
PYTHONPATH=. python3 scripts/eval_reid_tracking.py \
  --gt /path/to/gt.txt --det /path/to/det.txt \
  --video /path/to/video.mp4 --reid-model /path/to/osnet_x0_25.onnx \
  --compare bytetrack --assert-gates /path/to/gates.json
```

### 2. 跨平台精度一致度与吞吐压测（`scripts/verify_reid_parity.py`）

```bash
# 对比参考 FP32 ONNX 与 TensorRT / RKNN 制品的余弦一致度、Top-1 排名一致率及吞吐
PYTHONPATH=. python3 scripts/verify_reid_parity.py \
  --reference onnxruntime:/path/to/osnet_fp32.onnx \
  --candidate tensorrt:/path/to/osnet_fp16.onnx \
  --candidate rknn:/path/to/osnet_int8.rknn \
  --crops-dir /path/to/golden_person_crops \
  --batch-sizes 1,4,8,16,30 --target-crops-per-sec 480 \
  --enforce-throughput --output-md /tmp/reid_parity.md
```

