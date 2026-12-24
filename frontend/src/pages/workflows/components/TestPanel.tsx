import { tr, trf } from '@/i18n/tr';
import React, { useEffect, useMemo, useState } from 'react';
import { Upload, Alert, Space, Image, message, Table, Tag } from 'antd';
import Button from '@/components/common/AppButton';
import AppEmptyState from '@/components/common/AppEmptyState';
import {
  UploadOutlined,
  PlayCircleOutlined,
  VideoCameraOutlined,
  DeleteOutlined,
  CheckCircleOutlined,
  CloseCircleOutlined,
  InfoCircleOutlined,
  LoadingOutlined,
  ClockCircleOutlined,
  FileImageOutlined,
} from '@ant-design/icons';
import { useNavigate } from 'umi';
import { captureFrame, testWorkflow, testWorkflowWithFile } from '@/services/api';
import TestResultModal from './TestResultModal';
import './TestPanel.css';

const { Dragger } = Upload;

export interface TestPanelProps {
  workflow: any;
  nodes?: any[];
  edges?: any[];
  videoSources?: any[];
  onBeforeTest?: () => Promise<boolean | string | void>;
}

type InputMode = 'upload-image' | 'upload-video' | 'video-source';
type ReplayGateCount = { node_id: string; gate_id: string; gate_name: string; in_count: number; out_count: number };
type TrackingNodeSummary = {
  node_id: string;
  node_name: string;
  backend?: string;
  model_contract?: string;
  total_frames: number;
  unique_track_ids: number;
  max_active_tracks: number;
  appearance_matches: number;
  motion_matches: number;
  low_score_matches: number;
  occlusion_recoveries: number;
  reactivations: number;
  rejected_overlaps: number;
  crop_rejected_total: number;
  degraded_frames: number;
  degraded_ratio: number;
  degraded_reasons?: Record<string, number>;
  scene_cuts: number;
  gap_resets: number;
  avg_reid_inference_ms?: number | null;
  p95_reid_inference_ms?: number | null;
};

