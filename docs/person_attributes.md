# PP-Human 行人属性

在算法向导中选择「行人属性」，创建算法后在工作流里用数据线接到输出「全部轨迹」的目标追踪节点后。输入类别默认是 `person`，可与上游类别名称或编号对齐。RK3588/RK3588S Worker 从镜像本地加载随包提供的 FP16 制品，无需上传模型或联网下载。

检测框和 `track_id` 随原结果传递。支持的字段写入 `attributes.person`：

| 字段 | 值 |
| --- | --- |
| `age_group` | `<18`、`18–60`、`>60` |
| `gender` | `male`、`female`，表示模型对外观的估计 |
| `has_handbag` | `true`、`false` |
| `has_backpack` | `true`、`false` |

四个字段均可返回 `null`。每条轨迹最多每秒采样一次，最近三个有效观测中至少两次一致时才提供属性。没有新观测的包类结果在三秒后过期。工作流结果的 `metadata.person_attributes` 显示状态、精度和推理时间。

## 首版真机验收

- 年龄采用权重包和官方训练标注规范的输出顺序，`<18`、`18–60`、`>60` 分别对应从零开始的索引 21、20、19。Lagenda 的 65 张人体裁剪，以及 Open Images 和 Celeb-FBI 的 77 张人体裁剪，分别支持这个映射。 [PP-Human 标注规范](https://github.com/PaddlePaddle/PaddleDetection/blob/release/2.8/docs/advanced_tutorials/customization/pphuman_attribute_en.md) · [Lagenda](https://wildchlamydia.github.io/lagenda/) · [Open Images](https://storage.googleapis.com/openimages/web/index.html) · [Celeb-FBI](https://arxiv.org/abs/2407.03486)
- 在 357 张裁剪中，RK3588 FP16 对 ONNX 的年龄和背包判定一致率均为 100%，性别和提袋均为 99.72%。单裁剪设备推理 P95 为 15.26 ms。两种 INT8 校准均低于 98% 的逐字段门槛。
- FP16 保留原模型的年龄局限。Lagenda 样本中，模型正确输出了 2/23 张 `<18`、26/26 张 `18–60` 和 6/16 张 `>60`，多数错分落在中间年龄段。

## 更新内置制品

下载[官方 PP-LCNet x1.0 推理权重包](https://bj.bcebos.com/v1/paddledet/models/pipeline/PPLCNet_x1_0_person_attribute_945_infer.tar)。编译环境使用 Linux、PaddlePaddle 2.6.2、Paddle2ONNX 1.2.11 和 RKNN-Toolkit2 2.3.2。校准与验收各使用独立的行人裁剪目录。验收的年龄索引对照文件使用 CSV 列 `path,age_group`，路径相对验收目录，覆盖三档已知年龄段。

```bash
export PYTHONPATH=.
python scripts/build_pphuman_rknn.py export source.tar person_attribute.onnx
python scripts/build_pphuman_rknn.py compile person_attribute.onnx person_attribute.rknn --calibration crops/calibration
python scripts/build_pphuman_rknn.py reference source.tar person_attribute.onnx crops/holdout reference.npz --age-labels age_groups.csv
```

在安装 RKNNLite 2.3.2 的 RK3588/RK3588S 真机上验收。每个字段和 ONNX 的判定一致率须达到 98%。通过后，`--install` 将制品与校验清单写入 `app/assets/pphuman`，由现有 RK 镜像构建一并打包。若 INT8 未通过，用 `compile --precision fp16` 生成 FP16，再对应使用 `qualify --precision fp16`。

```bash
PYTHONPATH=. python scripts/build_pphuman_rknn.py qualify person_attribute.rknn crops/holdout reference.npz --install
```

权重来源为 PaddleDetection 官方 PP-Human。源码项目采用 Apache-2.0，权重由官方提供下载。上游记载训练资料包括 PA100k、RAPv2、PETA 及业务数据。 [模型文档](https://github.com/PaddlePaddle/PaddleDetection/blob/release/2.8/deploy/pipeline/docs/tutorials/pphuman_attribute_en.md) · [上游许可](https://github.com/PaddlePaddle/PaddleDetection/blob/release/2.8/LICENSE)
