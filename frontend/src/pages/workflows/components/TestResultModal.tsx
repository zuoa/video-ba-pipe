import { tr, trf } from '@/i18n/tr';
import React, { useMemo } from 'react';
import { Alert, Tag, Space, Descriptions, Image } from 'antd';
import { AppButton as Button, AppModal, StatusBadge } from '@/components/common';
import { appPalette } from '@/theme';
import {
  CheckCircleOutlined,
  CloseCircleOutlined,
  ClockCircleOutlined,
  MinusCircleOutlined,
  CloseOutlined,
} from '@ant-design/icons';
import ReactFlow, {
  Node,
  Edge,
  Background,
  Controls,
  MiniMap,
  NodeTypes,
  EdgeTypes,
  BackgroundVariant,
  Position,
  MarkerType,
  Handle,
  getBezierPath,
  EdgeText,
} from 'reactflow';
import 'reactflow/dist/style.css';
import './TestResultModal.css';

export interface TestResultModalProps {
  visible: boolean;
  onClose: () => void;
  nodes: Node[];
  edges: Edge[];
  testResult: any;
}

// 自定义边组件 - 未执行的边显示 X 标记
const SkippedEdge = ({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  style = {},
  markerEnd,
  data,
}: any) => {
  const [edgePath] = getBezierPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
  });

  const isSkipped = data?.isSkipped;

  return (
    <>
      <path
        id={id}
        style={style}
        className="react-flow__edge-path"
        d={edgePath}
        markerEnd={markerEnd}
      />
      {isSkipped && (
        <EdgeText
          x={(sourceX + targetX) / 2}
          y={(sourceY + targetY) / 2}
          className="edge-skipped-mark"
        >
          <CloseOutlined style={{ fontSize: 14, color: 'var(--app-on-solid)' }} />
        </EdgeText>
      )}
    </>
  );
};

const edgeTypes: EdgeTypes = {
  skipped: SkippedEdge,
  default: SkippedEdge,
};

// 自定义测试结果节点组件
const isGateSkippedResult = (nodeResult: any) => Boolean(
  nodeResult?.skipped || nodeResult?.data?.execution_state === 'skipped'
);

