import { useEffect, useState } from 'react';
import { Link } from '@umijs/max';
import {
  Alert,
  Collapse,
  Form,
  InputNumber,
  Select,
  Slider,
  Switch,
  Tag,
  message,
} from 'antd';
import { ReloadOutlined, SyncOutlined } from '@ant-design/icons';
import { AppButton as Button, AppModal, StatusBadge, useAppConfirm } from '@/components/common';
import { tr, trf } from '@/i18n/tr';
import { getReIdModelBundles, type ReIdModelBundle } from '@/services/api';
import {
  recomputeFlowDedup,
  updateFlowSettings,
  type FlowDedupConfig,
  type FlowDedupRuntime,
  type FlowSettings,
} from '@/services/people-flow';
import './modals.css';

const DEFAULT_DEDUP_CONFIG: FlowDedupConfig = {
  enabled: false,
  model_bundle_id: null,
  reid_backend: 'auto',
  same_camera_threshold: 0.75,
  cross_camera_threshold: 0.65,
  min_crop_height: 48,
  min_cross_camera_seconds: 2.0,
  embedding_retention_days: 1,
};

type DedupFormValues = {
  enabled: boolean;
  model_bundle_id: number | 'auto';
  reid_backend: string;
  same_camera_threshold: number;
  cross_camera_threshold: number;
  min_crop_height: number;
  min_cross_camera_seconds: number;
  embedding_retention_days: number;
};

