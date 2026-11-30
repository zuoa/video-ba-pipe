import React from 'react';
import { Alert, Collapse, Form, Input, InputNumber, Select } from 'antd';
import { ArrowRightOutlined, NodeIndexOutlined, VideoCameraOutlined } from '@ant-design/icons';
import type { Edge, Node } from 'reactflow';
import Button from '@/components/common/AppButton';
import { tr } from '@/i18n/tr';
import { getAlgorithmDefaultConfidence } from '../utils/algorithmDefaults';
import PeopleCountingControls from './PeopleCountingControls';
import type { ROIRegion } from './ROIDrawer';
import './PeopleCountingSettings.css';

interface PeopleCountingSettingsProps {
  enabled: boolean;
  onEnable: () => void;
  nodeId: string;
  nodes: Node[];
  edges: Edge[];
  algorithms: Array<{ id: number | string; name: string }>;
  videoSources: Array<{ id: number | string; name: string }>;
  workflowId?: number;
  isTemplate: boolean;
  trackLowThreshold: number;
  reidSettings: React.ReactNode;
}

function findDetectionRegions(nodeId: string, nodes: Node[], edges: Edge[], seen = new Set<string>()): ROIRegion[] {
  if (seen.has(nodeId)) return [];
  seen.add(nodeId);
  for (const edge of edges) {
    if (edge.target !== nodeId) continue;
    const upstream = nodes.find(item => item.id === edge.source);
    if (!upstream) continue;
    if (upstream.data?.roiRegions?.length) return upstream.data.roiRegions;
    const regions = findDetectionRegions(upstream.id, nodes, edges, seen);
    if (regions.length) return regions;
  }
  return [];
}