const TestResultNode = ({ data, selected }: { data: any; selected?: boolean }) => {
  const { label, testResult, nodeType, isAbsent, isGateSkipped } = data;

  const getStatusIcon = () => {
    if (isGateSkipped) {
      return <MinusCircleOutlined className="status-icon skipped" />;
    }
    if (isAbsent || !testResult) {
      return <CloseCircleOutlined className="status-icon skipped" />;
    }
    if (testResult.success) {
      return <CheckCircleOutlined className="status-icon success" />;
    }
    return <CloseCircleOutlined className="status-icon error" />;
  };

  const getStatusBadge = () => {
    if (isGateSkipped) {
      return <Tag color="default" icon={<MinusCircleOutlined />}>{tr("跳过")}</Tag>;
    }
    if (isAbsent || !testResult) {
      return <Tag color="default" icon={<CloseCircleOutlined />}>{tr("未执行")}</Tag>;
    }
    if (testResult.success) {
      return <Tag color="success" icon={<CheckCircleOutlined />}>{tr("成功")}</Tag>;
    }
    return <Tag color="error" icon={<CloseCircleOutlined />}>{tr("失败")}</Tag>;
  };

  return (
    <div className={`test-result-node ${
      isGateSkipped || isAbsent ? 'skipped' :
      testResult?.success ? 'success' :
      testResult?.success === false ? 'error' : 'pending'
    } ${selected ? 'selected' : ''}`}>
      {/* 连接点 - Input Handle */}
      <Handle
        type="target"
        position={Position.Left}
        className={`custom-handle ${isGateSkipped || isAbsent ? 'handle-skipped' : ''}`}
      />

      <div className="node-header">
        {getStatusIcon()}
        <span className="node-label">{label}</span>
        <Tag>{nodeType}</Tag>
      </div>

      <div className="node-body">
        <div className="node-status">{getStatusBadge()}</div>

        {testResult && (
          <>
            {testResult.execution_time !== undefined && (
              <div className="node-metric">
                <ClockCircleOutlined />
                <span>{testResult.execution_time}ms</span>
              </div>
            )}

            {testResult.data?.detection_count !== undefined && (
              <div className="node-metric">
                <span>{tr("检测:")} {testResult.data.detection_count} {tr("个")}</span>
              </div>
            )}

            {/* ROI 过滤提示 */}
            {testResult.data?.debug_info?.roi_filter_enabled && (
              <div className="node-metric" style={{ color: 'var(--app-warning)', fontSize: '11px' }}>
                <span>ROI: {testResult.data.debug_info.detections_before_roi} → {testResult.data.detection_count}</span>
              </div>
            )}

            {/* 追踪与 ReID 状态徽标 */}
            {testResult.data?.debug_info?.backend && (
              <div className="node-metric" style={{ fontSize: '11px', gap: 4, flexWrap: 'wrap' }}>
                <Tag
                  color={testResult.data.debug_info.backend === 'botsort_reid' ? 'cyan' : 'default'}
                  style={{ marginInlineEnd: 0, fontSize: 10, lineHeight: '16px', paddingInline: 5 }}
                >
                  {testResult.data.debug_info.backend === 'botsort_reid' ? 'ReID' : testResult.data.debug_info.backend}
                </Tag>
                {testResult.data.debug_info.reid_degraded_reason ? (
                  <Tag color="warning" style={{ marginInlineEnd: 0, fontSize: 10, lineHeight: '16px', paddingInline: 5 }}>
                    {tr("已降级")}
                  </Tag>
                ) : testResult.data.debug_info.backend === 'botsort_reid' ? (
                  <Tag color="success" style={{ marginInlineEnd: 0, fontSize: 10, lineHeight: '16px', paddingInline: 5 }}>
                    {tr("正常")}
                  </Tag>
                ) : null}
              </div>
            )}

            {/* 条件节点结果提示 */}
            {nodeType === 'condition' && testResult.data?.debug_info && (
              <div className="node-metric" style={{ color: testResult.data.condition_passed ? 'var(--app-success)' : 'var(--app-danger)', fontSize: '11px' }}>
                <span>{testResult.data.condition_passed ? tr("通过") : tr("未通过")}</span>
              </div>
            )}

            {(nodeType === 'http_request' || nodeType === 'httpRequest') && (
              <div className="node-metric" style={{ color: testResult.data?.request_success ? 'var(--app-info)' : 'var(--app-danger)', fontSize: '11px' }}>
                <span>{testResult.data?.status_code || tr("请求失败")} · {testResult.data?.duration_ms ?? '-'}ms</span>
              </div>
            )}

            {/* 告警节点触发提示 */}
            {(nodeType === 'alert' || nodeType === 'output') && testResult.data?.debug_info && (
              <div className="node-metric" style={{ color: testResult.data.debug_info.alert_triggered ? 'var(--app-success)' : 'var(--app-text-muted)', fontSize: '11px' }}>
                <span>{testResult.data.debug_info.alert_triggered ? tr("✓ 触发告警") : tr("✗ 未触发")}</span>
              </div>
            )}

            {nodeType === 'webhook' && testResult.data?.delivery_status && (
              <div className="node-metric" style={{ color: testResult.data.delivery_status === 'preview' ? 'var(--app-info)' : 'var(--app-text-muted)', fontSize: '11px' }}>
                <span>{testResult.data.delivery_status === 'preview' ? tr("✓ 已生成推送预览") : tr("未推送")}</span>
              </div>
            )}

            {testResult.data?.message && (
              <div className="node-message">{testResult.data.message}</div>
            )}
          </>
        )}
      </div>

      {testResult?.error && (
        <Alert
          className="node-error"
          type="error"
          showIcon
          message={testResult.error}
        />
      )}

      {/* 连接点 - Output Handle */}
      <Handle
        type="source"
        position={Position.Right}
        className={`custom-handle ${isGateSkipped || isAbsent ? 'handle-skipped' : ''}`}
      />
    </div>
  );
};

