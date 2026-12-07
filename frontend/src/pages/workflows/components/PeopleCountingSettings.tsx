import React from 'react';
import { Alert, Checkbox, Form } from 'antd';
import { ArrowRightOutlined, NodeIndexOutlined, VideoCameraOutlined } from '@ant-design/icons';
import type { Edge, Node } from 'reactflow';
import { tr } from '@/i18n/tr';
import { getAlgorithmDefaultConfidence } from '../utils/algorithmDefaults';
import { findUpstreamRoiRegions } from '../utils/roi';
import PeopleCountingControls from './PeopleCountingControls';
import './PeopleCountingSettings.css';

interface PeopleCountingSettingsProps {
  nodeId: string;
  nodes: Node[];
  edges: Edge[];
  algorithms: Array<{ id: number | string; name: string }>;
  videoSources: Array<{ id: number | string; name: string }>;
  workflowId?: number;
  isTemplate: boolean;
  algorithmConfig: { backend?: string; track_low_thresh?: number; disappear_seconds?: number };
}

export default function PeopleCountingSettings({
  nodeId, nodes, edges, algorithms, videoSources, workflowId, isTemplate, algorithmConfig,
}: PeopleCountingSettingsProps) {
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
  const regions = detector ? findUpstreamRoiRegions(detector.id, nodes, edges) : [];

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

      <div role="group" aria-label={tr("客流告警方向")}>
        <Form.Item
          name="countingAlertDirections"
          label={tr("客流告警方向")}
          extra={tr("勾选的方向可触发告警，两个方向均计入客流统计。")}
        >
          <Checkbox.Group options={[
            { label: tr("进入"), value: 'in' },
            { label: tr("离开"), value: 'out' },
          ]} />
        </Form.Item>
      </div>

      {detector && algorithmConfig.backend !== 'iou' && Number(threshold) > (algorithmConfig.track_low_thresh ?? 0.1) ? (
        <Alert type="warning" showIcon message={tr("检测置信度高于低分续轨阈值，部分低分行人框无法用于续轨")} />
      ) : null}
      {detector && Number(detectorConfig.interval_seconds ?? 1) >= (algorithmConfig.disappear_seconds ?? 3) ? (
        <Alert type="warning" showIcon message={tr("检测间隔接近或超过穿越最大观测间隔，可能漏计")} />
      ) : null}
    </div>
  );
}