export default function PeopleCountingSettings({
  enabled, onEnable, nodeId, nodes, edges, algorithms, videoSources,
  workflowId, isTemplate, trackLowThreshold, reidSettings,
}: PeopleCountingSettingsProps) {
  const form = Form.useFormInstance();
  const backend = Form.useWatch('countingBackend', { form, preserve: true });
  const anchor = Form.useWatch('countingAnchor', { form, preserve: true });
  const bufferMode = Form.useWatch('lineBufferMode', { form, preserve: true });
  const observationInterval = Form.useWatch('disappearSeconds', { form, preserve: true });

  const incoming = edges.filter(edge => edge.target === nodeId);
  const direct = incoming.length === 1 && [undefined, null, '', 'always'].includes(incoming[0].data?.condition);
  const detector = direct
    ? nodes.find(item => item.id === incoming[0].source && (item.data?.type || item.type) === 'algorithm')
    : undefined;
  const detectorAlgorithm = algorithms.find(item => String(item.id) === String(detector?.data?.dataId ?? detector?.data?.algorithmId));
  const detectorConfig = detector?.data?.config || {};
  const threshold = detectorConfig.confidence ?? detector?.data?.confidence ?? getAlgorithmDefaultConfidence(detectorAlgorithm);
  const source = nodes.find(item => ['source', 'videoSource'].includes(item.data?.type || item.type));
  const sourceId = Number(source?.data?.videoSourceId ?? source?.data?.dataId) || undefined;
  const sourceNames = Object.fromEntries(videoSources.map(item => [item.id, item.name]));
  const sourceName = sourceId ? sourceNames[sourceId] || source?.data?.videoSourceName || String(sourceId) : undefined;
  const detectorName = detector?.data?.label || detectorAlgorithm?.name || detector?.id;
  const regions = detector ? findDetectionRegions(detector.id, nodes, edges) : [];

  return (
    <div className="people-counting-settings">
      <div className="people-counting-settings__inputs">
        <div>
          <span><VideoCameraOutlined /> {tr("视频源")}</span>
          <strong title={sourceName}>{sourceName || (isTemplate ? tr("视频源占位节点") : tr("请选择视频源"))}</strong>
        </div>
        <ArrowRightOutlined aria-hidden="true" className="people-counting-settings__flow-arrow" />
        <div>
          <span><NodeIndexOutlined /> {tr("检测节点")}</span>
          <strong title={detectorName}>{detectorName || tr("未连接")}</strong>
        </div>
      </div>

      {!detector ? <Alert type="warning" showIcon message={tr("请通过一条无条件连线连接直接上游检测算法")} /> : null}

      {enabled ? (
        <>
          <section className="people-counting-settings__section">
            <h3>{tr("客流计数线")}</h3>
            {isTemplate && !sourceId ? <p>{tr("将模板应用到视频源后可在画面上绘制计数线。")}</p> : null}
            <Form.Item name="countingGates">
              <PeopleCountingControls
                sourceId={sourceId}
                regions={regions.length ? regions : detectorConfig.roi_regions || []}
                workflowId={workflowId}
                nodeId={nodeId}
                sourceNames={sourceNames}
              />
            </Form.Item>
          </section>

          <section className="people-counting-settings__section">
            <h3>{tr("跟踪设置")}</h3>
            <Form.Item label={tr("跟踪后端")} name="countingBackend">
              <Select options={[
                { value: 'bytetrack', label: 'ByteTrack' },
                { value: 'iou', label: 'IoU' },
                { value: 'botsort_reid', label: 'BoT-SORT ReID' },
              ]} />
            </Form.Item>
            {detector && backend !== 'iou' && Number(threshold) > trackLowThreshold ? (
              <Alert type="warning" showIcon message={tr("检测置信度高于低分续轨阈值，部分低分行人框无法用于续轨")} />
            ) : null}
            <Form.Item label={tr("统计目标类别")} name="countingLabels"
              extra={tr("多个类别用英文逗号分隔。默认 person，人头模型可填 head。")}>
              <Input placeholder="person" />
            </Form.Item>
            <Form.Item label={tr("轨迹参考锚点")} name="countingAnchor"
              extra={tr("平视场景用脚底中心，俯拍或人头检测建议用框中心")}>
              <Select options={[
                { value: 'bottom_center', label: tr("脚底中心（默认）") },
                { value: 'center', label: tr("目标框中心") },
                { value: 'top_center', label: tr("顶部中心") },
                { value: 'custom', label: tr("自定义垂直比例") },
              ]} />
            </Form.Item>
            {anchor === 'custom' ? (
              <Form.Item label={tr("锚点垂直比例")} name="anchorYRatio" extra={tr("0 为框顶，0.5 为中心，1 为框底")}>
                <InputNumber min={0} max={1} step={0.05} />
              </Form.Item>
            ) : null}
            {backend === 'botsort_reid' ? reidSettings : null}
          </section>

          {detector && Number(detectorConfig.interval_seconds ?? 1) >= Number(observationInterval) ? (
            <Alert type="warning" showIcon message={tr("检测间隔接近或超过穿越最大观测间隔，可能漏计")} />
          ) : null}
          <Collapse size="small" items={[{
            key: 'advanced', label: tr("计数高级设置"), forceRender: true,
            children: (
              <div className="people-counting-settings__advanced">
                <Form.Item label={tr("缓冲带模式")} name="lineBufferMode">
                  <Select options={[
                    { value: 'pixels', label: tr("固定像素") },
                    { value: 'height_ratio', label: tr("按目标框高度比例（抗透视）") },
                    { value: 'frame_ratio', label: tr("按画面短边比例（跨分辨率）") },
                  ]} />
                </Form.Item>
                {(bufferMode || 'pixels') === 'pixels' ? (
                  <Form.Item label={tr("计数线缓冲距离（像素）")} name="lineBufferPx"
                    extra={tr("目标到达缓冲带另一侧后确认穿越")}>
                    <InputNumber min={1} max={200} />
                  </Form.Item>
                ) : (
                  <Form.Item label={tr("计数线缓冲比例")} name="lineBufferRatio"
                    extra={tr("相对目标高度或画面短边的比例，推荐 0.10～0.25")}>
                    <InputNumber min={0.01} max={1} step={0.01} />
                  </Form.Item>
                )}
                <Form.Item label={tr("同门往返冷却（秒）")} name="reentryCooldownSeconds"
                  extra={tr("冷却期内同一轨迹只计一次。设为 0 可停用冷却。")}>
                  <InputNumber min={0} max={300} step={0.5} />
                </Form.Item>
                <Form.Item label={tr("低帧率续轨中心距倍距")} name="maxCenterDistRatio"
                  extra={tr("无框重叠时用目标框高度的倍数续轨。设为 0 时仅使用 IoU。")}>
                  <InputNumber min={0} max={10} step={0.1} />
                </Form.Item>
                <Form.Item label={tr("异常瞬移保护倍距")} name="maxStepHeightRatio"
                  extra={tr("单步位移超过目标框高度的指定倍数时跳过计数。设为 0 可停用保护。")}>
                  <InputNumber min={0} max={50} step={0.5} />
                </Form.Item>
                <Form.Item label={tr("穿越最大观测间隔（秒）")} name="disappearSeconds"
                  extra={tr("客流计数跟随检测节点的采样间隔")}>
                  <InputNumber min={0.1} max={120} step={0.1} />
                </Form.Item>
              </div>
            ),
          }]} />
        </>
      ) : (
        <section className="people-counting-settings__section">
          <p>{tr("启用后，目标跨过计数线时会按方向计入进入或离开人数。")}</p>
          <Button type="primary" onClick={onEnable}>{tr("启用人流统计")}</Button>
        </section>
      )}
    </div>
  );
}