const nodeTypes: NodeTypes = {
  custom: TestResultNode,
};

const TestResultModal: React.FC<TestResultModalProps> = ({
  visible,
  onClose,
  nodes,
  edges,
  testResult,
}) => {
  // 构建带测试结果的节点数据
  const testNodes = useMemo(() => {
    const resultMap = new Map(
      testResult?.nodes?.map((n: any) => [n.node_id, n]) || []
    );

    console.log('📊 TestResultModal nodes 原始数据:', nodes);
    console.log('📊 测试结果映射:', resultMap);

    const mappedNodes = nodes.map(node => {
      const nodeResult = resultMap.get(node.id) as any;
      const isAbsent = !resultMap.has(node.id);
      const isGateSkipped = isGateSkippedResult(nodeResult);

      return {
        ...node,
        type: 'custom',
        data: {
          ...node.data,
          label: node.data?.label || node.id,
          nodeType: node.type || node.data?.type || 'unknown',
          testResult: nodeResult || null,
          isAbsent,
          isGateSkipped,
          isSkipped: isAbsent,
        },
      };
    });

    console.log('📊 TestResultModal nodes 映射后:', mappedNodes);
    return mappedNodes;
  }, [nodes, testResult]);

  // 构建高亮路径的边数据
  const testEdges = useMemo(() => {
    const executedNodeIds = new Set(testResult?.nodes?.map((n: any) => n.node_id) || []);

    console.log('📊 TestResultModal edges 原始数据:', edges);
    console.log('📊 执行的节点 ID:', executedNodeIds);

    const mappedEdges = edges.map(edge => {
      const sourceExecuted = executedNodeIds.has(edge.source);
      const targetExecuted = executedNodeIds.has(edge.target);
      const isExecuted = sourceExecuted && targetExecuted;
      const isSkipped = !sourceExecuted || !targetExecuted;

      // 清理 handle 配置，使用默认位置
      const cleanedEdge = {
        ...edge,
        sourceHandle: edge.sourceHandle || undefined,
        targetHandle: edge.targetHandle || undefined,
        // 确保有 markerEnd 属性，使用 MarkerType 枚举
        markerEnd: edge.markerEnd || {
          type: MarkerType.ArrowClosed,
          width: 20,
          height: 20,
        },
        // 添加数据标记
        data: {
          ...edge.data,
          isSkipped,
        },
        // 添加样式类名
        className: isSkipped ? 'edge-skipped' : 'edge-executed',
        // 添加动画（只对已执行的边）
        animated: isExecuted,
        // 确保边的样式属性
        style: {
          ...edge.style,
          strokeWidth: isExecuted ? 3 : 2,
        },
        // 使用自定义边类型
        type: isSkipped ? 'skipped' : undefined,
      };

      console.log('边配置:', {
        source: edge.source,
        target: edge.target,
        sourceExecuted,
        targetExecuted,
        isExecuted,
        isSkipped,
        className: cleanedEdge.className,
      });

      return cleanedEdge;
    });

    console.log('📊 TestResultModal edges 映射后:', mappedEdges);
    return mappedEdges;
  }, [edges, testResult]);

  // 选中的节点详情
  const [selectedNode, setSelectedNode] = React.useState<Node | null>(null);

  const handleNodeClick = (_: React.MouseEvent, node: Node) => {
    setSelectedNode(node);
  };

  return (
    <AppModal
      open={visible}
      onCancel={onClose}
      footer={null}
      kind="fullscreen"
      size="full"
      bodyMode="canvas"
      className="test-result-modal"
      title={
        <div className="modal-title">
          <span>{tr("工作流测试结果")}</span>
          {testResult && (
            <Space size="large" style={{ marginLeft: 24 }}>
              <span className="title-metric">
                {tr("总耗时:")} <strong>{testResult.execution_time || testResult.totalTime}ms</strong>
              </span>
              <span className="title-metric">
                {tr("执行节点:")} <strong>{testResult.nodes?.length || 0}</strong> {tr("个")}
              </span>
              <StatusBadge
                tone={testResult.success ? 'success' : 'danger'}
                size="small"
                text={testResult.success ? tr("测试通过") : tr("测试失败")}
              />
            </Space>
          )}
        </div>
      }
    >
      <div className="test-result-layout">
        {/* 流程图区域 */}
        <div className="flow-container">
          <ReactFlow
            nodes={testNodes}
            edges={testEdges}
            onNodeClick={handleNodeClick}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            fitView
            className="test-result-flow"
          >
            <Background variant={BackgroundVariant.Dots} gap={16} size={1} />
            <Controls />
            <MiniMap
              nodeColor={(node) => {
                const testResult = node.data?.testResult;
                if (node.data?.isGateSkipped || node.data?.isAbsent) return appPalette.line;
                if (!testResult) return appPalette.line;
                if (testResult.success) return appPalette.success;
                return appPalette.danger;
              }}
            />
          </ReactFlow>
        </div>

        {/* 节点详情面板 */}
        {selectedNode && (
          <div className="node-detail-panel">
            <div className="detail-header">
              <h3>{tr("节点详情")}</h3>
              <Button
                variant="text"
                size="small"
                iconOnly
                aria-label={tr("关闭")}
                icon={<CloseOutlined />}
                onClick={() => setSelectedNode(null)}
              />
            </div>
            <div className="detail-content">
              <Descriptions column={1} bordered size="small">
                <Descriptions.Item label={tr("节点名称")}>
                  {selectedNode.data?.label}
                </Descriptions.Item>
                <Descriptions.Item label={tr("节点类型")}>
                  <Tag>{selectedNode.data?.nodeType}</Tag>
                </Descriptions.Item>

                {selectedNode.data?.testResult ? (
                  <>
                    <Descriptions.Item label={tr("执行状态")}>
                      {isGateSkippedResult(selectedNode.data.testResult) ? (
                        <Tag color="default" icon={<MinusCircleOutlined />}>{tr("跳过")}</Tag>
                      ) : selectedNode.data.testResult.success ? (
                        <Tag color="success" icon={<CheckCircleOutlined />}>{tr("成功")}</Tag>
                      ) : (
                        <Tag color="error" icon={<CloseCircleOutlined />}>{tr("失败")}</Tag>
                      )}
                    </Descriptions.Item>
                    <Descriptions.Item label={tr("执行耗时")}>
                      {selectedNode.data.testResult.execution_time} ms
                    </Descriptions.Item>

                    {selectedNode.data.testResult.error ? (
                      <Descriptions.Item label={tr("错误信息")}>
                        <span style={{ color: 'var(--app-danger)' }}>
                          {selectedNode.data.testResult.error}
                        </span>
                      </Descriptions.Item>
                    ) : (
                      <>
                        {selectedNode.data.testResult.data?.message && (
                          <Descriptions.Item label={tr("执行消息")}>
                            {selectedNode.data.testResult.data.message}
                          </Descriptions.Item>
                        )}

                        {/* ROI 过滤调试信息 */}
                        {selectedNode.data.testResult.data?.debug_info?.roi_filter_enabled && (
                          <Descriptions.Item label={<span style={{ color: 'var(--app-warning)', fontWeight: 500 }}>{tr("🔍 ROI 过滤详情")}</span>}>
                            <Space direction="vertical" size="small" style={{ width: '100%' }}>
                              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                                <span style={{ color: 'var(--app-text-muted)' }}>{tr("过滤前:")}</span>
                                <Tag color="orange" style={{ margin: 0 }}>
                                  {selectedNode.data.testResult.data.debug_info.detections_before_roi} {tr("个")}
                                </Tag>
                              </div>
                              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                                <span style={{ color: 'var(--app-text-muted)' }}>{tr("过滤后:")}</span>
                                <Tag color="green" style={{ margin: 0 }}>
                                  {selectedNode.data.testResult.data.detection_count} {tr("个")}
                                </Tag>
                              </div>
                              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                                <span style={{ color: 'var(--app-text-muted)' }}>{tr("过滤掉:")}</span>
                                <Tag color="red" style={{ margin: 0 }}>
                                  {selectedNode.data.testResult.data.debug_info.roi_filtered_count} {tr("个")}
                                </Tag>
                              </div>
                            </Space>
                          </Descriptions.Item>
                        )}

                        {/* 条件节点调试信息 */}
                        {selectedNode.data?.nodeType === 'condition' && selectedNode.data.testResult.data?.debug_info?.condition_kind !== 'http_value' && (
                          <Descriptions.Item label={<span style={{ color: 'var(--app-info)', fontWeight: 500 }}>{tr("⚖️ 条件判断详情")}</span>}>
                            <Space direction="vertical" size="small" style={{ width: '100%' }}>
                              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                                <span style={{ color: 'var(--app-text-muted)' }}>{tr("检测数量:")}</span>
                                <Tag color="blue" style={{ margin: 0 }}>
                                  {selectedNode.data.testResult.data.debug_info.detection_count} {tr("个")}
                                </Tag>
                              </div>
                              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                                <span style={{ color: 'var(--app-text-muted)' }}>{tr("判断条件:")}</span>
                                <Tag color="purple" style={{ margin: 0 }}>
                                  {selectedNode.data.testResult.data.debug_info.comparison_type} {selectedNode.data.testResult.data.debug_info.target_count}
                                </Tag>
                              </div>
                              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                                <span style={{ color: 'var(--app-text-muted)' }}>{tr("判断结果:")}</span>
                                <Tag color={selectedNode.data.testResult.data.debug_info.condition_result === '通过' ? 'success' : 'error'} style={{ margin: 0 }}>
                                  {tr(selectedNode.data.testResult.data.debug_info.condition_result)}
                                </Tag>
                              </div>
                            </Space>
                          </Descriptions.Item>
                        )}

                        {selectedNode.data?.nodeType === 'condition' && selectedNode.data.testResult.data?.debug_info?.condition_kind === 'http_value' && (
                          <Descriptions.Item label={tr("API 值判断")}>
                            <Space direction="vertical" size="small">
                              <Tag color={selectedNode.data.testResult.data.condition_passed ? 'success' : 'error'}>
                                {selectedNode.data.testResult.data.condition_passed ? tr("通过") : tr("未通过")}
                              </Tag>
                              <span>{tr("来源：")}{selectedNode.data.testResult.data.debug_info.source_node_id}</span>
                              <span>HTTP：{selectedNode.data.testResult.data.debug_info.status_code ?? '-'}</span>
                            </Space>
                          </Descriptions.Item>
                        )}

                        {(selectedNode.data?.nodeType === 'http_request' || selectedNode.data?.nodeType === 'httpRequest') && (
                          <>
                            <Descriptions.Item label={tr("HTTP 状态")}>
                              <Tag color={selectedNode.data.testResult.data?.request_success ? 'success' : 'error'}>
                                {selectedNode.data.testResult.data?.status_code ?? tr("失败")}
                              </Tag>
                              <span>{selectedNode.data.testResult.data?.duration_ms ?? '-'} ms</span>
                            </Descriptions.Item>
                            <Descriptions.Item label={tr("提取变量")}>
                              <pre style={{ margin: 0, maxHeight: 220, overflow: 'auto', whiteSpace: 'pre-wrap' }}>
                                {JSON.stringify(selectedNode.data.testResult.data?.outputs || {}, null, 2)}
                              </pre>
                            </Descriptions.Item>
                            {selectedNode.data.testResult.data?.error ? (
                              <Descriptions.Item label={tr("请求错误")}>
                                <pre style={{ margin: 0, whiteSpace: 'pre-wrap', color: 'var(--app-danger)' }}>
                                  {JSON.stringify(selectedNode.data.testResult.data.error, null, 2)}
                                </pre>
                              </Descriptions.Item>
                            ) : null}
                          </>
                        )}

                        {/* 告警节点调试信息 */}
                        {(selectedNode.data?.nodeType === 'alert' || selectedNode.data?.nodeType === 'output') && selectedNode.data.testResult.data?.debug_info && (
                          <Descriptions.Item label={<span style={{ color: 'var(--app-success)', fontWeight: 500 }}>{tr("🚨 告警触发详情")}</span>}>
                            <Space direction="vertical" size="small" style={{ width: '100%' }}>
                              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                                <span style={{ color: 'var(--app-text-muted)' }}>{tr("检测数量:")}</span>
                                <Tag color="blue" style={{ margin: 0 }}>
                                  {selectedNode.data.testResult.data.debug_info.detection_count} {tr("个")}
                                </Tag>
                              </div>
                              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                                <span style={{ color: 'var(--app-text-muted)' }}>{tr("触发状态:")}</span>
                                <Tag color={selectedNode.data.testResult.data.debug_info.alert_triggered ? 'success' : 'default'} style={{ margin: 0 }}>
                                  {selectedNode.data.testResult.data.debug_info.trigger_reason}
                                </Tag>
                              </div>
                              {selectedNode.data.testResult.data.debug_info.upstream_node_id && (
                                <div style={{ fontSize: '12px', color: 'var(--app-text-muted)' }}>
                                  {tr("上游节点:")} {selectedNode.data.testResult.data.debug_info.upstream_node_id}
                                </div>
                              )}
                            </Space>
                          </Descriptions.Item>
                        )}

                        {selectedNode.data?.nodeType === 'webhook' && selectedNode.data.testResult.data?.request_preview && (
                          <Descriptions.Item label={tr("Webhook 请求预览")}>
                            <pre style={{ margin: 0, maxHeight: 320, overflow: 'auto', whiteSpace: 'pre-wrap' }}>
                              {JSON.stringify(selectedNode.data.testResult.data.request_preview, null, 2)}
                            </pre>
                          </Descriptions.Item>
                        )}

                        {selectedNode.data.testResult.data?.detection_count !== undefined && (
                          <Descriptions.Item label={tr("检测数量")}>
                            <Tag color="blue">
                              {selectedNode.data.testResult.data.detection_count} {tr("个目标")}
                            </Tag>
                          </Descriptions.Item>
                        )}

                        {selectedNode.data.testResult.data?.debug_info?.backend && (
                          <Descriptions.Item label={tr("追踪与 ReID 调试")}>
                            <Space direction="vertical" size={6} style={{ width: '100%' }}>
                              <Space wrap size={6}>
                                <Tag color={selectedNode.data.testResult.data.debug_info.backend === 'botsort_reid' ? 'cyan' : 'default'}>
                                  {selectedNode.data.testResult.data.debug_info.backend}
                                </Tag>
                                {selectedNode.data.testResult.data.debug_info.reid_model_contract && (
                                  <Tag>{selectedNode.data.testResult.data.debug_info.reid_model_contract}</Tag>
                                )}
                                {selectedNode.data.testResult.data.debug_info.reid_degraded_reason ? (
                                  <Tag color="warning">
                                    {trf("降级：__VAR0__", [selectedNode.data.testResult.data.debug_info.reid_degraded_reason])}
                                  </Tag>
                                ) : selectedNode.data.testResult.data.debug_info.backend === 'botsort_reid' ? (
                                  <Tag color="success">{tr("外观特征正常")}</Tag>
                                ) : null}
                              </Space>
                              {selectedNode.data.testResult.data.debug_info.reid_telemetry && (
                                <div style={{
                                  display: 'grid',
                                  gridTemplateColumns: 'repeat(2, minmax(0, 1fr))',
                                  gap: '4px 12px',
                                  fontSize: 12,
                                  fontFamily: 'var(--app-font-mono)',
                                  fontVariantNumeric: 'tabular-nums',
                                  color: 'var(--app-text-secondary)',
                                }}>
                                  <span>{tr("外观匹配")}: {selectedNode.data.testResult.data.debug_info.reid_telemetry.appearance_matches ?? 0}</span>
                                  <span>{tr("运动匹配")}: {selectedNode.data.testResult.data.debug_info.reid_telemetry.motion_matches ?? 0}</span>
                                  <span>{tr("遮挡恢复")}: {selectedNode.data.testResult.data.debug_info.reid_telemetry.occlusion_recoveries ?? 0}</span>
                                  <span>{tr("离场重激活")}: {selectedNode.data.testResult.data.debug_info.reid_telemetry.reactivations ?? 0}</span>
                                  <span>{tr("交叉拒识")}: {selectedNode.data.testResult.data.debug_info.reid_telemetry.rejected_overlaps ?? 0}</span>
                                  <span>{tr("丢失库容量")}: {selectedNode.data.testResult.data.debug_info.reid_telemetry.lost_gallery_size ?? 0}</span>
                                  {selectedNode.data.testResult.data.debug_info.reid_telemetry.reid_inference_ms != null && (
                                    <span>{tr("ReID 推理")}: {Number(selectedNode.data.testResult.data.debug_info.reid_telemetry.reid_inference_ms).toFixed(1)}ms</span>
                                  )}
                                  {selectedNode.data.testResult.data.debug_info.reid_telemetry.reid_crop_rejected > 0 && (
                                    <span>{tr("裁剪过滤")}: {selectedNode.data.testResult.data.debug_info.reid_telemetry.reid_crop_rejected}</span>
                                  )}
                                </div>
                              )}
                            </Space>
                          </Descriptions.Item>
                        )}

                        {selectedNode.data.testResult.data?.detections && (
                          <Descriptions.Item label={tr("检测结果")}>
                            <Space direction="vertical" size="small" style={{ width: '100%' }}>
                              {selectedNode.data.testResult.data.detections.map((det: any, i: number) => {
                                const attrs = det?.attributes || {};
                                const reidStatus = attrs.reid_status;
                                const assocMethod = attrs.association_method;
                                const appScore = attrs.appearance_score;
                                const ineligibleReason = attrs.reid_ineligible_reason;
                                return (
                                  <div key={i} className="detection-item" style={{ flexWrap: 'wrap', gap: 6 }}>
                                    <Space wrap size={4}>
                                      {det.track_id !== undefined && det.track_id !== null && (
                                        <Tag color="geekblue" style={{ fontFamily: 'var(--app-font-mono)' }}>
                                          #{det.track_id}
                                        </Tag>
                                      )}
                                      <Tag color="blue">{det.label}</Tag>
                                      {reidStatus && (
                                        <Tag
                                          color={
                                            reidStatus === 'degraded'
                                              ? 'warning'
                                              : reidStatus === 'reactivated' || reidStatus === 'recovered'
                                                ? 'success'
                                                : 'cyan'
                                          }
                                        >
                                          {reidStatus}
                                        </Tag>
                                      )}
                                      {assocMethod && <Tag>{assocMethod}</Tag>}
                                      {typeof appScore === 'number' && (
                                        <span style={{ fontSize: 11, fontFamily: 'var(--app-font-mono)', color: 'var(--app-text-secondary)' }}>
                                          sim={appScore.toFixed(2)}
                                        </span>
                                      )}
                                      {ineligibleReason && (
                                        <Tag color="default">{trf("跳过特征：__VAR0__", [ineligibleReason])}</Tag>
                                      )}
                                    </Space>
                                    <span className="confidence">
                                      {tr("置信度:")} {(det.confidence * 100).toFixed(1)}%
                                    </span>
                                  </div>
                                );
                              })}
                            </Space>
                          </Descriptions.Item>
                        )}

                        {selectedNode.data.testResult.data?.result_image && (
                          <Descriptions.Item label={tr("结果图片")}>
                            <Image
                              src={selectedNode.data.testResult.data.result_image}
                              alt={tr("检测结果")}
                              style={{ maxWidth: '100%', borderRadius: 8 }}
                            />
                          </Descriptions.Item>
                        )}
                      </>
                    )}
                  </>
                ) : (
                  <Descriptions.Item label={tr("执行状态")}>
                    <Tag color="default">{tr("未执行")}</Tag>
                  </Descriptions.Item>
                )}
              </Descriptions>
            </div>
          </div>
        )}
      </div>
    </AppModal>
  );
};

export default TestResultModal;