export default function DedupSettingsModal({
  date,
  config,
  runtime,
  onCancel,
  onSaved,
  onRecomputed,
}: {
  date: string;
  config?: FlowDedupConfig;
  runtime?: FlowDedupRuntime;
  onCancel: () => void;
  onSaved: (settings: FlowSettings) => void;
  onRecomputed: () => void;
}) {
  const [form] = Form.useForm<DedupFormValues>();
  const confirmAction = useAppConfirm();
  const [bundles, setBundles] = useState<ReIdModelBundle[]>([]);
  const [bundlesLoaded, setBundlesLoaded] = useState(false);
  const [saving, setSaving] = useState(false);
  const [recomputing, setRecomputing] = useState(false);
  const [error, setError] = useState('');

  const sameThreshold = Form.useWatch('same_camera_threshold', form);
  const crossThreshold = Form.useWatch('cross_camera_threshold', form);

  const mergedConfig: FlowDedupConfig = {
    ...DEFAULT_DEDUP_CONFIG,
    ...(config || {}),
  };

  useEffect(() => {
    let active = true;
    getReIdModelBundles()
      .then((res) => {
        if (!active) return;
        setBundles(Array.isArray(res?.bundles) ? res.bundles : []);
      })
      .catch(() => {
        if (!active) return;
        setBundles([]);
      })
      .finally(() => {
        if (active) setBundlesLoaded(true);
      });
    return () => {
      active = false;
    };
  }, []);

  const enabledBundles = bundles.filter((bundle) => bundle.enabled);
  const noBundlesAvailable = bundlesLoaded && enabledBundles.length === 0;

  async function handleSubmit(values: DedupFormValues) {
    if (saving) return;
    setSaving(true);
    setError('');
    try {
      const payload: Partial<FlowDedupConfig> = {
        enabled: Boolean(values.enabled),
        model_bundle_id: values.model_bundle_id === 'auto' ? null : Number(values.model_bundle_id),
        reid_backend: values.reid_backend || 'auto',
        same_camera_threshold: Number(values.same_camera_threshold),
        cross_camera_threshold: Math.min(
          Number(values.cross_camera_threshold),
          Number(values.same_camera_threshold),
        ),
        min_crop_height: Number(values.min_crop_height),
        min_cross_camera_seconds: Number(values.min_cross_camera_seconds),
        embedding_retention_days: Number(values.embedding_retention_days),
      };
      const saved = await updateFlowSettings({ dedup: payload });
      message.success(tr('客流去重配置已保存'));
      onSaved(saved);
    } catch (err) {
      const detail = (err as { response?: { data?: { error?: string } } })?.response?.data?.error;
      setError(detail || tr('客流去重配置保存失败'));
    } finally {
      setSaving(false);
    }
  }

  async function handleRecompute() {
    if (recomputing) return;
    setRecomputing(true);
    setError('');
    try {
      const result = await recomputeFlowDedup(date);
      message.success(
        trf('已提交 __VAR0__ 的客流去重重算，共 __VAR1__ 条记录进入队列', [
          result.date,
          String(result.queued_events),
        ]),
      );
      onRecomputed();
    } catch (err) {
      const detail = (err as { response?: { data?: { error?: string } } })?.response?.data?.error;
      setError(detail || tr('提交去重重算失败'));
    } finally {
      setRecomputing(false);
    }
  }

  const bundleOptions = [
    {
      value: 'auto' as const,
      label: tr('自动择优（推荐：OSNet-AIN x1.0 优先）'),
    },
    ...enabledBundles.map((bundle) => {
      const statusLabel =
        bundle.validation_status === 'passed'
          ? tr('已验证')
          : bundle.validation_status === 'failed'
            ? tr('验证失败')
            : tr('待验证');
      return {
        value: bundle.id,
        label: `${bundle.name} (${bundle.embedding_dimension}d · ${statusLabel})`,
      };
    }),
  ];

  const runtimeOnline = Boolean(runtime?.worker_alive);
  const pendingCount = runtime?.pending_count ?? 0;

  return (
    <AppModal
      open
      kind="form"
      size="md"
      title={tr('客流去重设置')}
      description={tr('基于全局人体 ReID 的自然日独立访客（UV）去重与跨点位归并')}
      onOk={() => form.submit()}
      okText={tr('保存')}
      cancelText={tr('取消')}
      confirmLoading={saving}
      cancelButtonProps={{ disabled: saving || recomputing }}
      closable={!saving && !recomputing}
      keyboard={!saving && !recomputing}
      onCancel={onCancel}
    >
      <div className="people-flow__dedup-modal">
        <div className="people-flow__dedup-status">
          <div className="people-flow__dedup-status-row">
            <StatusBadge
              status={runtimeOnline ? 'RUNNING' : 'STOPPED'}
              tone={runtimeOnline ? 'success' : 'muted'}
              size="small"
              text={runtimeOnline ? tr('去重工作线程运行中') : tr('去重工作线程未汇报心跳')}
            />
            {runtime?.active_bundle_name && (
              <Tag color="blue">{runtime.active_bundle_name}</Tag>
            )}
            {runtime?.active_backend && (
              <Tag>{runtime.active_backend}</Tag>
            )}
            {pendingCount > 0 && (
              <Tag icon={<SyncOutlined spin />} color="processing">
                {trf('待处理 __VAR0__ 条', [String(pendingCount)])}
              </Tag>
            )}
          </div>
          {runtime?.recomputing_date && (
            <div className="people-flow__dedup-status-sub">
              {trf('正在重算 __VAR0__ 的去重记录', [runtime.recomputing_date])}
            </div>
          )}
          {runtime?.last_error && (
            <Alert
              type="warning"
              showIcon
              className="people-flow__dedup-alert"
              message={runtime.last_error}
            />
          )}
          {noBundlesAvailable && (
            <Alert
              type="info"
              showIcon
              className="people-flow__dedup-alert"
              message={tr('当前未检测到已启用的 ReID 模型包，开启去重前请先安装人体 ReID 模型')}
              action={
                <Link to="/reid-models" onClick={onCancel}>
                  {tr('前往模型管理')}
                </Link>
              }
            />
          )}
        </div>

        {error && (
          <Alert
            className="people-flow__dedup-alert"
            type="error"
            showIcon
            message={error}
          />
        )}

        <Form<DedupFormValues>
          form={form}
          name="people-flow-dedup-settings"
          layout="vertical"
          disabled={saving}
          initialValues={{
            enabled: mergedConfig.enabled,
            model_bundle_id: mergedConfig.model_bundle_id ?? 'auto',
            reid_backend: mergedConfig.reid_backend || 'auto',
            same_camera_threshold: mergedConfig.same_camera_threshold,
            cross_camera_threshold: mergedConfig.cross_camera_threshold,
            min_crop_height: mergedConfig.min_crop_height,
            min_cross_camera_seconds: mergedConfig.min_cross_camera_seconds,
            embedding_retention_days: mergedConfig.embedding_retention_days,
          }}
          onFinish={handleSubmit}
        >
          <div className="people-flow__dedup-switch-row">
            <div>
              <strong>{tr('启用跨编排客流去重')}</strong>
              <p>{tr('保留原有进出人次口径，同时异步计算自然日去重访客数（UV）与复访标记')}</p>
            </div>
            <Form.Item name="enabled" valuePropName="checked" noStyle>
              <Switch />
            </Form.Item>
          </div>

          <Form.Item
            name="model_bundle_id"
            label={tr('全局统一 ReID 模型')}
            extra={tr('所有摄像头共享同一特征空间；若追踪器模型与全局模型一致将零开销复用特征')}
          >
            <Select options={bundleOptions} loading={!bundlesLoaded} />
          </Form.Item>

          <div className="people-flow__dedup-thresholds">
            <Form.Item
              name="same_camera_threshold"
              label={
                <span className="people-flow__dedup-slider-label">
                  <span>{tr('同机位相似度阈值')}</span>
                  <code>{Number(sameThreshold ?? mergedConfig.same_camera_threshold).toFixed(2)}</code>
                </span>
              }
              extra={tr('值越高越严格，推荐 0.70–0.76')}
            >
              <Slider
                min={0.3}
                max={0.98}
                step={0.01}
                onChange={(val) => {
                  const currentCross = Number(form.getFieldValue('cross_camera_threshold'));
                  if (Number.isFinite(currentCross) && currentCross > val) {
                    form.setFieldValue('cross_camera_threshold', val);
                  }
                }}
              />
            </Form.Item>

            <Form.Item
              name="cross_camera_threshold"
              label={
                <span className="people-flow__dedup-slider-label">
                  <span>{tr('跨机位相似度阈值')}</span>
                  <code>{Number(crossThreshold ?? mergedConfig.cross_camera_threshold).toFixed(2)}</code>
                </span>
              }
              extra={tr('不能高于同机位阈值，推荐 0.62–0.68')}
            >
              <Slider
                min={0.3}
                max={Number(sameThreshold ?? mergedConfig.same_camera_threshold)}
                step={0.01}
              />
            </Form.Item>
          </div>

          <Collapse
            ghost
            size="small"
            className="people-flow__dedup-advanced"
            items={[
              {
                key: 'advanced',
                label: tr('高级参数与隐私保留'),
                forceRender: true,
                children: (
                  <div className="people-flow__dedup-advanced-grid">
                    <Form.Item name="reid_backend" label={tr('推理后端')}>
                      <Select
                        options={[
                          { value: 'auto', label: tr('自动选择') },
                          { value: 'onnxruntime', label: 'ONNX Runtime' },
                          { value: 'tensorrt', label: 'TensorRT' },
                          { value: 'rknn', label: 'RKNN NPU' },
                        ]}
                      />
                    </Form.Item>
                    <Form.Item
                      name="min_crop_height"
                      label={tr('最小行人框高度 (px)')}
                      extra={tr('低于此高度的模糊目标不参与原型更新')}
                    >
                      <InputNumber min={24} max={256} step={4} style={{ width: '100%' }} />
                    </Form.Item>
                    <Form.Item
                      name="min_cross_camera_seconds"
                      label={tr('跨机位最小通行间隔 (秒)')}
                      extra={tr('防止不同摄像头几乎同时抓拍的两人误合并，重叠视野可设 0')}
                    >
                      <InputNumber min={0} max={60} step={0.5} style={{ width: '100%' }} />
                    </Form.Item>
                    <Form.Item
                      name="embedding_retention_days"
                      label={tr('特征向量留存天数')}
                      extra={tr('到期自动销毁生物特征向量，匿名 UV 汇总永久保留')}
                    >
                      <InputNumber min={1} max={7} step={1} style={{ width: '100%' }} />
                    </Form.Item>
                  </div>
                ),
              },
            ]}
          />
        </Form>

        <div className="people-flow__dedup-recompute">
          <div>
            <strong>{trf('重算 __VAR0__ 去重结果', [date])}</strong>
            <p>{tr('调整模型或阈值后，可按当前配置重新回放当日抓拍记录并更新 UV 统计')}</p>
          </div>
          <Button
            icon={<ReloadOutlined />}
            loading={recomputing}
            disabled={saving || recomputing}
            onClick={() => confirmAction({
              tone: 'danger',
              title: trf('确认重新计算 __VAR0__ 的客流去重？', [date]),
              description: tr('将清空当日已有访客归属并由后台按时间顺序重新计算'),
              confirmText: tr('确认重算'),
              onConfirm: handleRecompute,
            })}
          >
            {tr('重新计算当日去重')}
          </Button>
        </div>
      </div>
    </AppModal>
  );
}