const TestPanel: React.FC<TestPanelProps> = ({ workflow, nodes = [], edges = [], videoSources = [], onBeforeTest }) => {
  const navigate = useNavigate();
  const [inputMode, setInputMode] = useState<InputMode>('video-source');
  const [testImage, setTestImage] = useState<string | null>(null);
  const [testVideoFile, setTestVideoFile] = useState<File | null>(null);
  const [testVideoUrl, setTestVideoUrl] = useState<string | null>(null);
  const [capturing, setCapturing] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<any>(null);
  const [showResultModal, setShowResultModal] = useState(false);

  const workflowVideoSourceNode = useMemo(() => {
    return nodes.find(node => {
      const type = node.data?.type || node.type;
      return type === 'videoSource' || type === 'source';
    });
  }, [nodes]);

  const workflowVideoSourceId = useMemo(() => {
    return workflowVideoSourceNode?.data?.dataId ?? workflowVideoSourceNode?.data?.videoSourceId;
  }, [workflowVideoSourceNode]);

  const videoSourceInfo = useMemo(() => {
    if (!workflowVideoSourceId) return null;
    return videoSources.find(s => s.id == workflowVideoSourceId);
  }, [workflowVideoSourceId, videoSources]);

  const canUseVideoSource = Boolean(workflowVideoSourceId && videoSourceInfo);

  useEffect(() => {
    return () => {
      if (testVideoUrl) {
        URL.revokeObjectURL(testVideoUrl);
      }
    };
  }, [testVideoUrl]);

  const handleImageUpload = (file: File) => {
    const reader = new FileReader();
    reader.onload = (e) => {
      setTestImage(e.target?.result as string);
      setTestVideoFile(null);
      if (testVideoUrl) {
        URL.revokeObjectURL(testVideoUrl);
      }
      setTestVideoUrl(null);
      setTestResult(null);
    };
    reader.readAsDataURL(file);
    return false;
  };

  const handleVideoUpload = (file: File) => {
    setTestVideoFile(file);
    setTestImage(null);
    if (testVideoUrl) {
      URL.revokeObjectURL(testVideoUrl);
    }
    setTestVideoUrl(URL.createObjectURL(file));
    setTestResult(null);
    return false;
  };

  const handleCaptureFrame = async () => {
    if (!workflowVideoSourceId) {
      message.error(tr("工作流中没有配置视频源"));
      return;
    }

    setCapturing(true);
    try {
      const response = await captureFrame(workflowVideoSourceId);

      if (response.error) {
        throw new Error(response.error);
      }

      if (response.success && response.image) {
        setTestImage(response.image);
        setTestVideoFile(null);
        if (testVideoUrl) {
          URL.revokeObjectURL(testVideoUrl);
        }
        setTestVideoUrl(null);
        setTestResult(null);
        message.success(trf("抓帧成功 (__VAR0__)", [response.resolution || '']));
      } else {
        throw new Error(tr("无效的响应数据"));
      }
    } catch (error: any) {
      message.error(error.message || tr("抓帧失败，请检查视频源连接"));
    } finally {
      setCapturing(false);
    }
  };

  const handleRunTest = async () => {
    if (!workflow?.id) {
      message.error(tr("工作流ID不存在"));
      return;
    }

    if (!testImage && !testVideoFile) {
      message.warning(tr("请先上传测试图片/视频，或从视频源抓帧"));
      return;
    }

    try {
      if (onBeforeTest) {
        const saveOk = await onBeforeTest();
        if (saveOk === false || typeof saveOk === 'string') {
          message.error(
            typeof saveOk === 'string'
              ? trf("保存失败，无法开始测试：__VAR0__", [saveOk])
              : tr("保存失败，无法开始测试")
          );
          return;
        }
      }

      setTesting(true);
      setTestResult(null);

      let response: any;

      if (testVideoFile) {
        response = await testWorkflowWithFile(workflow.id, testVideoFile);
      } else {
        response = await testWorkflow(workflow.id, testImage as string);
      }

      const hasNodeResults = Boolean(response.nodes?.length);
      const isSuccess = response.success !== false && (response.success || hasNodeResults);
      const resultError = response.error || tr("测试失败");
      setTestResult(isSuccess ? response : {
        ...response,
        success: false,
        error: resultError,
        details: response.traceback,
      });
      if (hasNodeResults) {
        setShowResultModal(true);
      }
      if (isSuccess) {
        const recordId = response.test_record_id;
        const suffix = recordId ? trf("（记录 #__VAR0__）", [recordId]) : '';
        message.success(trf("测试完成__VAR0__", [suffix]));
      } else {
        message.error(response.error ? tr("测试失败: ") + response.error : resultError);
      }
    } catch (error: any) {
      const errorMessage = error?.response?.data?.error || error?.message || tr("测试过程中出现错误");
      setTestResult({
        success: false,
        error: errorMessage,
        details: error.stack,
      });
      message.error(tr("测试失败: ") + errorMessage);
    } finally {
      setTesting(false);
    }
  };

  const handleClearMedia = () => {
    setTestImage(null);
    setTestVideoFile(null);
    if (testVideoUrl) {
      URL.revokeObjectURL(testVideoUrl);
    }
    setTestVideoUrl(null);
    setTestResult(null);
  };

  const canRunTest = Boolean(testImage || testVideoFile);

  return (
    <div className="test-panel">
      <div className="panel-header">
        <PlayCircleOutlined className="panel-icon" />
        <span className="panel-title">{tr("算法编排测试")}</span>
      </div>

      <div className="test-content">
        {workflowVideoSourceNode && videoSourceInfo && (
          <div className="test-section workflow-info-section">
            <Space direction="vertical" size="small" style={{ width: '100%' }}>
              <div className="info-title">
                <InfoCircleOutlined style={{ marginRight: 6, color: '#1890ff' }} />
                <span>{tr("工作流视频源")}</span>
              </div>
              <div className="video-source-card">
                <div className="video-source-name">{videoSourceInfo.name}</div>
                <div className="video-source-meta">
                  <Tag color="blue" style={{ margin: 0 }}>
                    {videoSourceInfo.source_code || videoSourceInfo.type}
                  </Tag>
                  {videoSourceInfo.url && (
                    <span className="video-source-url">{videoSourceInfo.url}</span>
                  )}
                </div>
              </div>
            </Space>
          </div>
        )}

        <div className="test-section">
          <div className="section-label">{tr("测试输入")}</div>
          <div className="source-tabs">
            <Button
              size="small"
              type={inputMode === 'upload-image' ? 'primary' : 'default'}
              icon={<FileImageOutlined />}
              onClick={() => {
                setInputMode('upload-image');
                setTestResult(null);
              }}
            >
              {tr("上传图片")}
            </Button>
            <Button
              size="small"
              type={inputMode === 'upload-video' ? 'primary' : 'default'}
              icon={<UploadOutlined />}
              onClick={() => {
                setInputMode('upload-video');
                setTestResult(null);
              }}
            >
              {tr("上传视频")}
            </Button>
            <Button
              size="small"
              type={inputMode === 'video-source' ? 'primary' : 'default'}
              icon={<VideoCameraOutlined />}
              onClick={() => {
                setInputMode('video-source');
                setTestResult(null);
              }}
            >
              {tr("视频源抓帧")}
            </Button>
          </div>
        </div>

        {inputMode === 'upload-image' && !testImage && !testVideoFile && (
          <div className="test-section">
            <Dragger
              accept="image/*"
              showUploadList={false}
              beforeUpload={handleImageUpload}
              className="upload-dragger"
            >
              <p className="ant-upload-drag-icon">
                <UploadOutlined />
              </p>
              <p className="ant-upload-text">{tr("点击或拖拽上传测试图片")}</p>
              <p className="ant-upload-hint">{tr("支持 JPG、PNG 等格式")}</p>
            </Dragger>
          </div>
        )}

        {inputMode === 'upload-video' && !testImage && !testVideoFile && (
          <div className="test-section">
            <Dragger
              accept="video/*"
              showUploadList={false}
              beforeUpload={handleVideoUpload}
              className="upload-dragger"
            >
              <p className="ant-upload-drag-icon">
                <VideoCameraOutlined />
              </p>
              <p className="ant-upload-text">{tr("点击或拖拽上传测试视频")}</p>
              <p className="ant-upload-hint">{tr("系统将抽样多帧执行编排测试")}</p>
            </Dragger>
          </div>
        )}

        {inputMode === 'video-source' && !testImage && !testVideoFile && (
          <div className="test-section">
            {!canUseVideoSource ? (
              <Alert
                type="warning"
                message={tr("工作流未配置视频源")}
                description={tr("请在工作流中添加视频源节点后再使用此功能")}
                showIcon
              />
            ) : (
              <Button
                type="primary"
                block
                size="large"
                icon={capturing ? <LoadingOutlined /> : <VideoCameraOutlined />}
                onClick={handleCaptureFrame}
                loading={capturing}
                className="capture-frame-btn"
              >
                {capturing ? tr("正在抓帧...") : tr("抓取当前帧")}
              </Button>
            )}
          </div>
        )}

        {testImage && (
          <div className="test-section">
            <div className="image-preview">
              <Image src={testImage} alt={tr("测试图片")} preview={false} />
              <Button
                size="small"
                danger
                icon={<DeleteOutlined />}
                onClick={handleClearMedia}
                className="clear-btn"
              >
                {tr("清除")}
              </Button>
            </div>
          </div>
        )}

        {testVideoUrl && testVideoFile && (
          <div className="test-section">
            <div className="image-preview">
              <video
                src={testVideoUrl}
                controls
                preload="metadata"
                style={{ width: '100%', display: 'block' }}
              />
              <Button
                size="small"
                danger
                icon={<DeleteOutlined />}
                onClick={handleClearMedia}
                className="clear-btn"
              >
                {tr("清除")}
              </Button>
            </div>
          </div>
        )}

        {canRunTest && (
          <div className="test-section">
            <Button
              type="primary"
              block
              size="large"
              icon={<PlayCircleOutlined />}
              onClick={handleRunTest}
              loading={testing}
              className="run-test-btn"
            >
              {tr("运行测试")}
            </Button>
          </div>
        )}

        {testResult && !testing && (
          <div className="test-section">
            {testResult.success ? (
              <>
                <Alert
                  type="success"
                  message={tr("测试完成")}
                  description={testResult.message || tr("执行成功")}
                  icon={<CheckCircleOutlined />}
                  className="result-alert"
                  action={
                    testResult.nodes?.length ? (
                      <Button
                        type="link"
                        onClick={() => setShowResultModal(true)}
                        style={{ color: '#52c41a' }}
                      >
                        {tr("查看流程图")}
                      </Button>
                    ) : undefined
                  }
                />

                <div className="result-summary">
                  <div className="summary-item">
                    <ClockCircleOutlined style={{ color: '#1890ff' }} />
                    <span className="summary-label">{tr("总耗时:")}</span>
                    <span className="summary-value">{testResult.execution_time || testResult.totalTime || 0}ms</span>
                  </div>
                  <div className="summary-item">
                    <CheckCircleOutlined style={{ color: '#52c41a' }} />
                    <span className="summary-label">{tr("执行节点:")}</span>
                    <span className="summary-value">{testResult.nodes?.length || 0} {tr("个")}</span>
                  </div>
                  <Button
                    type="default"
                    size="small"
                    onClick={() => navigate(workflow?.id ? `/workflow-test-results?workflow_id=${workflow.id}` : '/workflow-test-results')}
                    style={{ marginLeft: 'auto' }}
                  >
                    {tr("查看测试结果中心")}
                  </Button>
                </div>
                {testResult.video_summary?.people_counts && (
                  <Table<ReplayGateCount>
                    size="small"
                    dataSource={testResult.video_summary.people_counts}
                    rowKey={row => `${row.node_id}:${row.gate_id}`}
                    pagination={false}
                    columns={[
                      { title: tr("计数线名称"), dataIndex: 'gate_name' },
                      { title: tr("进入"), dataIndex: 'in_count', align: 'right' },
                      { title: tr("离开"), dataIndex: 'out_count', align: 'right' },
                    ]}
                  />
                )}
                {Array.isArray(testResult.video_summary?.tracking_summary) && testResult.video_summary.tracking_summary.length > 0 && (
                  <div style={{ marginTop: 12 }}>
                    {(testResult.video_summary.tracking_summary as TrackingNodeSummary[]).map((summary) => {
                      const degradedPct = Math.round((summary.degraded_ratio || 0) * 100);
                      const degradedReasons = Object.entries(summary.degraded_reasons || {})
                        .map(([reason, cnt]) => `${reason} (${cnt})`)
                        .join(' / ');
                      return (
                        <div
                          key={summary.node_id}
                          style={{
                            padding: 10,
                            marginBottom: 8,
                            borderRadius: 10,
                            border: '1px solid var(--app-line-soft)',
                            background: 'var(--app-surface-strong)',
                          }}
                        >
                          <Space wrap size={6} style={{ marginBottom: 8 }}>
                            <strong style={{ fontSize: 12, color: 'var(--app-text)' }}>{summary.node_name}</strong>
                            {summary.backend ? (
                              <Tag color={summary.backend === 'botsort_reid' ? 'cyan' : 'default'}>
                                {summary.backend === 'botsort_reid' ? 'BoT-SORT ReID' : summary.backend}
                              </Tag>
                            ) : null}
                            {summary.model_contract ? <Tag>{summary.model_contract}</Tag> : null}
                            {summary.degraded_frames > 0 ? (
                              <Tag color="warning">{trf("降级 __VAR0__% (__VAR1__ 帧)", [degradedPct, summary.degraded_frames])}</Tag>
                            ) : summary.backend === 'botsort_reid' ? (
                              <Tag color="success">{tr("ReID 正常")}</Tag>
                            ) : null}
                          </Space>
                          <div style={{
                            display: 'grid',
                            gridTemplateColumns: 'repeat(auto-fit, minmax(110px, 1fr))',
                            gap: 8,
                            fontSize: 12,
                            fontFamily: 'var(--app-font-mono)',
                            fontVariantNumeric: 'tabular-nums',
                          }}>
                            <div><span style={{ color: 'var(--app-text-muted)' }}>{tr("唯一轨迹")}: </span><strong>{summary.unique_track_ids}</strong></div>
                            <div><span style={{ color: 'var(--app-text-muted)' }}>{tr("外观匹配")}: </span><strong>{summary.appearance_matches}</strong></div>
                            <div><span style={{ color: 'var(--app-text-muted)' }}>{tr("运动匹配")}: </span><strong>{summary.motion_matches}</strong></div>
                            <div><span style={{ color: 'var(--app-text-muted)' }}>{tr("遮挡恢复")}: </span><strong>{summary.occlusion_recoveries}</strong></div>
                            <div><span style={{ color: 'var(--app-text-muted)' }}>{tr("离场重激活")}: </span><strong>{summary.reactivations}</strong></div>
                            <div><span style={{ color: 'var(--app-text-muted)' }}>{tr("交叉拒识")}: </span><strong>{summary.rejected_overlaps}</strong></div>
                            {summary.avg_reid_inference_ms != null ? (
                              <div>
                                <span style={{ color: 'var(--app-text-muted)' }}>{tr("ReID 耗时")}: </span>
                                <strong>{summary.avg_reid_inference_ms}ms</strong>
                                {summary.p95_reid_inference_ms != null ? ` (P95 ${summary.p95_reid_inference_ms}ms)` : ''}
                              </div>
                            ) : null}
                          </div>
                          {degradedReasons ? (
                            <Alert
                              type="warning"
                              showIcon
                              style={{ marginTop: 8 }}
                              message={trf("降级原因：__VAR0__", [degradedReasons])}
                            />
                          ) : null}
                        </div>
                      );
                    })}
                  </div>
                )}
              </>
            ) : (
              <>
                <Alert
                  type="error"
                  message={tr("测试失败")}
                  description={testResult.error}
                  icon={<CloseCircleOutlined />}
                  className="result-alert"
                  action={
                    <Space>
                      {testResult.nodes?.length ? (
                        <Button type="link" onClick={() => setShowResultModal(true)}>
                          {tr("查看流程图")}
                        </Button>
                      ) : null}
                      <Button
                        type="link"
                        onClick={() => navigate(workflow?.id ? `/workflow-test-results?workflow_id=${workflow.id}` : '/workflow-test-results')}
                        style={{ color: 'var(--app-danger)' }}
                      >
                        {tr("查看测试结果中心")}
                      </Button>
                    </Space>
                  }
                />
                {testResult.details && (
                  <div className="error-details">
                    <div className="error-title">{tr("错误详情:")}</div>
                    <pre className="error-stack">{testResult.details}</pre>
                  </div>
                )}
              </>
            )}
          </div>
        )}

        {!canRunTest && !testResult && (
          <div className="test-empty">
            <AppEmptyState
              compact
              title={tr("尚未准备测试素材")}
              description={
                canUseVideoSource
                  ? tr("上传图片或视频，或从工作流视频源抓取当前帧")
                  : tr("上传图片或视频后开始测试")
              }
            />
          </div>
        )}
      </div>

      <TestResultModal
        visible={showResultModal}
        onClose={() => setShowResultModal(false)}
        nodes={nodes}
        edges={edges}
        testResult={testResult}
      />
    </div>
  );
};

export default TestPanel;
