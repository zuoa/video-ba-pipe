import { useState } from 'react';
import { Alert, Form, Input, message, Select } from 'antd';
import { DeleteOutlined, PlusOutlined } from '@ant-design/icons';
import { AppButton as Button, AppEmptyState, AppModal } from '@/components/common';
import { tr } from '@/i18n/tr';
import {
  updateFlowRegions,
  type FlowRegionDraft,
  type FlowRegionSettings,
  type FlowWorkflow,
} from '@/services/people-flow';
import './modals.css';

type RegionForm = { regions: FlowRegionDraft[] };

export default function FlowRegionsModal({
  settings,
  workflows,
  onCancel,
  onSave,
}: {
  settings: FlowRegionSettings;
  workflows: FlowWorkflow[];
  onCancel: () => void;
  onSave: (saved: FlowRegionSettings) => void;
}) {
  const [form] = Form.useForm<RegionForm>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const workflowIds = new Set(workflows.map(({ id }) => id));
  const workflowOptions = workflows.map(({ id, name, source, is_active }) => ({
    value: id,
    label: [name, source?.name, !is_active ? tr('已停用') : null].filter(Boolean).join(' · '),
  }));

  async function save({ regions }: RegionForm) {
    if (saving) return;
    setSaving(true);
    setError('');
    try {
      const saved = await updateFlowRegions(regions, settings.version);
      message.success(tr('区域配置已保存'));
      onSave(saved);
    } catch (err) {
      const detail = (err as { response?: { data?: { error?: string } } })?.response?.data?.error;
      setError(tr(detail || '区域配置保存失败'));
    } finally {
      setSaving(false);
    }
  }

  return (
    <AppModal
      open
      kind="form"
      size="md"
      title={tr('区域管理')}
      description={tr('添加区域后，可按区域查看客流数据。')}
      onOk={() => form.submit()}
      okText={tr('保存')}
      cancelText={tr('取消')}
      confirmLoading={saving}
      cancelButtonProps={{ disabled: saving }}
      closable={!saving}
      keyboard={!saving}
      onCancel={onCancel}
    >
      <Form<RegionForm>
        form={form}
        name="people-flow-regions"
        layout="vertical"
        disabled={saving}
        initialValues={{
          regions: settings.regions.map((region) => ({
            ...region,
            workflow_ids: region.workflow_ids.filter((id) => workflowIds.has(id)),
          })),
        }}
        onFinish={save}
      >
        {error && <Alert className="people-flow__region-form-error" type="error" showIcon message={error} />}
        <Form.List name="regions">
          {(fields, { add, remove }) => (
            <>
              {!fields.length && (
                <AppEmptyState
                  compact
                  title={tr('添加区域后，可按区域查看客流数据。')}
                />
              )}
              {fields.map(({ key, name }) => (
                <div className="people-flow__region-row" key={key}>
                  <Form.Item name={[name, 'id']} hidden><Input /></Form.Item>
                  <Form.Item
                    name={[name, 'name']}
                    label={tr('区域名称')}
                    rules={[{ required: true, whitespace: true, message: tr('请输入区域名称') }]}
                  >
                    <Input maxLength={60} />
                  </Form.Item>
                  <Form.Item name={[name, 'workflow_ids']} label={tr('关联编排')}>
                    <Select
                      mode="multiple"
                      allowClear
                      optionFilterProp="label"
                      placeholder={tr('选择客流编排')}
                      options={workflowOptions}
                    />
                  </Form.Item>
                  <Button
                    className="people-flow__region-remove"
                    variant="text"
                    tone="danger"
                    iconOnly
                    icon={<DeleteOutlined />}
                    aria-label={tr('删除区域')}
                    title={tr('删除区域')}
                    onClick={() => remove(name)}
                  />
                </div>
              ))}
              <Button variant="outline" block icon={<PlusOutlined />} onClick={() => add({ name: '', workflow_ids: [] })}>
                {tr('添加区域')}
              </Button>
            </>
          )}
        </Form.List>
      </Form>
    </AppModal>
  );
}
